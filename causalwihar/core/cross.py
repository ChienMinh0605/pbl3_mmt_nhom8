"""Train trên 3 buổi Phúc (tn_prep.pkl), test trên buổi khác (phòng user) – so phương án gốc với phương án lai.
    PYTHONPATH=. python cross.py <buổi test>      (chạy trong Project_Cuoi_Ki/laptop)"""
import os
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
import pickle, sys, warnings  # noqa: E402
from concurrent.futures import ProcessPoolExecutor  # noqa: E402
from pathlib import Path  # noqa: E402

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tn  # noqa: E402
import features as F  # noqa: E402
from chuoi import window_seq  # noqa: E402


class KhongDongTac(F.Labels):
    def __init__(self, labels):
        super().__init__(labels)
        self.actions = []


def chuan_bi(s, cols):
    meta, boards, lab = F.load_session(s)
    t, amp, _ = boards["RX1"]
    F.Labels, goc = KhongDongTac, F.Labels
    try:
        df = F.action_windows(s)[1]
    finally:
        F.Labels = goc
    df = df[df["valid"] == 1].dropna(subset=cols).reset_index(drop=True)
    act = lab[(lab["event"] == "ACTION") & lab["value"].isin(list(tn.CLASSES))]
    return {"df": df, "act": list(zip(act["host_time"].astype(float), act["value"])),
            "g13": np.stack([window_seq(t, amp, w) for w in df["win_start"]])}


if __name__ == "__main__":
    from sklearn.metrics import average_precision_score, confusion_matrix, f1_score
    from sklearn.utils.class_weight import compute_sample_weight
    from xgboost import XGBClassifier
    from danh_gia_canh_bao import XGB_DONG_TAC
    S = Path(sys.argv[1])
    R = pickle.load(open(tn.PREP, "rb"))
    tr = [s for s in R if not s.startswith("_")]
    cols = tn.cot(R, "mot")
    cache = Path(tn.HERE / f"cross_{S.name}.pkl")
    if not cache.exists():
        pickle.dump(chuan_bi(S, cols), open(cache, "wb"))
    R[S.name] = pickle.load(open(cache, "rb"))
    assert len(R[S.name]["g13"]) == len(R[S.name]["df"])
    Ys = {s: tn.nhan(R[s]) for s in tr + [S.name]}
    yte = Ys[S.name]
    print(f"Test {S.name}: {len(yte)} window, có nhãn {np.sum(yte != None)} | "  # noqa: E711
          + str(pd.Series(yte[yte != None]).value_counts().to_dict()), flush=True)  # noqa: E711
    seeds = [0, 1, 2]
    P = {}
    for ten, lags in (("x_mot", ()), ("x_mot_lag", (1.5, 3.0))):
        Xs = {s: tn.bang(R, s, cols, None, lags) for s in tr + [S.name]}
        X = np.vstack([Xs[s][Ys[s] != None] for s in tr])  # noqa: E711
        y = tn.chi_so(np.concatenate([Ys[s][Ys[s] != None] for s in tr]).astype(str))  # noqa: E711
        for sd in seeds:
            m = XGBClassifier(**{"n_estimators": 300, "max_depth": 4, "learning_rate": 0.1, "subsample": 0.9,
                                 "colsample_bytree": 0.5, "eval_metric": "mlogloss", "n_jobs": 16,
                                 "random_state": sd, **XGB_DONG_TAC})
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                m.fit(X, y, sample_weight=compute_sample_weight("balanced", y))
            P[(ten, sd)] = m.predict_proba(Xs[S.name])
    Xtr = np.concatenate([R[s]["g13"][Ys[s] != None] for s in tr])  # noqa: E711
    ytr = tn.chi_so(np.concatenate([Ys[s][Ys[s] != None] for s in tr]).astype(str))  # noqa: E711
    with ProcessPoolExecutor(3) as ex:
        for (sd, _), p, _n in ex.map(tn._mot_cnn, [("c_g13", sd, S.name, Xtr, ytr, R[S.name]["g13"]) for sd in seeds]):
            P[("c_g13", sd)] = p

    def lai(sd):
        p = (P[("x_mot_lag", sd)] + P[("c_g13", sd)]) / 2
        p[:, 0] = P[("x_mot_lag", sd)][:, 0]
        return p
    PA = {"XGB mot (gốc)": lambda sd: P[("x_mot", sd)], "CNN (gốc)": lambda sd: P[("c_g13", sd)],
          "XGB+CNN (gốc, đã chốt)": lambda sd: (P[("x_mot", sd)] + P[("c_g13", sd)]) / 2,
          "XGB ngữ cảnh": lambda sd: P[("x_mot_lag", sd)],
          "XGB ngữ cảnh + CNN": lambda sd: (P[("x_mot_lag", sd)] + P[("c_g13", sd)]) / 2,
          "LAI (FALL từ XGB ngữ cảnh)": lai}
    m = yte != None  # noqa: E711
    ya, ws = yte[m].astype(str), R[S.name]["df"]["win_start"].to_numpy()[m]
    idx = np.where(ya == "FALL")[0]
    runs = np.split(idx, np.where(np.diff(ws[idx]) > 0.51)[0] + 1)
    for ten, f in PA.items():
        kq = []
        for sd in seeds:
            p = f(sd)[m]
            pa = tn.CLASSES[p.argmax(1)]
            pf = pa == "FALL"
            kq.append((f1_score(ya, pa, average="macro"), f1_score(ya, pa, labels=tn.CLASSES, average=None),
                       sum(bool(pf[r].any()) for r in runs), int((pf & (ya == "NONE")).sum()),
                       average_precision_score(ya == "FALL", p[:, 0]), confusion_matrix(ya, pa, labels=tn.CLASSES)))
        f1s = np.array([k[0] for k in kq])
        print(f"{ten:28s} F1 {f1s.mean():.3f} ± {f1s.std():.3f} | lớp " + " ".join(f"{v:.2f}" for v in np.mean([k[1] for k in kq], 0))
              + f" | ngã {'/'.join(str(k[2]) for k in kq)} của {len(runs)} | NONE→FALL {'/'.join(str(k[3]) for k in kq)}"
              + f" | AP(FALL) {np.mean([k[4] for k in kq]):.3f}")
        if ten.startswith("LAI") or "đã chốt" in ten:
            print(pd.DataFrame(kq[0][5], index=tn.CLASSES, columns=tn.CLASSES).to_string())
