"""Mỗi buổi: kênh, gói/s, gói lạ bị lọc/s (n_filtered: gói của MAC khác trên kênh), % giây kênh bận (canh_bao.kenh_ban),
noise floor, RSSI, và độ đổi CSI 0,5 s lúc PHÒNG TRỐNG (STATE EMPTY) / lúc ngồi yên (STILL)."""
import sys
from pathlib import Path
import numpy as np, pandas as pd
import features as F
try:
    from canh_bao import kenh_ban
except ImportError:
    kenh_ban = None

def doi05(t, amp):
    am = amp[:, F.kept_subcarriers(amp.shape[1])]
    am = am / np.maximum(np.nanmean(am, 1, keepdims=True), 1e-9)
    g = np.floor((t - t[0]) / 0.25).astype(int); n = np.bincount(g)
    m = np.zeros((n.size, am.shape[1])); np.add.at(m, g, np.nan_to_num(am)); m /= np.maximum(n, 1)[:, None]
    return t[0] + 0.25 * np.arange(2, n.size) + 0.125, np.mean(np.abs(m[2:] - m[:-2]), 1)

print(f"{'buổi':34s} kênh gói/s lạ/s(TB,p90) %bận  NF   RSSI(TB,sd)  đổi0,5s: EMPTY  STILL  (giây EMPTY)")
for s in map(Path, sys.argv[1:]):
    meta, boards, lab = F.load_session(s)
    st = pd.read_csv(s / "stat.csv"); st = st[st["board"] == "RX1"]
    csi = pd.read_csv(s / "csi.csv", usecols=["board", "rssi", "noise_floor", "channel"]); csi = csi[csi["board"] == "RX1"]
    t, amp, rssi = boards["RX1"]
    td, d = doi05(t, amp)
    L = F.Labels(lab)
    i = np.searchsorted(L.state_t, td, side="right") - 1
    sv = np.where(i >= 0, L.state_v[np.maximum(i, 0)], "")
    # bỏ 2 s đầu mỗi trạng thái (lúc bấm phím, người còn đang di chuyển)
    xa = td - np.where(i >= 0, L.state_t[np.maximum(i, 0)], -np.inf) > 2
    e, still = d[(sv == "EMPTY") & xa], d[(sv == "STILL") & xa]
    ban = kenh_ban(st["n_rx"], st["n_filtered"]).mean()
    print(f"{s.name:34s} {int(csi['channel'].mode()[0]):3d} {st['n_rx'].median():5.0f} {st['n_filtered'].mean():6.1f},{st['n_filtered'].quantile(.9):4.0f}"
          f" {ban:5.1%} {csi['noise_floor'].median():4.0f} {rssi.mean():6.1f},{rssi.std():4.1f}"
          f"      {np.median(e) if len(e) else float('nan'):.4f} {np.median(still) if len(still) else float('nan'):.4f}  ({len(e)/4:.0f})")
