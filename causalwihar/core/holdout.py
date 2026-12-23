"""Kiểm tra trên buổi để riêng (chưa từng dùng để chọn gì). Train trên mọi buổi của TN_PREP, test các buổi để riêng, 3 seed.
09/12: train 3 buổi (tn_prep.pkl) → test 20261206_1459. 10/12: TN_PREP=tn_prep4.pkl → test 4 buổi 09–10/12 (TN_HOLD).
    PYTHONPATH=. python holdout.py prep <thư mục buổi ...>
    TN_HOLD=a,b PYTHONPATH=. python holdout.py chay <ứng viên ...>   # "a+b" = TB xác suất; "h:a,b" = FALL từ a, lớp khác TB a,b
TN_PH: thư mục lưu xác suất (mặc định P_holdout)."""
import os
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
import pickle, sys, warnings  # noqa: E402
from concurrent.futures import ProcessPoolExecutor  # noqa: E402
from pathlib import Path  # noqa: E402

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import tn  # noqa: E402

HOLDS = os.environ.get("TN_HOLD", "20261206_1459_d4-b2").split(",")
PH = HERE / os.environ.get("TN_PH", "P_holdout")


def cache(s):
    return HERE / f"holdout_{s}.pkl"


def prep(paths):
    for S in map(Path, paths):
        prep1(S)


def prep1(S):
    import features as F
    import cross, duongbao, duongbao2
    R = pickle.load(open(tn.PREP, "rb"))
    r = cross.chuan_bi(S, tn.cot(R, "mot"))
    meta, boards, lab = F.load_session(S)
    tt, amp, _ = boards["RX1"]
    ws = r["df"]["win_start"].to_numpy()
    r["env"], r["spec"] = duongbao.env_cua(tt, amp, ws), duongbao2.spec_cua(tt, amp, ws)
    from pha import doc_iq                             # đường bao pha (tinh_pha.py) cho thí nghiệm 1
    from tinh_pha import envp_cua
    ti, H, g = doc_iq(S)
    r["envp"] = envp_cua(ti[g], H[g], ws)
    from doppler import dop_cua                         # phổ Doppler 100 Hz (thí nghiệm 2)
    r["dop_nhom"] = dop_cua(tt, amp, ws, "nhom")
    assert len(r["g13"]) == len(r["df"]) == len(r["env"]) == len(r["spec"]) == len(r["envp"])
    y = tn.nhan(r)
    print(S.name, len(ws), "window | có nhãn:", pd.Series(y[y != None]).value_counts().to_dict(), flush=True)  # noqa: E711
    pickle.dump(r, open(cache(S.name), "wb"))


def nap():
    R = pickle.load(open(tn.PREP, "rb"))
    tr = [s for s in R if not s.startswith("_")]
    assert not set(tr) & set(HOLDS), "buổi để riêng không được nằm trong tập train"
    for s in HOLDS:
        h = pickle.load(open(cache(s), "rb"))
        R[s] = h
        tn.kho("env")[s], tn.kho("spec")[s] = h["env"], h["spec"]
        for k in ("envp", "dop_nhom"):
            if k in h:
                tn.kho(k)[s] = h[k]
    return R, tr


def thanh_phan(ten, R, tr, seeds=(0, 1, 2)):
    """Xác suất trên HOLD của một thành phần (cấu hình TAB hoặc CNNS), train trên tr; lưu P_holdout/<ten>.pkl."""
    f = PH / f"{ten}.pkl"
    if f.exists():
        return pickle.load(open(f, "rb"))
    PH.mkdir(exist_ok=True)
    P = {}
    if ten in tn.TAB:
        from sklearn.utils.class_weight import compute_sample_weight
        from xgboost import XGBClassifier
        from danh_gia_canh_bao import XGB_DONG_TAC
        bo, chuan, lags, xp, *cap = tn.TAB[ten]
        cols = tn.cot(R, bo)
        Xs = {s: tn.bang(R, s, cols, chuan, lags, cap[0] if cap else ()) for s in tr + HOLDS}
        Ys = {s: tn.nhan(R[s], tn.NGUONG.get(ten, 2.0)) for s in tr}
        X = np.vstack([Xs[s][Ys[s] != None] for s in tr])  # noqa: E711
        y = tn.chi_so(np.concatenate([Ys[s][Ys[s] != None] for s in tr]).astype(str))  # noqa: E711
        for sd in seeds:
            m = XGBClassifier(**{"n_estimators": 300, "max_depth": 4, "learning_rate": 0.1, "subsample": 0.9,
                                 "colsample_bytree": 0.5, "eval_metric": "mlogloss", "n_jobs": int(os.environ.get("TN_XGB_JOBS", 6)),
                                 "random_state": sd, **XGB_DONG_TAC, **xp})
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                m.fit(X, y, sample_weight=compute_sample_weight("balanced", y))
            for h in HOLDS:
                P[(sd, h)] = m.predict_proba(Xs[h])
    else:
        inp = tn.CNNS[ten][0]
        env = inp.split("+")[0] in ("env", "env13", "spec", "spec2")
        Xs = {s: (tn.env_cnn(s, inp) if env else R[s][inp]).astype(np.float32) for s in tr + HOLDS}
        Ys = {s: tn.nhan(R[s], tn.NGUONG.get(ten, 2.0)) for s in tr}
        Xtr = np.concatenate([Xs[s][Ys[s] != None] for s in tr])  # noqa: E711
        ytr = tn.chi_so(np.concatenate([Ys[s][Ys[s] != None] for s in tr]).astype(str))  # noqa: E711
        Xh = np.concatenate([Xs[h] for h in HOLDS])          # train 1 lần / seed, dự đoán mọi buổi để riêng
        cut = np.cumsum([len(Xs[h]) for h in HOLDS])[:-1]
        with ProcessPoolExecutor(len(seeds)) as ex:
            for k, p, _ in ex.map(tn._mot_cnn, [(ten, (sd, "hold"), Xtr, ytr, Xh) for sd in seeds]):
                for h, ph in zip(HOLDS, np.split(p, cut)):
                    P[(k[0], h)] = ph
    pickle.dump(P, open(f, "wb"))
    return P


def ket_hop(u, R, tr):
    if u.startswith("h:"):
        a, b = u[2:].split(",")
        A, B = thanh_phan(a, R, tr), thanh_phan(b, R, tr)
        out = {}
        for k in A:
            h = (A[k] + B[k]) / 2; h[:, 0] = A[k][:, 0]; out[k] = h
        return out
    parts = [thanh_phan(x, R, tr) for x in u.split("+")]
    return {k: np.mean([p[k] for p in parts], 0) for k in parts[0]}


def cham(u, R, tr, cm=False):
    """Gộp mọi buổi để riêng (như tn.cham): macro F1, F1 từng buổi, F1 lớp, ngã bắt (chuỗi window FALL liền nhau), NONE→FALL, AP."""
    from sklearn.metrics import average_precision_score, confusion_matrix, f1_score
    P = ket_hop(u, R, tr)
    kq = []
    for sd in sorted({k[0] for k in P}):
        yt, yp, pf, fb, bat, tong = [], [], [], [], 0, 0
        for h in HOLDS:
            y = tn.nhan(R[h]); m = y != None  # noqa: E711
            ya, p = y[m].astype(str), P[(sd, h)][m]
            pa = tn.CLASSES[p.argmax(1)]
            ws = R[h]["df"]["win_start"].to_numpy()[m]
            idx = np.where(ya == "FALL")[0]
            runs = np.split(idx, np.where(np.diff(ws[idx]) > 0.51)[0] + 1)
            bat += sum(bool((pa[r] == "FALL").any()) for r in runs); tong += len(runs)
            yt.append(ya); yp.append(pa); pf.append(p[:, 0]); fb.append(f1_score(ya, pa, average="macro"))
        yt, yp, pf = np.concatenate(yt), np.concatenate(yp), np.concatenate(pf)
        kq.append({"f1": f1_score(yt, yp, average="macro"), "fb": fb, "bat": bat, "tong": tong,
                   "nf": int(((yp == "FALL") & (yt == "NONE")).sum()), "ap": average_precision_score(yt == "FALL", pf),
                   "lop": f1_score(yt, yp, labels=tn.CLASSES, average=None), "cm": confusion_matrix(yt, yp, labels=tn.CLASSES)})
    f = np.array([x["f1"] for x in kq])
    print(f"{u:34s} F1 {f.mean():.3f} ± {f.std():.3f} | buổi " + ", ".join(f"{v:.2f}" for v in np.mean([x['fb'] for x in kq], 0))
          + " | lớp " + " ".join(f"{v:.2f}" for v in np.mean([x['lop'] for x in kq], 0))
          + f" | ngã {'/'.join(str(x['bat']) for x in kq)} của {kq[0]['tong']} | NONE→FALL {'/'.join(str(x['nf']) for x in kq)}"
          + f" | AP(FALL) {np.mean([x['ap'] for x in kq]):.3f}", flush=True)
    if cm:
        print(pd.DataFrame(kq[0]["cm"], index=tn.CLASSES, columns=tn.CLASSES).to_string())


if __name__ == "__main__":
    sys.path.insert(0, os.getcwd())
    if sys.argv[1] == "prep":
        prep(sys.argv[2:])
    else:
        R, tr = nap()
        for u in sys.argv[2:]:
            cham(u, R, tr, cm=True)
