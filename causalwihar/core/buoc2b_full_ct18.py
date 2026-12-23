"""Bước 2B-2 (chạy trọn gói qua đêm): FULL CT18 cho D1_c1dom (5s) + D2_dilated_t (5s)
mỗi lượt lưu song song 3 bản suy luận (0 giây train thêm!):
  - frozen: BatchNorm đóng băng từ tập train
  - adabn:  Causal AdaBN (chunk=64, mom=0.05, 100% nhân quả, reset mỗi buổi)
  - anc:    Anchored Causal AdaBN (alpha=0.6, var_floor=0.25*var_train chống suy biến phương sai)
Kèm X3_dop_dom (3s, ~819 KB/seed) và đánh giá đầy đủ H8_online (tre=0 sau=6s) + PT-0_cal (0% rò rỉ).
Checkpoint nguyên tử từng (buổi, seed), kiểm nhiệt sensors mỗi 9 lượt.
KHÔNG sửa laptop/, models/, P10L*, kq_sk/*.
"""
import argparse
import copy
import os
import pickle
import time
from collections import Counter

os.environ.setdefault("TN_LUOI", "6L")
os.environ.setdefault("TN8_EMPTY", "1")
os.environ.setdefault("TN8_FULL", "1")
os.environ.setdefault("TN8_HINH", "1")
os.environ.setdefault("TN8_WALK", "1")

import numpy as np
import torch
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import f1_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from torch import nn

import bo_ct18 as CT
import buoc2_sang_loc as B2
import buoc2b_tinh_chinh as B2B
import dong_tac as DT
import kiem_online as KO
import kiem_ttv2 as K2
import tn
import tn8
import trong
from chuoi import proba
from tu_the import AC, su_kien

H = tn.HERE
OUT_DIR = H / "thu_nhanh"
FULL_DIR = OUT_DIR / "full_ct18"
FULL_DIR.mkdir(parents=True, exist_ok=True)
K6 = KO.K6
DT6 = KO.DT6
R8 = B2.R8
R6 = KO.R6
Y6 = KO.Y6
HINH13 = KO.HINH13
ENV6L = B2.ENV6L
DOP6L = B2.DOP6L


# --------------------------------------------------------------------------- Anchored Causal AdaBN
def predict_anchored_adabn(model, Xte_n, chunk=64, mom=0.05, alpha=0.6, var_floor=0.25):
    """100% nhân quả, neo vào thống kê train (mu0, var0) để không suy biến phương sai khi phòng trống lâu."""
    m = copy.deepcopy(model).eval()
    bns = [mod for mod in m.modules() if isinstance(mod, nn.BatchNorm1d)]
    mu0s = [bn.running_mean.clone() for bn in bns]
    var0s = [bn.running_var.clone() for bn in bns]
    mu_emas = [mu0.clone() for mu0 in mu0s]
    var_emas = [v0.clone() for v0 in var0s]
    for bn in bns:
        bn.momentum = mom

    outs = []
    with torch.no_grad():
        for i in range(0, len(Xte_n), chunk):
            xb = torch.from_numpy(np.ascontiguousarray(Xte_n[i:i + chunk], np.float32))
            # 1) Áp thống kê neo (chỉ từ train + quá khứ < i) -> dự đoán
            for bn, mu0, v0, mu_e, v_e in zip(bns, mu0s, var0s, mu_emas, var_emas):
                bn.running_mean.copy_((1.0 - alpha) * mu0 + alpha * mu_e)
                bn.running_var.copy_((1.0 - alpha) * v0 + alpha * torch.maximum(v_e, var_floor * v0))
                bn.eval()
            outs.append(m(xb).softmax(1).numpy())
            # 2) Cập nhật EMA sau khi đã dự đoán
            if len(xb) >= 2:
                for bn, mu_e, v_e in zip(bns, mu_emas, var_emas):
                    bn.running_mean.copy_(mu_e)
                    bn.running_var.copy_(v_e)
                    bn.train()
                _ = m(xb)
                for j, bn in enumerate(bns):
                    mu_emas[j] = bn.running_mean.clone()
                    var_emas[j] = bn.running_var.clone()
    return np.vstack(outs)


def self_test_anchored():
    _m = B2B.make_cnn_by_arch("c1", 24, 10).eval()
    _x = np.zeros((200, 24, 36), np.float32)
    _p = predict_anchored_adabn(_m, _x, chunk=64, mom=0.05, alpha=0.6, var_floor=0.25)
    assert _p.shape == (200, 10) and np.isfinite(_p).all() and np.allclose(_p.sum(1), 1.0, atol=1e-5)
    print("SELF-TEST predict_anchored_adabn PASS!", flush=True)


# --------------------------------------------------------------------------- Checkpoint training helpers
def atomic_dump(obj, path):
    tmp = path.with_suffix(".tmp")
    with open(tmp, "wb") as f:
        pickle.dump(obj, f)
    tmp.rename(path)


def train_cnn_split_3modes(model_name, cfg, split_name, tr_ds, te_ds, Xs, Ys, seeds=(0, 1, 2, 3, 4), loso=False):
    dirs = {
        "frz": FULL_DIR / model_name / split_name,
        "ada": FULL_DIR / f"{model_name}_adabn" / split_name,
        "anc": FULL_DIR / f"{model_name}_anc" / split_name,
    }
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)
    cin = Xs[CT.CT18[0]].shape[1]
    n_out = len(tn.CLASSES)
    cnt = 0

    def done_all(s, sd):
        return all((d / f"{s}_{sd}.pkl").exists() for d in dirs.values())

    if not loso:
        need_seeds = [sd for sd in seeds if not all(done_all(s, sd) for s in te_ds)]
        if not need_seeds:
            print(f"  [SKIP] {model_name}/{split_name} (đủ 3 chế độ)", flush=True)
            return
        Xtr = np.concatenate([Xs[s][Ys[s] != None] for s in tr_ds])  # noqa: E711
        ytr = tn.chi_so(np.concatenate([Ys[s][Ys[s] != None] for s in tr_ds]).astype(str))  # noqa: E711
        for sd in need_seeds:
            ts = time.time()
            model, med, sd_arr, _ = B2B.fit_cnn_cfg(cin, n_out, Xtr, ytr, sd, cfg)
            for s in te_ds:
                Xte_n = ((Xs[s] - med) / sd_arr).astype(np.float32)
                atomic_dump(proba(model, Xte_n), dirs["frz"] / f"{s}_{sd}.pkl")
                atomic_dump(B2B.predict_causal_adabn(model, Xte_n, chunk=64, mom=0.05), dirs["ada"] / f"{s}_{sd}.pkl")
                atomic_dump(predict_anchored_adabn(model, Xte_n, chunk=64, mom=0.05, alpha=0.6, var_floor=0.25), dirs["anc"] / f"{s}_{sd}.pkl")
            cnt += 1
            print(f"  [CNN] {model_name}/{split_name} seed={sd}: {time.time()-ts:.1f}s", flush=True)
            if cnt % 9 == 0:
                B2B.check_temp_safe()
    else:
        for te in te_ds:
            tr = [s for s in tr_ds if s != te]
            need = [sd for sd in seeds if not done_all(te, sd)]
            if not need:
                continue
            Xtr = np.concatenate([Xs[s][Ys[s] != None] for s in tr])  # noqa: E711
            ytr = tn.chi_so(np.concatenate([Ys[s][Ys[s] != None] for s in tr]).astype(str))  # noqa: E711
            for sd in need:
                ts = time.time()
                model, med, sd_arr, _ = B2B.fit_cnn_cfg(cin, n_out, Xtr, ytr, sd, cfg)
                Xte_n = ((Xs[te] - med) / sd_arr).astype(np.float32)
                atomic_dump(proba(model, Xte_n), dirs["frz"] / f"{te}_{sd}.pkl")
                atomic_dump(B2B.predict_causal_adabn(model, Xte_n, chunk=64, mom=0.05), dirs["ada"] / f"{te}_{sd}.pkl")
                atomic_dump(predict_anchored_adabn(model, Xte_n, chunk=64, mom=0.05, alpha=0.6, var_floor=0.25), dirs["anc"] / f"{te}_{sd}.pkl")
                cnt += 1
                if cnt % 5 == 0:
                    print(f"  [CNN] {model_name}/{split_name} tiến độ +{cnt} ({te[:13]} s={sd}, {time.time()-ts:.1f}s)", flush=True)
                if cnt % 9 == 0:
                    B2B.check_temp_safe()
    if cnt > 0:
        print(f"  [DONE] {model_name}/{split_name} (+{cnt} lượt)", flush=True)
        B2B.check_temp_safe()


def train_xgb_split(xgb_name, split_name, tr_ds, te_ds, Xs, Ys, seeds=(0, 1, 2), loso=False):
    sdir = FULL_DIR / xgb_name / split_name
    sdir.mkdir(parents=True, exist_ok=True)
    use_shift = (xgb_name == "X3_dop_dom")
    cnt = 0

    def prep_xy(ds):
        Xl, yl = [], []
        for s in ds:
            y = Ys[s]
            act_m = np.isin(y, list(B2.ACT_CLASSES))
            st_idx = np.where((y != None) & ~act_m)[0][::2]  # noqa: E711
            idx = np.sort(np.concatenate([np.where(act_m)[0], st_idx]))
            Xl.append(Xs[s][idx])
            yl.append(tn.chi_so(y[idx].astype(str)))
        return np.vstack(Xl), np.concatenate(yl)

    if not loso:
        Xtr, ytr = prep_xy(tr_ds)
        for sd in seeds:
            if all((sdir / f"{s}_{sd}.pkl").exists() for s in te_ds):
                continue
            ts = time.time()
            m = B2B.fit_xgb_x3(Xtr, ytr, sd, use_shift_aug=use_shift)
            for s in te_ds:
                atomic_dump(m.predict_proba(Xs[s]), sdir / f"{s}_{sd}.pkl")
            cnt += 1
            print(f"  [XGB] {xgb_name}/{split_name} seed={sd}: {time.time()-ts:.1f}s", flush=True)
    else:
        for te in te_ds:
            tr = [s for s in tr_ds if s != te]
            need = [sd for sd in seeds if not (sdir / f"{te}_{sd}.pkl").exists()]
            if not need:
                continue
            Xtr, ytr = prep_xy(tr)
            for sd in need:
                ts = time.time()
                m = B2B.fit_xgb_x3(Xtr, ytr, sd, use_shift_aug=use_shift)
                atomic_dump(m.predict_proba(Xs[te]), sdir / f"{te}_{sd}.pkl")
                cnt += 1
                if cnt % 9 == 0:
                    print(f"  [XGB] {xgb_name}/{split_name} tiến độ +{cnt} ({time.time()-ts:.1f}s/lượt)", flush=True)
                    B2B.check_temp_safe()
    if cnt > 0:
        print(f"  [DONE] {xgb_name}/{split_name} (+{cnt} lượt)", flush=True)
        B2B.check_temp_safe()


def load_split_avg(model_name, split_name, ds, seeds):
    sdir = FULL_DIR / model_name / split_name
    return {s: np.mean([pickle.load(open(sdir / f"{s}_{sd}.pkl", "rb")) for sd in seeds], 0) for s in ds}


def load_weighted_combo(parts):
    """parts: list of (model_name, seeds, weight). Normalized weights sum to 1."""
    wt = sum(w for _, _, w in parts)

    def get_sp(split_name, ds):
        acc = {s: 0.0 for s in ds}
        for nm, sds, w in parts:
            pm = load_split_avg(nm, split_name, ds, sds)
            for s in ds:
                acc[s] = acc[s] + (w / wt) * pm[s]
        return acc

    Pl = get_sp("loso_ct18", CT.CT18)
    Pg = get_sp("loso_ghe9", CT.GHE9)
    Pn = get_sp("loso_nem9", CT.NEM9)
    Pc = {**get_sp("cheo_ghe9_nem9", CT.NEM9), **get_sp("cheo_nem9_ghe9", CT.GHE9)}
    return Pl, Pg, Pn, Pc


# --------------------------------------------------------------------------- H8_online (24 đặc trưng sạch) & PT-0_cal
def build_ev_features(s, p10, wait_s=6.0):
    ws = R6[s]["df"]["win_start"].to_numpy()
    p6 = tn8.sang6(tn8.ve9(p10))
    ev = su_kien(p6, ws)
    p9 = tn8.ve9(p10)
    pr = p9[:, [2, 6, 7]]

    D = np.nan_to_num(DOP6L[s].astype(np.float32), nan=-20.0)
    d_rat = (D[:, 4:8, 12:24].mean(1) - D[:, 0:2, 12:24].mean(1)).max(1)
    E_raw = ENV6L[s].astype(np.float32)
    E = np.log(np.where(np.isfinite(E_raw), np.maximum(E_raw, 1e-5), np.nan))
    e_drop = np.nan_to_num(np.nanmax(E[:, 0, 12:24], axis=1) - np.nanmean(E[:, 0, 24:36], axis=1), nan=0.0, posinf=0.0, neginf=0.0)

    sau_list, truoc_list, F = [], [], []
    for k, e in enumerate(ev):
        a = ws[e[-1]] + 3.0
        b = min(a + wait_s, ws[ev[k + 1][0]] if k + 1 < len(ev) else np.inf)
        m_s = (ws >= a) & (ws + 3.0 <= b)
        vs = pr[m_s].mean(0) if m_s.any() and pr[m_s].mean(0).sum() > 1e-12 else None
        if vs is not None:
            vs = vs / vs.sum()
        sau_list.append(vs)

        b_t = ws[e[0]]
        a_t = max(b_t - 10.0, ws[ev[k - 1][-1]] + 3.0 if k else -np.inf)
        m_t = (ws >= a_t) & (ws + 3.0 <= b_t)
        vt = pr[m_t].mean(0) if m_t.any() and pr[m_t].mean(0).sum() > 1e-12 else None
        if vt is not None:
            vt = vt / vt.sum()
        truoc_list.append(vt)

        f = [
            p6[e].mean(0),
            p6[e].max(0),
            [np.log(len(e))],
            np.ones(3) / 3 if vs is None else vs, [0.0 if vs is None else 1.0],
            np.ones(3) / 3 if vt is None else vt, [0.0 if vt is None else 1.0],
            [float(d_rat[e].max()), float(d_rat[e].mean()), float(e_drop[e].max())],
        ]
        F.append(np.concatenate(f))

    yR = DT.nhan_dong_tac(R6[s])
    Y = []
    for e in ev:
        c = Counter(v for v in yR[e] if v not in (None, "NONE"))
        Y.append(c.most_common(1)[0][0] if c else None)
    return p6, ws, ev, sau_list, truoc_list, np.nan_to_num(np.array(F, dtype=np.float32).reshape(len(ev), 24), nan=0.0, posinf=0.0, neginf=0.0), Y


def fit_ev_lr(feats_list):
    X = np.vstack([F[[i for i, y in enumerate(Y) if y is not None]] for F, Y in feats_list if any(y is not None for y in Y)])
    y = np.concatenate([[v for v in Y if v is not None] for _, Y in feats_list if any(y is not None for y in Y)])
    return make_pipeline(StandardScaler(), LogisticRegression(max_iter=3000, class_weight="balanced")).fit(X, y)


def apply_h8_online(s, p10, wait_s=6.0, tre=0, clf=None, pre_ev=None):
    p6, ws, ev, sau_list, _, F, _ = pre_ev if pre_ev is not None else build_ev_features(s, p10, wait_s)
    Qn = None
    if clf is not None and len(ev):
        pr = clf.predict_proba(F)
        ci = list(clf.classes_)
        Qn = [np.array([pr[i][ci.index(c)] if c in ci else 1e-6 for c in AC]) for i in range(len(pr))]
    lp = B2.loc_delta_fast(p6, ws, HINH13[s], tre=tre, giu_nga=0.5, sau=sau_list, Qn=Qn, win_ev=20)
    return DT6[lp.argmax(1)]


def pt0_cal_preds(P, Ptr_fn):
    out, taus = {}, []
    p_log = {s: np.log(np.maximum(p, 1e-6)) for s, p in P.items()}
    for s in P:
        Q = Ptr_fn(s)
        q_keys = list(Q.keys())
        Xt = np.vstack([np.log(np.maximum(Q[x], 1e-6))[Y6[x] != None] for x in q_keys])  # noqa: E711
        yt = np.concatenate([Y6[x][Y6[x] != None] == "EMPTY" for x in q_keys])  # noqa: E711
        clf = make_pipeline(StandardScaler(), LogisticRegression(max_iter=3000, class_weight="balanced")).fit(Xt, yt)
        p_te = clf.predict_proba(p_log[s])[:, 1]
        q_probs = {x: clf.predict_proba(np.log(np.maximum(Q[x], 1e-6)))[:, 1] for x in q_keys}
        yt_q = np.concatenate([Y6[x][Y6[x] != None].astype(str) for x in q_keys])  # noqa: E711

        best_tau, best_f1 = 0.50, -1.0
        fb_tau, fb_d2e = 0.75, 100.0
        for tau in (0.50, 0.55, 0.60, 0.65, 0.70, 0.75):
            ep_q = np.concatenate([
                ((trong.tbnq(q_probs[x], 60) > tau) & ~((Q[x][:, KO.DT_IDX].max(1) >= 0.5) | (q_probs[x] < 0.2)))[Y6[x] != None]  # noqa: E711
                for x in q_keys
            ])
            d2e = 100.0 * ep_q[yt_q == "DOWN"].mean()
            ef = f1_score(yt_q == "EMPTY", ep_q, zero_division=0)
            if d2e < fb_d2e:
                fb_d2e, fb_tau = d2e, tau
            if d2e <= 3.0 and ef > best_f1:
                best_f1, best_tau = ef, tau
        tau_use = best_tau if best_f1 >= 0 else fb_tau
        taus.append(tau_use)
        out[s] = (trong.tbnq(p_te, 60) > tau_use) & ~((P[s][:, KO.DT_IDX].max(1) >= 0.5) | (p_te < 0.2))
    return out, float(np.median(taus))


def empty_c_f1(preds):
    yt3, yp3 = [], []
    for s in CT.CT18:
        r = R6[s]
        y = Y6[s]
        ws = r["df"]["win_start"].to_numpy()
        t0, t1, gv = r["goc"]
        k = np.searchsorted(t0, ws, "right") - 1
        hc = (gv[k] == "STILL") & ((t1 - t0)[k] >= 50)
        gan = np.zeros(len(ws), bool)
        for e in np.where(gv == "EMPTY")[0]:
            gan |= ((ws >= t0[e]) & (ws < t0[e] + 20)) | ((ws >= t1[e]) & (ws < t1[e] + 20))
        m3 = (y != None) & ~hc & ~gan  # noqa: E711
        yt3.append(y[m3] == "EMPTY")
        yp3.append(preds[s][m3] == "EMPTY")
    return float(f1_score(np.concatenate(yt3), np.concatenate(yp3), zero_division=0))


def fall_events_metrics(preds):
    bat = tong = nham = n_win = 0
    for s in CT.CT18:
        y = Y6[s]
        m = y != None  # noqa: E711
        ya = y[m].astype(str)
        pa = preds[s][m].astype(str)
        n_win += len(ya)
        i = 0
        while i < len(pa):
            j = i
            while j < len(pa) and (pa[j] == "FALL") == (pa[i] == "FALL"):
                j += 1
            if pa[i] == "FALL" and not (ya[i:j] == "FALL").any():
                nham += 1
            i = j
        i = 0
        while i < len(ya):
            j = i
            while j < len(ya) and ya[j] == ya[i]:
                j += 1
            if ya[i] == "FALL":
                tong += 1
                bat += int((pa[i:j] == "FALL").any())
            i = j
    gio = n_win * 0.5 / 3600.0
    return bat, tong, nham, nham / max(gio, 1e-6)


def eval_full_config(label, Pl, Pg, Pn, Pc, size_str=""):
    print(f"\n==================== {label} [{size_str}] ====================", flush=True)
    rows = []
    for split, P, Poof_fn in [
        ("LOSO", Pl, lambda s: {x: Pl[x] for x in CT.CT18 if x != s}),
        ("CHEO", Pc, lambda s: Pg if s in CT.NEM9 else Pn),
    ]:
        ev_P = {s: build_ev_features(s, P[s], wait_s=6.0) for s in CT.CT18}
        ev_P10 = {s: build_ev_features(s, P[s], wait_s=10.0) for s in CT.CT18}
        if split == "CHEO":
            ev_g = {s: build_ev_features(s, Pg[s], wait_s=6.0) for s in CT.GHE9}
            ev_n = {s: build_ev_features(s, Pn[s], wait_s=6.0) for s in CT.NEM9}
            ev_g10 = {s: build_ev_features(s, Pg[s], wait_s=10.0) for s in CT.GHE9}
            ev_n10 = {s: build_ev_features(s, Pn[s], wait_s=10.0) for s in CT.NEM9}
            clf_g = fit_ev_lr([(ev_g[x][5], ev_g[x][6]) for x in CT.GHE9])
            clf_n = fit_ev_lr([(ev_n[x][5], ev_n[x][6]) for x in CT.NEM9])
            clf_g10 = fit_ev_lr([(ev_g10[x][5], ev_g10[x][6]) for x in CT.GHE9])
            clf_n10 = fit_ev_lr([(ev_n10[x][5], ev_n10[x][6]) for x in CT.NEM9])
            clf_of = lambda s: clf_g if s in CT.NEM9 else clf_n
            clf10_of = lambda s: clf_g10 if s in CT.NEM9 else clf_n10
        else:
            clfs = {s: fit_ev_lr([(ev_P[x][5], ev_P[x][6]) for x in CT.CT18 if x != s]) for s in CT.CT18}
            clfs10 = {s: fit_ev_lr([(ev_P10[x][5], ev_P10[x][6]) for x in CT.CT18 if x != s]) for s in CT.CT18}
            clf_of = lambda s: clfs[s]
            clf10_of = lambda s: clfs10[s]

        pe_t35 = K2.empty_t35_preds(P)
        pe_cal, tau_med = pt0_cal_preds(P, Poof_fn)

        dgs = {
            "W": {s: DT6[tn8.sang6(tn8.ve9(P[s])).argmax(1)] for s in CT.CT18},
            "E_t0_s6": {s: apply_h8_online(s, P[s], 6.0, tre=0, clf=None, pre_ev=ev_P[s]) for s in CT.CT18},
            "H8o_t0_s6": {s: apply_h8_online(s, P[s], 6.0, tre=0, clf=clf_of(s), pre_ev=ev_P[s]) for s in CT.CT18},
            "H8o_t1_s10": {s: apply_h8_online(s, P[s], 10.0, tre=1, clf=clf10_of(s), pre_ev=ev_P10[s]) for s in CT.CT18},
        }
        print(f"--- {split} CT18 (PT-0_cal med tau={tau_med:.2f}) ---", flush=True)
        for mname, dg in dgs.items():
            for ename, pe in [("t35", pe_t35), ("cal", pe_cal)]:
                if mname == "E_t0_s6" and ename == "cal":
                    continue
                preds = {s: K2.gop_online_v2(P[s], R6[s]["df"]["win_start"].to_numpy(), dg[s], pe[s]) for s in CT.CT18}
                f, mac, fp, fr, d2e, _ = K2.score_full(preds)
                ec = empty_c_f1(preds)
                bat, tong, nham, nh_gio = fall_events_metrics(preds)
                print(
                    f"  {mname:10s}+{ename:3s} | " + " ".join(f"{c[:4]} {v:.3f}" for c, v in zip(K6, f))
                    + f" | mac {mac:.3f} | D->E {d2e:.1f}% | EMP(c) {ec:.3f} | FALL {bat}/{tong} nhầm {nham} ({nh_gio:.1f}/h)",
                    flush=True,
                )
                rows.append(dict(label=label, split=split, mode=f"{mname}+{ename}", f=f, mac=mac, d2e=d2e, emp_c=ec, bat=bat, tong=tong, nham=nham, nh_gio=nh_gio))
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval-only", action="store_true")
    args = ap.parse_args()

    self_test_anchored()
    B2B.check_temp_safe()

    Ys = {s: tn8.nhan8(R8[s]) for s in CT.CT18}
    mot_cols = tn.cot(R8, "mot")
    Xs24 = B2.build_inputs(use_dom24=True)
    Xs_xgb = {s: B2.build_xgb_features(s, mot_cols, use_mot=True) for s in CT.CT18}

    if not args.eval_only:
        for nm in ("D1_c1dom", "D2_dilated_t"):
            cfg = B2B.CNN_CONFIGS[nm]
            print(f"\n>>> TRAIN CNN {nm} (5 seeds, lưu cả frozen / adabn / anc) <<<", flush=True)
            train_cnn_split_3modes(nm, cfg, "cheo_ghe9_nem9", CT.GHE9, CT.NEM9, Xs24, Ys, seeds=(0, 1, 2, 3, 4), loso=False)
            train_cnn_split_3modes(nm, cfg, "cheo_nem9_ghe9", CT.NEM9, CT.GHE9, Xs24, Ys, seeds=(0, 1, 2, 3, 4), loso=False)
            train_cnn_split_3modes(nm, cfg, "loso_ghe9", CT.GHE9, CT.GHE9, Xs24, Ys, seeds=(0, 1, 2, 3, 4), loso=True)
            train_cnn_split_3modes(nm, cfg, "loso_nem9", CT.NEM9, CT.NEM9, Xs24, Ys, seeds=(0, 1, 2, 3, 4), loso=True)
            train_cnn_split_3modes(nm, cfg, "loso_ct18", CT.CT18, CT.CT18, Xs24, Ys, seeds=(0, 1, 2, 3, 4), loso=True)

        print("\n>>> TRAIN XGB X3_dop_dom (3 seeds) <<<", flush=True)
        train_xgb_split("X3_dop_dom", "cheo_ghe9_nem9", CT.GHE9, CT.NEM9, Xs_xgb, Ys, seeds=(0, 1, 2), loso=False)
        train_xgb_split("X3_dop_dom", "cheo_nem9_ghe9", CT.NEM9, CT.GHE9, Xs_xgb, Ys, seeds=(0, 1, 2), loso=False)
        train_xgb_split("X3_dop_dom", "loso_ghe9", CT.GHE9, CT.GHE9, Xs_xgb, Ys, seeds=(0, 1, 2), loso=True)
        train_xgb_split("X3_dop_dom", "loso_nem9", CT.NEM9, CT.NEM9, Xs_xgb, Ys, seeds=(0, 1, 2), loso=True)
        train_xgb_split("X3_dop_dom", "loso_ct18", CT.CT18, CT.CT18, Xs_xgb, Ys, seeds=(0, 1, 2), loso=True)

    # --- Đánh giá toàn diện ---
    all_rows = []
    Pl_old = KO.load_p("P10Lct18", CT.CT18, mo="xb")
    Pg_old = KO.load_p("P10Lghe9", CT.GHE9, mo="xb")
    Pn_old = KO.load_p("P10Lnem9", CT.NEM9, mo="xb")
    Pc_old = {**KO.load_p("P10L_cheo_ghe9_nem9", CT.NEM9, mo="xb"), **KO.load_p("P10L_cheo_nem9_ghe9", CT.GHE9, mo="xb")}
    all_rows += eval_full_config("B0_old (XGB+CNN cũ)", Pl_old, Pg_old, Pn_old, Pc_old, "~5000 KB")

    s5 = (0, 1, 2, 3, 4)
    s3 = (0, 1, 2)
    configs = [
        ("D1_c1dom 5s frozen", [("D1_c1dom", s5, 1.0)], "~203 KB"),
        ("D1_c1dom 5s adabn", [("D1_c1dom_adabn", s5, 1.0)], "~203 KB +1.3K RAM"),
        ("D1_c1dom 5s anc", [("D1_c1dom_anc", s5, 1.0)], "~203 KB +2.6K RAM"),
        ("D2_dilated_t 5s frozen", [("D2_dilated_t", s5, 1.0)], "~228 KB"),
        ("D2_dilated_t 5s adabn", [("D2_dilated_t_adabn", s5, 1.0)], "~228 KB +1.3K RAM"),
        ("D2_dilated_t 5s anc", [("D2_dilated_t_anc", s5, 1.0)], "~228 KB +2.6K RAM"),
        ("Dual-CNN Lean 3s+3s adabn", [("D1_c1dom_adabn", s3, 0.5), ("D2_dilated_t_adabn", s3, 0.5)], "~259 KB"),
        ("Dual-CNN Lean 3s+3s anc", [("D1_c1dom_anc", s3, 0.5), ("D2_dilated_t_anc", s3, 0.5)], "~259 KB"),
        ("Dual-CNN 5s+5s adabn", [("D1_c1dom_adabn", s5, 0.5), ("D2_dilated_t_adabn", s5, 0.5)], "~431 KB"),
        ("Dual-CNN 5s+5s anc", [("D1_c1dom_anc", s5, 0.5), ("D2_dilated_t_anc", s5, 0.5)], "~431 KB"),
        ("Hybrid D2 5s adabn + 1s X3", [("D2_dilated_t_adabn", s5, 0.5), ("X3_dop_dom", (0,), 0.5)], "~1047 KB"),
        ("Hybrid Dual 3s adabn + 1s X3", [("D1_c1dom_adabn", s3, 0.25), ("D2_dilated_t_adabn", s3, 0.25), ("X3_dop_dom", (0,), 0.5)], "~1078 KB"),
        ("Hybrid Dual 5s adabn + 3s X3 (w=0.5)", [("D1_c1dom_adabn", s5, 0.25), ("D2_dilated_t_adabn", s5, 0.25), ("X3_dop_dom", s3, 0.5)], "~2888 KB"),
        ("Hybrid Dual 5s adabn + 3s X3 (w=0.7)", [("D1_c1dom_adabn", s5, 0.35), ("D2_dilated_t_adabn", s5, 0.35), ("X3_dop_dom", s3, 0.3)], "~2888 KB"),
        ("Hybrid Dual 5s anc + 1s X3 (w=0.7)", [("D1_c1dom_anc", s5, 0.35), ("D2_dilated_t_anc", s5, 0.35), ("X3_dop_dom", (0,), 0.3)], "~1250 KB"),
    ]
    for lbl, parts, sz in configs:
        all_rows += eval_full_config(lbl, *load_weighted_combo(parts), sz)

    pickle.dump({"rows": all_rows}, open(OUT_DIR / "buoc2b_summary.pkl", "wb"))
    print("\n[ALL DONE] Đã lưu buoc2b_summary.pkl", flush=True)


if __name__ == "__main__":
    main()
