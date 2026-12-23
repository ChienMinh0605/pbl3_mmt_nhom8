"""Bước 2 (Pha 2A): Sàng lọc kiến trúc CNN_T (3 vùng thời gian bef/mid/aft), 5 kênh bất biến thang đo,
aug_domain (chống suy giảm lệch khoảng cách NEM9 vs GHE9), XGB gọn có Doppler (không hinh),
và hậu xử lý nhanh O(K) nhân quả nhìn sau hữu hạn 6 s.
KHÔNG sửa laptop/, models/, P10L*, kq_sk/*.
Chạy từ Project_Cuoi_Ki/laptop:
    TN_LUOI=6L TN8_EMPTY=1 TN8_FULL=1 TN8_HINH=1 TN8_WALK=1 \
        PYTHONPATH=.:../data/phuc_data/thi_nghiem:../data/phuc_data/thi_nghiem/thu_nhanh \
        ~/.venvs/pbl3/bin/python -W ignore ../data/phuc_data/thi_nghiem/thu_nhanh/buoc2_sang_loc.py
"""
import os
import pickle
import subprocess
import time
import warnings

os.environ.setdefault("TN_LUOI", "6L")
os.environ.setdefault("TN8_EMPTY", "1")
os.environ.setdefault("TN8_FULL", "1")
os.environ.setdefault("TN8_HINH", "1")
os.environ.setdefault("TN8_WALK", "1")

import numpy as np
import torch
from sklearn.metrics import precision_recall_fscore_support
from sklearn.utils.class_weight import compute_sample_weight
from torch import nn
from xgboost import XGBClassifier

import bo_ct18 as CT
import kiem_online as KO
import kiem_ttv2 as K2
import thu_cnn_nhanh as TCN
import tn
import tn8
import trong
from chuoi import DSBlock, proba
from tu_the import COT, _chuyen, delta_su_kien, loc_delta, su_kien

H = tn.HERE
OUT_DIR = H / "thu_nhanh"
OUT_DIR.mkdir(exist_ok=True)
tn8.bat()

R8 = pickle.load(open(H / "tn_prep8fL_ct18.pkl", "rb"))
HINH13 = KO.HINH13
K6 = KO.K6
DT6 = KO.DT6
ACT_CLASSES = {"FALL", "LIE_DOWN", "BEND", "SIT_DOWN", "STAND_UP"}

ENV6L = pickle.load(open(H / "env6L.pkl", "rb"))
SPEC6L = pickle.load(open(H / "spec6L.pkl", "rb"))
DOP6L = pickle.load(open(H / "dop_nhom6L.pkl", "rb"))


def check_temp_and_cool(limit=92, cool_s=45):
    try:
        out = subprocess.check_output(["sensors"], text=True, stderr=subprocess.DEVNULL)
        for line in out.splitlines():
            if "Tctl" in line:
                val = float(line.split()[1].replace("+", "").replace("°C", ""))
                print(f"  [CPU] Tctl = {val:.1f}°C", flush=True)
                if val > limit:
                    print(f"  [COOL] Tctl > {limit}°C -> nghỉ {cool_s}s...", flush=True)
                    time.sleep(cool_s)
                break
    except Exception:
        pass


# --------------------------------------------------------------------------- Hậu xử lý nhanh O(K) nhân quả
def sau_finite(p6, p10, ws, wait_s=6.0):
    ev = su_kien(p6, ws)
    p9 = tn8.ve9(p10)
    pr = p9[:, [2, 6, 7]]
    out = []
    for k, e in enumerate(ev):
        a = ws[e[-1]] + 3.0
        b = min(a + wait_s, ws[ev[k + 1][0]] if k + 1 < len(ev) else np.inf)
        m = (ws >= a) & (ws + 3.0 <= b)
        if m.any():
            v = pr[m].mean(0)
            s = v.sum()
            out.append(None if s <= 1e-12 else v / s)
        else:
            out.append(None)
    return out


def loc_delta_fast(p, ws, hinh, eps=0.05, gamma=0.05, lam=0.1, vong=4, tre=0, giu_nga=0.5, sau=None, beta=1.0, win_ev=20, Qn=None):
    """Như tu_the.loc_delta(online=True) nhưng chỉ chạy EM trên cửa sổ win_ev sự kiện gần nhất -> O(K) thay vì O(K^2)."""
    p = p.copy()
    T, N = _chuyen(eps)
    ev = su_kien(p, ws)
    Q = [p[ix][:, COT].mean(0) / max(p[ix][:, COT].mean(0).sum(), 1e-12) for ix in ev]
    if Qn is not None:
        assert len(Qn) == len(ev), (len(Qn), len(ev))
        Q = [np.maximum(np.asarray(v, float), 1e-6) / max(np.maximum(np.asarray(v, float), 1e-6).sum(), 1e-12) for v in Qn]
    D = delta_su_kien(ev, ws, hinh)
    K = len(ev)
    dd = hinh[1].shape[1]
    NF = [1, 3, 4, 5]

    def diem(k, mu, s2):
        if D[k] is None or mu is None:
            return np.ones((3, 5))
        r = D[k][None, None, :] - (mu[N] - mu[np.arange(3)][:, None])
        lg = -lam * (r ** 2 / (2 * s2)).sum(2)
        return np.exp(lg - lg.max())

    def uoc(Xi, idx):
        Mx, My, n = np.zeros((2, 2)), np.zeros((2, dd)), 0.0
        for k in idx:
            if D[k] is None:
                continue
            for s in range(3):
                for j in range(5):
                    w = Xi[k][s, j]
                    if w < 1e-3:
                        continue
                    a = np.zeros(3)
                    a[N[s, j]] += 1
                    a[s] -= 1
                    a = a[1:]
                    Mx += w * np.outer(a, a)
                    My += w * np.outer(a, D[k])
                    n += w
        if n < 3 or np.linalg.matrix_rank(Mx + 1e-6 * np.eye(2)) < 2:
            return None, None
        m = np.linalg.solve(Mx + 1e-3 * np.eye(2), My)
        mu = np.vstack([np.zeros(dd), m])
        r2 = np.zeros(dd)
        for k in idx:
            if D[k] is None:
                continue
            r2 += (Xi[k][:, :, None] * (D[k][None, None, :] - (mu[N] - mu[:, None])) ** 2).sum((0, 1))
        return mu, max(r2.sum() / (n * dd), 1e-6)

    gs_all = []
    for k in range(K):
        g = np.ones((3, 5)) if (sau is None or sau[k] is None) else np.maximum(np.asarray(sau[k], float), 1e-6)[N] ** beta
        gs_all.append(g)

    def em(idx):
        E = {k: gs_all[k] for k in idx}
        Xi = {}
        for _ in range(vong):
            A = {}
            a = np.array([1.0, 0.0, 0.0])
            for k in idx:
                A[k] = a
                w = a[:, None] * Q[k][None, :] * T * E[k]
                w /= max(w.sum(), 1e-12)
                nb = np.zeros(3)
                np.add.at(nb, N.ravel(), w.ravel())
                a = (1 - gamma) * nb + gamma / 3
            bp = np.ones(3)
            Bp = {}
            for k in reversed(idx):
                Bp[k] = bp
                pre = (T * Q[k][None, :] * E[k] * bp[N]).sum(1)
                pre /= max(pre.sum(), 1e-12)
                bp = (1 - gamma) * pre + gamma * pre.mean()
            for k in idx:
                w = A[k][:, None] * Q[k][None, :] * T * E[k] * Bp[k][N]
                Xi[k] = w / max(w.sum(), 1e-12)
            mu, s2 = uoc(Xi, idx)
            E = {k: diem(k, mu, s2) * gs_all[k] for k in idx}
        return Xi

    w_fl = float(giu_nga)
    for k in range(K):
        lo = max(0, k + 1 - win_ev)
        hi = min(K, k + 1 + tre)
        Xi = em(list(range(lo, hi)))
        pi = Xi[k].sum(0)
        pi = pi / max(pi.sum(), 1e-12)
        for i in ev[k]:
            p[i, 0] = w_fl * p[i, 0] + (1 - w_fl) * (1 - p[i, 2]) * pi[0]
            r = pi[[1, 2, 3, 4]]
            p[i, NF] = (1 - p[i, 2] - p[i, 0]) * r / max(r.sum(), 1e-12)
    return p


def empty_t30_preds(P):
    out = {}
    for s, p in P.items():
        pe = p[:, 8]
        out[s] = (trong.tbnq(pe, 60) > 0.30) & ~((p[:, KO.DT_IDX].max(1) >= 0.5) | (pe < 0.12))
    return out


# --------------------------------------------------------------------------- Kiến trúc CNN_T
class CNN_T(nn.Module):
    def __init__(self, cin, n_out=10, ch=(24, 32, 48, 64), drop=0.3):
        super().__init__()
        c0, c1, c2, c3 = ch
        self.body = nn.Sequential(
            nn.Conv1d(cin, c0, 5, 1, 2, bias=False), nn.BatchNorm1d(c0), nn.ReLU(),
            DSBlock(c0, c1, 2),  # 36 -> 18
            DSBlock(c1, c2, 2),  # 18 -> 9 (0..2=bef, 3..5=mid, 6..8=aft)
            DSBlock(c2, c3, 1),  # 9 -> 9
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


def build_inputs(use_dom24=False):
    Xs = {}
    for s in CT.CT18:
        X19 = tn.env_cnn(s, "env+spec+dop_nhom").astype(np.float32)
        if not use_dom24:
            Xs[s] = X19
        else:
            E = X19[:, 0:3, :]
            S = X19[:, 3:9, :]
            D = X19[:, 9:19, :]
            env_rel = E - E.min(axis=2, keepdims=True)
            dop_rat = D[:, 4:8, :].mean(axis=1, keepdims=True) - D[:, 0:2, :].mean(axis=1, keepdims=True)
            spec_rat = S[:, 3:5, :].mean(axis=1, keepdims=True) - S[:, 0:2, :].mean(axis=1, keepdims=True)
            Xs[s] = np.concatenate([X19, env_rel, dop_rat, spec_rat], axis=1).astype(np.float32)
    return Xs


def aug_domain(x, rng):
    """Tăng cường mô phỏng suy giảm khoảng cách lệch 1 m (NEM9 vs GHE9) trên mảng đã chuẩn hoá."""
    b, c, t = x.shape
    k = rng.integers(-2, 3, size=b)
    idx = np.clip(np.arange(t)[None, :] - k[:, None], 0, t - 1)
    out = np.take_along_axis(x, idx[:, None, :], axis=2).copy()

    # 19 kênh gốc: co giãn [0.75, 1.25] + dịch mức [-0.5, 0.5] chung + jitter nhỏ [-0.15, 0.15] theo nhóm
    sc = rng.uniform(0.75, 1.25, size=(b, 1, 1)).astype(np.float32)
    sh_base = rng.uniform(-0.5, 0.5, size=(b, 1, 1)).astype(np.float32)
    out[:, :19, :] *= sc
    for a, z in ((0, 3), (3, 9), (9, 19)):
        sh_g = sh_base + rng.uniform(-0.15, 0.15, size=(b, 1, 1)).astype(np.float32)
        out[:, a:z, :] += sh_g

    # 5 kênh tương đối: chỉ nhân nhẹ [0.85, 1.15]
    if c > 19:
        sc_r = rng.uniform(0.85, 1.15, size=(b, 1, 1)).astype(np.float32)
        out[:, 19:, :] *= sc_r

    out += rng.normal(0.0, 0.05, size=(b, c, t)).astype(np.float32)
    return out


def fit_cnnt(cin, n_out, Xtr, ytr, seed, cfg):
    torch.set_num_threads(4)
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    model = CNN_T(cin=cin, n_out=n_out, ch=cfg["ch"], drop=cfg["drop"])

    med = np.median(Xtr, axis=(0, 2))[None, :, None].astype(np.float32)
    sd = (Xtr.std(axis=(0, 2))[None, :, None] + 1e-6).astype(np.float32)
    Xtr_n = ((Xtr - med) / sd).astype(np.float32)

    bs = cfg["batch_size"]
    epochs = cfg["epochs"]
    n_batch = int(np.ceil(len(Xtr_n) / bs))
    opt = torch.optim.AdamW(model.parameters(), cfg["lr"], weight_decay=cfg["wd"])
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, cfg["lr"], total_steps=epochs * n_batch)

    n = np.bincount(ytr, minlength=n_out).astype(np.float64)
    w_raw = np.where(n > 0, (len(ytr) / (n_out * np.maximum(n, 1.0))) ** cfg["w_exp"], 0.0)
    w = w_raw / max(w_raw[n > 0].mean(), 1e-12)
    lossf = nn.CrossEntropyLoss(weight=torch.tensor(w, dtype=torch.float32), label_smoothing=cfg["ls"])
    aug_fn = aug_domain if cfg["aug"] == "domain" else TCN.aug_env_vec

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


def run_cnn_variant(name, cfg, Xs_cache, Ys, seeds=(0, 1, 2)):
    out_path = OUT_DIR / f"P_{name}_cheo.pkl"
    if out_path.exists():
        saved = pickle.load(open(out_path, "rb"))
        print(f"[SKIP] {name}: {saved['n_params']} params, {saved['elapsed']:.1f}s", flush=True)
        return saved["P"], saved["n_params"], saved["elapsed"]

    Xs = Xs_cache[cfg["dom24"]]
    cin = Xs[CT.CT18[0]].shape[1]
    n_out = len(tn.CLASSES)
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
            model, med, sd_arr, n_params = fit_cnnt(cin, n_out, Xtr, ytr, sd, cfg)
            probs = proba(model, ((Xte - med) / sd_arr).astype(np.float32))
            for s, ph in zip(te_ds, np.split(probs, cuts)):
                P[(sd, s)] = ph
            print(f"  {name} {tag} seed {sd}: {time.time() - ts:.1f}s", flush=True)

    elapsed = time.time() - t0
    pickle.dump({"P": P, "n_params": n_params, "elapsed": elapsed, "cfg": cfg}, open(out_path, "wb"))
    print(f"[DONE] {name}: {n_params} params ({n_params * 4 / 1024:.1f} KB f32), tổng {elapsed:.1f}s", flush=True)
    return P, n_params, elapsed


# --------------------------------------------------------------------------- XGBoost gọn có Doppler
def build_xgb_features(s, mot_cols, use_mot=False):
    E = np.log(np.maximum(ENV6L[s].astype(np.float32), 1e-5))  # (n, 3, 36)
    n = len(E)
    E6 = E.reshape(n, 3, 6, 6)
    env_f = np.concatenate([
        E6.mean(3).reshape(n, -1),                                    # 18
        E6.max(3).reshape(n, -1),                                     # 18
        E[:, :, 12:24].max(2) - E[:, :, 24:36].mean(2),               # 3
        E[:, :, 12:24].max(2) - E[:, :, 0:12].mean(2),                # 3
        E[:, :, 12:24].mean(2) - E[:, :, 24:36].mean(2),              # 3
    ], axis=1)                                                        # 45

    S = np.nan_to_num(SPEC6L[s].astype(np.float32), nan=-20.0)        # (n, 6, 18)
    S3 = S.reshape(n, 6, 3, 6)
    s_hi_lo = S3[:, 3:5].mean(1) - S3[:, 0:2].mean(1)                 # (n, 3, 6)
    spec_f = np.concatenate([
        S3.mean(3).reshape(n, -1),                                    # 18
        S3.max(3).reshape(n, -1),                                     # 18
        S[:, :, 6:12].max(2) - S[:, :, 12:18].mean(2),                # 6
        s_hi_lo.mean(2),                                              # 3
    ], axis=1)                                                        # 45

    D = np.nan_to_num(DOP6L[s].astype(np.float32), nan=-20.0)         # (n, 10, 36)
    D3 = D.reshape(n, 10, 3, 12)
    d_hi_lo = D3[:, 4:8].mean(1) - D3[:, 0:2].mean(1)                 # (n, 3, 12)
    dop_f = np.concatenate([
        D3.mean(3).reshape(n, -1),                                    # 30
        D3.max(3).reshape(n, -1),                                     # 30
        D[:, :, 12:24].max(2) - D[:, :, 24:36].mean(2),               # 10
        d_hi_lo.mean(2),                                              # 3
    ], axis=1)                                                        # 73

    parts = [env_f, spec_f, dop_f]
    if use_mot:
        parts.append(R8[s]["df"][mot_cols].to_numpy(np.float32))      # 25
    return np.hstack(parts).astype(np.float32)


def run_xgb_variant(name, use_mot, mot_cols, Ys, seeds=(0, 1, 2)):
    out_path = OUT_DIR / f"P_{name}_cheo.pkl"
    if out_path.exists():
        saved = pickle.load(open(out_path, "rb"))
        print(f"[SKIP] {name}: {saved['n_cols']} cols, ~{saved['kb_1seed']:.1f} KB/seed, {saved['elapsed']:.1f}s", flush=True)
        return saved["P"], saved["kb_1seed"], saved["elapsed"]

    Xs = {s: build_xgb_features(s, mot_cols, use_mot=use_mot) for s in CT.CT18}
    n_cols = Xs[CT.CT18[0]].shape[1]
    t0 = time.time()
    P = {}
    node_counts = []

    for tr_ds, te_ds, tag in [(CT.GHE9, CT.NEM9, "ghe9->nem9"), (CT.NEM9, CT.GHE9, "nem9->ghe9")]:
        X_list, y_list = [], []
        for s in tr_ds:
            y = Ys[s]
            act_m = np.isin(y, list(ACT_CLASSES))
            st_idx = np.where((y != None) & ~act_m)[0][::2]  # noqa: E711  # stride 2 lớp tĩnh
            idx = np.sort(np.concatenate([np.where(act_m)[0], st_idx]))
            X_list.append(Xs[s][idx])
            y_list.append(tn.chi_so(y[idx].astype(str)))
        Xtr = np.vstack(X_list)
        ytr = np.concatenate(y_list)
        sw = compute_sample_weight("balanced", ytr)

        for sd in seeds:
            ts = time.time()
            m = XGBClassifier(
                n_estimators=200, max_depth=4, learning_rate=0.08,
                min_child_weight=5, subsample=0.8, colsample_bytree=0.5,
                reg_lambda=3.0, eval_metric="mlogloss", n_jobs=4, random_state=sd,
            )
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                m.fit(Xtr, ytr, sample_weight=sw)
            n_nodes = len(m.get_booster().trees_to_dataframe())
            node_counts.append(n_nodes)
            for s in te_ds:
                P[(sd, s)] = m.predict_proba(Xs[s])
            print(f"  {name} {tag} seed {sd}: {time.time() - ts:.1f}s (nodes={n_nodes}, ~{n_nodes*16/1024:.0f} KB)", flush=True)

    kb_1seed = float(np.mean(node_counts) * 16.0 / 1024.0)
    elapsed = time.time() - t0
    pickle.dump({"P": P, "n_cols": n_cols, "kb_1seed": kb_1seed, "elapsed": elapsed}, open(out_path, "wb"))
    print(f"[DONE] {name}: {n_cols} cols, ~{kb_1seed:.1f} KB/seed, tổng {elapsed:.1f}s", flush=True)
    return P, kb_1seed, elapsed


# --------------------------------------------------------------------------- Đánh giá nhanh
def fall_prf(preds, ds):
    yt = np.concatenate([KO.Y6[s][KO.Y6[s] != None].astype(str) for s in ds])  # noqa: E711
    yp = np.concatenate([preds[s][KO.Y6[s] != None].astype(str) for s in ds])  # noqa: E711
    p, r, f, _ = precision_recall_fscore_support(yt == "FALL", yp == "FALL", average="binary", zero_division=0)
    return p, r, f


def seed_flip(P_raw):
    fl = [((P_raw[(0, s)].argmax(1)) != (P_raw[(1, s)].argmax(1))).mean() for s in CT.CT18]
    dp = [np.abs(P_raw[(0, s)] - P_raw[(1, s)]).mean() for s in CT.CT18]
    return 100.0 * np.mean(fl), np.mean(dp)


def eval_p(label, P_raw, seeds=(0, 1, 2), also_t30=False):
    P = {s: np.mean([P_raw[(k, s)] for k in seeds], 0) for s in CT.CT18}
    all_arr = np.concatenate([P[s] for s in CT.CT18], 0)
    dt_pct = 100.0 * (all_arr[:, KO.DT_IDX].sum(1) >= 0.5).mean()
    pe35 = K2.empty_t35_preds(P)
    pe30 = empty_t30_preds(P) if also_t30 else None

    print(f"\n--- {label} (P(DT5)>=0.5: {dt_pct:.2f}%) ---", flush=True)
    res = {}
    for mode, tre, wait_s in [("Online-W", None, 0), ("tre=0 sau=6s", 0, 6.0), ("tre=1 sau=10s", 1, 10.0)]:
        if mode == "Online-W":
            dg = {s: DT6[tn8.sang6(tn8.ve9(P[s])).argmax(1)] for s in CT.CT18}
        else:
            dg = {}
            for s in CT.CT18:
                ws = KO.R6[s]["df"]["win_start"].to_numpy()
                p6 = tn8.sang6(tn8.ve9(P[s]))
                sau = sau_finite(p6, P[s], ws, wait_s)
                lp = loc_delta_fast(p6, ws, HINH13[s], tre=tre, giu_nga=0.5, sau=sau, win_ev=20)
                dg[s] = DT6[lp.argmax(1)]
        preds = {s: K2.gop_online_v2(P[s], KO.R6[s]["df"]["win_start"].to_numpy(), dg[s], pe35[s]) for s in CT.CT18}
        f, mac, fp, fr, d2e, _ = K2.score_full(preds)
        gn_p, gn_r, gn_f = fall_prf(preds, CT.NEM9)
        ng_p, ng_r, ng_f = fall_prf(preds, CT.GHE9)
        res[mode] = (mac, f, d2e)
        print(
            f"  {mode:14s} t35 | " + " ".join(f"{c[:4]} {v:.3f}" for c, v in zip(K6, f))
            + f" | mac {mac:.3f} | D->E {d2e:.1f}% | FALL g->n {gn_p:.2f}/{gn_r:.2f}/{gn_f:.2f} | n->g {ng_p:.2f}/{ng_r:.2f}/{ng_f:.2f}",
            flush=True,
        )
        if also_t30 and mode == "tre=0 sau=6s":
            p30 = {s: K2.gop_online_v2(P[s], KO.R6[s]["df"]["win_start"].to_numpy(), dg[s], pe30[s]) for s in CT.CT18}
            f3, m3, _, _, d3, _ = K2.score_full(p30)
            print(
                f"  {mode:14s} t30 | " + " ".join(f"{c[:4]} {v:.3f}" for c, v in zip(K6, f3))
                + f" | mac {m3:.3f} | D->E {d3:.1f}%",
                flush=True,
            )
    return res


def main():
    check_temp_and_cool()
    Ys = {s: tn8.nhan8(R8[s]) for s in CT.CT18}
    mot_cols = tn.cot(R8, "mot")
    print(f"mot_cols: {len(mot_cols)} cột", flush=True)

    # --- Tự kiểm loc_delta_fast vs loc_delta gốc trên C1_fix chéo ---
    print("\n=== TỰ KIỂM loc_delta_fast (tre=0, sau=6s, win_ev=20) vs loc_delta gốc ===", flush=True)
    Pc1 = pickle.load(open(OUT_DIR / "P_C1_fix_cheo.pkl", "rb"))["P"]
    P1 = {s: np.mean([Pc1[(k, s)] for k in (0, 1, 2)], 0) for s in CT.CT18}
    pe1 = K2.empty_t35_preds(P1)

    t0 = time.time()
    dg_ref = {}
    for s in CT.CT18:
        ws = KO.R6[s]["df"]["win_start"].to_numpy()
        p6 = tn8.sang6(tn8.ve9(P1[s]))
        lp = loc_delta(p6, ws, HINH13[s], online=True, tre=0, giu_nga=0.5, sau=sau_finite(p6, P1[s], ws, 6.0))
        dg_ref[s] = DT6[lp.argmax(1)]
    dt_ref = time.time() - t0
    _, mac_ref, *_ = K2.score_full({s: K2.gop_online_v2(P1[s], KO.R6[s]["df"]["win_start"].to_numpy(), dg_ref[s], pe1[s]) for s in CT.CT18})

    t0 = time.time()
    dg_fast = {}
    for s in CT.CT18:
        ws = KO.R6[s]["df"]["win_start"].to_numpy()
        p6 = tn8.sang6(tn8.ve9(P1[s]))
        lp = loc_delta_fast(p6, ws, HINH13[s], tre=0, giu_nga=0.5, sau=sau_finite(p6, P1[s], ws, 6.0), win_ev=20)
        dg_fast[s] = DT6[lp.argmax(1)]
    dt_fast = time.time() - t0
    _, mac_fast, *_ = K2.score_full({s: K2.gop_online_v2(P1[s], KO.R6[s]["df"]["win_start"].to_numpy(), dg_fast[s], pe1[s]) for s in CT.CT18})
    diff = abs(mac_fast - mac_ref)
    print(f"loc_delta gốc: mac={mac_ref:.4f} ({dt_ref:.1f}s) | fast(win_ev=20): mac={mac_fast:.4f} ({dt_fast:.1f}s) | |Δ|={diff:.4f} | speedup={dt_ref/max(dt_fast,1e-6):.1f}×", flush=True)
    assert diff <= 0.005, f"FAIL loc_delta_fast diff={diff:.4f} > 0.005"
    print("SELF-TEST loc_delta_fast PASS!", flush=True)

    # --- Huấn luyện 4 biến thể CNN_T ---
    Xs_cache = {
        False: build_inputs(use_dom24=False),
        True: build_inputs(use_dom24=True),
    }
    cnn_cfgs = [
        ("M1_cnnt", dict(dom24=False, aug="env", ch=(24, 32, 48, 64), drop=0.30, batch_size=256, epochs=35, lr=3e-3, wd=1e-3, w_exp=1.0, ls=0.0)),
        ("M2_cnnt_dom", dict(dom24=True, aug="domain", ch=(24, 32, 48, 64), drop=0.30, batch_size=256, epochs=35, lr=3e-3, wd=1e-3, w_exp=1.0, ls=0.0)),
        ("M3_cnnt_wide", dict(dom24=True, aug="domain", ch=(32, 48, 64, 96), drop=0.35, batch_size=256, epochs=40, lr=3e-3, wd=1e-3, w_exp=1.0, ls=0.0)),
        ("M4_cnnt_w07", dict(dom24=True, aug="domain", ch=(24, 32, 48, 64), drop=0.30, batch_size=256, epochs=35, lr=3e-3, wd=1e-3, w_exp=0.7, ls=0.02)),
    ]
    cnn_res = {}
    for name, cfg in cnn_cfgs:
        print(f"\n=== CHẠY {name} ===", flush=True)
        cnn_res[name] = run_cnn_variant(name, cfg, Xs_cache, Ys, seeds=(0, 1, 2))
        check_temp_and_cool()

    # --- Huấn luyện 2 biến thể XGB gọn có Doppler ---
    xgb_res = {}
    for name, use_mot in [("X1_dop", False), ("X2_dop_mot", True)]:
        print(f"\n=== CHẠY {name} (use_mot={use_mot}) ===", flush=True)
        xgb_res[name] = run_xgb_variant(name, use_mot, mot_cols, Ys, seeds=(0, 1, 2))
        check_temp_and_cool()

    # --- Nạp mốc cũ ---
    Px_old = {**pickle.load(open(H / "P10L_cheo_ghe9_nem9/x_env_spec.pkl", "rb")),
              **pickle.load(open(H / "P10L_cheo_nem9_ghe9/x_env_spec.pkl", "rb"))}
    Pc_old = {**pickle.load(open(H / "P10L_cheo_ghe9_nem9/c_esd.pkl", "rb")),
              **pickle.load(open(H / "P10L_cheo_nem9_ghe9/c_esd.pkl", "rb"))}
    Pb_old = {k: 0.5 * (Px_old[k] + Pc_old[k]) for k in Px_old}

    print("\n==================== TỔNG KẾT ĐỘ ỔN ĐỊNH & KÍCH THƯỚC ====================", flush=True)
    for nm, P_raw, sz in [
        ("C1_fix", Pc1, "38.3 KB/seed"),
        *[(n, cnn_res[n][0], f"{cnn_res[n][1]*4/1024:.1f} KB/seed ({cnn_res[n][2]:.0f}s)") for n, _ in cnn_cfgs],
        *[(n, xgb_res[n][0], f"~{xgb_res[n][1]:.0f} KB/seed ({xgb_res[n][2]:.0f}s)") for n in xgb_res],
    ]:
        fl, dp = seed_flip(P_raw)
        print(f"  {nm:14s} | {sz:24s} | seed0 vs 1 flip={fl:.2f}%, mean|dp|={dp:.4f}", flush=True)

    print("\n==================== BẢNG CHÉO ONLINE SẠCH (TT_v2 + EMPTY-t35) ====================", flush=True)
    eval_p("B0_old (XGB+CNN cũ)", Pb_old)
    eval_p("C1_fix (CNN cũ fix seed)", Pc1)

    scores_t0 = {}
    for n, _ in cnn_cfgs:
        r = eval_p(n, cnn_res[n][0], also_t30=True)
        scores_t0[n] = r["tre=0 sau=6s"][0]
    for n in xgb_res:
        r = eval_p(n, xgb_res[n][0])
        scores_t0[n] = r["tre=0 sau=6s"][0]

    # --- Tổ hợp gộp ---
    top_cnns = sorted([n for n, _ in cnn_cfgs], key=lambda x: scores_t0[x], reverse=True)
    M_best, M_2nd = top_cnns[0], top_cnns[1]
    print(f"\n==================== TỔ HỢP GỘP (M_best={M_best}, M_2nd={M_2nd}) ====================", flush=True)
    P_mb, P_m2 = cnn_res[M_best][0], cnn_res[M_2nd][0]
    P_x1, P_x2 = xgb_res["X1_dop"][0], xgb_res["X2_dop_mot"][0]

    for lbl, P_ens in [
        (f"{M_best} + X1_dop", {k: 0.5 * (P_mb[k] + P_x1[k]) for k in P_mb}),
        (f"{M_best} + X2_dop_mot", {k: 0.5 * (P_mb[k] + P_x2[k]) for k in P_mb}),
        (f"{M_best} + {M_2nd}", {k: 0.5 * (P_mb[k] + P_m2[k]) for k in P_mb}),
        (f"{M_best} + C1_fix", {k: 0.5 * (P_mb[k] + Pc1[k]) for k in P_mb}),
        (f"{M_best} + XGB_old", {k: 0.5 * (P_mb[k] + Px_old[k]) for k in P_mb}),
    ]:
        eval_p(lbl, P_ens, also_t30=True)


if __name__ == "__main__":
    main()
