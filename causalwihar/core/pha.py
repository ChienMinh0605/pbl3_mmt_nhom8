"""14/12: pha CSI (1 anten ESP32) – đọc I/Q, làm sạch pha, so khả năng tách chuyển động với biên độ.
Làm sạch (kiểu PhaseFi, cho máy 1 anten – không có CSI-ratio giữa 2 anten): xếp 52 sóng mang con theo tần số (−26…−1, 1…26),
unwrap theo sóng mang con, trừ đường thẳng hồi quy theo chỉ số tần số → bỏ lệch pha chung (CFO, pha ngẫu nhiên) và độ dốc (STO/SFO).
    PYTHONPATH=. python pha.py <thư mục buổi ...>     (chạy từ Project_Cuoi_Ki/laptop) – in bảng chẩn đoán."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

import features as F

SC_NEG, SC_POS = list(range(38, 64)), list(range(1, 27))      # len 128: chỉ số 38..63 = −26..−1, 1..26 = +1..+26
SC = SC_NEG + SC_POS
KF = np.r_[np.arange(-26, 0), np.arange(1, 27)].astype(float)  # tần số (đơn vị khoảng sóng mang con)


def doc_iq(d):
    """→ (host_time, CSI phức (n, 52) theo thứ tự tần số, mặt nạ gói tốt). Byte đầu phần ảo, byte sau phần thực."""
    csi = pd.read_csv(Path(d) / "csi.csv", dtype={"csi_hex": str})
    csi = csi[(csi["len"] == 128) & (csi["first_word_invalid"] == 0)]
    raw = np.frombuffer(bytes.fromhex("".join(csi["csi_hex"])), dtype=np.int8).astype(float).reshape(len(csi), -1)
    H = (raw[:, 1::2] + 1j * raw[:, 0::2])[:, SC]
    return csi["host_time"].to_numpy(float), H, F.good_packets(np.abs(H))


def pha_sach(H):
    """Pha đã làm sạch (n, 52): unwrap theo tần số, trừ hồi quy tuyến tính a·k + b của từng gói."""
    p = np.unwrap(np.angle(H), axis=1)
    A = np.column_stack([KF, np.ones_like(KF)])
    coef = np.linalg.lstsq(A, p.T, rcond=None)[0]                # (2, n)
    return p - (A @ coef).T


assert np.allclose(pha_sach(np.exp(1j * (0.3 * KF + 1.2))[None]), 0, atol=1e-9)   # pha tuyến tính thuần → 0


def doi(t, X, wrap):
    """Độ đổi 0,5 s theo ô 0,25 s (giống env d2): TB |X(ô) − X(ô − 2)| trên sóng mang con."""
    b = np.floor((t - t[0]) / 0.25).astype(int)
    n = np.bincount(b)
    if wrap:   # TB vòng cho pha
        Z = np.zeros((n.size, X.shape[1]), complex); np.add.at(Z, b, np.exp(1j * X))
        D = np.abs(np.angle(Z[2:] * np.conj(Z[:-2])))
    else:
        M = np.zeros((n.size, X.shape[1])); np.add.at(M, b, X); M /= np.maximum(n, 1)[:, None]
        D = np.abs(M[2:] - M[:-2])
    d = D.mean(1); d[(n[2:] == 0) | (n[:-2] == 0)] = np.nan
    return t[0] + 0.25 * np.arange(2, n.size) + 0.125, d


if __name__ == "__main__":
    for d in map(Path, sys.argv[1:]):
        t, H, g = doc_iq(d)
        t, H = t[g], H[g]
        A = np.abs(H); A = A / np.maximum(A.mean(1, keepdims=True), 1e-9)
        _, _, lab = F.load_session(d)
        st = lab[lab["event"] == "STATE"]; ac = lab[lab["event"] == "ACTION"]
        print(d.name)
        for ten, X, w in (("biên độ", A, False), ("pha sạch", pha_sach(H), True)):
            td, dd = doi(t, X, w)
            def max3(t0, t1):
                m = (td >= t0) & (td < t1)
                return np.nanmax(dd[m]) if m.any() else np.nan
            kq = {}
            for (a, v), b in zip(st[["host_time", "value"]].values, list(st["host_time"].values[1:]) + [t[-1]]):
                if v in ("EMPTY", "STILL", "ACTIVE"):
                    kq.setdefault(v, []).extend(max3(x, x + 3) for x in np.arange(a, b - 3, 3))
            for a, v in ac[["host_time", "value"]].values:
                kq.setdefault(v, []).append(max3(a - 0.5, a + 2.5))
            med = {k: np.nanmedian(v) for k, v in kq.items()}
            print(f"  {ten:8s} " + " ".join(f"{k} {med[k]:.3f}" for k in ("EMPTY", "STILL", "ACTIVE", "FALL", "LIE_DOWN",
                  "SIT_DOWN", "BEND", "STAND_UP") if k in med)
                  + f" | FALL/STILL {med['FALL'] / med['STILL']:.1f} LIE/STILL {med['LIE_DOWN'] / med['STILL']:.1f}"
                  + f" SIT/STILL {med['SIT_DOWN'] / med['STILL']:.1f} STILL/EMPTY {med['STILL'] / med['EMPTY']:.1f}")
