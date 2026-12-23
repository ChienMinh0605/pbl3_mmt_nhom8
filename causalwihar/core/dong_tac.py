#!/usr/bin/env python3
"""Tầng động tác / ngã (1 RX): XGBoost + CNN 1D gộp bằng soft voting (trung bình xác suất từng lớp), trên đặc trưng
"nhìn rộng" 12 s [ws − 3; ws + 9] quanh mỗi window 3 s (trượt 0,5 s) → báo trễ thêm 6 s sau khi window kết thúc.

    python dong_tac.py loso ../data/raw/<buổi> ...     # đánh giá chéo theo buổi (LOSO), 3 seed
    python dong_tac.py train ../data/raw/<buổi> ...    # train trên mọi buổi → ../models/dong_tac_latest.joblib

Đặc trưng (lấy nguyên phương án chốt ở phòng Phúc 09/12 – data/phuc_data/thi_nghiem, x_env_spec + c_es_all –
không chỉnh theo dữ liệu phòng mình; kết quả: data/phan_tich/KET_QUA.md):
- XGBoost (463 cột): 25 cột `mot`/`mon` (features.robust_features) của window và của 6 window lệch −3, −1,5, +1,5, +3,
  +4,5, +6 s; đường bao (env_cua, log) 3 × 48 ô 0,25 s; phổ chuyển động (spec_cua) 6 × 24 ô 0,5 s.
- Tư thế / vị trí (hinh_doan, hinh_buoc): hình dạng CSI 13 nhóm sóng mang con (biên độ chia mức gói) – XGBoost thêm 105 cột
  (log tỉ lệ TB từng đoạn 1,5 s so với đoạn đầu 13 × 7, độ lớn thay đổi 7, đổi log mức gói 7) → tổng 568 cột;
  CNN thêm 13 kênh (ô 0,25 s, log tỉ lệ so với 1 s đầu).
- Phổ Doppler 100 Hz (dop_cua, 15/12; cách tính của phòng Phúc data/phuc_data/thi_nghiem/doppler.py, gộp 13 nhóm): 10 dải
  2–50 Hz × 48 ô 0,25 s – XGBoost thêm 160 cột (gộp ô 0,75 s) → tổng 728 cột; CNN thêm 10 kênh.
- Hậu xử lý luật Δ (luat_delta.py, chép từ phòng Phúc 16/12): tư thế đứng / ngồi / nằm theo chuỗi sự kiện + Δ hình phổ
  trước / sau sự kiện; P(FALL) giữ nguyên, động tác khác báo trễ tới sự kiện kế. LOSO 13 buổi TB 2 seed 0,768 → 0,777.
- CNN (chuoi.CNN): 32 kênh × 48 bước = đường bao (log) + phổ (lặp đôi cho khớp 48 bước) + hình dạng + Doppler, chuẩn hoá từng
  kênh bằng trung vị / độ lệch của dữ liệu train, tăng cường aug_env, 30 epoch, dùng mọi window NONE.
Căn cứ chọn: LOSO 4 buổi phòng mình 0,254 (XGB + CNN trên chuỗi 3 s) → 0,697; phòng Phúc 7 buổi 0,240 → 0,611.
CNN lớn hơn (44 nghìn tham số) hay 60 epoch: gộp không hơn (0,685 / 0,691).
Nhìn sau 9 s thay vì 6 s (13/12, data/phan_tich/thu_xao.py): LOSO 8 buổi (5 kịch bản cố định + 3 xáo trộn) 0,664 → 0,757;
train chỉ buổi cố định, test buổi xáo 0,565 → 0,637 (không phải nhờ học thứ tự kịch bản). Chuẩn hoá theo buổi: không hơn.
Thêm tư thế / vị trí (13/12, data/phan_tich/thu_82.py): LOSO 8 buổi seed 0 / 1 0,755 / 0,759 → 0,772 / 0,760, TB xác suất
2 seed 0,763 → 0,773; ngã 0,76 → 0,80. Các hướng khác đã thử mà không hơn: KET_QUA.md.
Thêm Doppler 100 Hz (15/12, data/phan_tich/loso10.py LOSO=12 biến thể dp+dx; bản trước lưu data/phan_tich/dong_tac_truoc_doppler.py):
LOSO 12 buổi (8 cũ + b3-1..4) seed 0 / 1 0,721 / 0,729 → 0,759 / 0,769; riêng CNN 0,648 → 0,710, riêng XGB 0,674 → 0,689.
9 lớp (16/12, data/phan_tich/loso_tt.py; bản 6 lớp lưu data/phan_tich/dong_tac_6lop.py – các script phân tích trước 16/12 dùng
bản đó): NONE tách theo nhãn STATE của kịch bản thành EMPTY (phòng trống, kể cả người ở phòng bên – trước đây window 0 người
bị bỏ), ACTIVE (đi lại, sinh hoạt, kể cả đứng yên chờ), STILL (ngồi yên), DOWN (nằm yên); window không động tác mà không nằm
trọn trong một đoạn trạng thái → None. Động tác chấm như cũ (4 trạng thái cộng thành NONE, window 1 người): LOSO 13 TB 2 seed
0,768 / 0,777 (+ Δ) → 0,774 / 0,781. Trạng thái (trang_thai(): gán theo cả đoạn yên + động tác ngay trước đoạn):
4 lớp macro 0,613 (từng window) → 0,740, trên xác suất đã qua luật Δ 0,782; có người / trống 0,709 → 0,829;
sửa luật phòng trống (16/12 chiều) → 0,881, có người / trống 0,960, EMPTY 0,69 → 0,93; macro 9 lớp 0,761 → 0,805.
Thêm lớp đứng yên (STAND, nhãn bán tự động từ lời đọc kịch bản + cử động; data/phan_tich/dong_tac_10lop.py): động tác
+ Δ 0,781 → 0,760, STAND 0,43 → không chốt (user chốt 9 lớp 16/12); cần kịch bản có nhãn STATE riêng cho đứng yên.
Phạm vi BEND (16/12, user chốt; data/phan_tich/loso_pham_vi.py): KHÔNG xét "cúi nhặt rồi đi tiếp" (60 sự kiện b3, doc_act → BO_QUA,
không train, không chấm). LOSO 13 TB 2 seed + Δ: động tác 0,787, BEND 0,54 → 0,65 (so cặp 10/3 buổi, p 0,005), SIT / LIE / FALL
giảm nhẹ (0,69 / 0,69 / 0,73), trạng thái 0,874, 9 lớp 0,805, ngã bắt 62/78; phạm vi cũ (có cúi đi tiếp) 0,767.
"""
import argparse
import difflib
import json
import sys
import warnings
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import features as F  # noqa: E402
import luat_delta as LD  # noqa: E402
try:
    import train as T  # noqa: E402
except ImportError:
    T = None
from nhan import ACTION_WINDOW  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
# BEND = cúi xuống (15/12): nhặt đồ, quỳ, ngồi xổm, cúi làm việc khác – nhãn sửa bằng data/phan_tich/them_cui.py
DONG_TAC = np.array(["BEND", "FALL", "LIE_DOWN", "NONE", "SIT_DOWN", "STAND_UP"])     # lớp động tác (chấm, luật Δ)
TRANG_THAI = ["ACTIVE", "DOWN", "EMPTY", "STILL"]                                     # NONE tách thành 4 trạng thái
CLASSES = np.array(sorted(set(DONG_TAC) - {"NONE"} | set(TRANG_THAI)))               # 9 lớp mô hình, xếp abc (searchsorted)
TT = {"ACTIVE": "ACTIVE", "EMPTY": "EMPTY", "NEIGHBOR": "EMPTY", "STILL": "STILL", "DOWN": "DOWN"}   # PAUSE, BREATH_ABN: None
LAGS = (1.5, 3.0, -1.5, -3.0, -4.5, -6.0)   # window kết thúc sớm hơn lag giây (âm: muộn hơn → nhìn sau)
SAU = 9.0                              # đường bao / phổ phủ [ws − 3; ws + SAU]
B = 0.25                               # ô đường bao (s)
FS_SPEC = 50.0                         # lưới đều cho phổ (Hz)
BANDS = [(0, 1), (1, 2), (2, 4), (4, 8), (8, 25)]
FS_DOP, W_DOP, BUOC_DOP = 100, 50, 25    # Doppler: lưới 100 Hz, đoạn 0,5 s (2 Hz/bin), bước 0,25 s
DAI_DOP = [(2, 4), (4, 8), (8, 12), (12, 16), (16, 20), (20, 26), (26, 32), (32, 40), (40, 51), (2, 51)]
XGB = {"n_estimators": 300, "max_depth": 5, "learning_rate": 0.1, "subsample": 0.9, "colsample_bytree": 0.5,
       "eval_metric": "mlogloss"}
CNN_EPOCHS = 30


# --------------------------------------------------------------------------- đặc trưng nhìn rộng
def _sach(tt, amp):
    """Bỏ sóng mang con rỗng, gói hỏng; ô NaN (first_word_invalid) thay bằng TB gói → (tt, hình phổ, mức gói)."""
    amp = amp[:, F.kept_subcarriers(amp.shape[1])]
    g = F.good_packets(amp)
    tt, amp = tt[g], amp[g]
    amp = np.where(np.isfinite(amp), amp, np.nanmean(amp, 1, keepdims=True))
    lvl = np.maximum(amp.mean(1), 1e-9)
    return tt, amp / lvl[:, None], lvl


def env_cua(tt, amp, ws, sau=SAU):
    """Đường bao chuyển động (n_window, 3, 4·(3 + sau) = 48): ô 0,25 s phủ [ws − 3; ws + sau]; 3 đại lượng mỗi ô: đổi hình phổ so với
    ô trước 0,5 s, so với ô trước 0,25 s, |đổi log mức gói| 0,5 s."""
    tt, sh, lvl = _sach(tt, amp)
    t0 = tt[0]
    b = np.floor((tt - t0) / B).astype(int)
    n = np.bincount(b)
    M = np.zeros((n.size, sh.shape[1])); np.add.at(M, b, sh); M /= np.maximum(n, 1)[:, None]
    L = np.zeros(n.size); np.add.at(L, b, np.log(lvl)); L /= np.maximum(n, 1)
    M[n == 0], L[n == 0] = np.nan, np.nan
    d2 = np.full(n.size, np.nan); d1 = d2.copy(); dl = d2.copy()
    d2[2:] = np.nanmean(np.abs(M[2:] - M[:-2]), 1)
    d1[1:] = np.nanmean(np.abs(M[1:] - M[:-1]), 1)
    dl[2:] = np.abs(L[2:] - L[:-2])
    E = np.stack([d2, d1, dl])
    k0 = np.round((ws - 3 - t0) / B).astype(int)
    idx = k0[:, None] + np.arange(int(round((3 + sau) / B)))[None]
    ok = (idx >= 0) & (idx < n.size)
    return np.where(ok[:, None, :], E[:, np.clip(idx, 0, n.size - 1)].transpose(1, 0, 2), np.nan).astype(np.float32)


def spec_cua(tt, amp, ws, sau=SAU):
    """Phổ tần chuyển động (n_window, 6, 2·(3 + sau) = 24), log: ô 0,5 s phủ [ws − 3; ws + sau]; mỗi ô = năng lượng đoạn 1 s (Hann) của
    13 nhóm hình phổ ở 5 dải 0–1, 1–2, 2–4, 4–8, 8–25 Hz + tổng."""
    tt, sh, lvl = _sach(tt, amp)
    sh = np.column_stack([c.mean(1) for c in np.array_split(sh, 13, axis=1)])
    t0 = tt[0]
    tg = np.arange(t0, tt[-1], 1 / FS_SPEC)
    xg = np.column_stack([np.interp(tg, tt, sh[:, j]) for j in range(13)])
    W = int(FS_SPEC)
    fr = np.fft.rfftfreq(W, 1 / FS_SPEC)
    c = np.arange(int(FS_SPEC * 0.5), len(tg) - W, int(FS_SPEC * 0.5))
    seg = np.stack([xg[i:i + W] for i in c])
    seg = (seg - seg.mean(1, keepdims=True)) * np.hanning(W)[None, :, None]
    P = (np.abs(np.fft.rfft(seg, axis=1)) ** 2).mean(2)
    S = np.column_stack([P[:, (fr >= a) & (fr < b)].sum(1) for a, b in BANDS] + [P[:, fr > 0].sum(1)])
    tc = tg[c] + 0.5
    j0 = np.searchsorted(tc, ws - 3 + 0.25)
    jdx = np.clip(j0[:, None] + np.arange(int(round((3 + sau) / 0.5)))[None], 0, len(tc) - 1)
    return np.log(np.maximum(S[jdx], 1e-12)).transpose(0, 2, 1).astype(np.float32)


def _nhom(tt, amp):
    tt, sh, lvl = _sach(tt, amp)
    return tt, np.column_stack([c.mean(1) for c in np.array_split(sh, 13, axis=1)]), np.log(lvl)


def hinh_doan(tt, amp, ws):
    """Tư thế / vị trí (n_window, 14, 8): 13 nhóm hình dạng CSI + log mức gói, TB từng đoạn 1,5 s của [ws − 3; ws + 9]."""
    tt, g, lv = _nhom(tt, amp)
    x = np.column_stack([g, lv])
    b = np.floor((tt - tt[0]) / B).astype(int)
    n = np.bincount(b); M = np.zeros((n.size, x.shape[1])); np.add.at(M, b, x); M /= np.maximum(n, 1)[:, None]
    M[n == 0] = np.nan
    k0 = np.round((ws - 3 - tt[0]) / B).astype(int)
    out = [np.nanmean(M[np.clip(k0[:, None] + j * 6 + np.arange(6)[None], 0, n.size - 1)], axis=1) for j in range(8)]
    return np.stack(out, axis=2).astype(np.float32)


def hinh_buoc(tt, amp, ws):
    """Tư thế cho CNN (n_window, 13, 48): hình dạng ô 0,25 s trên [ws − 3; ws + 9], log tỉ lệ so với TB 1 s đầu."""
    tt, g, _ = _nhom(tt, amp)
    b = np.floor((tt - tt[0]) / B).astype(int)
    n = np.bincount(b); M = np.zeros((n.size, 13)); np.add.at(M, b, g); M /= np.maximum(n, 1)[:, None]
    M[n == 0] = np.nan
    k0 = np.round((ws - 3 - tt[0]) / B).astype(int)
    H = M[np.clip(k0[:, None] + np.arange(int(round((3 + SAU) / B)))[None], 0, n.size - 1)]
    goc = np.nanmean(H[:, :4], axis=1, keepdims=True)
    return np.log(np.maximum(H / goc, 1e-3)).transpose(0, 2, 1).astype(np.float32)


# --------------------------------------------------------------------------- dữ liệu
def chuan_bi(d):
    """Một buổi → {sid, df (mọi window 3 s hợp lệ, 25 cột mot), act [(t, động tác)], env, spec, hinh, hinh_b, dop,
    hinh_t (hình phổ tĩnh cả buổi cho luật Δ), tt (đoạn trạng thái)}. Giữ cả window lúc phòng trống (0 người)."""
    d = Path(d)
    _, df = F.action_windows(d, nhan_dong_tac=False, so_nguoi=(0, 1))
    cols = T.select_features([c for c in df.columns if T.FEATURE_RE.match(c)], "mot")
    df = df[df["valid"] == 1].dropna(subset=cols).reset_index(drop=True)
    _, boards, lab = F.load_session(d)
    tt, amp, _ = boards["RX1"]
    ws = df["win_start"].to_numpy()
    return {"sid": d.name, "df": df, "cols": cols, "act": doc_act(lab, d),
            "env": env_cua(tt, amp, ws), "spec": spec_cua(tt, amp, ws),
            "hinh": hinh_doan(tt, amp, ws), "hinh_b": hinh_buoc(tt, amp, ws), "dop": dop_cua(tt, amp, ws),
            "hinh_t": LD.hinh_tinh(tt, amp), "tt": doan_trang_thai(lab)}


def doc_act(lab, d=None):
    """labels.csv → [(t, lớp)] các ACTION thuộc DONG_TAC. Có thư mục buổi d: BEND mà lời đọc kịch bản có "đi tiếp" (cúi nhặt rồi
    đi luôn, chỉ có ở b3) → "BO_QUA": ngoài phạm vi (user chốt 16/12), window của nó None – không train, không chấm."""
    a = lab[lab["event"] == "ACTION"]
    t, v = a["host_time"].to_numpy(float), a["value"].to_numpy()
    if d is not None:
        tk, txt = buoc_kich_ban(d, lab)
        di = {x for x, c in zip(tk, txt) if "đi tiếp" in c}
        v = np.array(["BO_QUA" if x == "BEND" and tx in di else x for tx, x in zip(t, v)], dtype=object)
    return [(x, y) for x, y in zip(t, v) if y in DONG_TAC or y == "BO_QUA"]


def buoc_kich_ban(d, lab):
    """(host_time, lời đọc) các dòng STATE / ACTION của labels.csv, căn với file kịch bản trong meta.json bằng difflib; dòng không
    khớp hoặc buổi không có kịch bản → "?"."""
    import logger
    iv = lab.index[lab["event"].isin(["STATE", "ACTION"])]
    txt = np.full(len(iv), "?", dtype=object)
    f = json.load(open(Path(d) / "meta.json")).get("kich_ban")
    if f and (Path(__file__).resolve().parent / "kich_ban" / f).exists():
        steps = logger.doc_kich_ban(Path(__file__).resolve().parent / "kich_ban" / f)
        a = list(lab["value"][iv]); b = [[v for e, v in x[1] if e in ("STATE", "ACTION")][0] for x in steps]
        for blk in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks():
            txt[blk.a:blk.a + blk.size] = [steps[blk.b + q][2] for q in range(blk.size)]
    return lab["host_time"][iv].to_numpy(float), txt.astype(str)


def doan_trang_thai(lab):
    """labels.csv → đoạn trạng thái (bắt đầu, kết thúc, giá trị), gộp các dòng STATE cùng giá trị liền nhau."""
    st = lab[lab["event"] == "STATE"]
    t, v = st["host_time"].to_numpy(float), st["value"].to_numpy()
    k = np.r_[True, v[1:] != v[:-1]]
    return t[k], np.r_[t[k][1:], lab["host_time"].max()], v[k]


def nhan(r, nguong=2.0):
    """Nhãn 9 lớp: động tác như nhan_dong_tac; window NONE → trạng thái của đoạn chứa TRỌN window, không thì None."""
    y = nhan_dong_tac(r, nguong)
    t0, t1, v = r["tt"]
    ws, we = r["df"]["win_start"].to_numpy(), r["df"]["win_end"].to_numpy()
    out = np.where(y == "NONE", None, y)
    for i in np.where(y == "NONE")[0]:
        k = np.searchsorted(t0, ws[i], "right") - 1
        if k >= 0 and we[i] <= t1[k]:
            out[i] = TT.get(v[k])
    return out


def nhan_dong_tac(r, nguong=2.0):
    """Nhãn từng window như features.action_windows: trùng ≥ nguong giây với [t − 0,5; t + 2,5] → động tác; không trùng
    → NONE; trùng một phần → None (không train, không chấm)."""
    seg = [(t + ACTION_WINDOW[0], t + ACTION_WINDOW[1], v) for t, v in r["act"]]
    out = []
    for s0, s1 in zip(r["df"]["win_start"], r["df"]["win_end"]):
        ov = [(min(s1, e) - max(s0, s), v) for s, e, v in seg if min(s1, e) > max(s0, s)]
        big = [v for o, v in sorted(ov, reverse=True) if o >= nguong]
        v = big[0] if big else ("NONE" if not ov else None)
        out.append(None if v == "BO_QUA" else v)
    return np.array(out, dtype=object)


def dop_cua(tt, amp, ws, sau=SAU):
    """Phổ Doppler (n_window, 10, 4·(3 + sau) = 48), log: hình phổ nội suy lưới 100 Hz, trừ TB trượt 0,5 s, TB 13 nhóm sóng mang con;
    STFT đoạn 0,5 s (Hann) bước 0,25 s, công suất cộng 13 nhóm ở 9 dải 2–50 Hz + tổng; ô k tâm ws − 3 + 0,25k + 0,125 như env."""
    tt, sh, _ = _sach(tt, amp)
    tg = np.arange(tt[0], tt[-1], 1 / FS_DOP)
    x = np.column_stack([np.interp(tg, tt, sh[:, j]) for j in range(sh.shape[1])])
    k = np.ones(FS_DOP // 2) / (FS_DOP // 2)
    x = x - np.column_stack([np.convolve(x[:, j], k, "same") for j in range(x.shape[1])])
    z = np.column_stack([c.mean(1) for c in np.array_split(x, 13, axis=1)])
    st = np.arange(0, len(tg) - W_DOP, BUOC_DOP)
    seg = np.stack([z[i:i + W_DOP] for i in st]) * np.hanning(W_DOP)[None, :, None]
    P = (np.abs(np.fft.rfft(seg, axis=1)) ** 2).sum(2)
    fr = np.fft.rfftfreq(W_DOP, 1 / FS_DOP)
    S = np.log(np.maximum(np.column_stack([P[:, (fr >= a) & (fr < b)].sum(1) for a, b in DAI_DOP]), 1e-12))
    tc = tg[st] + W_DOP / FS_DOP / 2
    j = np.clip(np.searchsorted(tc, ws - 3 + B / 2)[:, None] + np.arange(int(round((3 + sau) / B)))[None], 0, len(tc) - 1)
    return S[j].transpose(0, 2, 1).astype(np.float32)


def bang(r, cols):
    """Ma trận XGBoost (n_window, 728): cột mot + 6 window lệch (NaN nếu không có) + log đường bao + phổ + tư thế + Doppler."""
    X = r["df"][cols].to_numpy(float)
    ws = r["df"]["win_start"].round(2).to_numpy()
    idx = pd.Index(ws)
    parts = [X]
    for lag in LAGS:
        j = idx.get_indexer((ws - lag).round(2))
        L = X[np.maximum(j, 0)].copy()
        L[j < 0] = np.nan
        parts.append(L)
    env = np.log(np.maximum(r["env"].astype(float), 1e-5))
    H = r["hinh"].astype(float)
    g, lv = np.log(np.maximum(H[:, :13], 1e-6)), H[:, 13]
    tl = g[:, :, 1:] - g[:, :, :1]                               # log tỉ lệ so với đoạn đầu
    dop = r["dop"].astype(float)
    dop = dop.reshape(len(X), dop.shape[1], -1, 3).mean(3)                         # ô 0,75 s
    return np.hstack(parts + [env.reshape(len(X), -1), r["spec"].reshape(len(X), -1), tl.reshape(len(X), -1),
                              np.sqrt((tl ** 2).sum(1)), lv[:, 1:] - lv[:, :1], dop.reshape(len(X), -1)])


def vao_cnn(r):
    """Đầu vào CNN (n_window, 32, 48): log đường bao + phổ lặp đôi + tư thế + Doppler; NaN → nhỏ nhất của chính buổi/lô đó (tư thế → 0).
    shortcut: lấp NaN bằng min của cả lô đưa vào, khi chạy trực tuyến nên lưu hằng số lấp từ dữ liệu train."""
    E = np.log(np.maximum(r["env"].astype(float), 1e-5))
    S = np.repeat(r["spec"].astype(float), 2, axis=2)
    return np.concatenate([np.nan_to_num(E, nan=np.nanmin(E)), np.nan_to_num(S, nan=np.nanmin(S)),
                           np.nan_to_num(r["hinh_b"], nan=0.0), r["dop"]], axis=1).astype(np.float32)


def aug_env(x, rng):
    """Tăng cường cho đường bao: dịch ±0,5 s (2 ô, lặp mép), cộng hằng số ±0,2 (log ≈ ×0,8–1,2), nhiễu nhỏ."""
    out = np.empty_like(x)
    t = x.shape[2]
    for i in range(len(x)):
        k = rng.integers(-2, 3)
        out[i] = x[i][:, np.clip(np.arange(t) - k, 0, t - 1)] + rng.uniform(-0.2, 0.2) + rng.normal(0, 0.05, x[i].shape)
    return out


# --------------------------------------------------------------------------- mô hình
def train_xgb(X, y, seed, n_jobs=16):
    from sklearn.utils.class_weight import compute_sample_weight
    from xgboost import XGBClassifier
    m = XGBClassifier(**XGB, n_jobs=n_jobs, random_state=seed)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        m.fit(X, y, sample_weight=compute_sample_weight("balanced", y))
    return m


def train_cnn(X, y, seed):
    """→ (CNN, trung vị, độ lệch từng kênh) – chuẩn hoá bằng thống kê của chính dữ liệu train."""
    import torch
    from chuoi import CNN, fit
    torch.set_num_threads(1)
    med, sd = np.median(X, axis=(0, 2))[None, :, None], X.std(axis=(0, 2))[None, :, None] + 1e-6
    none = list(CLASSES).index("ACTIVE")
    idx = np.r_[np.where(y != none)[0], np.where(y == none)[0]]     # thứ tự như lúc chọn phương án (kết quả lặp lại được)
    m = fit(CNN(cin=X.shape[1], n_out=len(CLASSES)), ((X[idx] - med) / sd).astype(np.float32), y[idx], seed,
            CNN_EPOCHS, balanced=True, aug=aug_env)
    return m, med, sd


def p_cnn(c, X):
    from chuoi import proba
    m, med, sd = c
    return proba(m, ((X - med) / sd).astype(np.float32))


def _du_lieu(rs):
    """Gộp các buổi: chỉ window có nhãn (bỏ trùng một phần) → (X bảng, X CNN, y chỉ số lớp)."""
    Xt, Xc, y = [], [], []
    for r in rs:
        lab = nhan(r)
        m = lab != None  # noqa: E711
        Xt.append(bang(r, r["cols"])[m]); Xc.append(vao_cnn(r)[m])
        y.append(np.searchsorted(CLASSES, lab[m].astype(str)))
    return np.vstack(Xt), np.concatenate(Xc), np.concatenate(y)


def train_bo(rs, seed=0, n_jobs=16):
    """Train XGBoost + CNN trên các buổi rs → bộ mô hình (dict)."""
    Xt, Xc, y = _du_lieu(rs)
    assert set(np.unique(y)) == set(range(len(CLASSES))), "thiếu lớp động tác trong dữ liệu train"
    return {"xgb": train_xgb(Xt, y, seed, n_jobs), "cnn": train_cnn(Xc, y, seed), "cols": rs[0]["cols"],
            "classes": CLASSES, "lags": LAGS, "sau": SAU, "seed": seed}


def gop6(p):
    """Xác suất 9 lớp → lớp động tác DONG_TAC (4 trạng thái cộng thành NONE)."""
    out = np.zeros((len(p), len(DONG_TAC)))
    for j, c in enumerate(CLASSES):
        out[:, list(DONG_TAC).index("NONE" if c in TRANG_THAI else c)] += p[:, j]
    return out


def du_doan(bo, r, delta=True):
    """Xác suất 9 lớp (n_window, 9) cho MỌI window của buổi r = trung bình XGBoost và CNN, rồi luật Δ (luat_delta.py,
    16/12; delta=False: bỏ luật) trên lớp động tác: P(NONE) = tổng 4 trạng thái và P(FALL) giữ nguyên, chỉ chia lại BEND /
    LIE_DOWN / SIT_DOWN / STAND_UP → cột trạng thái không đổi."""
    p = (bo["xgb"].predict_proba(bang(r, bo["cols"])) + p_cnn(bo["cnn"], vao_cnn(r))) / 2
    if delta:
        q = LD.ap_dung(gop6(p), r["df"]["win_start"].to_numpy(), r["hinh_t"], DONG_TAC)
        for j, c in enumerate(CLASSES):
            if c not in TRANG_THAI:
                p[:, j] = q[:, list(DONG_TAC).index(c)]
    return p


def trang_thai(p, cua=40):
    """Trạng thái từng window (ACTIVE / DOWN / EMPTY / STILL) từ xác suất 9 lớp: window có lớp lớn nhất là trạng thái yên
    (DOWN / EMPTY / STILL) liền nhau thành một đoạn, cả đoạn nhận lớp có TB xác suất lớn nhất; rồi theo động tác gần nhất trước
    đoạn (window có P động tác > 0,5): ngã / nằm xuống → DOWN, ngồi xuống → STILL, đứng dậy / cúi → giữ lớp mô hình; KHÔNG có
    động tác nào trong `cua` window đi lại (= 20 s; window yên không tính, để người ngồi lâu thỉnh thoảng cựa quậy vẫn là ngồi)
    → EMPTY (đi lại rồi yên mà không ngồi / nằm = đã ra khỏi phòng; đứng yên có nhãn ACTIVE). Window khác: lớn nhất trong 4 trạng thái.
    Căn cứ (LOSO 13 TB 2 seed, xác suất sau luật Δ; data/phan_tich/KET_QUA.md): 4 lớp macro từng window 0,613; theo đoạn + động tác
    trước (bản đầu, còn luật "đứng dậy → không nằm", 20 s tính cả window yên) 0,782; bỏ luật đứng dậy (169 đoạn sau "đứng dậy" thật
    ra là nằm yên – đứng dậy báo nhầm) 0,801; + không động tác → EMPTY 0,873; chỉ đếm window đi lại 0,881 (EMPTY 0,69 → 0,93).
    Đã thử không hơn: logistic theo đoạn (log P + động tác trước) 0,868; thêm năng lượng thở 0,15–0,6 Hz 20 s / hiệu chỉnh bằng
    phòng trống đầu buổi / độ dài đoạn."""
    C = list(CLASSES)
    YEN = ("DOWN", "EMPTY", "STILL")
    dt = [C.index(c) for c in DONG_TAC if c != "NONE"]
    out = np.array(TRANG_THAI)[p[:, [C.index(c) for c in TRANG_THAI]].argmax(1)]
    la_yen = np.isin(p.argmax(1), [C.index(c) for c in YEN])
    i, n = 0, len(p)
    while i < n:
        if not la_yen[i]:
            i += 1
            continue
        j = i
        while j + 1 < n and la_yen[j + 1]:
            j += 1
        lop = YEN[p[i:j + 1][:, [C.index(c) for c in YEN]].mean(0).argmax()]
        k, di = i - 1, 0
        while k >= 0 and di < cua and p[k, dt].max() < 0.5:
            di += not la_yen[k]
            k -= 1
        if k >= 0 and di < cua and p[k, dt].max() >= 0.5:
            d = C[dt[p[k, dt].argmax()]]
            if d in ("FALL", "LIE_DOWN"):
                lop = "DOWN"
            elif d == "SIT_DOWN":
                lop = "STILL"
        else:
            lop = "EMPTY"
        out[i:j + 1] = lop
        i = j + 1
    return out


# --------------------------------------------------------------------------- đánh giá
def cham(r, p):
    """Động tác: → (nhãn thật, nhãn đoán) lớp DONG_TAC trên window 1 người có nhãn, số cú ngã, số bắt được (≥ 1 window đoán
    FALL), số NONE → FALL."""
    y = nhan_dong_tac(r)
    m = (y != None) & (r["df"]["n_people"].to_numpy() == 1)  # noqa: E711
    ya, pa = y[m].astype(str), DONG_TAC[gop6(p[m]).argmax(1)]
    ws = r["df"]["win_start"].to_numpy()[m]
    idx = np.where(ya == "FALL")[0]
    runs = np.split(idx, np.where(np.diff(ws[idx]) > 0.51)[0] + 1) if len(idx) else []
    return ya, pa, len(runs), sum(bool((pa[k] == "FALL").any()) for k in runs), int(((pa == "FALL") & (ya == "NONE")).sum())


def _luot(args):
    rs, test, seed = args
    bo = train_bo([r for r in rs if r["sid"] != test], seed, n_jobs=4)
    r = next(r for r in rs if r["sid"] == test)
    p = du_doan(bo, r, delta=False)
    return (test, seed, p, bo["xgb"].predict_proba(bang(r, bo["cols"])), p_cnn(bo["cnn"], vao_cnn(r)), du_doan(bo, r))


def loso(rs, seeds=(0, 1, 2)):
    from sklearn.metrics import confusion_matrix, f1_score
    with ProcessPoolExecutor(min(12, len(rs) * len(seeds))) as ex:
        kq = list(ex.map(_luot, [(rs, r["sid"], s) for s in seeds for r in rs]))
    R = {r["sid"]: r for r in rs}
    for ten, k in (("XGBoost", 3), ("CNN", 4), ("Gộp XGBoost + CNN", 2), ("Gộp + luật Δ", 5)):
        f1s = []
        for s in seeds:
            Y, P, tong, bat, nf, buoi = [], [], 0, 0, 0, []
            for x in kq:
                if x[1] != s:
                    continue
                ya, pa, n, b, f = cham(R[x[0]], x[k])
                Y.append(ya); P.append(pa); tong += n; bat += b; nf += f
                buoi.append(f"{f1_score(ya, pa, average='macro'):.2f}")
            Y, P = np.concatenate(Y), np.concatenate(P)
            f1s.append(f1_score(Y, P, average="macro"))
            print(f"{ten:18s} seed {s}: macro F1 {f1s[-1]:.3f} | buổi {' '.join(buoi)} | lớp "
                  + " ".join(f"{v:.2f}" for v in f1_score(Y, P, labels=DONG_TAC, average=None))
                  + f" | ngã {bat}/{tong} | NONE→FALL {nf}")
        print(f"{ten:18s} macro F1 {np.mean(f1s):.3f} ± {np.std(f1s):.3f}  (lớp: {' '.join(DONG_TAC)})\n")
    print("Ma trận nhầm động tác, gộp + luật Δ, seed", seeds[-1], "(hàng = thật):")
    print(pd.DataFrame(confusion_matrix(Y, P, labels=DONG_TAC), index=DONG_TAC, columns=DONG_TAC).to_string())
    print("\nTrạng thái (gộp + luật Δ, window có nhãn trạng thái):")
    for s in seeds:
        Y, P1, P2 = [], [], []
        for x in kq:
            if x[1] != s:
                continue
            y = nhan(R[x[0]]); m = np.isin(y.astype(str), TRANG_THAI)
            Y.append(y[m].astype(str)); P2.append(trang_thai(x[5])[m])
            P1.append(np.array(TRANG_THAI)[x[5][m][:, [list(CLASSES).index(c) for c in TRANG_THAI]].argmax(1)])
        Y, P1, P2 = np.concatenate(Y), np.concatenate(P1), np.concatenate(P2)
        for ten, P in (("từng window", P1), ("theo đoạn", P2)):
            print(f"seed {s} {ten:11s}: 4 lớp macro {f1_score(Y, P, average='macro'):.3f} | "
                  + " ".join(f"{c} {v:.2f}" for c, v in zip(TRANG_THAI, f1_score(Y, P, labels=TRANG_THAI, average=None)))
                  + f" | có người / trống {f1_score(Y == 'EMPTY', P == 'EMPTY', average='macro'):.3f}")
    print("Ma trận nhầm trạng thái theo đoạn, seed", seeds[-1], "(hàng = thật):")
    print(pd.DataFrame(confusion_matrix(Y, P2, labels=TRANG_THAI), index=TRANG_THAI, columns=TRANG_THAI).to_string())


def main():
    ap = argparse.ArgumentParser(description="Tầng động tác: XGBoost + CNN trên đặc trưng nhìn rộng 12 s.")
    ap.add_argument("lenh", choices=["loso", "train"])
    ap.add_argument("buoi", nargs="+", help="thư mục buổi thu (data/raw/...)")
    ap.add_argument("--seeds", type=int, nargs="+", default=[0, 1, 2])
    ap.add_argument("--out", default=str(ROOT / "models" / "dong_tac_latest.joblib"))
    a = ap.parse_args()
    with ProcessPoolExecutor(min(4, len(a.buoi))) as ex:
        rs = list(ex.map(chuan_bi, a.buoi))
    for r in rs:
        y = nhan(r)
        print(r["sid"], len(y), "window |", pd.Series(y[y != None]).value_counts().to_dict(), flush=True)  # noqa: E711
    if a.lenh == "loso":
        loso(rs, a.seeds)
        return
    import joblib
    bo = train_bo(rs, a.seeds[0])
    bo["buoi"] = [r["sid"] for r in rs]
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(bo, a.out)
    print("Đã lưu", a.out)


if __name__ == "__main__":
    main()
