"""14/12 thí nghiệm 2: phổ Doppler mịn ở 100 Hz. spec (duongbao2.py) nội suy 50 Hz, đoạn 1 s, 5 dải ≤ 25 Hz; photan.py (kiểu CARM)
50 Hz, 1–20 Hz – đã thử giai đoạn đầu, không giúp. Ở đây giữ đúng nhịp gói 100 Hz → tới 50 Hz (ngã nhanh có thể > 25 Hz).
dop_cua(tt, amp, ws, kieu) → (n_window, 10, 36): biên độ chuẩn hoá theo mức gói, lưới 100 Hz, lọc thông cao (trừ TB trượt 0,5 s),
gộp sóng mang con: "pca" = 3 PC đầu (PCA mỗi khúc 60 s, không dùng nhãn) | "nhom" = TB phổ 13 nhóm (rẻ cho board);
STFT đoạn 0,5 s (Hann, 2 Hz/bin) bước 0,25 s; 9 dải + tổng 2–50 Hz; log. Ô k tâm ws − 3 + 0,25k + 0,125 như env.
    PYTHONPATH=.:<thi_nghiem> python doppler.py chan_doan <thư mục buổi ...>   # AUC tách lớp từng dải (chạy từ laptop/)
    TN_PREP=tn_prep14.pkl PYTHONPATH=.:<thi_nghiem> python doppler.py tinh pca|nhom   # → dop_<kieu>.pkl"""
import os
import pickle
import sys
from pathlib import Path

import numpy as np

import features as F

HERE = Path(__file__).resolve().parent
G = HERE.parent / "giai_nen"
FS, W, BUOC = 100, 50, 25
DAI = [(2, 4), (4, 8), (8, 12), (12, 16), (16, 20), (20, 26), (26, 32), (32, 40), (40, 51), (2, 51)]


def pho(tt, amp, kieu):
    """→ (tâm đoạn (k,), log công suất (k, 10))."""
    amp = amp[:, F.kept_subcarriers(amp.shape[1])]
    g = F.good_packets(amp); tt, amp = tt[g], amp[g]
    amp = np.where(np.isfinite(amp), amp, np.nanmean(amp, 1, keepdims=True))
    sh = amp / np.maximum(amp.mean(1), 1e-9)[:, None]
    tg = np.arange(tt[0], tt[-1], 1 / FS)
    x = np.column_stack([np.interp(tg, tt, sh[:, j]) for j in range(sh.shape[1])])
    k = np.ones(FS // 2) / (FS // 2)
    x = x - np.column_stack([np.convolve(x[:, j], k, "same") for j in range(x.shape[1])])
    if kieu == "pca":
        z = np.zeros((len(x), 3))
        for a in range(0, len(x), 60 * FS):
            blk = x[a:a + 60 * FS]
            if len(blk) >= 3 * FS:
                _, _, vt = np.linalg.svd(blk - blk.mean(0), full_matrices=False)
                z[a:a + len(blk)] = blk @ vt[:3].T
    else:
        z = np.column_stack([c.mean(1) for c in np.array_split(x, 13, axis=1)])
    st = np.arange(0, len(tg) - W, BUOC)
    seg = np.stack([z[i:i + W] for i in st]) * np.hanning(W)[None, :, None]
    P = (np.abs(np.fft.rfft(seg, axis=1)) ** 2).sum(2)          # (k, 26): bin 0, 2, …, 50 Hz
    fr = np.fft.rfftfreq(W, 1 / FS)
    S = np.column_stack([P[:, (fr >= a) & (fr < b)].sum(1) for a, b in DAI])
    return tg[st] + W / FS / 2, np.log(np.maximum(S, 1e-12))


def dop_cua(tt, amp, ws, kieu):
    tc, S = pho(tt, amp, kieu)
    j0 = np.searchsorted(tc, ws - 3 + 0.125)
    jdx = np.clip(j0[:, None] + np.arange(36)[None], 0, len(tc) - 1)
    return S[jdx].transpose(0, 2, 1).astype(np.float32)


def auc(a, b):
    """P(a > b) – không cần sklearn; NaN bỏ."""
    a, b = np.asarray(a)[np.isfinite(a)], np.asarray(b)[np.isfinite(b)]
    return ((a[:, None] > b[None]).mean() + 0.5 * (a[:, None] == b[None]).mean()) if len(a) and len(b) else np.nan


assert abs(auc([2, 3], [0, 1]) - 1) < 1e-9 and abs(auc([0], [0]) - 0.5) < 1e-9


def chan_doan(d):
    """AUC tách lớp theo max trong đoạn nhãn [t − 0,5; t + 2,5]: ngã vs động tác khác, ngã vs đứng yên (3 s), nằm vs ngồi."""
    sys.argv_ = sys.argv; sys.argv = [sys.argv[0]]
    from nhieu_kenh import doi05
    sys.argv = sys.argv_
    meta, boards, lab = F.load_session(d)
    tt, amp, _ = boards["RX1"]
    st = lab[lab["event"] == "STATE"]; ac = lab[lab["event"] == "ACTION"]
    td, dd = doi05(tt, amp)
    nguon = [("đổi 0,5 s (env)", td, dd[:, None])] + [(k, *pho(tt, amp, k)) for k in ("pca", "nhom")]
    print(d.name)
    for ten, tc, S in nguon:
        def mx(a, b):
            m = (tc >= a) & (tc < b)
            return S[m].max(0) if m.any() else np.full(S.shape[1], np.nan)
        kq = {}
        for (a, v), b in zip(st[["host_time", "value"]].values, list(st["host_time"].values[1:]) + [tt[-1]]):
            if v == "STILL":
                kq.setdefault(v, []).extend(mx(x, x + 3) for x in np.arange(a + 2, b - 3, 3))
        for a, v in ac[["host_time", "value"]].values:
            kq.setdefault(v, []).append(mx(a - 0.5, a + 2.5))
        kq = {k: np.array(v) for k, v in kq.items()}
        khac = np.vstack([kq[k] for k in ("LIE_DOWN", "SIT_DOWN", "BEND", "STAND_UP")])
        for nhan, a, b in (("ngã>động tác khác", kq["FALL"], khac), ("ngã>đứng yên", kq["FALL"], kq["STILL"]),
                           ("nằm>ngồi", kq["LIE_DOWN"], kq["SIT_DOWN"])):
            print(f"  {ten:16s} {nhan:18s} " + " ".join(f"{auc(a[:, j], b[:, j]):.2f}" for j in range(S.shape[1])))


if __name__ == "__main__":
    if sys.argv[1] == "chan_doan":
        print("dải Hz:", " ".join(f"{a}-{b - 1}" for a, b in DAI[:-1]), "tổng")
        for d in map(Path, sys.argv[2:]):
            chan_doan(d)
    else:
        kieu = sys.argv[2]
        R = pickle.load(open(HERE / os.environ.get("TN_PREP", "tn_prep14.pkl"), "rb"))
        out = {}
        for s in [k for k in R if not k.startswith("_")]:
            d = next(p for p in [G / s, *G.glob(f"*/{s}")] if (p / "csi.csv").exists())
            meta, boards, lab = F.load_session(d)
            tt, amp, _ = boards["RX1"]
            ws = R[s]["df"]["win_start"].to_numpy()
            out[s] = dop_cua(tt, amp, ws, kieu)
            assert out[s].shape == (len(ws), 10, 36) and np.isfinite(out[s]).all()
            print(s, out[s].shape, f"TB tổng {out[s][:, -1].mean():.2f}", flush=True)
        pickle.dump(out, open(HERE / f"dop_{kieu}.pkl", "wb"))
