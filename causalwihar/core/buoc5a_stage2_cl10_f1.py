"""Pha 5A (Wave 5): Nâng cấp Stage-2 lên 46 kênh vật lý nhân quả + dự đoán đủ 10 lớp CL10
+ loss tổng hợp CE10(w**0.35) + 0.5 * Soft-Macro-F1(K6) + Inner-OOF Calibration (b_FALL, b_LIE)
trên nền Tier 3 (D8+D5+D1).
- CausalTCN_10 (cin=46, ch=40, n_out=10, ~53 KB f32)
- AlignedTCN_10 (cin=46, ch=44, n_out=10, ~70-78 KB f32)
Bắt buộc vượt self_test_stage2_v5() (max|diff| == 0.0) trước khi chạy!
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
import torch.nn.functional as F
from sklearn.metrics import f1_score, precision_recall_fscore_support
from torch import nn

import bo_ct18 as CT
import buoc2_sang_loc as B2
import buoc2b_full_ct18 as F18
import buoc2b_tinh_chinh as B2B
import buoc2d_fast_stage2 as D2F
import buoc2d_stage2 as D2S
import buoc3b_aligned_tcn as B3B
import kiem_online as KO
import tn
import tn8

OUT_DIR = tn.HERE / "thu_nhanh"
K6 = KO.K6
CL10 = KO.CL10
Y6 = KO.Y6
R6 = KO.R6
R8 = B2.R8
HINH13 = KO.HINH13
ENV6L = B2.ENV6L
K6_TO_IDX = D2S.K6_TO_IDX
I_WALK = CL10.index("WALK")
I_STAND = CL10.index("STAND")
SEEDS_5 = (0, 1, 2, 3, 4)
SEEDS_IN = (0, 1)

# Ma trận gộp cố định CL10 -> K6
CL10_TO_K6_NAME = {
    "FALL": "FALL",
    "LIE_DOWN": "LIE_DOWN",
    "DOWN": "DOWN",
    "WALK": "WALK",
    "EMPTY": "EMPTY",
    "BEND": "KHAC",
    "SIT_DOWN": "KHAC",
    "STAND_UP": "KHAC",
    "STILL": "KHAC",
    "STAND": "KHAC",
}
CL10_TO_K6_IDX = np.array([K6_TO_IDX[CL10_TO_K6_NAME[c]] for c in CL10], dtype=np.int64)
M_10TO6_NP = np.zeros((10, 6), dtype=np.float32)
for i10, i6 in enumerate(CL10_TO_K6_IDX):
    M_10TO6_NP[i10, i6] = 1.0
M_10TO6_T = torch.from_numpy(M_10TO6_NP)
CL10_TO_IDX = {c: i for i, c in enumerate(CL10)}
ACT_CENTER_IDX = (CL10_TO_IDX["FALL"], CL10_TO_IDX["LIE_DOWN"], CL10_TO_IDX["SIT_DOWN"])


# --------------------------------------------------------------------------- 8 đặc trưng vật lý nhân quả -> 46 kênh
def compute_phys8(s, p10):
    """8 kênh vật lý bất biến thang đo, 100% nhân quả, NaN-safe, clip [-6, 6]."""
    ws = R6[s]["df"]["win_start"].to_numpy()
    E_raw = ENV6L[s].astype(np.float32)
    E = np.log(np.where(np.isfinite(E_raw), np.maximum(E_raw, 1e-5), np.nan))
    e0 = np.nan_to_num(E[:, 0, :], nan=0.0, posinf=0.0, neginf=0.0)
    e_pre = e0[:, 0:12].mean(1)
    e_mid = e0[:, 12:24]
    e_aft_s = e0[:, 24:36]
    e_aft = e_aft_s.mean(1)
    e_max = e_mid.max(1)
    e_shift = e_aft - e_pre
    e_rise = e_max - e_pre
    e_aft_std = e_aft_s.std(1)
    thr = e_pre[:, None] + 0.5 * np.maximum(e_rise[:, None], 1e-4)
    e_width = (e_mid > thr).mean(1).astype(np.float32)
    e_sharp = e_max - e_mid.mean(1)
    e_dmin = -np.diff(e_mid, axis=1).min(1)

    th, H = HINH13[s]
    idx = np.clip(np.searchsorted(th, ws + 1.5), 0, len(th) - 1)
    Hw = np.nan_to_num(H[idx].astype(np.float32), nan=0.0, posinf=0.0, neginf=0.0)
    Hw_n = Hw / (np.linalg.norm(Hw, axis=1, keepdims=True) + 1e-8)

    n = len(ws)
    d_prev3 = np.zeros(n, dtype=np.float32)
    d_stand = np.zeros(n, dtype=np.float32)
    p_st = p10[:, I_WALK] + p10[:, I_STAND]
    ref = Hw_n[0].copy()
    for t in range(n):
        d_prev3[t] = 1.0 - float(np.dot(Hw_n[t], Hw_n[max(0, t - 6)]))
        d_stand[t] = 1.0 - float(np.dot(Hw_n[t], ref))
        if p_st[t] > 0.75:
            ref = 0.97 * ref + 0.03 * Hw_n[t]
            ref /= (float(np.linalg.norm(ref)) + 1e-8)

    F8 = np.column_stack([e_shift, e_rise, e_aft_std, e_width, e_sharp, e_dmin, d_prev3, d_stand]).astype(np.float32)
    F8 = np.nan_to_num(F8, nan=0.0, posinf=0.0, neginf=0.0)
    return np.clip(F8, -6.0, 6.0)


def build_tcn_feats_46(s, p10, lp_h8, dg_h8, p_ev2_d1, kin_map):
    x38 = B3B.build_tcn_feats_38(s, p10, lp_h8, dg_h8, p_ev2_d1, kin_map)
    x8 = compute_phys8(s, p10)
    return np.nan_to_num(np.hstack([x38, x8]).astype(np.float32), nan=0.0, posinf=0.0, neginf=0.0)


# --------------------------------------------------------------------------- Unit test nhân quả bắt buộc
def self_test_stage2_v5():
    torch.manual_seed(0)
    mc = D2F.CausalTCN_S2_BN(46, 40, 10, drop=0.0)
    mc.train()
    _ = mc(torch.randn(4, 46, 128))
    mc.eval()
    nc = sum(p.numel() for p in mc.parameters())
    x1 = torch.randn(1, 46, 220)
    for d_steps in (0, 12, 20):
        t0 = 100
        x2 = x1.clone()
        x2[:, :, t0 + d_steps + 1:] += 10.0
        with torch.no_grad():
            y1 = mc(D2S.shift_future(x1, d_steps))
            y2 = mc(D2S.shift_future(x2, d_steps))
        diff = float((y1[:, :, :t0 + 1] - y2[:, :, :t0 + 1]).abs().max().item())
        assert diff == 0.0, f"CausalTCN_10 leak at delay={d_steps}: {diff}"
    print(f"SELF-TEST CausalTCN_10(46,40,10) PASS! {nc} params ≈ {nc*4/1024:.1f} KB f32 | max|diff|=0.0 (delay=0/12/20)", flush=True)

    for ds, d_steps in ((6, 12), (10, 20)):
        torch.manual_seed(0)
        ma = B3B.AlignedTCN_S2(46, 44, 10, delay_s=ds, drop=0.0)
        ma.train()
        _ = ma(torch.randn(4, 46, 160))
        ma.eval()
        na = sum(p.numel() for p in ma.parameters())
        t0, T = 150, 300
        xa1 = torch.randn(1, 46, T)
        xa2 = xa1.clone()
        xa2[:, :, t0 + d_steps + 1:] += 10.0
        with torch.no_grad():
            ya1 = ma(xa1)
            ya2 = ma(xa2)
        diff_past = float((ya1[:, :, :t0 + 1] - ya2[:, :, :t0 + 1]).abs().max().item())
        diff_next = float((ya1[:, :, t0 + 1] - ya2[:, :, t0 + 1]).abs().max().item())
        assert diff_past == 0.0, f"AlignedTCN_10 leak at delay={ds}s: {diff_past}"
        assert diff_next > 0.0, f"AlignedTCN_10 boundary inactive at delay={ds}s"
        print(f"SELF-TEST AlignedTCN_10(46,44,10, d={ds}s) PASS! {na} params ≈ {na*4/1024:.1f} KB f32 | diff_past=0.0, diff_next={diff_next:.3e}", flush=True)


# --------------------------------------------------------------------------- Loss CE10 + Soft-Macro-F1(K6)
def soft_macro_f1_k6_loss(logits10, y10, map10to6_idx):
    """Differentiable Soft-Macro-F1 trên 6 lớp K6 (chỉ tính lớp có thật trong batch)."""
    valid = y10 >= 0
    if not valid.any():
        return logits10.sum() * 0.0
    p10 = logits10.softmax(dim=1)  # (B, 10, T)
    p6 = torch.einsum("bct,ck->bkt", p10, M_10TO6_T)  # (B, 6, T)
    y_safe = torch.where(valid, y10, torch.zeros_like(y10))
    y6 = map10to6_idx[y_safe]  # (B, T)
    y6_oh = F.one_hot(y6, num_classes=6).permute(0, 2, 1).float()  # (B, 6, T)
    vm = valid.unsqueeze(1).float()
    p6 = p6 * vm
    y6_oh = y6_oh * vm

    tp = (p6 * y6_oh).sum(dim=(0, 2))
    psum = p6.sum(dim=(0, 2))
    tsum = y6_oh.sum(dim=(0, 2))
    present = tsum > 0
    if not present.any():
        return logits10.sum() * 0.0
    f1_c = (2.0 * tp[present] + 1e-4) / (psum[present] + tsum[present] + 1e-4)
    return 1.0 - f1_c.mean()


def fit_s2v5_fold(arch, X_list, y10_list, seed, delay_s, crop_len=512, crops_per_ses=2, epochs=75, bs=12):
    torch.set_num_threads(4)
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    d_steps = int(round(delay_s / 0.5))

    if arch == "causal":
        model = D2F.CausalTCN_S2_BN(46, 40, 10, drop=0.25)
    elif arch == "aligned":
        model = B3B.AlignedTCN_S2(46, 44, 10, delay_s=delay_s, drop=0.25)
    else:
        raise ValueError(arch)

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
    map10to6_t = torch.from_numpy(CL10_TO_K6_IDX)

    Xt = [x.T.astype(np.float32) for x in X_list]
    yt = [y.astype(np.int64) for y in y10_list]
    centers = [np.where(np.isin(y, ACT_CENTER_IDX))[0] for y in yt]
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
            # Nhiễu nhẹ các kênh còn lại
            bx[:, :6, :] += rng.normal(0.0, 0.03, size=(len(bi), 6, crop_len)).astype(np.float32)
            bx[:, 26:, :] += rng.normal(0.0, 0.03, size=(len(bi), 20, crop_len)).astype(np.float32)

            bxt = (torch.from_numpy(bx) - mu_t) / sd_t
            if arch == "causal":
                bxt = D2S.shift_future(bxt, d_steps)
            byt = torch.from_numpy(by)
            logits = model(bxt)
            loss = loss_ce(logits, byt) + 0.5 * soft_macro_f1_k6_loss(logits, byt, map10to6_t)
            if not torch.isfinite(loss):
                raise ValueError(f"Non-finite loss in fit_s2v5_fold(arch={arch}, seed={seed}, delay={delay_s})")
            opt.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            sched.step()
    model.eval()
    return model, mu_t, sd_t


def predict_s2v5_6(arch, model, mu_t, sd_t, X_raw, delay_s, adabn=False, chunk=128, mom=0.05):
    d_steps = int(round(delay_s / 0.5))
    if not adabn:
        with torch.no_grad():
            x = (torch.from_numpy(X_raw.T.copy()).unsqueeze(0) - mu_t) / sd_t
            if arch == "causal":
                x = D2S.shift_future(x, d_steps)
            p10 = model(x).softmax(1)[0].T.numpy()
    else:
        m = copy.deepcopy(model).eval()
        bns = [mod for mod in m.modules() if isinstance(mod, nn.BatchNorm1d)]
        for bn in bns:
            bn.momentum = mom
        x_un = (torch.from_numpy(X_raw.T.copy()).unsqueeze(0) - mu_t) / sd_t
        x_sh = D2S.shift_future(x_un, d_steps) if arch == "causal" else x_un
        T = x_un.shape[2]
        ctx = 256 if (arch == "aligned" and d_steps == 20) else 128
        outs = []
        with torch.no_grad():
            for i in range(0, T, chunk):
                j = min(T, i + chunk)
                lo = max(0, i - ctx)
                hi = min(T, j + d_steps) if arch == "aligned" else j
                for bn in bns:
                    bn.eval()
                p_win = m(x_sh[:, :, lo:hi]).softmax(1)[0].T.numpy()
                outs.append(p_win[i - lo:j - lo])
                if j - lo >= 16:
                    for bn in bns:
                        bn.train()
                    _ = m(x_un[:, :, lo:j])
        p10 = np.vstack(outs)
    return (p10 @ M_10TO6_NP).astype(np.float32)


# --------------------------------------------------------------------------- Inner-OOF Calibration (b_FALL, b_LIE)
def apply_fl_bias(P6_map, b0, b1):
    b = np.array([b0, b1, 0.0, 0.0, 0.0, 0.0], dtype=np.float32)
    out = {}
    for s, p in P6_map.items():
        lp = np.log(np.maximum(p, 1e-7)) + b
        out[s] = np.array([K6[i] for i in lp.argmax(1)], object)
    return out


def fit_fl_bias(P6_map, keys, d2e_cap=0.5):
    yt = np.concatenate([Y6[x][Y6[x] != None].astype(str) for x in keys])  # noqa: E711
    Pcat = np.vstack([P6_map[x][Y6[x] != None] for x in keys])  # noqa: E711
    lp = np.log(np.maximum(Pcat, 1e-7))
    m_down = yt == "DOWN"
    grid = np.round(np.arange(-1.6, 0.61, 0.2), 2)
    best = None  # (mac, -(abs(b0)+abs(b1)), b0, b1)
    fb = None
    for b0 in grid:
        for b1 in grid:
            b = np.array([b0, b1, 0.0, 0.0, 0.0, 0.0], dtype=np.float32)
            pred_i = (lp + b).argmax(1)
            d2e = 100.0 * float((pred_i[m_down] == 4).mean())
            yp = np.array([K6[i] for i in pred_i], str)
            mac = float(f1_score(yt, yp, labels=K6, average="macro", zero_division=0))
            pen = -(abs(float(b0)) + abs(float(b1)))
            if d2e <= d2e_cap:
                if best is None or (mac, pen) > (best[0], best[1]):
                    best = (mac, pen, float(b0), float(b1))
            if fb is None or (mac, pen) > (fb[0], fb[1]):
                fb = (mac, pen, float(b0), float(b1))
    if best is not None:
        return best[2], best[3]
    return fb[2], fb[3]


def inner_oof_3fold(X_tr_map, y10_map, keys, delay_s, crops_per_ses=3, epochs=65):
    """3-fold group CV nội bộ trong tập train (0% rò rỉ nhóm kiểm) để fit (b_FALL, b_LIE)."""
    Pc_ev, Pc_ad, Pa_ev, Pa_ad = {}, {}, {}, {}
    folds = [keys[0:3], keys[3:6], keys[6:9]]
    for fi in range(3):
        val_k = folds[fi]
        tr_k = [k for k in keys if k not in val_k]
        Xl = [X_tr_map[k] for k in tr_k]
        yl = [y10_map[k] for k in tr_k]
        mc = [fit_s2v5_fold("causal", Xl, yl, sd, delay_s, crop_len=512, crops_per_ses=crops_per_ses, epochs=epochs, bs=12) for sd in SEEDS_IN]
        ma = [fit_s2v5_fold("aligned", Xl, yl, sd, delay_s, crop_len=512, crops_per_ses=crops_per_ses, epochs=epochs, bs=12) for sd in SEEDS_IN]
        for vk in val_k:
            Pc_ev[vk] = np.mean([predict_s2v5_6("causal", m, mt, st, X_tr_map[vk], delay_s, False) for m, mt, st in mc], 0)
            Pc_ad[vk] = np.mean([predict_s2v5_6("causal", m, mt, st, X_tr_map[vk], delay_s, True) for m, mt, st in mc], 0)
            Pa_ev[vk] = np.mean([predict_s2v5_6("aligned", m, mt, st, X_tr_map[vk], delay_s, False) for m, mt, st in ma], 0)
            Pa_ad[vk] = np.mean([predict_s2v5_6("aligned", m, mt, st, X_tr_map[vk], delay_s, True) for m, mt, st in ma], 0)
    return Pc_ev, Pc_ad, Pa_ev, Pa_ad


def print_pr_detail(tag, pr_map):
    yt = np.concatenate([Y6[s][Y6[s] != None].astype(str) for s in CT.CT18])  # noqa: E711
    yp = np.concatenate([pr_map[s][Y6[s] != None].astype(str) for s in CT.CT18])  # noqa: E711
    p, r, f, _ = precision_recall_fscore_support(yt, yp, labels=K6, zero_division=0)
    print(f"    PR {tag:22s}: FALL P={p[0]:.3f} R={r[0]:.3f} F={f[0]:.3f} | LIE P={p[1]:.3f} R={r[1]:.3f} F={f[1]:.3f}", flush=True)


def main():
    torch.set_num_threads(4)
    t_all = time.time()
    self_test_stage2_v5()
    B2B.check_temp_safe()

    kin_map = {s: D2S.compute_session_kinematics(s) for s in CT.CT18}
    y10_map = {}
    for s in CT.CT18:
        y10_raw = tn8.nhan8(R8[s])
        y6_raw = Y6[s]
        yi = np.full(len(y10_raw), -100, dtype=np.int64)
        for i in range(len(y10_raw)):
            if y10_raw[i] is not None and y6_raw[i] is not None:
                yi[i] = CL10_TO_IDX[str(y10_raw[i])]
        y10_map[s] = yi

    s5 = (0, 1, 2, 3, 4)
    D1_Pl, D1_Pg, D1_Pn, D1_Pc = F18.load_weighted_combo([("D1_c1dom_adabn", s5, 1.0)])
    Pl, Pg, Pn, Pc = F18.load_weighted_combo([
        ("D8_dil_mix_adabn", s5, 0.35),
        ("D5_c1dom_mix_adabn", s5, 0.35),
        ("D1_c1dom_adabn", s5, 0.30),
    ])

    summary_path = OUT_DIR / "buoc5a_s2v5_summary.pkl"
    summary = pickle.load(open(summary_path, "rb")) if summary_path.exists() else {"rows": [], "preds": {}, "biases": {}}
    # Chạy d=10s trước, sau đó d=6s
    for delay_s in (10, 6):
        tre = 0 if delay_s == 6 else 1
        wait_s = float(delay_s)
        print(f"\n==================== PHA 5A: Stage2-v5 (46ch, CL10+SoftF1) | d={delay_s}s ====================", flush=True)
        for split, P, D1P, D1oof_fn in [
            ("CHEO", Pc, D1_Pc, lambda s: D1_Pg if s in CT.NEM9 else D1_Pn),
            ("LOSO", Pl, D1_Pl, lambda s: {x: D1_Pl[x] for x in CT.CT18 if x != s}),
        ]:
            if (split, delay_s) in summary["preds"]:
                print(f"  [SKIP] ({split}, d={delay_s}s) đã có trong cache", flush=True)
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

                X_g = {s: build_tcn_feats_46(s, Pg[s], lp_g[s], dg_g[s], pe_g_oof[s], kin_map) for s in CT.GHE9}
                X_n = {s: build_tcn_feats_46(s, Pn[s], lp_n[s], dg_n[s], pe_n_oof[s], kin_map) for s in CT.NEM9}
                X_te = {s: build_tcn_feats_46(s, P[s], lp_te[s], dg_te[s], pe_te_prob[s], kin_map) for s in CT.CT18}

                # Inner 3-fold group OOF cho H8_v2 ref trên train để calibrate Mix3 sạch 100%
                pe_bin_g, _ = D2S.empty_v2_oof(D1_Pg, dg_g, lambda s: {x: D1_Pg[x] for x in CT.GHE9 if x != s}, lambda s: {x: dg_g[x] for x in CT.GHE9 if x != s}, d2e_cap=2.5)
                pe_bin_n, _ = D2S.empty_v2_oof(D1_Pn, dg_n, lambda s: {x: D1_Pn[x] for x in CT.NEM9 if x != s}, lambda s: {x: dg_n[x] for x in CT.NEM9 if x != s}, d2e_cap=2.5)
                oh_g = B3B.oh_from_preds({s: D2S.gop_online_v3(Pg[s], dg_g[s], pe_bin_g[s], eta=0.0) for s in CT.GHE9})
                oh_n = B3B.oh_from_preds({s: D2S.gop_online_v3(Pn[s], dg_n[s], pe_bin_n[s], eta=0.0) for s in CT.NEM9})

                Pc_ev, Pc_ad, Pa_ev, Pa_ad = {}, {}, {}, {}
                Pc_ev_oof, Pc_ad_oof, Pa_ev_oof, Pa_ad_oof = {}, {}, {}, {}
                oh_oof_all = {**oh_g, **oh_n}
                for tr_ds, te_ds, X_tr_m in [(CT.GHE9, CT.NEM9, X_g), (CT.NEM9, CT.GHE9, X_n)]:
                    print(f"  [Inner 3-fold OOF] on {len(tr_ds)} train sessions -> calibrate for {len(te_ds)} test sessions...", flush=True)
                    ce_o, ca_o, ae_o, aa_o = inner_oof_3fold(X_tr_m, y10_map, tr_ds, delay_s, crops_per_ses=3, epochs=65)
                    Pc_ev_oof.update(ce_o); Pc_ad_oof.update(ca_o)
                    Pa_ev_oof.update(ae_o); Pa_ad_oof.update(aa_o)

                    Xl = [X_tr_m[x] for x in tr_ds]
                    yl = [y10_map[x] for x in tr_ds]
                    mc = [fit_s2v5_fold("causal", Xl, yl, sd, delay_s, crop_len=512, crops_per_ses=4, epochs=75, bs=12) for sd in SEEDS_5]
                    ma = [fit_s2v5_fold("aligned", Xl, yl, sd, delay_s, crop_len=512, crops_per_ses=4, epochs=75, bs=12) for sd in SEEDS_5]
                    for te in te_ds:
                        Pc_ev[te] = np.mean([predict_s2v5_6("causal", m, mt, st, X_te[te], delay_s, False) for m, mt, st in mc], 0)
                        Pc_ad[te] = np.mean([predict_s2v5_6("causal", m, mt, st, X_te[te], delay_s, True) for m, mt, st in mc], 0)
                        Pa_ev[te] = np.mean([predict_s2v5_6("aligned", m, mt, st, X_te[te], delay_s, False) for m, mt, st in ma], 0)
                        Pa_ad[te] = np.mean([predict_s2v5_6("aligned", m, mt, st, X_te[te], delay_s, True) for m, mt, st in ma], 0)
                    B2B.check_temp_safe()

                def cal_cheo(P_te_map, P_oof_map):
                    bg = fit_fl_bias(P_oof_map, CT.GHE9, d2e_cap=0.5)
                    bn = fit_fl_bias(P_oof_map, CT.NEM9, d2e_cap=0.5)
                    pr_out = {}
                    pr_out.update(apply_fl_bias({s: P_te_map[s] for s in CT.NEM9}, *bg))
                    pr_out.update(apply_fl_bias({s: P_te_map[s] for s in CT.GHE9}, *bn))
                    return pr_out, {"ghe->nem": bg, "nem->ghe": bn}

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
                X_te = {s: build_tcn_feats_46(s, P[s], lp_te[s], dg_te[s], pe_oof_l[s], kin_map) for s in CT.CT18}

                Pc_ev, Pc_ad, Pa_ev, Pa_ad = {}, {}, {}, {}
                for fi, te in enumerate(CT.CT18):
                    tr_ds = [x for x in CT.CT18 if x != te]
                    Xl = [X_te[x] for x in tr_ds]
                    yl = [y10_map[x] for x in tr_ds]
                    mc = [fit_s2v5_fold("causal", Xl, yl, sd, delay_s, crop_len=512, crops_per_ses=2, epochs=75, bs=12) for sd in SEEDS_5]
                    ma = [fit_s2v5_fold("aligned", Xl, yl, sd, delay_s, crop_len=512, crops_per_ses=2, epochs=75, bs=12) for sd in SEEDS_5]
                    Pc_ev[te] = np.mean([predict_s2v5_6("causal", m, mt, st, X_te[te], delay_s, False) for m, mt, st in mc], 0)
                    Pc_ad[te] = np.mean([predict_s2v5_6("causal", m, mt, st, X_te[te], delay_s, True) for m, mt, st in mc], 0)
                    Pa_ev[te] = np.mean([predict_s2v5_6("aligned", m, mt, st, X_te[te], delay_s, False) for m, mt, st in ma], 0)
                    Pa_ad[te] = np.mean([predict_s2v5_6("aligned", m, mt, st, X_te[te], delay_s, True) for m, mt, st in ma], 0)
                    if (fi + 1) % 6 == 0:
                        print(f"  [LOSO] {fi+1}/18 xong ({time.time()-ts:.0f}s)", flush=True)
                        B2B.check_temp_safe()

                def cal_loso(P_te_map):
                    pr_out, bs_list = {}, []
                    for te in CT.CT18:
                        tr_k = [x for x in CT.CT18 if x != te]
                        b0, b1 = fit_fl_bias(P_te_map, tr_k, d2e_cap=0.5)
                        bs_list.append((b0, b1))
                        pr_out.update(apply_fl_bias({te: P_te_map[te]}, b0, b1))
                    return pr_out, {"med": (float(np.median([z[0] for z in bs_list])), float(np.median([z[1] for z in bs_list])))}

            el = time.time() - ts
            print(f"  (thời gian {split} d={delay_s}s: {el:.1f}s)", flush=True)

            # Tổ hợp xác suất
            Pd_ad = {s: 0.50 * Pc_ad[s] + 0.50 * Pa_ad[s] for s in CT.CT18}
            Pm_ad = {s: 0.45 * Pc_ad[s] + 0.40 * Pa_ad[s] + 0.15 * oh_te[s] for s in CT.CT18}

            if split == "CHEO":
                Pd_oof = {s: 0.50 * Pc_ad_oof[s] + 0.50 * Pa_ad_oof[s] for s in CT.CT18}
                Pm_oof = {s: 0.45 * Pc_ad_oof[s] + 0.40 * Pa_ad_oof[s] + 0.15 * oh_oof_all[s] for s in CT.CT18}
                c_cal, bc = cal_cheo(Pc_ad, Pc_ad_oof)
                a_cal, ba = cal_cheo(Pa_ad, Pa_ad_oof)
                d_cal, bd = cal_cheo(Pd_ad, Pd_oof)
                m_cal, bm = cal_cheo(Pm_ad, Pm_oof)
                summary["biases"][(split, delay_s)] = {"C": bc, "A": ba, "Dual": bd, "Mix3": bm}
            else:
                c_cal, bc = cal_loso(Pc_ad)
                a_cal, ba = cal_loso(Pa_ad)
                d_cal, bd = cal_loso(Pd_ad)
                m_cal, bm = cal_loso(Pm_ad)
                summary["biases"][(split, delay_s)] = {"C": bc, "A": ba, "Dual": bd, "Mix3": bm}

            D2S.print_row(f"d={delay_s}s H8v2+D1E (ref)", pr_h8)
            for mtag, Pmap in [
                ("Causal10 ev", Pc_ev),
                ("Causal10 ad", Pc_ad),
                ("Align10 ev", Pa_ev),
                ("Align10 ad", Pa_ad),
                ("Dual10 ev (50/50)", {s: 0.50 * Pc_ev[s] + 0.50 * Pa_ev[s] for s in CT.CT18}),
                ("Dual10 ad (50/50)", Pd_ad),
                ("Mix3_10 ad (45/40/15)", Pm_ad),
                ("Mix3_10 ev (45/40/15)", {s: 0.45 * Pc_ev[s] + 0.40 * Pa_ev[s] + 0.15 * oh_te[s] for s in CT.CT18}),
            ]:
                pr_raw = {s: np.array([K6[i] for i in Pmap[s].argmax(1)], object) for s in CT.CT18}
                r = D2S.print_row(f"d={delay_s}s {mtag} RAW", pr_raw)
                r_clean = {k: v for k, v in r.items() if k != "tag"}
                summary["rows"].append(dict(split=split, delay=delay_s, tag=f"{mtag}_RAW", **r_clean))
                if mtag in ("Causal10 ev", "Causal10 ad", "Align10 ev", "Align10 ad", "Dual10 ev (50/50)", "Dual10 ad (50/50)", "Mix3_10 ad (45/40/15)"):
                    print_pr_detail(f"{mtag}_RAW", pr_raw)

            for mtag, pr_c, bi in [
                ("Causal10 ad CAL", c_cal, bc),
                ("Align10 ad CAL", a_cal, ba),
                ("Dual10 ad CAL", d_cal, bd),
                ("Mix3_10 ad CAL", m_cal, bm),
            ]:
                r = D2S.print_row(f"d={delay_s}s {mtag} {bi}", pr_c)
                r_clean = {k: v for k, v in r.items() if k != "tag"}
                summary["rows"].append(dict(split=split, delay=delay_s, tag=mtag, **r_clean))
                print_pr_detail(mtag, pr_c)

            if delay_s == 10:
                D2S.print_cm(f"Pha5A {split} d=10s Dual10 ad CAL", d_cal)

            summary["preds"][(split, delay_s)] = {
                "pr_h8": pr_h8, "oh_te": oh_te,
                "Pc_ev": Pc_ev, "Pc_ad": Pc_ad,
                "Pa_ev": Pa_ev, "Pa_ad": Pa_ad,
                "Dual_cal": d_cal, "Mix3_cal": m_cal,
            }
            if split == "CHEO":
                summary["preds"][(split, delay_s)]["oof_train"] = {
                    "Pc_ev": Pc_ev_oof, "Pc_ad": Pc_ad_oof,
                    "Pa_ev": Pa_ev_oof, "Pa_ad": Pa_ad_oof,
                    "oh": oh_oof_all,
                }
            tmp_p = summary_path.with_suffix(".tmp")
            with open(tmp_p, "wb") as f:
                pickle.dump(summary, f)
            tmp_p.rename(summary_path)
            B2B.check_temp_safe()

    print(f"\n[ALL DONE] buoc5a_stage2_cl10_f1.py hoàn tất sau {time.time()-t_all:.1f}s!", flush=True)


if __name__ == "__main__":
    main()
