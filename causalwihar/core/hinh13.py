"""15/12: hình phổ tĩnh theo ô 0,25 s cho tu_the.py: log TB 13 nhóm sóng mang con (biên độ chia mức gói) → hinh13.pkl
{buổi: (tâm ô (k,), X (k, 13))}; ô trống lấp bằng ô trước.
    TN_PREP=tn_prep14.pkl PYTHONPATH=.:<thi_nghiem> python hinh13.py [thư mục buổi để riêng ...]   (chạy từ laptop/)"""
import os, pickle, sys
from pathlib import Path
import numpy as np
import features as F

HERE = Path(__file__).resolve().parent
G = HERE.parent / "giai_nen"


def hinh_tinh(tt, amp, B=0.25, muc=False):
    amp = amp[:, F.kept_subcarriers(amp.shape[1])]
    g = F.good_packets(amp); tt, amp = tt[g], amp[g]
    amp = np.where(np.isfinite(amp), amp, np.nanmean(amp, 1, keepdims=True))
    sh = np.log(np.maximum(np.column_stack([c.mean(1) for c in np.array_split(amp / np.maximum(amp.mean(1), 1e-9)[:, None], 13, axis=1)]), 1e-6))
    if muc:                                                               # 16/12: thêm cột 14 = log mức biên độ TB gói
        sh = np.column_stack([sh, np.log(np.maximum(amp.mean(1), 1e-9))])
    b = np.floor((tt - tt[0]) / B).astype(int); n = np.bincount(b)
    X = np.zeros((n.size, sh.shape[1])); np.add.at(X, b, sh); X /= np.maximum(n, 1)[:, None]
    for i in np.where(n == 0)[0]:
        X[i] = X[i - 1] if i else X[i]
    return tt[0] + B * (np.arange(n.size) + 0.5), X


if __name__ == "__main__":
    muc = os.environ.get("HINH_MUC") == "1"                               # HINH_MUC=1 → hinh14.pkl (13 nhóm + mức)
    f = HERE / ("hinh14.pkl" if muc else "hinh13.pkl")
    out = pickle.load(open(f, "rb")) if f.exists() else {}
    R = pickle.load(open(HERE / os.environ.get("TN_PREP", "tn_prep14.pkl"), "rb"))
    ds = [Path(p) for p in sys.argv[1:]] or [next(p for p in [G / s, *G.glob(f"*/{s}")] if (p / "csi.csv").exists())
                                             for s in R if not s.startswith("_")]
    for d in ds:
        if d.name in out: continue
        meta, boards, lab = F.load_session(d)
        tt, amp, _ = boards["RX1"]
        out[d.name] = hinh_tinh(tt, amp, muc=muc)
        assert np.isfinite(out[d.name][1]).all()
        print(d.name, out[d.name][1].shape, flush=True)
        pickle.dump(out, open(f, "wb"))
