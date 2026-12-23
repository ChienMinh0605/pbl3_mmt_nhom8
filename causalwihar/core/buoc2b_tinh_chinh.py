"""Bước 2B-1: Tinh chỉnh chéo (D1_c1dom, D2_dilated_t, D3_c1dom_w08, X3_dop_dom, Causal AdaBN)
trên CHÉO 2 chiều (ghe9→nem9, nem9→ghe9), chọn tự động best_cnn / second_cnn / best_xgb
và lưu vào thu_nhanh/buoc2b_winners.json.
KHÔNG sửa laptop/, models/, P10L*, kq_sk/*.
"""
import copy
import json
import os
import pickle
import time
import warnings

os.environ.setdefault("TN_LUOI", "6L")
os.environ.setdefault("TN8_EMPTY", "1")
os.environ.setdefault("TN8_FULL", "1")
os.environ.setdefault("TN8_HINH", "1")
os.environ.setdefault("TN8_WALK", "1")

import numpy as np
import torch
from sklearn.utils.class_weight import compute_sample_weight
from torch import nn
from xgboost import XGBClassifier

import bo_ct18 as CT
import buoc2_sang_loc as B2
import kiem_online as KO
import tn
import tn8
from chuoi import CNN, DSBlock, proba

H = tn.HERE
OUT_DIR = H / "thu_nhanh"
OUT_DIR.mkdir(exist_ok=True)

ABS_LOG_COLS = list(range(0, 36)) + list(range(45, 81)) + list(range(90, 150))  # 132 cột log tuyệt đối


def check_temp_safe():
    B2.check_temp_and_cool(limit=92, cool_s=45)
    B2.check_temp_and_cool(limit=95, cool_s=90)


class CNN_T_Dil(nn.Module):
    """CNN_T mở rộng receptive field ở lớp cuối bằng dilation=2 nhưng giữ đúng 9 bước (3 vùng bef/mid/aft)."""
    def __init__(self, cin, n_out=10, ch=(24, 32, 48, 64), drop=0.3):
        super().__init__()
        c0, c1, c2, c3 = ch
        self.body = nn.Sequential(
            nn.Conv1d(cin, c0, 5, 1, 2, bias=False), nn.BatchNorm1d(c0), nn.ReLU(),
            DSBlock(c0, c1, 2),  # 36 -> 18
            DSBlock(c1, c2, 2),  # 18 -> 9
            nn.Conv1d(c2, c2, 5, stride=1, padding=4, dilation=2, groups=c2, bias=False),
            nn.Conv1d(c2, c3, 1, bias=False),
            nn.BatchNorm1d(c3),
            nn.ReLU(),
        )
        self.drop = nn.Dropout(drop)
        self.head = nn.Linear(4 * c3, n_out)

    def forward(self, x, tab=None):
        h = self.body(x)
        feat = torch.cat([
            h[:, :, 0:3].mean(2),
            h[:, :, 3:6].mean(2),
            h[:, :, 3:6].amax(2),
            h[:, :, 6:9].mean(2),
        ], dim=1)
        return self.head(self.drop(feat))


def make_cnn_by_arch(arch, cin, n_out=10):
    if arch == "c1":
        return CNN(cin=cin, n_out=n_out)
    if arch == "cnnt":
        return B2.CNN_T(cin=cin, n_out=n_out, ch=(24, 32, 48, 64), drop=0.30)
    if arch == "cnnt_dil":
        return CNN_T_Dil(cin=cin, n_out=n_out, ch=(24, 32, 48, 64), drop=0.30)
    raise ValueError(f"Unknown arch: {arch}")


def fit_cnn_cfg(cin, n_out, Xtr, ytr, seed, cfg):
    torch.set_num_threads(4)
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    model = make_cnn_by_arch(cfg["arch"], cin, n_out)

    med = np.median(Xtr, axis=(0, 2))[None, :, None].astype(np.float32)
    sd = (Xtr.std(axis=(0, 2))[None, :, None] + 1e-6).astype(np.float32)
    Xtr_n = ((Xtr - med) / sd).astype(np.float32)

    bs = cfg.get("batch_size", 256)
    epochs = cfg["epochs"]
    n_batch = int(np.ceil(len(Xtr_n) / bs))
    opt = torch.optim.AdamW(model.parameters(), cfg.get("lr", 3e-3), weight_decay=cfg.get("wd", 1e-3))
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, cfg.get("lr", 3e-3), total_steps=epochs * n_batch)

    n = np.bincount(ytr, minlength=n_out).astype(np.float64)
    w_raw = np.where(n > 0, (len(ytr) / (n_out * np.maximum(n, 1.0))) ** cfg["w_exp"], 0.0)
    w = w_raw / max(w_raw[n > 0].mean(), 1e-12)
    lossf = nn.CrossEntropyLoss(weight=torch.tensor(w, dtype=torch.float32), label_smoothing=cfg["ls"])
    aug_fn = B2.aug_domain if cfg["aug"] == "domain" else B2.TCN.aug_env_vec

    model.train()
    for _ in range(epochs):
        perm = rng.permutation(len(Xtr_n))
        for bi in np.array_split(perm, n_batch):
            xb = torch.from_numpy(aug_fn(Xtr_n[bi], rng))
            yb = torch.from_numpy(ytr[bi].astype(np.int64))
            loss = lossf(model(xb), yb)
            opt.zero_grad()
            loss.backward()
            opt.step()
            sched.step()
    model.eval()
    return model, med, sd, sum(p.numel() for p in model.parameters())


def predict_causal_adabn(model, Xte_n, chunk=64, mom=0.05):
    """Dự đoán lô chunk nhân quả bằng BN hiện tại, SAU ĐÓ mới cập nhật running_mean/var (momentum=mom)."""
    m = copy.deepcopy(model).eval()
    bns = [mod for mod in m.modules() if isinstance(mod, nn.BatchNorm1d)]
    for bn in bns:
        bn.momentum = mom
    outs = []
    with torch.no_grad():
        for i in range(0, len(Xte_n), chunk):
            xb = torch.from_numpy(np.ascontiguousarray(Xte_n[i:i + chunk], np.float32))
            for bn in bns:
                bn.eval()
            outs.append(m(xb).softmax(1).numpy())
            if len(xb) >= 2:
                for bn in bns:
                    bn.train()
                _ = m(xb)
    return np.vstack(outs)


def run_cnn_2b(name, cfg, Xs, Ys, seeds=(0, 1, 2), do_adabn=False):
    out_path = OUT_DIR / f"P_{name}_cheo.pkl"
    ada_path = OUT_DIR / f"P_{name}_adabn_cheo.pkl"
    if out_path.exists() and (not do_adabn or ada_path.exists()):
        sv = pickle.load(open(out_path, "rb"))
        P_ada = pickle.load(open(ada_path, "rb"))["P"] if do_adabn else None
        print(f"[SKIP] {name}: {sv['n_params']} params, {sv['elapsed']:.1f}s", flush=True)
        return sv["P"], sv["n_params"], sv["elapsed"], P_ada

    cin = Xs[CT.CT18[0]].shape[1]
    n_out = len(tn.CLASSES)
    t0 = time.time()
    P, P_ada = {}, {}
    n_params = 0
    for tr_ds, te_ds, tag in [(CT.GHE9, CT.NEM9, "ghe9->nem9"), (CT.NEM9, CT.GHE9, "nem9->ghe9")]:
        Xtr = np.concatenate([Xs[s][Ys[s] != None] for s in tr_ds])  # noqa: E711
        ytr = tn.chi_so(np.concatenate([Ys[s][Ys[s] != None] for s in tr_ds]).astype(str))  # noqa: E711
        for sd in seeds:
            ts = time.time()
            model, med, sd_arr, n_params = fit_cnn_cfg(cin, n_out, Xtr, ytr, sd, cfg)
            for s in te_ds:
                Xte_n = ((Xs[s] - med) / sd_arr).astype(np.float32)
                P[(sd, s)] = proba(model, Xte_n)
                if do_adabn:
                    P_ada[(sd, s)] = predict_causal_adabn(model, Xte_n, chunk=64, mom=0.05)
            print(f"  {name} {tag} seed {sd}: {time.time() - ts:.1f}s", flush=True)

    elapsed = time.time() - t0
    pickle.dump({"P": P, "n_params": n_params, "elapsed": elapsed, "cfg": cfg}, open(out_path, "wb"))
    if do_adabn:
        pickle.dump({"P": P_ada, "n_params": n_params, "elapsed": elapsed, "cfg": cfg}, open(ada_path, "wb"))
    print(f"[DONE] {name}: {n_params} params ({n_params * 4 / 1024:.1f} KB f32), tổng {elapsed:.1f}s", flush=True)
    return P, n_params, elapsed, (P_ada if do_adabn else None)


def fit_xgb_x3(Xtr, ytr, seed, use_shift_aug=True):
    if use_shift_aug:
        X_m = Xtr.copy()
        X_p = Xtr.copy()
        X_m[:, ABS_LOG_COLS] -= 0.45
        X_p[:, ABS_LOG_COLS] += 0.45
        Xa = np.vstack([Xtr, X_m, X_p])
        ya = np.concatenate([ytr, ytr, ytr])
    else:
        Xa, ya = Xtr, ytr
    sw = compute_sample_weight("balanced", ya)
    m = XGBClassifier(
        n_estimators=200, max_depth=4, learning_rate=0.08,
        min_child_weight=5, subsample=0.8, colsample_bytree=0.5,
        reg_lambda=3.0, eval_metric="mlogloss", n_jobs=4, random_state=seed,
    )
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        m.fit(Xa, ya, sample_weight=sw)
    return m


def run_x3(mot_cols, Ys, seeds=(0, 1, 2)):
    out_path = OUT_DIR / "P_X3_dop_dom_cheo.pkl"
    if out_path.exists():
        sv = pickle.load(open(out_path, "rb"))
        print(f"[SKIP] X3_dop_dom: {sv['n_cols']} cols, ~{sv['kb_1seed']:.1f} KB/seed, {sv['elapsed']:.1f}s", flush=True)
        return sv["P"], sv["kb_1seed"], sv["elapsed"]

    Xs = {s: B2.build_xgb_features(s, mot_cols, use_mot=True) for s in CT.CT18}
    n_cols = Xs[CT.CT18[0]].shape[1]
    t0 = time.time()
    P, node_counts = {}, []
    for tr_ds, te_ds, tag in [(CT.GHE9, CT.NEM9, "ghe9->nem9"), (CT.NEM9, CT.GHE9, "nem9->ghe9")]:
        X_list, y_list = [], []
        for s in tr_ds:
            y = Ys[s]
            act_m = np.isin(y, list(B2.ACT_CLASSES))
            st_idx = np.where((y != None) & ~act_m)[0][::2]  # noqa: E711
            idx = np.sort(np.concatenate([np.where(act_m)[0], st_idx]))
            X_list.append(Xs[s][idx])
            y_list.append(tn.chi_so(y[idx].astype(str)))
        Xtr, ytr = np.vstack(X_list), np.concatenate(y_list)
        for sd in seeds:
            ts = time.time()
            m = fit_xgb_x3(Xtr, ytr, sd, use_shift_aug=True)
            n_nodes = len(m.get_booster().trees_to_dataframe())
            node_counts.append(n_nodes)
            for s in te_ds:
                P[(sd, s)] = m.predict_proba(Xs[s])
            print(f"  X3_dop_dom {tag} seed {sd}: {time.time() - ts:.1f}s (nodes={n_nodes}, ~{n_nodes*16/1024:.0f} KB)", flush=True)

    kb_1seed = float(np.mean(node_counts) * 16.0 / 1024.0)
    elapsed = time.time() - t0
    pickle.dump({"P": P, "n_cols": n_cols, "kb_1seed": kb_1seed, "elapsed": elapsed}, open(out_path, "wb"))
    print(f"[DONE] X3_dop_dom: {n_cols} cols, ~{kb_1seed:.1f} KB/seed, tổng {elapsed:.1f}s", flush=True)
    return P, kb_1seed, elapsed


CNN_CONFIGS = {
    "C1_fix": dict(arch="c1", dom24=False, aug="env", batch_size=256, epochs=30, lr=3e-3, wd=1e-3, w_exp=1.0, ls=0.0),
    "M2_cnnt_dom": dict(arch="cnnt", dom24=True, aug="domain", batch_size=256, epochs=35, lr=3e-3, wd=1e-3, w_exp=1.0, ls=0.0),
    "D1_c1dom": dict(arch="c1", dom24=True, aug="domain", batch_size=256, epochs=35, lr=3e-3, wd=1e-3, w_exp=1.0, ls=0.0),
    "D2_dilated_t": dict(arch="cnnt_dil", dom24=True, aug="domain", batch_size=256, epochs=35, lr=3e-3, wd=1e-3, w_exp=1.0, ls=0.0),
    "D3_c1dom_w08": dict(arch="c1", dom24=True, aug="domain", batch_size=256, epochs=40, lr=3e-3, wd=1e-3, w_exp=0.85, ls=0.02),
}


def main():
    check_temp_safe()
    Ys = {s: tn8.nhan8(B2.R8[s]) for s in CT.CT18}
    mot_cols = tn.cot(B2.R8, "mot")
    Xs24 = B2.build_inputs(use_dom24=True)

    # Sanity check CNN_T_Dil shape
    _tmp = make_cnn_by_arch("cnnt_dil", 24, 10)
    assert _tmp(torch.zeros(2, 24, 36)).shape == (2, 10)
    print(f"CNN_T_Dil params: {sum(p.numel() for p in _tmp.parameters())} | C1_dom params: {sum(p.numel() for p in make_cnn_by_arch('c1', 24, 10).parameters())}", flush=True)

    # Train D1 (with Causal AdaBN), D2, D3
    P_d1, np_d1, _, P_d1_ada = run_cnn_2b("D1_c1dom", CNN_CONFIGS["D1_c1dom"], Xs24, Ys, do_adabn=True)
    check_temp_safe()
    P_d2, np_d2, _, _ = run_cnn_2b("D2_dilated_t", CNN_CONFIGS["D2_dilated_t"], Xs24, Ys, do_adabn=False)
    check_temp_safe()
    P_d3, np_d3, _, _ = run_cnn_2b("D3_c1dom_w08", CNN_CONFIGS["D3_c1dom_w08"], Xs24, Ys, do_adabn=False)
    check_temp_safe()

    # Train X3_dop_dom
    P_x3, kb_x3, _ = run_x3(mot_cols, Ys)
    check_temp_safe()

    # Load previous models
    Px_old = {**pickle.load(open(H / "P10L_cheo_ghe9_nem9/x_env_spec.pkl", "rb")),
              **pickle.load(open(H / "P10L_cheo_nem9_ghe9/x_env_spec.pkl", "rb"))}
    Pc_old = {**pickle.load(open(H / "P10L_cheo_ghe9_nem9/c_esd.pkl", "rb")),
              **pickle.load(open(H / "P10L_cheo_nem9_ghe9/c_esd.pkl", "rb"))}
    Pb_old = {k: 0.5 * (Px_old[k] + Pc_old[k]) for k in Px_old}

    P_c1 = pickle.load(open(OUT_DIR / "P_C1_fix_cheo.pkl", "rb"))["P"]
    P_m2 = pickle.load(open(OUT_DIR / "P_M2_cnnt_dom_cheo.pkl", "rb"))["P"]
    P_x1 = pickle.load(open(OUT_DIR / "P_X1_dop_cheo.pkl", "rb"))["P"]
    P_x2 = pickle.load(open(OUT_DIR / "P_X2_dop_mot_cheo.pkl", "rb"))["P"]

    print("\n==================== BẢNG 2B-1: CHÉO ONLINE SẠCH (TT_v2 + EMPTY-t35) ====================", flush=True)
    B2.eval_p("B0_old (XGB+CNN cũ)", Pb_old)
    all_cnn = {
        "C1_fix": (P_c1, 38.3),
        "M2_cnnt_dom": (P_m2, 45.6),
        "D1_c1dom": (P_d1, np_d1 * 4 / 1024),
        "D2_dilated_t": (P_d2, np_d2 * 4 / 1024),
        "D3_c1dom_w08": (P_d3, np_d3 * 4 / 1024),
    }
    cnn_scores = {}
    for nm, (Pr, kb) in all_cnn.items():
        r = B2.eval_p(f"{nm} ({kb:.1f} KB/s)", Pr, also_t30=True)
        cnn_scores[nm] = r["tre=0 sau=6s"][0]

    # Causal AdaBN check (report separately, check finite)
    ada_ok = all(np.isfinite(v).all() for v in P_d1_ada.values())
    if ada_ok:
        B2.eval_p("D1_c1dom_adabn (causal)", P_d1_ada, also_t30=True)
    else:
        print("D1_c1dom_adabn: CÓ NaN -> bỏ!", flush=True)

    all_xgb = {
        "X1_dop": (P_x1, 743.5),
        "X2_dop_mot": (P_x2, 746.5),
        "X3_dop_dom": (P_x3, kb_x3),
    }
    xgb_scores = {}
    for nm, (Pr, kb) in all_xgb.items():
        r = B2.eval_p(f"{nm} (~{kb:.0f} KB/s)", Pr)
        xgb_scores[nm] = r["tre=0 sau=6s"][0]

    # Pick winners strictly by tre=0 sau=6s clean cross macro
    top_cnns = sorted(cnn_scores.keys(), key=lambda x: cnn_scores[x], reverse=True)
    best_cnn, second_cnn = top_cnns[0], top_cnns[1]
    best_xgb = max(xgb_scores.keys(), key=lambda x: xgb_scores[x])

    # Evaluate ensembles using winners
    print(f"\n==================== TỔ HỢP TOP (best_cnn={best_cnn}, 2nd={second_cnn}, best_xgb={best_xgb}) ====================", flush=True)
    Pc_b, Pc_2, Px_b = all_cnn[best_cnn][0], all_cnn[second_cnn][0], all_xgb[best_xgb][0]
    B2.eval_p(f"{best_cnn} + {best_xgb}", {k: 0.5 * (Pc_b[k] + Px_b[k]) for k in Pc_b}, also_t30=True)
    B2.eval_p(f"{best_cnn} + {second_cnn}", {k: 0.5 * (Pc_b[k] + Pc_2[k]) for k in Pc_b}, also_t30=True)
    B2.eval_p(f"{best_cnn} + {second_cnn} + {best_xgb}", {k: (Pc_b[k] + Pc_2[k] + Px_b[k]) / 3 for k in Pc_b}, also_t30=True)

    # Also test best_cnn + X2_dop_mot if X3 wasn't best or vice versa for comparison
    for xnm in ("X2_dop_mot", "X3_dop_dom", "X1_dop"):
        if xnm != best_xgb:
            Px_o = all_xgb[xnm][0]
            B2.eval_p(f"{best_cnn} + {xnm}", {k: 0.5 * (Pc_b[k] + Px_o[k]) for k in Pc_b}, also_t30=True)

    # Also print CNN + XGB hybrid score to choose best_xgb for ensemble (often X2 beats X1 in ensemble even if X1 higher solo)
    ens_scores = {}
    for xnm, (Px_o, _) in all_xgb.items():
        pe = {k: 0.5 * (Pc_b[k] + Px_o[k]) for k in Pc_b}
        P_m = {s: np.mean([pe[(k, s)] for k in (0, 1, 2)], 0) for s in CT.CT18}
        pe35 = B2.K2.empty_t35_preds(P_m)
        dg = {}
        for s in CT.CT18:
            ws = KO.R6[s]["df"]["win_start"].to_numpy()
            p6 = tn8.sang6(tn8.ve9(P_m[s]))
            lp = B2.loc_delta_fast(p6, ws, B2.HINH13[s], tre=0, giu_nga=0.5, sau=B2.sau_finite(p6, P_m[s], ws, 6.0), win_ev=20)
            dg[s] = KO.DT6[lp.argmax(1)]
        _, mac, *_ = B2.K2.score_full({s: B2.K2.gop_online_v2(P_m[s], KO.R6[s]["df"]["win_start"].to_numpy(), dg[s], pe35[s]) for s in CT.CT18})
        ens_scores[xnm] = float(mac)
    best_xgb_ens = max(ens_scores.keys(), key=lambda x: ens_scores[x])

    winners = {
        "best_cnn": best_cnn,
        "best_cnn_cfg": CNN_CONFIGS[best_cnn],
        "best_cnn_kb_1seed": round(all_cnn[best_cnn][1], 2),
        "second_cnn": second_cnn,
        "second_cnn_cfg": CNN_CONFIGS[second_cnn],
        "second_cnn_kb_1seed": round(all_cnn[second_cnn][1], 2),
        "best_xgb_solo": best_xgb,
        "best_xgb": best_xgb_ens,
        "best_xgb_kb_1seed": round(all_xgb[best_xgb_ens][1], 1),
        "cnn_scores_t0_sau6": {k: round(float(v), 4) for k, v in cnn_scores.items()},
        "xgb_scores_t0_sau6": {k: round(float(v), 4) for k, v in xgb_scores.items()},
        "ens_scores_t0_sau6": {k: round(float(v), 4) for k, v in ens_scores.items()},
    }
    json.dump(winners, open(OUT_DIR / "buoc2b_winners.json", "w"), indent=2)
    print("\n=== WINNERS SAVED ===")
    print(json.dumps(winners, indent=2), flush=True)


if __name__ == "__main__":
    main()
