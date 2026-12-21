"""Baseline B1: RT-Fall (1-RX adapted, Wang et al., IEEE TMC 2017) + WiFall 6-stat features.
Adapts RT-Fall's [5,10] Hz dual-stream statistics, PDR, and TimeLag to single-antenna
ESP32-S3 CSI windows (9 s, 0.5 s hop) with StandardScaler + RBF-SVM (balanced).
Evaluates on: LOSO Room-A, Cross-Location (Loc-A1 <-> Loc-A2), Test-A (5s), Room-B (13s).
"""
import time

import numpy as np
from sklearn.preprocessing import StandardScaler
from sklearn.svm import SVC

import common_eval as CE


def _stream_6stats(x):
    """[N, T] -> [N, 6]: STD, MAD, mean(offset), IQR, entropy, max|velocity|."""
    xf = np.nan_to_num(x.astype(np.float64), nan=0.0, posinf=0.0, neginf=0.0)
    sd = xf.std(axis=1)
    med = np.median(xf, axis=1, keepdims=True)
    mad = np.median(np.abs(xf - med), axis=1)
    mu = xf.mean(axis=1)
    q75 = np.percentile(xf, 75, axis=1)
    q25 = np.percentile(xf, 25, axis=1)
    iqr = q75 - q25
    # Histogram-free normalized energy entropy across time
    ax = np.abs(xf - xf.min(axis=1, keepdims=True)) + 1e-8
    p = ax / ax.sum(axis=1, keepdims=True)
    ent = -(p * np.log(p)).sum(axis=1)
    vel = np.abs(np.diff(xf, axis=1)).max(axis=1)
    return np.stack([sd, mad, mu, iqr, ent, vel], axis=1).astype(np.float32)


def extract_rtfall_feats(env_a, spec_a, dop_a):
    """17 physical features per 9 s window (1-RX adapted RT-Fall / WiFall)."""
    E_raw = env_a[:, 0, :].astype(np.float64)
    E = np.log(np.where(np.isfinite(E_raw), np.maximum(E_raw, 1e-5), np.nan))
    e_raw = np.nan_to_num(E, nan=0.0, posinf=0.0, neginf=0.0)

    # [5,10] Hz / high-velocity proxy from spec[3:5] + dop[4:8]
    S = np.nan_to_num(np.repeat(spec_a.astype(np.float64), 2, axis=2), nan=-20.0, posinf=0.0, neginf=-20.0)
    D = np.nan_to_num(dop_a.astype(np.float64), nan=-20.0, posinf=0.0, neginf=-20.0)
    hi_band = 0.5 * S[:, 3:5, :].mean(axis=1) + 0.5 * D[:, 4:8, :].mean(axis=1)

    s_env = _stream_6stats(e_raw)
    s_hi = _stream_6stats(hi_band)

    # PDR (Power Decline Ratio): mid high-band power - after high-band power
    pdr = (hi_band[:, 12:24].max(axis=1) - hi_band[:, 24:36].mean(axis=1)).astype(np.float32)

    # TimeLag: time offset between peak activity on raw envelope vs high-band proxy
    t_pk_env = np.argmax(np.abs(np.diff(e_raw, axis=1, prepend=e_raw[:, :1])), axis=1)
    t_pk_hi = np.argmax(hi_band, axis=1)
    timelag = ((t_pk_env - t_pk_hi) * 0.25).astype(np.float32)

    env_drop = (e_raw[:, 12:24].max(axis=1) - e_raw[:, 24:36].mean(axis=1)).astype(np.float32)
    env_rise = (e_raw[:, 12:24].max(axis=1) - e_raw[:, 0:12].mean(axis=1)).astype(np.float32)
    e_aft_std = e_raw[:, 24:36].std(axis=1).astype(np.float32)

    X = np.concatenate(
        [s_env, s_hi, pdr[:, None], timelag[:, None], env_drop[:, None], env_rise[:, None], e_aft_std[:, None]],
        axis=1,
    )
    return np.nan_to_num(X, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)


def fit_predict_svm(X_tr, y_tr, X_te_dict, seed=0, cap_major=2500):
    rng = np.random.default_rng(seed)
    idx_keep = []
    for cls in CE.K6:
        ci = np.where(y_tr == cls)[0]
        if cls in ("FALL", "LIE_DOWN") or len(ci) <= cap_major:
            idx_keep.append(ci)
        else:
            idx_keep.append(rng.choice(ci, size=cap_major, replace=False))
    sel = np.concatenate(idx_keep)
    sc = StandardScaler()
    Xs = sc.fit_transform(X_tr[sel])
    clf = SVC(kernel="rbf", C=1.0, class_weight="balanced", random_state=seed)
    clf.fit(Xs, y_tr[sel])
    return {s: clf.predict(sc.transform(Xt)).astype(object) for s, Xt in X_te_dict.items()}


def stack_labeled(sids, f_map, y6_map):
    Xs, ys = [], []
    for s in sids:
        m = y6_map[s] != None  # noqa: E711
        Xs.append(f_map[s][m])
        ys.append(y6_map[s][m].astype(str))
    return np.vstack(Xs), np.concatenate(ys)


def main():
    t0 = time.time()
    ds = CE.load_all_datasets()
    all_sids = ds["room_a"] + ds["test_a"] + ds["room_b"]
    f_map = {s: extract_rtfall_feats(ds["env_map"][s], ds["spec_map"][s], ds["dop_map"][s]) for s in all_sids}
    print(f"=== B1: RT-Fall (1-RX adapted, 17 phys feats + RBF-SVM) ===", flush=True)
    rows = []

    # 1. Cross-Location (Loc-A1 <-> Loc-A2)
    pr_cl = {}
    for tr_ds, te_ds in [(ds["loc_a1"], ds["loc_a2"]), (ds["loc_a2"], ds["loc_a1"])]:
        Xtr, ytr = stack_labeled(tr_ds, f_map, ds["y6_map"])
        pr_cl.update(fit_predict_svm(Xtr, ytr, {s: f_map[s] for s in te_ds}))
    rows.append(CE.eval_k6("B1 RT-Fall | Cross-Loc (A1<->A2)", ds["room_a"], pr_cl, ds["r_map"], ds["y6_map"], binary_fall=True))

    # 2. LOSO Room-A (18 folds)
    pr_lo = {}
    for fi, te in enumerate(ds["room_a"]):
        tr_ds = [x for x in ds["room_a"] if x != te]
        Xtr, ytr = stack_labeled(tr_ds, f_map, ds["y6_map"])
        pr_lo.update(fit_predict_svm(Xtr, ytr, {te: f_map[te]}))
        if (fi + 1) % 6 == 0:
            print(f"  [B1 LOSO] {fi+1}/18 ({time.time()-t0:.1f}s)", flush=True)
    rows.append(CE.eval_k6("B1 RT-Fall | LOSO Room-A", ds["room_a"], pr_lo, ds["r_map"], ds["y6_map"], binary_fall=True))

    # 3. Full Room-A -> Test-A (5s) & Room-B (13s)
    Xtr_all, ytr_all = stack_labeled(ds["room_a"], f_map, ds["y6_map"])
    pr_ta = fit_predict_svm(Xtr_all, ytr_all, {s: f_map[s] for s in ds["test_a"]})
    rows.append(CE.eval_k6("B1 RT-Fall | Test-A (5s)", ds["test_a"], pr_ta, ds["r_map"], ds["y6_map"], binary_fall=True))

    pr_rb = fit_predict_svm(Xtr_all, ytr_all, {s: f_map[s] for s in ds["room_b"]})
    rows.append(CE.eval_k6("B1 RT-Fall | Room-B (13s)", ds["room_b"], pr_rb, ds["r_map"], ds["y6_map"], binary_fall=True, show_cm=True))

    CE.save_result("b1_rtfall", {"rows": rows, "preds": {"cl": pr_cl, "lo": pr_lo, "ta": pr_ta, "rb": pr_rb}})
    print(f"[B1 DONE] {time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
