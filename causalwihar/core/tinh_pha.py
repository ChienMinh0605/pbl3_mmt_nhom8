"""14/12 thí nghiệm 1: đường bao PHA (pha.py: unwrap theo tần số, trừ hồi quy tuyến tính) cho mọi buổi của TN_PREP
→ envp.pkl {buổi: (n_window, 2, 36)}: ô 0,25 s phủ [ws−3; ws+6] như env.pkl; 2 đại lượng mỗi ô = TB trên 52 sóng mang con của
|độ đổi pha| so với ô trước 0,5 s và 0,25 s (TB vòng trong ô, hiệu pha có quấn).
    TN_PREP=tn_prep14.pkl PYTHONPATH=.:<thi_nghiem> python tinh_pha.py      (chạy từ Project_Cuoi_Ki/laptop)"""
import os
import pickle
from pathlib import Path

import numpy as np

from pha import doc_iq, pha_sach

HERE = Path(__file__).resolve().parent
G = HERE.parent / "giai_nen"
B, SAU = 0.25, 6.0


def envp_cua(t, H, ws):
    P = pha_sach(H)
    b = np.floor((t - t[0]) / B).astype(int)
    n = np.bincount(b)
    Z = np.zeros((n.size, P.shape[1]), complex); np.add.at(Z, b, np.exp(1j * P))
    Z[n == 0] = np.nan
    d2 = np.full(n.size, np.nan); d1 = d2.copy()
    d2[2:] = np.nanmean(np.abs(np.angle(Z[2:] * np.conj(Z[:-2]))), 1)
    d1[1:] = np.nanmean(np.abs(np.angle(Z[1:] * np.conj(Z[:-1]))), 1)
    E = np.stack([d2, d1])
    k0 = np.round((ws - 3 - t[0]) / B).astype(int)
    idx = k0[:, None] + np.arange(int(round((3 + SAU) / B)))[None]
    ok = (idx >= 0) & (idx < n.size)
    return np.where(ok[:, None, :], E[:, np.clip(idx, 0, n.size - 1)].transpose(1, 0, 2), np.nan).astype(np.float32)


if __name__ == "__main__":
    R = pickle.load(open(HERE / os.environ.get("TN_PREP", "tn_prep14.pkl"), "rb"))
    out = {}
    for s in [k for k in R if not k.startswith("_")]:
        d = next(p for p in [G / s, *G.glob(f"*/{s}")] if (p / "csi.csv").exists())
        t, H, g = doc_iq(d)
        ws = R[s]["df"]["win_start"].to_numpy()
        out[s] = envp_cua(t[g], H[g], ws)
        assert out[s].shape == (len(ws), 2, 36)
        print(s, out[s].shape, f"gói {g.sum()}/{len(g)}", f"NaN {np.isnan(out[s]).mean():.3f}",
              f"TB d2 {np.nanmean(out[s][:, 0]):.3f}", flush=True)
    pickle.dump(out, open(HERE / "envp.pkl", "wb"))
