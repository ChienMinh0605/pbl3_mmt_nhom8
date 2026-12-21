"""Baseline B3: Causal CNN-GRU (ABLSTM-adapted, Chen et al., IEEE TMC 2019, d=10s).
Apples-to-apples replacement of BD-TCN (Khối 3) with a strictly causal 2-layer GRU(46->48->10)
on the exact same 46-ch causal features (CD-CNN + PTCM, K=5), same loss
(CE10(w^0.35) + 0.5*Soft-Macro-F1(K6)), same delay d=10s, and K=5 ensemble.
Runs mandatory causality unit test (max|diff| == 0.0 at delay=0/12/20) before training.
"""
import time

import numpy as np
import torch
from torch import nn

import bo_ct18 as CT
import buoc2_sang_loc as B2
import buoc2b_full_ct18 as F18
import buoc2d_fast_stage2 as D2F
import buoc2d_stage2 as D2S
import buoc5a_stage2_cl10_f1 as B5A
import buoc5b_screen_stage1_v5 as B5B
import cham_kiem_cuoi_causalwihar as KC
import common_eval as CE
import kiem_online as KO
import thu_pa2_d12_h8_tcn as PA2
import tn8

SEEDS_5 = (0, 1, 2, 3, 4)


class CausalGRU_S2(nn.Module):
    def __init__(self, c_in=46, hid=48, n_out=10, layers=2, drop=0.25):
        super().__init__()
        self.norm = nn.LayerNorm(c_in)
        self.gru = nn.GRU(c_in, hid, num_layers=layers, batch_first=True, dropout=drop, bidirectional=False)
        self.drop = nn.Dropout(drop)
        self.head = nn.Linear(hid, n_out)

    def forward(self, x_bct):
        # x_bct: [B, C, T] -> logits [B, n_out, T]
        xt = self.norm(x_bct.transpose(1, 2))
        h, _ = self.gru(xt)
        return self.head(self.drop(h)).transpose(1, 2)


def self_test_gru_causal():
    torch.manual_seed(0)
    m = CausalGRU_S2(46, 48, 10, layers=2, drop=0.0).eval()
    n_p = sum(p.numel() for p in m.parameters())
    x1 = torch.randn(1, 46, 220)
    for d_steps in (0, 12, 20):
        t0 = 100
        x2 = x1.clone()
        x2[:, :, t0 + d_steps + 1 :] += 10.0
        with torch.no_grad():
            y1 = m(D2S.shift_future(x1, d_steps))
            y2 = m(D2S.shift_future(x2, d_steps))
        diff = float((y1[:, :, : t0 + 1] - y2[:, :, : t0 + 1]).abs().max().item())
        assert diff == 0.0, f"B3 CausalGRU leak at delay={d_steps}: {diff}"
    print(f"SELF-TEST B3 CausalGRU(46->48x2->10) PASS! {n_p} params ≈ {n_p*4/1024:.1f} KB/seed | max|diff|=0.0", flush=True)
    return n_p


def fit_gru_fold(X_list, y10_list, seed, delay_s=10, crop_len=512, crops_per_ses=2, epochs=60, bs=12):
    torch.set_num_threads(6)
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    d_steps = int(round(delay_s / 0.5))
    model = CausalGRU_S2(46, 48, 10, layers=2, drop=0.25)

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
    opt = torch.optim.AdamW(model.parameters(), lr=3e-3, weight_decay=1e-2)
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
                    xc = Xt[idx][:, st : st + crop_len].copy()
                    yc = yt[idx][st : st + crop_len].copy()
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
            if not torch.isfinite(loss):
                raise ValueError("Non-finite loss in B3 CausalGRU")
            opt.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            sched.step()
    model.eval()
    return model, mu_t, sd_t


def predict_gru_k6(model, mu_t, sd_t, X_raw, delay_s=10):
    d_steps = int(round(delay_s / 0.5))
    with torch.no_grad():
        x = (torch.from_numpy(X_raw.T.copy()).unsqueeze(0) - mu_t) / sd_t
        x = D2S.shift_future(x, d_steps)
        p10 = model(x).softmax(1)[0].T.numpy()
    return (p10 @ B5A.M_10TO6_NP).astype(np.float32)


def main():
    torch.set_num_threads(6)
    t0 = time.time()
    n_p = self_test_gru_causal()
    ds = CE.load_all_datasets()

    # Register external sessions in RAM for kinematics & PTCM feature builder
    for s in ds["test_a"] + ds["room_b"]:
        KO.R6[s] = ds["r_map"][s]
        B2.ENV6L[s] = ds["env_map"][s]
        B2.SPEC6L[s] = ds["spec_map"][s]
        B2.DOP6L[s] = ds["dop_map"][s]
        KO.HINH13[s] = ds["hinh_map"][s]

    kin_rooma = {s: D2S.compute_session_kinematics(s) for s in ds["room_a"]}
    kin_ext = {s: D2S.compute_session_kinematics(s) for s in ds["test_a"] + ds["room_b"]}

    y10_map = {}
    for s in CT.CT18:
        y10_raw = tn8.nhan8(B2.R8[s])
        y6_raw = KO.Y6[s]
        yi = np.full(len(y10_raw), -100, dtype=np.int64)
        for i in range(len(y10_raw)):
            if y10_raw[i] is not None and y6_raw[i] is not None:
                yi[i] = B5A.CL10_TO_IDX[str(y10_raw[i])]
        y10_map[s] = yi

    Pl, Pg, Pn, Pc = F18.load_weighted_combo([("D12_dil_wide_adabn", SEEDS_5, 1.0)])
    rows = []

    # 1. Cross-Location (Loc-A1 <-> Loc-A2), K=5
    print("\n=== B3: Causal CNN-GRU (K=5, d=10s) ===", flush=True)
    (Xg, Xn, Xte_cl), _ = PA2.build_h8_and_features("CHEO", False, Pl, Pg, Pn, Pc, 10, kin_rooma)
    P_list = [{} for _ in SEEDS_5]
    for tr_ds, te_ds, Xm in [(CT.GHE9, CT.NEM9, Xg), (CT.NEM9, CT.GHE9, Xn)]:
        Xl, yl = [Xm[x] for x in tr_ds], [y10_map[x] for x in tr_ds]
        for si, sd in enumerate(SEEDS_5):
            m, mt, st = fit_gru_fold(Xl, yl, sd, 10, crops_per_ses=4)
            for te in te_ds:
                P_list[si][te] = predict_gru_k6(m, mt, st, Xte_cl[te], 10)
    P_cl = {s: np.mean([P_list[si][s] for si in range(5)], 0) for s in ds["room_a"]}
    pr_cl = {s: np.array([CE.K6[i] for i in P_cl[s].argmax(1)], object) for s in ds["room_a"]}
    rows.append(CE.eval_k6("B3 Causal CNN-GRU | Cross-Loc", ds["room_a"], pr_cl, ds["r_map"], ds["y6_map"]))
    CE.temp_guard()

    # 2. LOSO Room-A (18 folds, K=3 seeds to keep runtime concise and fair, or K=5 if fast)
    t_lo = time.time()
    Xte_l, _ = PA2.build_h8_and_features("LOSO", False, Pl, Pg, Pn, Pc, 10, kin_rooma)
    P_list_l = [{} for _ in range(3)]
    for fi, te in enumerate(ds["room_a"]):
        tr_ds = [x for x in ds["room_a"] if x != te]
        Xl, yl = [Xte_l[x] for x in tr_ds], [y10_map[x] for x in tr_ds]
        for si in range(3):
            m, mt, st = fit_gru_fold(Xl, yl, si, 10, crops_per_ses=2)
            P_list_l[si][te] = predict_gru_k6(m, mt, st, Xte_l[te], 10)
        if (fi + 1) % 6 == 0:
            print(f"  [B3 LOSO K=3] {fi+1}/18 ({time.time()-t_lo:.1f}s)", flush=True)
            CE.temp_guard()
    P_lo = {s: np.mean([P_list_l[si][s] for si in range(3)], 0) for s in ds["room_a"]}
    pr_lo = {s: np.array([CE.K6[i] for i in P_lo[s].argmax(1)], object) for s in ds["room_a"]}
    rows.append(CE.eval_k6("B3 Causal CNN-GRU(K3) | LOSO", ds["room_a"], pr_lo, ds["r_map"], ds["y6_map"]))

    # 3. Locked Room-A -> Test-A (5s) & Room-B (13s), K=5
    bundle = torch.load(CE.FINAL_DIR / "causalwihar_ct18_bundle.pt", weights_only=False)
    P_cd_ext = {}
    for sd in SEEDS_5:
        d = torch.load(CE.FINAL_DIR / f"cd_cnn_ct18_sd{sd}.pt", weights_only=False)
        mc = B5B.make_model_v5("D12_dil_wide", 34, 10)
        mc.load_state_dict(d["state_dict"])
        mc.eval()
        for s in ds["test_a"] + ds["room_b"]:
            Xn = ((ds["x34_map"][s] - d["med"]) / d["sd"]).astype(np.float32)
            p = KC.predict_cdcnn_adabn(mc, Xn, 64, 0.05)
            P_cd_ext[s] = p if sd == 0 else (P_cd_ext[s] + p)
    P_cd_ext = {s: P_cd_ext[s] / 5.0 for s in P_cd_ext}
    X_ext = KC.build_holdout_feats(ds["test_a"] + ds["room_b"], P_cd_ext, bundle["d10"]["clf_ptcm"], 10, kin_ext)

    X_ct_all, _ = KC.build_h8_ct18_and_clf(Pl, 10, kin_rooma)
    Xl_all = [X_ct_all[x] for x in ds["room_a"]]
    yl_all = [y10_map[x] for x in ds["room_a"]]
    gru_models = [fit_gru_fold(Xl_all, yl_all, sd, 10, crops_per_ses=2) for sd in SEEDS_5]

    P_ta = {s: np.mean([predict_gru_k6(m, mt, st, X_ext[s], 10) for m, mt, st in gru_models], 0) for s in ds["test_a"]}
    pr_ta = {s: np.array([CE.K6[i] for i in P_ta[s].argmax(1)], object) for s in ds["test_a"]}
    rows.append(CE.eval_k6("B3 Causal CNN-GRU | Test-A (5s)", ds["test_a"], pr_ta, ds["r_map"], ds["y6_map"]))

    P_rb = {s: np.mean([predict_gru_k6(m, mt, st, X_ext[s], 10) for m, mt, st in gru_models], 0) for s in ds["room_b"]}
    pr_rb = {s: np.array([CE.K6[i] for i in P_rb[s].argmax(1)], object) for s in ds["room_b"]}
    rows.append(CE.eval_k6("B3 Causal CNN-GRU | Room-B (13s)", ds["room_b"], pr_rb, ds["r_map"], ds["y6_map"], show_cm=True))

    CE.save_result("b3_cnngru", {"rows": rows, "n_params_gru": n_p, "preds": {"cl": pr_cl, "lo": pr_lo, "ta": pr_ta, "rb": pr_rb}})
    print(f"[B3 DONE] {time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
