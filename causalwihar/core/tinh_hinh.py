"""13/12: đặc trưng tư thế / vị trí của model phòng mình (laptop/dong_tac.py hinh_doan) nhưng chỉ phủ [ws−3; ws+6]
(nhìn sau 6 s như bản chốt, không trễ thêm) → hinh.pkl {buổi: (n, 14, 6)}: 13 nhóm hình dạng CSI + log mức gói,
TB từng đoạn 1,5 s. Đọc mọi buổi của TN_PREP (mặc định tn_prep11.pkl).
    PYTHONPATH=. python tinh_hinh.py      (chạy từ Project_Cuoi_Ki/laptop)"""
import os
import pickle
from pathlib import Path

import numpy as np
import features as F
from dong_tac import B, _nhom

HERE = Path(__file__).resolve().parent
G = HERE.parent / "giai_nen"
N_DOAN = 6                                   # 6 × 1,5 s = 9 s = [ws − 3; ws + 6]


def hinh_doan6(tt, amp, ws):
    tt, g, lv = _nhom(tt, amp)
    x = np.column_stack([g, lv])
    b = np.floor((tt - tt[0]) / B).astype(int)
    n = np.bincount(b); M = np.zeros((n.size, x.shape[1])); np.add.at(M, b, x); M /= np.maximum(n, 1)[:, None]
    M[n == 0] = np.nan
    k0 = np.round((ws - 3 - tt[0]) / B).astype(int)
    out = [np.nanmean(M[np.clip(k0[:, None] + j * 6 + np.arange(6)[None], 0, n.size - 1)], axis=1) for j in range(N_DOAN)]
    return np.stack(out, axis=2).astype(np.float32)


if __name__ == "__main__":
    R = pickle.load(open(HERE / os.environ.get("TN_PREP", "tn_prep11.pkl"), "rb"))
    H = {}
    for s in [k for k in R if not k.startswith("_")]:
        d = next(p for p in [G / s, *G.glob(f"*/{s}")] if (p / "csi.csv").exists())
        _, boards, _ = F.load_session(d)
        tt, amp, _ = boards["RX1"]
        ws = R[s]["df"]["win_start"].to_numpy()
        H[s] = hinh_doan6(tt, amp, ws)
        assert H[s].shape == (len(ws), 14, N_DOAN)
        print(s, H[s].shape, flush=True)
    pickle.dump(H, open(HERE / "hinh.pkl", "wb"))
