"""Đường bao chuyển động theo thời gian cho mỗi window (bổ sung cho tn.py): ô 0,25 s, mỗi ô = TB biên độ chuẩn hoá theo mức gói
(hình phổ) và log mức gói. Ba đại lượng mỗi ô: đổi hình phổ so với ô trước 0,5 s (như nhieu_kenh.doi05), so với ô trước 0,25 s,
|đổi log mức| 0,5 s. Lấy 36 ô phủ [ws−3; ws+6] → env.pkl {buổi: (n_window, 3, 36)} khớp hàng df."""
import pickle
from pathlib import Path
import numpy as np
import features as F

HERE = Path(__file__).resolve().parent
G = HERE.parent / "giai_nen"
B = 0.25
def env_cua(tt, amp, ws, sau=6.0):
    """(n_window, 3, số ô) cho các window bắt đầu ws, phủ [ws−3; ws+sau] (mặc định 36 ô)."""
    amp = amp[:, F.kept_subcarriers(amp.shape[1])]
    g = F.good_packets(amp); tt, amp = tt[g], amp[g]
    amp = np.where(np.isfinite(amp), amp, np.nanmean(amp, 1, keepdims=True))
    lvl = np.maximum(amp.mean(1), 1e-9)
    sh = amp / lvl[:, None]
    t0 = tt[0]
    b = np.floor((tt - t0) / B).astype(int); n = np.bincount(b)
    M = np.zeros((n.size, sh.shape[1])); np.add.at(M, b, sh); M /= np.maximum(n, 1)[:, None]
    L = np.zeros(n.size); np.add.at(L, b, np.log(lvl)); L /= np.maximum(n, 1)
    M[n == 0], L[n == 0] = np.nan, np.nan
    d2 = np.full(n.size, np.nan); d1 = d2.copy(); dl = d2.copy()
    d2[2:] = np.nanmean(np.abs(M[2:] - M[:-2]), 1)
    d1[1:] = np.nanmean(np.abs(M[1:] - M[:-1]), 1)
    dl[2:] = np.abs(L[2:] - L[:-2])
    E = np.stack([d2, d1, dl])                                  # (3, số ô); ô k phủ [t0 + kB, t0 + (k+1)B)
    k0 = np.round((ws - 3 - t0) / B).astype(int)
    idx = k0[:, None] + np.arange(int(round((3 + sau) / B)))[None]
    ok = (idx >= 0) & (idx < n.size)
    return np.where(ok[:, None, :], E[:, np.clip(idx, 0, n.size - 1)].transpose(1, 0, 2), np.nan).astype(np.float32)


if __name__ == "__main__":
    R = pickle.load(open(HERE / "tn_prep.pkl", "rb"))
    out = {}
    for s in [k for k in R if not k.startswith("_")]:
        meta, boards, lab = F.load_session(G / s)
        tt, amp, _ = boards["RX1"]
        out[s] = env_cua(tt, amp, R[s]["df"]["win_start"].to_numpy())
        print(s, out[s].shape, flush=True)
    pickle.dump(out, open(HERE / "env.pkl", "wb"))
