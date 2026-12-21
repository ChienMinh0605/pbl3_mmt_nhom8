"""Option 2 (PA2): Clean 3-block single-backbone paper-grade pipeline.
  - Block 1: Single Stage-1 CNN architecture: D12_dil_wide_adabn (104.4 KB/seed, dom34 + Causal AdaBN)
  - Block 2: Event posture-transition H8_v2 built strictly from D12 probabilities (~0.8 KB)
             (Screened on CHEO d=10s: PA2-Clean [0 EMPTY_v2 LR] vs PA2-EV2 [D12-EMPTY_v2 LR, ~0.2 KB])
  - Block 3: Single Stage-2 TCN architecture: CausalTCN_10 (46->40->10, 51.3 KB/seed,
             CE10(w**0.35) + 0.5*Soft-Macro-F1(K6), RAW argmax after summing CL10->K6)
Evaluates 1s+1T (mean±std across 5 seeds), 3s+1T, 3s+3T, 5s+1T, 5s+5T on CHEO & LOSO CT18 (d=10s, d=6s).
Mandatory causality unit test (max|diff| == 0.0) runs before any training.
"""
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
from sklearn.metrics import precision_recall_fscore_support
from torch import nn

import bo_ct18 as CT
import buoc2_sang_loc as B2
import buoc2b_full_ct18 as F18
import buoc2b_tinh_chinh as B2B
import buoc2d_fast_stage2 as D2F
import buoc2d_stage2 as D2S
import buoc3b_aligned_tcn as B3B
import buoc5a_stage2_cl10_f1 as B5A
import buoc5d_wave5_champion as B5D
import kiem_online as KO
import tn
import tn8

OUT_DIR = tn.HERE / "thu_nhanh"
K6 = KO.K6
CL10 = KO.CL10
Y6 = KO.Y6
R8 = B2.R8
I_EMPTY = CL10.index("EMPTY")
S1_NAME = "D12_dil_wide_adabn"
S1_KB = 104.4
H8_KB = 0.8
EV2_KB = 0.2
SEEDS_5 = (0, 1, 2, 3, 4)


def self_test_pa2_causal():
    torch.manual_seed(0)
    m = D2F.CausalTCN_S2_BN(46, 40, 10, drop=0.0)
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
        assert diff == 0.0, f"PA2 CausalTCN_10 leak at delay={d_steps}: {diff}"
    tcn_kb = n_params * 4 / 1024.0
    print(
        f"SELF-TEST PA2 CausalTCN_10(46,40,10) PASS! {n_params} params ≈ {tcn_kb:.1f} KB f32 | max|diff|=0.0 (delay=0/12/20)",
        flush=True,
    )
    return tcn_kb


def fit_tcn46_fold(X_list, y10_list, seed, delay_s, crop_len=512, crops_per_ses=2, epochs=75, bs=12):
    torch.set_num_threads(6)
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    d_steps = int(round(delay_s / 0.5))
    model = D2F.CausalTCN_S2_BN(46, 40, 10, drop=0.25)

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
            # Augment log(p10) (6..16) -> p10 (16..26)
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
            if not torch.isfinite(loss):
                raise ValueError(f"Non-finite loss in PA2 (seed={seed}, delay={delay_s})")
            opt.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            sched.step()
    model.eval()
    return model, mu_t, sd_t


def pred_to_k6(P_map):
    return {s: np.array([K6[i] for i in P_map[s].argmax(1)], object) for s in CT.CT18}


def eval_log(tag, kb, P_map, rows, meta, print_ses=False, print_cm=False):
    pr = pred_to_k6(P_map)
    r = D2S.print_row(f"{tag} ({kb:.1f}K)", pr)
    B5A.print_pr_detail(tag, pr)
    if print_cm:
        D2S.print_cm(tag, pr)
    if print_ses:
        B5D.print_session_stats(tag, pr)
    rows.append(dict(kb=round(kb, 1), **meta, **{k: v for k, v in r.items() if k != "tag"}))
    return r, pr


def build_h8_and_features(split, use_ev2, Pl, Pg, Pn, Pc, delay_s, kin_map):
    tre = 0 if delay_s == 6 else 1
    wait_s = float(delay_s)

    if split == "CHEO":
        ev_te = {s: D2F.build_ev_features_v2(s, Pc[s], wait_s) for s in CT.CT18}
        eg = {s: D2F.build_ev_features_v2(s, Pg[s], wait_s) for s in CT.GHE9}
        en = {s: D2F.build_ev_features_v2(s, Pn[s], wait_s) for s in CT.NEM9}
        cg = D2F.fit_ev_lr_5([(eg[x][5], eg[x][6]) for x in CT.GHE9])
        cn = D2F.fit_ev_lr_5([(en[x][5], en[x][6]) for x in CT.NEM9])

        lp_te, dg_te = {}, {}
        for s in CT.CT18:
            lp_te[s], dg_te[s] = D2F.apply_h8_probs(s, Pc[s], wait_s, tre, cg if s in CT.NEM9 else cn, ev_te[s], False)
        lp_g, dg_g, lp_n, dg_n = {}, {}, {}, {}
        for s in CT.GHE9:
            lp_g[s], dg_g[s] = D2F.apply_h8_probs(s, Pg[s], wait_s, tre, cg, eg[s], False)
        for s in CT.NEM9:
            lp_n[s], dg_n[s] = D2F.apply_h8_probs(s, Pn[s], wait_s, tre, cn, en[s], False)

        if use_ev2:
            pe_g, clf_g_ev = B3B.compute_ev2_probs_inner_oof(Pg, dg_g)
            pe_n, clf_n_ev = B3B.compute_ev2_probs_inner_oof(Pn, dg_n)
            pe_te = {
                s: (clf_g_ev if s in CT.NEM9 else clf_n_ev).predict_proba(
                    D2S.build_empty_v2_feats(Pc[s], dg_te[s])
                )[:, 1].astype(np.float32)
                for s in CT.CT18
            }
            p_oof_fn = lambda s: Pg if s in CT.NEM9 else Pn
            dg_tr_fn = lambda s: dg_g if s in CT.NEM9 else dg_n
            pe_bin, _ = D2S.empty_v2_oof(Pc, dg_te, p_oof_fn, dg_tr_fn, d2e_cap=2.5)
            pr_h8 = {s: D2S.gop_online_v3(Pc[s], dg_te[s], pe_bin[s], eta=0.0) for s in CT.CT18}
        else:
            pe_g = {s: Pg[s][:, I_EMPTY] for s in CT.GHE9}
            pe_n = {s: Pn[s][:, I_EMPTY] for s in CT.NEM9}
            pe_te = {s: Pc[s][:, I_EMPTY] for s in CT.CT18}
            pr_h8 = {s: np.array([K6[i] for i in lp_te[s].argmax(1)], object) for s in CT.CT18}

        Xg = {s: B5A.build_tcn_feats_46(s, Pg[s], lp_g[s], dg_g[s], pe_g[s], kin_map) for s in CT.GHE9}
        Xn = {s: B5A.build_tcn_feats_46(s, Pn[s], lp_n[s], dg_n[s], pe_n[s], kin_map) for s in CT.NEM9}
        Xte = {s: B5A.build_tcn_feats_46(s, Pc[s], lp_te[s], dg_te[s], pe_te[s], kin_map) for s in CT.CT18}
        return (Xg, Xn, Xte), pr_h8

    ev_te = {s: D2F.build_ev_features_v2(s, Pl[s], wait_s) for s in CT.CT18}
    clfs = {s: D2F.fit_ev_lr_5([(ev_te[x][5], ev_te[x][6]) for x in CT.CT18 if x != s]) for s in CT.CT18}
    lp_te, dg_te = {}, {}
    for s in CT.CT18:
        lp_te[s], dg_te[s] = D2F.apply_h8_probs(s, Pl[s], wait_s, tre, clfs[s], ev_te[s], False)

    if use_ev2:
        pe_oof, _ = B3B.compute_ev2_probs_inner_oof(Pl, dg_te)
        p_oof_fn = lambda s: {x: Pl[x] for x in CT.CT18 if x != s}
        dg_tr_fn = lambda s: {x: dg_te[x] for x in CT.CT18 if x != s}
        pe_bin, _ = D2S.empty_v2_oof(Pl, dg_te, p_oof_fn, dg_tr_fn, d2e_cap=2.5)
        pr_h8 = {s: D2S.gop_online_v3(Pl[s], dg_te[s], pe_bin[s], eta=0.0) for s in CT.CT18}
        Xte = {s: B5A.build_tcn_feats_46(s, Pl[s], lp_te[s], dg_te[s], pe_oof[s], kin_map) for s in CT.CT18}
    else:
        pr_h8 = {s: np.array([K6[i] for i in lp_te[s].argmax(1)], object) for s in CT.CT18}
        Xte = {s: B5A.build_tcn_feats_46(s, Pl[s], lp_te[s], dg_te[s], Pl[s][:, I_EMPTY], kin_map) for s in CT.CT18}
    return Xte, pr_h8


def run_variant_split(name, use_ev2, tcn_kb, split, delay_s, kin_map, y10_map, rows, preds_dict, do_1seed=True, seed_groups=(3, 5)):
    ts_all = time.time()
    mid_kb = H8_KB + (EV2_KB if use_ev2 else 0.0)
    print(f"\n=== [{name}] {split} CT18 | d={delay_s}s | mid_kb={mid_kb:.1f}K ===", flush=True)

    if do_1seed:
        res_1s = []
        p_s0 = None
        for sd in SEEDS_5:
            Pl, Pg, Pn, Pc = F18.load_weighted_combo([(S1_NAME, (sd,), 1.0)])
            feats, _ = build_h8_and_features(split, use_ev2, Pl, Pg, Pn, Pc, delay_s, kin_map)
            P_out = {}
            if split == "CHEO":
                Xg, Xn, Xte = feats
                for tr_ds, te_ds, Xm in [(CT.GHE9, CT.NEM9, Xg), (CT.NEM9, CT.GHE9, Xn)]:
                    m, mt, st = fit_tcn46_fold([Xm[x] for x in tr_ds], [y10_map[x] for x in tr_ds], sd, delay_s, crops_per_ses=4)
                    for te in te_ds:
                        P_out[te] = B5A.predict_s2v5_6("causal", m, mt, st, Xte[te], delay_s, True)
            else:
                Xte = feats
                for te in CT.CT18:
                    tr_ds = [x for x in CT.CT18 if x != te]
                    m, mt, st = fit_tcn46_fold([Xte[x] for x in tr_ds], [y10_map[x] for x in tr_ds], sd, delay_s, crops_per_ses=2)
                    P_out[te] = B5A.predict_s2v5_6("causal", m, mt, st, Xte[te], delay_s, True)
            pr = pred_to_k6(P_out)
            yt = np.concatenate([Y6[s][Y6[s] != None].astype(str) for s in CT.CT18])  # noqa: E711
            yp = np.concatenate([pr[s][Y6[s] != None].astype(str) for s in CT.CT18])  # noqa: E711
            _, _, f_, _ = precision_recall_fscore_support(yt, yp, labels=K6, zero_division=0)
            res_1s.append((float(f_.mean()), float(f_[0]), float(f_[1]), float(f_[2]), float(f_[3]), float(f_[4]), float(f_[5])))
            if sd == 0:
                p_s0 = P_out
            if split == "LOSO":
                B2B.check_temp_safe()
        arr = np.array(res_1s)
        kb1 = S1_KB + mid_kb + tcn_kb
        print(
            f"  [1-SEED mean±std across 5 seeds | {kb1:.1f} KB] "
            f"mac={arr[:,0].mean():.3f}±{arr[:,0].std():.3f} | "
            f"FALL={arr[:,1].mean():.3f}±{arr[:,1].std():.3f} | "
            f"LIE={arr[:,2].mean():.3f}±{arr[:,2].std():.3f} | "
            f"DOWN={arr[:,3].mean():.3f} WALK={arr[:,4].mean():.3f} EMP={arr[:,5].mean():.3f} KHAC={arr[:,6].mean():.3f}",
            flush=True,
        )
        eval_log(f"{name} 1s+1T(sd0)", kb1, p_s0, rows, dict(model=name, use_ev2=use_ev2, split=split, delay=delay_s, variant="1s_1T_sd0"))
        preds_dict[(name, split, delay_s, "1s_meanstd")] = arr
        preds_dict[(name, split, delay_s, "1s_1T_sd0")] = p_s0
        B2B.check_temp_safe()

    out_last_5 = None
    for n_s in seed_groups:
        seeds = tuple(range(n_s))
        Pl, Pg, Pn, Pc = F18.load_weighted_combo([(S1_NAME, seeds, 1.0)])
        base_kb = n_s * S1_KB + mid_kb
        feats, pr_h8 = build_h8_and_features(split, use_ev2, Pl, Pg, Pn, Pc, delay_s, kin_map)
        oh_te = B3B.oh_from_preds(pr_h8)
        if n_s == 5:
            D2S.print_row(f"{name} H8v2 ref ({n_s}s)", pr_h8)

        P_list = [{} for _ in seeds]
        if split == "CHEO":
            Xg, Xn, Xte = feats
            for tr_ds, te_ds, Xm in [(CT.GHE9, CT.NEM9, Xg), (CT.NEM9, CT.GHE9, Xn)]:
                Xl, yl = [Xm[x] for x in tr_ds], [y10_map[x] for x in tr_ds]
                for si, sd in enumerate(seeds):
                    m, mt, st = fit_tcn46_fold(Xl, yl, sd, delay_s, crops_per_ses=4)
                    for te in te_ds:
                        P_list[si][te] = B5A.predict_s2v5_6("causal", m, mt, st, Xte[te], delay_s, True)
        else:
            Xte = feats
            for fi, te in enumerate(CT.CT18):
                tr_ds = [x for x in CT.CT18 if x != te]
                Xl, yl = [Xte[x] for x in tr_ds], [y10_map[x] for x in tr_ds]
                for si, sd in enumerate(seeds):
                    m, mt, st = fit_tcn46_fold(Xl, yl, sd, delay_s, crops_per_ses=2)
                    P_list[si][te] = B5A.predict_s2v5_6("causal", m, mt, st, Xte[te], delay_s, True)
                if (fi + 1) % 6 == 0:
                    print(f"  [{name} {n_s}s LOSO d={delay_s}s] {fi+1}/18 ({time.time()-ts_all:.0f}s)", flush=True)
                    B2B.check_temp_safe()

        P_ens = {s: np.mean([P_list[si][s] for si in range(len(seeds))], 0) for s in CT.CT18}
        eval_log(f"{name} {n_s}s+1T", base_kb + tcn_kb, P_list[0], rows, dict(model=name, use_ev2=use_ev2, split=split, delay=delay_s, variant=f"{n_s}s_1T"))
        r_ens, _ = eval_log(
            f"{name} {n_s}s+{n_s}T",
            base_kb + n_s * tcn_kb,
            P_ens,
            rows,
            dict(model=name, use_ev2=use_ev2, split=split, delay=delay_s, variant=f"{n_s}s_{n_s}T"),
            print_ses=(n_s == 5 and delay_s == 10),
            print_cm=(n_s == 5 and delay_s == 10),
        )
        preds_dict[(name, split, delay_s, f"{n_s}s_1T")] = P_list[0]
        preds_dict[(name, split, delay_s, f"{n_s}s_{n_s}T")] = P_ens

        if n_s == 5 and delay_s == 10:
            P_mix = {s: 0.75 * P_ens[s] + 0.25 * oh_te[s] for s in CT.CT18}
            eval_log(
                f"{name} {n_s}s+{n_s}T+H8(75/25)",
                base_kb + n_s * tcn_kb,
                P_mix,
                rows,
                dict(model=name, use_ev2=use_ev2, split=split, delay=delay_s, variant="5s_5T_H8_75_25"),
            )
            preds_dict[(name, split, delay_s, "5s_5T_H8_75_25")] = P_mix
            out_last_5 = r_ens
        B2B.check_temp_safe()

    print(f"  [TIME] {name} {split} d={delay_s}s: {time.time()-ts_all:.1f}s", flush=True)
    return out_last_5


def save_summary(out_path, summary):
    tmp_p = out_path.with_suffix(".tmp")
    with open(tmp_p, "wb") as f:
        pickle.dump(summary, f)
    tmp_p.rename(out_path)


def main():
    torch.set_num_threads(6)
    t_all = time.time()
    tcn_kb = self_test_pa2_causal()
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

    out_path = OUT_DIR / "thu_pa2_summary.pkl"
    summary = {"rows": [], "preds": {}, "selected": None}

    # Step A: Screen PA2-Clean vs PA2-EV2 on CHEO d=10s (5s+5T first, fast ~1 min each)
    r_clean = run_variant_split(
        "PA2-Clean", False, tcn_kb, "CHEO", 10, kin_map, y10_map,
        summary["rows"], summary["preds"], do_1seed=False, seed_groups=(5,),
    )
    save_summary(out_path, summary)

    r_ev2 = run_variant_split(
        "PA2-EV2", True, tcn_kb, "CHEO", 10, kin_map, y10_map,
        summary["rows"], summary["preds"], do_1seed=False, seed_groups=(5,),
    )
    save_summary(out_path, summary)

    clean_ok = (r_clean["mac"] >= r_ev2["mac"] - 0.003) and (r_clean["d2e"] <= 1.0)
    if clean_ok:
        sel_name, sel_ev2 = "PA2-Clean", False
    else:
        sel_name, sel_ev2 = "PA2-EV2", True
    summary["selected"] = sel_name
    print(
        f"\n[SELECT] PA2-Clean mac={r_clean['mac']:.3f} D->E={r_clean['d2e']:.2f}% | "
        f"PA2-EV2 mac={r_ev2['mac']:.3f} D->E={r_ev2['d2e']:.2f}% => CHON: {sel_name}",
        flush=True,
    )
    save_summary(out_path, summary)

    # Step B: Complete CHEO d=10s (1s+1T mean±std + 3s+1T + 3s+3T) for selected variant
    run_variant_split(
        sel_name, sel_ev2, tcn_kb, "CHEO", 10, kin_map, y10_map,
        summary["rows"], summary["preds"], do_1seed=True, seed_groups=(3,),
    )
    save_summary(out_path, summary)

    # Step C: Full LOSO CT18 d=10s (1s+1T mean±std, 3s+1T, 3s+3T, 5s+1T, 5s+5T)
    run_variant_split(
        sel_name, sel_ev2, tcn_kb, "LOSO", 10, kin_map, y10_map,
        summary["rows"], summary["preds"], do_1seed=True, seed_groups=(3, 5),
    )
    save_summary(out_path, summary)

    # Step D: Fast d=6s (CHEO + LOSO) for 3s+3T and 5s+5T
    for sp in ("CHEO", "LOSO"):
        run_variant_split(
            sel_name, sel_ev2, tcn_kb, sp, 6, kin_map, y10_map,
            summary["rows"], summary["preds"], do_1seed=False, seed_groups=(3, 5),
        )
        save_summary(out_path, summary)

    print(f"\n[ALL DONE] thu_pa2_d12_h8_tcn.py ({sel_name}) hoàn tất sau {time.time()-t_all:.1f}s!", flush=True)


if __name__ == "__main__":
    main()
