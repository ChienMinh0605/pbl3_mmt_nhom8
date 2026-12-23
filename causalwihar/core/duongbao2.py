"""Đường bao chi tiết hơn cho mỗi window, phủ [ws−3; ws+6] (bổ sung cho tn.py):
- env13.pkl (n, 14, 36): đổi hình phổ 0,5 s theo từng nhóm trong 13 nhóm sóng mang con + |đổi log mức| 0,5 s, ô 0,25 s.
- spec.pkl (n, 6, 18): phổ tần chuyển động ô 0,5 s: năng lượng trong 1 s quanh ô của chuỗi hình phổ (sau khi trừ TB),
  tách 5 dải 0–1, 1–2, 2–4, 4–8, 8–25 Hz (TB 13 nhóm) + tổng. log."""
import pickle
from pathlib import Path
import numpy as np
import features as F

HERE = Path(__file__).resolve().parent
G = HERE.parent / "giai_nen"
B, FS = 0.25, 50.0
BANDS = [(0, 1), (1, 2), (2, 4), (4, 8), (8, 25)]
def spec_cua(tt, amp, ws, sau=6.0):
    """(n_window, 6, số ô 0,5 s) phổ tần chuyển động (log), phủ [ws−3; ws+sau] (mặc định 18 ô)."""
    amp = amp[:, F.kept_subcarriers(amp.shape[1])]
    g = F.good_packets(amp); tt, amp = tt[g], amp[g]
    amp = np.where(np.isfinite(amp), amp, np.nanmean(amp, 1, keepdims=True))
    lvl = np.maximum(amp.mean(1), 1e-9)
    sh = np.column_stack([c.mean(1) for c in np.array_split(amp / lvl[:, None], 13, axis=1)])
    x = np.column_stack([sh, np.log(lvl)])
    t0 = tt[0]
    tg = np.arange(t0, tt[-1], 1 / FS)
    xg = np.column_stack([np.interp(tg, tt, x[:, j]) for j in range(14)])
    W = int(FS); hann = np.hanning(W)
    fr = np.fft.rfftfreq(W, 1 / FS)
    c = np.arange(int(FS * 0.5), len(tg) - W, int(FS * 0.5))
    seg = np.stack([xg[i:i + W, :13] for i in c])
    seg = (seg - seg.mean(1, keepdims=True)) * hann[None, :, None]
    P = (np.abs(np.fft.rfft(seg, axis=1)) ** 2).mean(2)
    S = np.column_stack([P[:, (fr >= a) & (fr < b)].sum(1) for a, b in BANDS] + [P[:, fr > 0].sum(1)])
    tc = tg[c] + 0.5
    j0 = np.searchsorted(tc, ws - 3 + 0.25)
    jdx = np.clip(j0[:, None] + np.arange(int(round((3 + sau) / 0.5)))[None], 0, len(tc) - 1)
    return np.log(np.maximum(S[jdx], 1e-12)).transpose(0, 2, 1).astype(np.float32)


if __name__ == "__main__":
    R = pickle.load(open(HERE / "tn_prep.pkl", "rb"))
    o13, osp = {}, {}
    for s in [k for k in R if not k.startswith("_")]:
        meta, boards, lab = F.load_session(G / s)
        tt, amp, _ = boards["RX1"]
        amp = amp[:, F.kept_subcarriers(amp.shape[1])]
        g = F.good_packets(amp); tt, amp = tt[g], amp[g]
        amp = np.where(np.isfinite(amp), amp, np.nanmean(amp, 1, keepdims=True))
        lvl = np.maximum(amp.mean(1), 1e-9)
        sh = np.column_stack([c.mean(1) for c in np.array_split(amp / lvl[:, None], 13, axis=1)])
        x = np.column_stack([sh, np.log(lvl)])                       # (gói, 14)
        t0 = tt[0]
        # lưới đều 50 Hz (nội suy) cho phổ, và ô 0,25 s cho đường bao
        tg = np.arange(t0, tt[-1], 1 / FS)
        xg = np.column_stack([np.interp(tg, tt, x[:, j]) for j in range(14)])
        nb = int(np.ceil((tt[-1] - t0) / B))
        per = int(B * FS)
        M = xg[: nb * per].reshape(nb, per, 14).mean(1)
        E = np.full((nb, 14), np.nan)
        E[2:] = np.abs(M[2:] - M[:-2])
        ws = R[s]["df"]["win_start"].to_numpy()
        k0 = np.round((ws - 3 - t0) / B).astype(int)
        idx = np.clip(k0[:, None] + np.arange(36)[None], 0, nb - 1)
        o13[s] = E[idx].transpose(0, 2, 1).astype(np.float32)
        # phổ: đoạn 1 s (50 mẫu) tâm mỗi ô 0,5 s, cửa sổ Hann, trên 13 nhóm hình phổ
        W = int(FS); hann = np.hanning(W)
        fr = np.fft.rfftfreq(W, 1 / FS)
        c = np.arange(int(FS * 0.5), len(tg) - W, int(FS * 0.5))     # điểm bắt đầu đoạn, mỗi 0,5 s
        seg = np.stack([xg[i:i + W, :13] for i in c])                # (k, 50, 13)
        seg = (seg - seg.mean(1, keepdims=True)) * hann[None, :, None]
        P = (np.abs(np.fft.rfft(seg, axis=1)) ** 2).mean(2)          # (k, 26)
        S = np.column_stack([P[:, (fr >= a) & (fr < b)].sum(1) for a, b in BANDS] + [P[:, fr > 0].sum(1)])
        tc = tg[c] + 0.5                                             # tâm đoạn
        j0 = np.searchsorted(tc, ws - 3 + 0.25)
        jdx = np.clip(j0[:, None] + np.arange(18)[None], 0, len(tc) - 1)
        osp[s] = np.log(np.maximum(S[jdx], 1e-12)).transpose(0, 2, 1).astype(np.float32)
        print(s, o13[s].shape, osp[s].shape, flush=True)
    pickle.dump(o13, open(HERE / "env13.pkl", "wb")); pickle.dump(osp, open(HERE / "spec.pkl", "wb"))
