"""Bước 1B: Sửa bug seed CNN + vector hóa tăng cường + batch 256 + trọng số lớp mềm + kênh hình dạng tương đối.
Sàng lọc nhanh trên CHÉO 2 chiều (ghe9→nem9, nem9→ghe9), chấm bằng bộ hậu xử lý online sạch (không mat_na_cu).
KHÔNG sửa laptop/, models/, P10L*, kq_sk/*.
Chạy từ Project_Cuoi_Ki/laptop:
    TN_LUOI=6L TN8_EMPTY=1 TN8_FULL=1 TN8_HINH=1 TN8_WALK=1 PYTHONPATH=.:../data/phuc_data/thi_nghiem:../data/phuc_data/thi_nghiem/thu_nhanh \
        ~/.venvs/pbl3/bin/python -W ignore ../data/phuc_data/thi_nghiem/thu_nhanh/thu_cnn_nhanh.py
"""
import os
import pickle
import sys
import time
from pathlib import Path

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
import kiem_online as KO
import kiem_ttv2 as K2
import tn
import tn8
from chuoi import CNN, proba

H = tn.HERE
OUT_DIR = H / "thu_nhanh"
OUT_DIR.mkdir(exist_ok=True)
tn8.bat()

HINH6L = pickle.load(open(H / "hinh6L.pkl", "rb"))
HINH13 = KO.HINH13
R6L = pickle.load(open(H / "tn_prep8fL_ct18.pkl", "rb"))
DT6 = KO.DT6
K6 = KO.K6


def aug_env_vec(x, rng):
    """Tăng cường vector hóa cho đường bao (b, c, t): dịch ±2 ô (lặp mép), cộng uniform(-0.2, 0.2), nhiễu N(0, 0.05)."""
    b, c, t = x.shape
    k = rng.integers(-2, 3, size=b)
    idx = np.clip(np.arange(t)[None, :] - k[:, None], 0, t - 1)
    out = np.take_along_axis(x, idx[:, None, :], axis=2).copy()
    out += rng.uniform(-0.2, 0.2, size=(b, 1, 1)).astype(np.float32)
    out += rng.normal(0.0, 0.05, size=(b, c, t)).astype(np.float32)
    return out


def build_hinh_channels(s):
    """14 kênh hình dạng CSI tương đối từ hinh6L (n, 14, 6) lặp thành (n, 14, 36)."""
    Hm = HINH6L[s].astype(np.float32)
    g = np.log(np.maximum(Hm[:, :13], 1e-6))
    tl = g - g[:, :, :1]
    dlv = Hm[:, 13:14] - Hm[:, 13:14, :1]
    out = np.concatenate([tl, dlv], axis=1)
    out = np.repeat(out, 6, axis=2)
    return np.nan_to_num(out, nan=0.0).astype(np.float32)


def build_inputs(use_hinh=False):
    Xs = {}
    for s in CT.CT18:
        X = tn.env_cnn(s, "env+spec+dop_nhom").astype(np.float32)
        if use_hinh:
            X = np.concatenate([X, build_hinh_channels(s)], axis=1).astype(np.float32)
        Xs[s] = X
    return Xs


def fit_nhanh(cin, n_out, Xtr, ytr, seed, epochs=30, batch_size=256, lr=3e-3, wd=1e-3, w_exp=1.0, label_smoothing=0.0):
    """Sửa bug seed: đặt manual_seed TRƯỚC khi khởi tạo CNN."""
    torch.set_num_threads(4)
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    model = CNN(cin=cin, n_out=n_out)

    # Chuẩn hoá theo tập train
    med = np.median(Xtr, axis=(0, 2))[None, :, None].astype(np.float32)
    sd = (Xtr.std(axis=(0, 2))[None, :, None] + 1e-6).astype(np.float32)
    Xtr_n = ((Xtr - med) / sd).astype(np.float32)

    n_batch = int(np.ceil(len(Xtr_n) / batch_size))
    opt = torch.optim.AdamW(model.parameters(), lr, weight_decay=wd)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, lr, total_steps=epochs * n_batch)

    n = np.bincount(ytr, minlength=n_out).astype(np.float64)
    w_raw = np.where(n > 0, (len(ytr) / (n_out * np.maximum(n, 1.0))) ** w_exp, 0.0)
    w = w_raw / max(w_raw[n > 0].mean(), 1e-12)
    lossf = nn.CrossEntropyLoss(weight=torch.tensor(w, dtype=torch.float32), label_smoothing=label_smoothing)

    model.train()
    for _ in range(epochs):
        perm = rng.permutation(len(Xtr_n))
        for bi in np.array_split(perm, n_batch):
            xb = torch.from_numpy(aug_env_vec(Xtr_n[bi], rng))
            yb = torch.from_numpy(ytr[bi].astype(np.int64))
            loss = lossf(model(xb), yb)
            opt.zero_grad()
            loss.backward()
            opt.step()
            sched.step()
    model.eval()
    n_params = sum(p.numel() for p in model.parameters())
    return model, med, sd, n_params


def run_variant(name, cfg, Xs_cache, Ys, seeds=(0, 1, 2)):
    out_path = OUT_DIR / f"P_{name}_cheo.pkl"
    Xs = Xs_cache[cfg["use_hinh"]]
    cin = Xs[CT.CT18[0]].shape[1]
    n_out = len(tn.CLASSES)

    if out_path.exists():
        saved = pickle.load(open(out_path, "rb"))
        print(f"[SKIP] {name}: đã có {out_path.name} ({saved['n_params']} params, {saved['elapsed']:.1f}s)", flush=True)
        return saved["P"], saved["n_params"], saved["elapsed"]

    t0 = time.time()
    P = {}
    n_params = 0
    for tr_ds, te_ds, tag in [(CT.GHE9, CT.NEM9, "ghe9->nem9"), (CT.NEM9, CT.GHE9, "nem9->ghe9")]:
        Xtr = np.concatenate([Xs[s][Ys[s] != None] for s in tr_ds])  # noqa: E711
        ytr = tn.chi_so(np.concatenate([Ys[s][Ys[s] != None] for s in tr_ds]).astype(str))  # noqa: E711
        Xte = np.concatenate([Xs[s] for s in te_ds])
        cuts = np.cumsum([len(Xs[s]) for s in te_ds])[:-1]
        for sd in seeds:
            ts = time.time()
            model, med, sd_arr, n_params = fit_nhanh(
                cin, n_out, Xtr, ytr, sd,
                epochs=cfg.get("epochs", 30),
                batch_size=cfg.get("batch_size", 256),
                lr=cfg.get("lr", 3e-3),
                wd=cfg.get("wd", 1e-3),
                w_exp=cfg["w_exp"],
                label_smoothing=cfg["ls"],
            )
            Xte_n = ((Xte - med) / sd_arr).astype(np.float32)
            probs = proba(model, Xte_n)
            for s, ph in zip(te_ds, np.split(probs, cuts)):
                P[(sd, s)] = ph
            print(f"  {name} {tag} seed {sd}: {time.time() - ts:.1f}s", flush=True)

    elapsed = time.time() - t0
    pickle.dump({"P": P, "n_params": n_params, "elapsed": elapsed, "cfg": cfg}, open(out_path, "wb"))
    print(f"[DONE] {name}: {n_params} params ({n_params * 4 / 1024:.1f} KB f32), tổng {elapsed:.1f}s", flush=True)
    return P, n_params, elapsed


def fall_prf(preds, ds):
    yt = np.concatenate([KO.Y6[s][KO.Y6[s] != None].astype(str) for s in ds])  # noqa: E711
    yp = np.concatenate([preds[s][KO.Y6[s] != None].astype(str) for s in ds])  # noqa: E711
    p, r, f, _ = precision_recall_fscore_support(yt == "FALL", yp == "FALL", average="binary", zero_division=0)
    return p, r, f


def eval_p(label, P_raw, seeds=(0, 1, 2)):
    P = {s: np.mean([P_raw[(k, s)] for k in seeds], 0) for s in CT.CT18}
    pe = K2.empty_t35_preds(P)
    all_arr = np.concatenate([P[s] for s in CT.CT18], 0)
    dt_pct = 100.0 * (all_arr[:, KO.DT_IDX].sum(1) >= 0.5).mean()

    print(f"\n--- {label} (seeds={seeds}, P(DT5)>=0.5: {dt_pct:.2f}%, TT_v2 + EMPTY-t35) ---", flush=True)
    for mode in ("Online-W", "Online-E tre=0", "Online-E tre=1"):
        if mode == "Online-W":
            dg = {s: DT6[tn8.sang6(tn8.ve9(P[s])).argmax(1)] for s in CT.CT18}
        elif mode == "Online-E tre=0":
            dg = {s: KO.run_loc_delta(P[s], KO.R6[s]["df"]["win_start"].to_numpy(), HINH13[s], tre=0, use_sau=False) for s in CT.CT18}
        else:
            dg = {s: KO.run_loc_delta(P[s], KO.R6[s]["df"]["win_start"].to_numpy(), HINH13[s], tre=1, use_sau=True) for s in CT.CT18}
        preds = {s: K2.gop_online_v2(P[s], KO.R6[s]["df"]["win_start"].to_numpy(), dg[s], pe[s]) for s in CT.CT18}
        f, macro, fp, fr, d2e, erec = K2.score_full(preds)
        gn_p, gn_r, gn_f = fall_prf(preds, CT.NEM9)
        ng_p, ng_r, ng_f = fall_prf(preds, CT.GHE9)
        print(
            f"  {mode:16s} | " + " ".join(f"{c[:4]} {v:.3f}" for c, v in zip(K6, f))
            + f" | mac {macro:.3f} | D->E {d2e:.1f}% | FALL g->n {gn_p:.2f}/{gn_r:.2f}/{gn_f:.2f} | n->g {ng_p:.2f}/{ng_r:.2f}/{ng_f:.2f}",
            flush=True,
        )


def seed_flip(P_raw):
    fl = [((P_raw[(0, s)].argmax(1)) != (P_raw[(1, s)].argmax(1))).mean() for s in CT.CT18]
    dp = [np.abs(P_raw[(0, s)] - P_raw[(1, s)]).mean() for s in CT.CT18]
    return 100.0 * np.mean(fl), np.mean(dp)


def main():
    print("Nạp dữ liệu 6L...", flush=True)
    Ys = {s: tn8.nhan8(R6L[s]) for s in CT.CT18}
    Xs_cache = {
        False: build_inputs(use_hinh=False),
        True: build_inputs(use_hinh=True),
    }

    # --- Test tất định bắt buộc trước khi chạy hàng loạt ---
    print("\n=== TEST TẤT ĐỊNH (C1_fix seed 0 × 2 trên ghe9->nem9) ===", flush=True)
    Xtr = np.concatenate([Xs_cache[False][s][Ys[s] != None] for s in CT.GHE9])  # noqa: E711
    ytr = tn.chi_so(np.concatenate([Ys[s][Ys[s] != None] for s in CT.GHE9]).astype(str))  # noqa: E711
    Xte = Xs_cache[False][CT.NEM9[0]]
    m1, med1, sd1, _ = fit_nhanh(19, 10, Xtr, ytr, 0, epochs=30, batch_size=256, w_exp=1.0, label_smoothing=0.0)
    p1 = proba(m1, ((Xte - med1) / sd1).astype(np.float32))
    m2, med2, sd2, _ = fit_nhanh(19, 10, Xtr, ytr, 0, epochs=30, batch_size=256, w_exp=1.0, label_smoothing=0.0)
    p2 = proba(m2, ((Xte - med2) / sd2).astype(np.float32))
    max_d = float(np.abs(p1 - p2).max())
    print(f"TAT_DINH C1_fix: max|p1 - p2| = {max_d:.2e}", flush=True)
    assert max_d < 1e-5, f"FAIL tất định: max|p1 - p2| = {max_d}"
    print("TAT_DINH PASS!", flush=True)

    # --- Chạy 4 biến thể ---
    variants = [
        ("C1_fix", {"use_hinh": False, "batch_size": 256, "w_exp": 1.0, "ls": 0.0}),
        ("C2_w05", {"use_hinh": False, "batch_size": 256, "w_exp": 0.5, "ls": 0.0}),
        ("C3_w05_hinh", {"use_hinh": True, "batch_size": 256, "w_exp": 0.5, "ls": 0.0}),
        ("C4_w03_hinh", {"use_hinh": True, "batch_size": 256, "w_exp": 0.35, "ls": 0.03}),
    ]
    results = {}
    for name, cfg in variants:
        print(f"\n=== CHẠY {name}: {cfg} ===", flush=True)
        results[name] = run_variant(name, cfg, Xs_cache, Ys, seeds=(0, 1, 2))

    # --- Nạp mốc cũ để so sánh ---
    Px_old = {**pickle.load(open(H / "P10L_cheo_ghe9_nem9/x_env_spec.pkl", "rb")),
              **pickle.load(open(H / "P10L_cheo_nem9_ghe9/x_env_spec.pkl", "rb"))}
    Pc_old = {**pickle.load(open(H / "P10L_cheo_ghe9_nem9/c_esd.pkl", "rb")),
              **pickle.load(open(H / "P10L_cheo_nem9_ghe9/c_esd.pkl", "rb"))}
    Pb_old = {k: 0.5 * (Px_old[k] + Pc_old[k]) for k in Px_old}

    print("\n==================== TỔNG KẾT ĐỘ ỔN ĐỊNH & KÍCH THƯỚC ====================", flush=True)
    fl0, dp0 = seed_flip(Pc_old)
    print(f"C0_old (c_esd cũ)  : 9802 params (38.3 KB f32) | seed0 vs seed1 flip={fl0:.2f}%, mean|dp|={dp0:.4f}", flush=True)
    for name, _ in variants:
        P_raw, npa, el = results[name]
        fl, dp = seed_flip(P_raw)
        print(f"{name:18s}: {npa:5d} params ({npa * 4 / 1024:.1f} KB f32) | time={el:.1f}s | seed0 vs seed1 flip={fl:.2f}%, mean|dp|={dp:.4f}", flush=True)

    print("\n==================== BẢNG CHÉO ONLINE SẠCH (KHÔNG mat_na_cu, TT_v2 + EMPTY-t35) ====================", flush=True)
    eval_p("B0_old (XGB+CNN cũ)", Pb_old, seeds=(0, 1, 2))
    eval_p("C0_old (CNN cũ)", Pc_old, seeds=(0, 1, 2))
    eval_p("C0_old (CNN cũ, 1s)", Pc_old, seeds=(0,))
    for name, _ in variants:
        P_raw, _, _ = results[name]
        eval_p(f"{name} (3 seeds)", P_raw, seeds=(0, 1, 2))
        eval_p(f"{name} (1 seed)", P_raw, seeds=(0,))
        Pens = {k: 0.5 * (P_raw[k] + Px_old[k]) for k in P_raw}
        eval_p(f"{name} + XGB_old", Pens, seeds=(0, 1, 2))


if __name__ == "__main__":
    main()
