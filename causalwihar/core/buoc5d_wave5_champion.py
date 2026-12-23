"""Pha 5D (Wave 5): Chung kết Wave 5 (Pure-CNN, 0 XGBoost, Flash ≤ 1.5 MB = 1,536 KB)
Đánh giá Stage-2 v5 (46ch, CL10 + CE10(w**0.35) + 0.5*Soft-Macro-F1(K6)) trên:
  1. Tier3-v5 (~685-763 KB):   D8(5s) + D5(5s) + D1(5s) + Causal10 (+ Dual10/Mix3_10)
  2. TierW5-1M (~998 KB):      D12(3s) + D8(5s) + D5(5s) + D1(5s) + Causal10
  3. TierW5-Quad (~1,207-1,285 KB): D12(5s) + D8(5s) + D5(5s) + D1(5s) + Causal10 (+ Dual10/Mix3_10)
  4. Kiểm chứng trung thực Ablation RF ngắn (RF=15s, dilation 1,2,4,8) vs RF dài (RF=63s, 1,2,4,8,16,32)
     trên cả LOSO (cùng thứ tự kịch bản) và CHÉO (khác thứ tự kịch bản!).
Bắt buộc vượt unit test nhân quả max|diff| == 0.0 cho Causal10_RF15 trước khi chạy.
KHÔNG sửa laptop/, models/, P10L*, kq_sk/*, kiem_cuoi/.
"""
import copy
import os
import pickle
import time

os.environ.setdefault("TN_LUOI", "6L")
os.environ.setdefault("TN8_EMPTY", "1")
os.environ.setdefault("TN8_FULL", "1")
os.environ.setdefault("TN8_HINH", "1")
os.environ.setdefault("TN8_WALK", "1")

import numpy as np
import torch
from sklearn.metrics import f1_score, precision_recall_fscore_support
from torch import nn

import bo_ct18 as CT
import buoc2_sang_loc as B2
import buoc2b_full_ct18 as F18
import buoc2b_tinh_chinh as B2B
import buoc2d_fast_stage2 as D2F
import buoc2d_stage2 as D2S
import buoc3b_aligned_tcn as B3B
import buoc5a_stage2_cl10_f1 as B5A
import kiem_online as KO
import tn
import tn8

OUT_DIR = tn.HERE / "thu_nhanh"
K6 = KO.K6
CL10 = KO.CL10
Y6 = KO.Y6
R8 = B2.R8
SEEDS_5 = (0, 1, 2, 3, 4)


# --------------------------------------------------------------------------- Ablation RF ngắn (15s, d=1,2,4,8)
class CausalTCN_10_RF15(nn.Module):
    """Chỉ 4 block dilation (1,2,4,8) -> RF quá khứ = 30 bước = 15s (không nhớ được thứ tự kịch bản dài!)."""
    def __init__(self, cin=46, ch=40, n_out=10, drop=0.25):
        super().__init__()
        self.in_proj = nn.Sequential(nn.Conv1d(cin, ch, 1, bias=False), nn.BatchNorm1d(ch), nn.ReLU())
        self.blocks = nn.Sequential(*[D2F.CausalDSBlockBN(ch, d, drop=drop) for d in (1, 2, 4, 8)])
        self.head = nn.Conv1d(ch, n_out, 1)

    def forward(self, x):
        return self.head(self.blocks(self.in_proj(x)))


def self_test_rf15():
    torch.manual_seed(0)
    m = CausalTCN_10_RF15(46, 40, 10, drop=0.0)
    m.train()
    _ = m(torch.randn(4, 46, 128))
    m.eval()
    n_params = sum(p.numel() for p in m.parameters())
    x1 = torch.randn(1, 46, 220)
    for d_steps in (0, 12, 20):
        t0 = 100
        x2 = x1.clone()
        x2[:, :, t0 + d_steps + 1:] += 10.0
        with torch.no_grad():
            y1 = m(D2S.shift_future(x1, d_steps))
            y2 = m(D2S.shift_future(x2, d_steps))
        diff = float((y1[:, :, :t0 + 1] - y2[:, :, :t0 + 1]).abs().max().item())
        assert diff == 0.0, f"RF15 leak at delay={d_steps}: {diff}"
    print(f"SELF-TEST CausalTCN_10_RF15(46,40,10) PASS! {n_params} params ≈ {n_params*4/1024:.1f} KB f32 | max|diff|=0.0", flush=True)
    return n_params


def fit_rf15_fold(X_list, y10_list, seed, delay_s, crop_len=512, crops_per_ses=2, epochs=75, bs=12):
    torch.set_num_threads(6)
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    d_steps = int(round(delay_s / 0.5))
    model = CausalTCN_10_RF15(46, 40, 10, drop=0.25)

    all_x = np.vstack(X_list)
    mu = all_x.mean(0).astype(np.float32)
    sd = (all_x.std(0) + 1e-6).astype(np.float32)
    mu_t = torch.from_numpy(mu)[None, :, None]
    sd_t = torch.from_numpy(sd)[None, :, None]

    y_valid = np.concatenate([y[y >= 0] for y in y10_list])
    cnt = np.bincount(y_valid, minlength=10).astype(np.float64)
    w_raw = np.where(cnt > 0, (len(y_valid) / (10.0 * np.maximum(cnt, 1.0))) ** 0.35, 0.0)
    w = w_raw / max(w_raw[cnt > 0].mean(), 1e-12)
    loss_ce = nn.CrossEntropyLoss(weight=torch.tensor(w, dtype=torch.float32), ignore_index=-100)
    map10to6_t = torch.from_numpy(B5A.CL10_TO_K6_IDX)

    Xt = [x.T.astype(np.float32) for x in X_list]
    yt = [y.astype(np.int64) for y in y10_list]
    centers = [np.where(np.isin(y, B5A.ACT_CENTER_IDX))[0] for y in yt]
    n_ses = len(Xt)
    total_crops = n_ses * crops_per_ses
    n_batch = int(np.ceil(total_crops / bs))
    opt = torch.optim.AdamW(model.parameters(), lr=3e-3, weight_decay=1.5e-2)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, 3e-3, total_steps=epochs * n_batch)

    model.train()
    for _ in range(epochs):
        samples = []
        for idx in range(n_ses):
            L = Xt[idx].shape[1]
            c_idx = centers[idx]
            for _ in range(crops_per_ses):
                if L > crop_len:
                    if len(c_idx) > 0 and rng.random() < 0.5:
                        ct = int(c_idx[rng.integers(0, len(c_idx))])
                        jitter = int(rng.integers(-crop_len // 3, crop_len // 3 + 1))
                        st = int(np.clip(ct - crop_len // 2 + jitter, 0, L - crop_len))
                    else:
                        st = int(rng.integers(0, L - crop_len + 1))
                    xc = Xt[idx][:, st:st + crop_len].copy()
                    yc = yt[idx][st:st + crop_len].copy()
                else:
                    pad_w = crop_len - L
                    xc = np.pad(Xt[idx], ((0, 0), (0, pad_w)), mode="edge")
                    yc = np.pad(yt[idx], (0, pad_w), constant_values=-100)
                samples.append((xc, yc))
        order = rng.permutation(total_crops)
        for bi in np.array_split(order, n_batch):
            bx = np.stack([samples[i][0] for i in bi], axis=0)
            by = np.stack([samples[i][1] for i in bi], axis=0)
            sc = rng.uniform(0.85, 1.20, size=(len(bi), 1, 1)).astype(np.float32)
            ns = rng.normal(0.0, 0.12, size=(len(bi), 10, crop_len)).astype(np.float32)
            lp_a = bx[:, 6:16, :] * sc + ns
            lp_m = lp_a - lp_a.max(axis=1, keepdims=True)
            ep = np.exp(lp_m)
            bx[:, 6:16, :] = lp_a
            bx[:, 16:26, :] = ep / ep.sum(axis=1, keepdims=True)
            bx[:, :6, :] += rng.normal(0.0, 0.03, size=(len(bi), 6, crop_len)).astype(np.float32)
            bx[:, 26:, :] += rng.normal(0.0, 0.03, size=(len(bi), 20, crop_len)).astype(np.float32)
            bxt = D2S.shift_future((torch.from_numpy(bx) - mu_t) / sd_t, d_steps)
            byt = torch.from_numpy(by)
            logits = model(bxt)
            loss = loss_ce(logits, byt) + 0.5 * B5A.soft_macro_f1_k6_loss(logits, byt, map10to6_t)
            opt.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            sched.step()
    model.eval()
    return model, mu_t, sd_t


def print_session_stats(title, pr_map):
    ses = []
    for s in CT.CT18:
        m = Y6[s] != None  # noqa: E711
        yt, yp = Y6[s][m].astype(str), pr_map[s][m].astype(str)
        fs = f1_score(yt, yp, labels=K6, average=None, zero_division=0)
        ses.append((float(fs.mean()), s, fs[0], fs[1], fs[4]))
    ses.sort()
    macs = [z[0] for z in ses]
    print(f"  [SES] {title}: min={macs[0]:.3f} | med={np.median(macs):.3f} | max={macs[-1]:.3f}", flush=True)
    print("    Worst 4: " + ", ".join(f"{'G' if s in CT.GHE9 else 'N'}:{s[4:13]}={m:.3f}(F{f0:.2f}/L{f1:.2f}/E{f4:.2f})" for m, s, f0, f1, f4 in ses[:4]), flush=True)
    print("    Best 3:  " + ", ".join(f"{'G' if s in CT.GHE9 else 'N'}:{s[4:13]}={m:.3f}(F{f0:.2f}/L{f1:.2f}/E{f4:.2f})" for m, s, f0, f1, f4 in ses[-3:]), flush=True)


def main():
    torch.set_num_threads(6)
    t_all = time.time()
    B5A.self_test_stage2_v5()
    rf15_params = self_test_rf15()
    B2B.check_temp_safe()

    kin_map = {s: D2S.compute_session_kinematics(s) for s in CT.CT18}
    y10_map = {}
    for s in CT.CT18:
        y10_raw = tn8.nhan8(R8[s])
        y6_raw = Y6[s]
        yi = np.full(len(y10_raw), -100, dtype=np.int64)
        for i in range(len(y10_raw)):
            if y10_raw[i] is not None and y6_raw[i] is not None:
                yi[i] = B5A.CL10_TO_IDX[str(y10_raw[i])]
        y10_map[s] = yi

    s5, s3 = (0, 1, 2, 3, 4), (0, 1, 2)
    D1_Pl, D1_Pg, D1_Pn, D1_Pc = F18.load_weighted_combo([("D1_c1dom_adabn", s5, 1.0)])

    tiers = [
        (
            "TierW5-1M D12(3s)+D8+D5+D1 (~998K C10)",
            [("D12_dil_wide_adabn", s3, 0.25), ("D8_dil_mix_adabn", s5, 0.25), ("D5_c1dom_mix_adabn", s5, 0.25), ("D1_c1dom_adabn", s5, 0.25)],
            947.2, False, True,
        ),
        (
            "TierW5-Quad D12+D8+D5+D1(5s) (~1207K/1285K)",
            [("D12_dil_wide_adabn", s5, 0.25), ("D8_dil_mix_adabn", s5, 0.25), ("D5_c1dom_mix_adabn", s5, 0.25), ("D1_c1dom_adabn", s5, 0.25)],
            1155.9, True, True,
        ),
        (
            "TierW5-QuadW D12(.35)+D8(.25)+D5(.20)+D1(.20)",
            [("D12_dil_wide_adabn", s5, 0.35), ("D8_dil_mix_adabn", s5, 0.25), ("D5_c1dom_mix_adabn", s5, 0.20), ("D1_c1dom_adabn", s5, 0.20)],
            1155.9, False, False,
        ),
    ]

    out_path = OUT_DIR / "buoc5d_wave5_summary.pkl"
    summary = pickle.load(open(out_path, "rb")) if out_path.exists() else {"rows": [], "preds": {}}

    # 1) Chạy 3 bậc Wave 5 (d=10s trước, rồi d=6s cho TierW5-Quad)
    for lbl, parts, s1_kb, do_aligned, do_d6 in tiers:
        Pl, Pg, Pn, Pc = F18.load_weighted_combo(parts)
        delays = (10, 6) if do_d6 else (10,)
        print(f"\n==================== {lbl} (Stage-1={s1_kb:.1f} KB) ====================", flush=True)
        for delay_s in delays:
            tre = 0 if delay_s == 6 else 1
            wait_s = float(delay_s)
            for split, P, D1P, D1oof_fn in [
                ("CHEO", Pc, D1_Pc, lambda s: D1_Pg if s in CT.NEM9 else D1_Pn),
                ("LOSO", Pl, D1_Pl, lambda s: {x: D1_Pl[x] for x in CT.CT18 if x != s}),
            ]:
                if (lbl, split, delay_s) in summary["preds"]:
                    print(f"  [SKIP] ({lbl}, {split}, d={delay_s}s)", flush=True)
                    continue
                print(f"\n--- {split} CT18 | d={delay_s}s ---", flush=True)
                ev_te = {s: D2F.build_ev_features_v2(s, P[s], wait_s) for s in CT.CT18}
                ts = time.time()

                if split == "CHEO":
                    eg = {s: D2F.build_ev_features_v2(s, Pg[s], wait_s) for s in CT.GHE9}
                    en = {s: D2F.build_ev_features_v2(s, Pn[s], wait_s) for s in CT.NEM9}
                    cg = D2F.fit_ev_lr_5([(eg[x][5], eg[x][6]) for x in CT.GHE9])
                    cn = D2F.fit_ev_lr_5([(en[x][5], en[x][6]) for x in CT.NEM9])
                    lp_te, dg_te = {}, {}
                    for s in CT.CT18:
                        lp_te[s], dg_te[s] = D2F.apply_h8_probs(s, P[s], wait_s, tre, cg if s in CT.NEM9 else cn, ev_te[s], False)
                    lp_g, dg_g, lp_n, dg_n = {}, {}, {}, {}
                    for s in CT.GHE9:
                        lp_g[s], dg_g[s] = D2F.apply_h8_probs(s, Pg[s], wait_s, tre, cg, eg[s], False)
                    for s in CT.NEM9:
                        lp_n[s], dg_n[s] = D2F.apply_h8_probs(s, Pn[s], wait_s, tre, cn, en[s], False)
                    dg_tr_fn = lambda s: dg_g if s in CT.NEM9 else dg_n
                    pe_g_oof, clf_g_ev = B3B.compute_ev2_probs_inner_oof(D1_Pg, dg_g)
                    pe_n_oof, clf_n_ev = B3B.compute_ev2_probs_inner_oof(D1_Pn, dg_n)
                    pe_te_prob = {
                        s: (clf_g_ev if s in CT.NEM9 else clf_n_ev).predict_proba(D2S.build_empty_v2_feats(D1P[s], dg_te[s]))[:, 1].astype(np.float32)
                        for s in CT.CT18
                    }
                    pe_bin, _ = D2S.empty_v2_oof(D1P, dg_te, D1oof_fn, dg_tr_fn, d2e_cap=2.5)
                    pr_h8 = {s: D2S.gop_online_v3(P[s], dg_te[s], pe_bin[s], eta=0.0) for s in CT.CT18}
                    oh_te = B3B.oh_from_preds(pr_h8)
                    X_g = {s: B5A.build_tcn_feats_46(s, Pg[s], lp_g[s], dg_g[s], pe_g_oof[s], kin_map) for s in CT.GHE9}
                    X_n = {s: B5A.build_tcn_feats_46(s, Pn[s], lp_n[s], dg_n[s], pe_n_oof[s], kin_map) for s in CT.NEM9}
                    X_te = {s: B5A.build_tcn_feats_46(s, P[s], lp_te[s], dg_te[s], pe_te_prob[s], kin_map) for s in CT.CT18}

                    Pc_ad, Pa_ad = {}, ({} if do_aligned else None)
                    Prf_ad = {}
                    for tr_ds, te_ds, X_tr_m in [(CT.GHE9, CT.NEM9, X_g), (CT.NEM9, CT.GHE9, X_n)]:
                        Xl = [X_tr_m[x] for x in tr_ds]
                        yl = [y10_map[x] for x in tr_ds]
                        mc = [B5A.fit_s2v5_fold("causal", Xl, yl, sd, delay_s, crop_len=512, crops_per_ses=4, epochs=75, bs=12) for sd in SEEDS_5]
                        mr = [fit_rf15_fold(Xl, yl, sd, delay_s, crop_len=512, crops_per_ses=4, epochs=75, bs=12) for sd in SEEDS_5] if (lbl.startswith("TierW5-Quad ") and delay_s == 10) else None
                        ma = [B5A.fit_s2v5_fold("aligned", Xl, yl, sd, delay_s, crop_len=512, crops_per_ses=4, epochs=75, bs=12) for sd in SEEDS_5] if do_aligned else None
                        for te in te_ds:
                            Pc_ad[te] = np.mean([B5A.predict_s2v5_6("causal", m, mt, st, X_te[te], delay_s, True) for m, mt, st in mc], 0)
                            if mr is not None:
                                Prf_ad[te] = np.mean([B5A.predict_s2v5_6("causal", m, mt, st, X_te[te], delay_s, True) for m, mt, st in mr], 0)
                            if ma is not None:
                                Pa_ad[te] = np.mean([B5A.predict_s2v5_6("aligned", m, mt, st, X_te[te], delay_s, True) for m, mt, st in ma], 0)
                else:
                    clfs = {s: D2F.fit_ev_lr_5([(ev_te[x][5], ev_te[x][6]) for x in CT.CT18 if x != s]) for s in CT.CT18}
                    lp_te, dg_te = {}, {}
                    for s in CT.CT18:
                        lp_te[s], dg_te[s] = D2F.apply_h8_probs(s, P[s], wait_s, tre, clfs[s], ev_te[s], False)
                    dg_tr_fn = lambda s: {x: dg_te[x] for x in CT.CT18 if x != s}
                    pe_oof_l, _ = B3B.compute_ev2_probs_inner_oof(D1P, dg_te)
                    pe_bin, _ = D2S.empty_v2_oof(D1P, dg_te, D1oof_fn, dg_tr_fn, d2e_cap=2.5)
                    pr_h8 = {s: D2S.gop_online_v3(P[s], dg_te[s], pe_bin[s], eta=0.0) for s in CT.CT18}
                    oh_te = B3B.oh_from_preds(pr_h8)
                    X_te = {s: B5A.build_tcn_feats_46(s, P[s], lp_te[s], dg_te[s], pe_oof_l[s], kin_map) for s in CT.CT18}

                    Pc_ad, Pa_ad = {}, ({} if do_aligned else None)
                    Prf_ad = {}
                    for fi, te in enumerate(CT.CT18):
                        tr_ds = [x for x in CT.CT18 if x != te]
                        Xl = [X_te[x] for x in tr_ds]
                        yl = [y10_map[x] for x in tr_ds]
                        mc = [B5A.fit_s2v5_fold("causal", Xl, yl, sd, delay_s, crop_len=512, crops_per_ses=2, epochs=75, bs=12) for sd in SEEDS_5]
                        Pc_ad[te] = np.mean([B5A.predict_s2v5_6("causal", m, mt, st, X_te[te], delay_s, True) for m, mt, st in mc], 0)
                        if lbl.startswith("TierW5-Quad ") and delay_s == 10:
                            mr = [fit_rf15_fold(Xl, yl, sd, delay_s, crop_len=512, crops_per_ses=2, epochs=75, bs=12) for sd in SEEDS_5]
                            Prf_ad[te] = np.mean([B5A.predict_s2v5_6("causal", m, mt, st, X_te[te], delay_s, True) for m, mt, st in mr], 0)
                        if do_aligned:
                            ma = [B5A.fit_s2v5_fold("aligned", Xl, yl, sd, delay_s, crop_len=512, crops_per_ses=2, epochs=75, bs=12) for sd in SEEDS_5]
                            Pa_ad[te] = np.mean([B5A.predict_s2v5_6("aligned", m, mt, st, X_te[te], delay_s, True) for m, mt, st in ma], 0)
                        if (fi + 1) % 6 == 0:
                            print(f"  [LOSO] {fi+1}/18 xong ({time.time()-ts:.0f}s)", flush=True)
                            B2B.check_temp_safe()

                print(f"  ({split} d={delay_s}s: {time.time()-ts:.1f}s)", flush=True)
                D2S.print_row(f"d={delay_s}s H8v2+D1E (ref)", pr_h8)
                pr_c = {s: np.array([K6[i] for i in Pc_ad[s].argmax(1)], object) for s in CT.CT18}
                rc = D2S.print_row(f"d={delay_s}s Causal10_RF63 ad (+51.3K)", pr_c)
                B5A.print_pr_detail("Causal10_RF63", pr_c)
                summary["rows"].append(dict(tier=lbl, split=split, delay=delay_s, mode="Causal10_RF63", kb=round(s1_kb + 51.3, 1), **{k: v for k, v in rc.items() if k != "tag"}))

                pr_ch = {s: np.array([K6[i] for i in (0.75 * Pc_ad[s] + 0.25 * oh_te[s]).argmax(1)], object) for s in CT.CT18}
                rch = D2S.print_row(f"d={delay_s}s C10+H8v2(75/25) (+51.3K)", pr_ch)
                B5A.print_pr_detail("C10+H8v2(75/25)", pr_ch)
                summary["rows"].append(dict(tier=lbl, split=split, delay=delay_s, mode="C10_H8v2", kb=round(s1_kb + 51.3, 1), **{k: v for k, v in rch.items() if k != "tag"}))

                if Prf_ad:
                    pr_rf = {s: np.array([K6[i] for i in Prf_ad[s].argmax(1)], object) for s in CT.CT18}
                    rf_kb = round(rf15_params * 4 / 1024.0, 1)
                    rrf = D2S.print_row(f"d={delay_s}s [ABL] Causal10_RF15 ad (+{rf_kb}K)", pr_rf)
                    B5A.print_pr_detail("Causal10_RF15", pr_rf)
                    summary["rows"].append(dict(tier=lbl, split=split, delay=delay_s, mode="Causal10_RF15", kb=round(s1_kb + rf_kb, 1), **{k: v for k, v in rrf.items() if k != "tag"}))

                if Pa_ad is not None:
                    a_kb = 69.0 if delay_s == 6 else 77.4
                    dual_kb = round(s1_kb + 51.3 + a_kb, 1)
                    for mtag, Pmap in [
                        ("Dual10(50/50)", {s: 0.50 * Pc_ad[s] + 0.50 * Pa_ad[s] for s in CT.CT18}),
                        ("Dual10(65C/35A)", {s: 0.65 * Pc_ad[s] + 0.35 * Pa_ad[s] for s in CT.CT18}),
                        ("Mix3_10(55C/30A/15H)", {s: 0.55 * Pc_ad[s] + 0.30 * Pa_ad[s] + 0.15 * oh_te[s] for s in CT.CT18}),
                        ("Mix3_10(45C/40A/15H)", {s: 0.45 * Pc_ad[s] + 0.40 * Pa_ad[s] + 0.15 * oh_te[s] for s in CT.CT18}),
                    ]:
                        pr_m = {s: np.array([K6[i] for i in Pmap[s].argmax(1)], object) for s in CT.CT18}
                        rm = D2S.print_row(f"d={delay_s}s {mtag} ad ({dual_kb:.0f}K)", pr_m)
                        B5A.print_pr_detail(mtag, pr_m)
                        summary["rows"].append(dict(tier=lbl, split=split, delay=delay_s, mode=mtag, kb=dual_kb, **{k: v for k, v in rm.items() if k != "tag"}))

                if lbl.startswith("TierW5-Quad ") and delay_s == 10:
                    D2S.print_cm(f"{lbl} | {split} | d=10s Causal10_RF63", pr_c)
                    print_session_stats(f"{lbl} | {split} | d=10s Causal10_RF63", pr_c)
                    if Pa_ad is not None:
                        pr_m3 = {s: np.array([K6[i] for i in (0.55 * Pc_ad[s] + 0.30 * Pa_ad[s] + 0.15 * oh_te[s]).argmax(1)], object) for s in CT.CT18}
                        D2S.print_cm(f"{lbl} | {split} | d=10s Mix3_10(55/30/15)", pr_m3)
                        print_session_stats(f"{lbl} | {split} | d=10s Mix3_10(55/30/15)", pr_m3)

                summary["preds"][(lbl, split, delay_s)] = {"pr_h8": pr_h8, "oh_te": oh_te, "Pc_ad": Pc_ad, "Pa_ad": Pa_ad, "Prf_ad": Prf_ad}
                tmp_p = out_path.with_suffix(".tmp")
                with open(tmp_p, "wb") as f:
                    pickle.dump(summary, f)
                tmp_p.rename(out_path)
                B2B.check_temp_safe()

    print(f"\n[ALL DONE] buoc5d_wave5_champion.py hoàn tất sau {time.time()-t_all:.1f}s!", flush=True)


if __name__ == "__main__":
    main()
