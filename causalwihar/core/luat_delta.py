#!/usr/bin/env python3
"""Hậu xử lý tư thế + Δ hình phổ (luật Δ) cho tầng động tác – không train. Chép nguyên từ phòng Phúc
(data/phuc_data/thi_nghiem/tu_the.py: su_kien, _chuyen, delta_su_kien, loc_delta; hinh13.py: hinh_tinh – bản 16/12),
chỉ thêm ap_dung() đổi thứ tự cột lớp. Tham số (λ = 0,1, ε = γ = 0,05) chọn trên LOSO 14 buổi phòng Phúc, không chỉnh theo phòng mình.

Ý tưởng: xác suất window → sự kiện (chuỗi window P(NONE) < 0,5 liền nhau) → forward-backward trên chuỗi tư thế {ĐỨNG, NGỒI, NẰM}
với luật vật lý (SIT_DOWN: đứng→ngồi; LIE_DOWN: đứng/ngồi→nằm; STAND_UP: ngồi/nằm→đứng; BEND: đứng→đứng; FALL: mọi tư thế→sàn),
cộng điểm Δ hình phổ tĩnh 13 nhóm sóng mang con trước / sau sự kiện, tâm tư thế học trong chính buổi bằng EM (không cần nhãn).
online: sự kiện k chỉ dùng sự kiện 0 … k+1 → báo động tác (trừ ngã) trễ tới khi có sự kiện kế; P(FALL) từng window giữ nguyên
(không mất / trễ báo ngã).
Kết quả (KET_QUA.md): phòng mình LOSO 13 TB 2 seed 0,768 → 0,777; phòng Phúc LOSO 14 0,723 (luật cũ) → 0,759."""
import numpy as np

import features as F

AC = ["FALL", "LIE_DOWN", "BEND", "SIT_DOWN", "STAND_UP"]          # cột 0, 1, 3, 4, 5 của TH (cuối file)
COT = [0, 1, 3, 4, 5]
DUNG, NGOI, NAM = 0, 1, 2
DEN = {"FALL": {DUNG: NAM, NGOI: NAM, NAM: NAM}, "LIE_DOWN": {DUNG: NAM, NGOI: NAM}, "BEND": {DUNG: DUNG},
       "SIT_DOWN": {DUNG: NGOI}, "STAND_UP": {NGOI: DUNG, NAM: DUNG}}
DICH = {"FALL": NAM, "LIE_DOWN": NAM, "BEND": DUNG, "SIT_DOWN": NGOI, "STAND_UP": DUNG}   # đích khi luật bị vi phạm


def su_kien(p, ws, nguong=0.5):
    """Chuỗi chỉ số window liền nhau (bước 0,5 s) có P(NONE) < nguong."""
    on = p[:, 2] < nguong
    out, cur = [], []
    for i in np.argsort(ws):
        if on[i] and cur and abs(ws[i] - ws[cur[-1]] - 0.5) < 0.01:
            cur.append(i)
        else:
            if cur: out.append(cur)
            cur = [i] if on[i] else []
    if cur: out.append(cur)
    return out


NF = [1, 3, 4, 5]                                                         # cột không phải FALL / NONE


def tb_hinh(tc, X, a, b):
    m = (tc >= a) & (tc < b)
    return X[m].mean(0) if m.any() else None




def _chuyen(eps):
    """T[s, j] = hệ số luật, N[s, j] = tư thế sau sự kiện j khi đang ở s."""
    T, N = np.zeros((3, 5)), np.zeros((3, 5), int)
    for s in range(3):
        for j, c in enumerate(AC):
            T[s, j] = 1.0 if s in DEN[c] else eps
            N[s, j] = DEN[c].get(s, DICH[c])
    return T, N


def delta_su_kien(ev, ws, hinh):
    """Δ hình phổ tĩnh (13 nhóm, log) quanh mỗi sự kiện: TB [đầu − 1,5; đầu + 0,5] → TB [cuối + 2,5; cuối + 4,5] (như loc)."""
    D = []
    for ix in ev:
        w0, w1 = ws[ix].min(), ws[ix].max()
        xb, xa = tb_hinh(*hinh, w0 - 1.5, w0 + 0.5), tb_hinh(*hinh, w1 + 2.5, w1 + 4.5)
        D.append(None if xb is None or xa is None else xa - xb)
    return D


def loc_delta(p, ws, hinh, eps=0.05, gamma=0.05, lam=0.1, vong=4, online=True, tre=1, giu_nga=True, cheo=False):
    """16/12: luật tư thế + Δ hình phổ quanh sự kiện, TÂM TƯ THẾ HỌC TRONG BUỔI (không nhãn): Δ_k ~ N(μ[sau] − μ[trước], σ²),
    μ[ĐỨNG] = 0, μ[NGỒI], μ[NẰM] ước từ hậu nghiệm cặp (tư thế trước, lớp) của chính buổi đó. Dấu Δ đổi giữa buổi không
    còn là vấn đề vì μ học riêng từng buổi. online=True: hậu nghiệm sự kiện k = EM + forward-backward CHỈ trên sự kiện 0 … k+tre (có tới lúc quyết định) → dùng thật được
    (báo trễ tre sự kiện như loc_fb);
    online=False: EM cả buổi `vong` vòng + forward-backward (tham khảo). lam: trọng số (mũ) của điểm Δ (0,1 chọn trên LOSO 14). cheo: σ² riêng từng chiều (cần khi thêm cột mức)."""
    p = p.copy(); T, N = _chuyen(eps)
    ev = su_kien(p, ws)
    Q = [p[ix][:, COT].mean(0) / p[ix][:, COT].mean(0).sum() for ix in ev]
    D = delta_su_kien(ev, ws, hinh)
    K = len(ev); dd = hinh[1].shape[1]                                   # số chiều hình (13, hoặc 14 kèm mức)

    def diem(k, mu, s2):                                                  # E[s, j] = khả năng Δ_k với (trước s, lớp j)
        if D[k] is None or mu is None:
            return np.ones((3, 5))
        r = D[k][None, None, :] - (mu[N] - mu[np.arange(3)][:, None])      # (3, 5, dd)
        lg = -lam * (r ** 2 / (2 * s2)).sum(2)                            # s2: số, hoặc (dd,) nếu cheo
        return np.exp(lg - lg.max())

    def uoc(Xi, idx):                                                     # μ, σ² từ hậu nghiệm cặp Xi[k] (3, 5)
        # bình phương tối thiểu có trọng số: Δ_k ≈ μ[N[s,j]] − μ[s], ẩn μ[NGỒI], μ[NẰM]
        Mx, My, n = np.zeros((2, 2)), np.zeros((2, dd)), 0.0
        for k in idx:
            if D[k] is None: continue
            for s in range(3):
                for j in range(5):
                    w = Xi[k][s, j]
                    if w < 1e-3: continue
                    a = np.zeros(3); a[N[s, j]] += 1; a[s] -= 1; a = a[1:]
                    Mx += w * np.outer(a, a); My += w * np.outer(a, D[k]); n += w
        if n < 3 or np.linalg.matrix_rank(Mx + 1e-6 * np.eye(2)) < 2:
            return None, None
        m = np.linalg.solve(Mx + 1e-3 * np.eye(2), My)
        mu = np.vstack([np.zeros(dd), m])
        r2 = np.zeros(dd)
        for k in idx:
            if D[k] is None: continue
            r2 += (Xi[k][:, :, None] * (D[k][None, None, :] - (mu[N] - mu[:, None])) ** 2).sum((0, 1))
        return mu, (np.maximum(r2 / n, 1e-6) if cheo else max(r2.sum() / (n * dd), 1e-6))

    def em(idx):                                                          # EM forward-backward trên các sự kiện idx → μ, σ², Xi
        E = {k: np.ones((3, 5)) for k in idx}; mu = s2 = None; Xi = {}
        for _ in range(vong):
            A = {}; a = np.array([1.0, 0, 0])
            for k in idx:
                A[k] = a
                w = a[:, None] * Q[k][None, :] * T * E[k]; w /= w.sum()
                nb = np.zeros(3); np.add.at(nb, N.ravel(), w.ravel())
                a = (1 - gamma) * nb + gamma / 3
            bp = np.ones(3); Bp = {}
            for k in reversed(idx):
                Bp[k] = bp
                pre = (T * Q[k][None, :] * E[k] * bp[N]).sum(1); pre /= pre.sum()
                bp = (1 - gamma) * pre + gamma * pre.mean()
            for k in idx:
                w = A[k][:, None] * Q[k][None, :] * T * E[k] * Bp[k][N]; Xi[k] = w / w.sum()
            mu, s2 = uoc(Xi, idx)
            E = {k: diem(k, mu, s2) for k in idx}
        return mu, s2, Xi

    if online:
        PI = []
        for k in range(K):                                                # chỉ dùng sự kiện đã có tới lúc quyết định (≤ k + tre)
            _, _, Xi = em(list(range(min(K, k + 1 + tre))))
            PI.append(Xi[k].sum(0))
    else:
        _, _, Xi = em(list(range(K)))
        PI = [Xi[k].sum(0) for k in range(K)]
    for k in range(K):
        pi = PI[k] / PI[k].sum()
        for i in ev[k]:
            if giu_nga:
                r = pi[[1, 2, 3, 4]]; p[i, NF] = (1 - p[i, 2] - p[i, 0]) * r / r.sum()
            else:
                p[i, COT] = (1 - p[i, 2]) * pi
    return p


def hinh_tinh(tt, amp, B=0.25, muc=False):
    """Hình phổ tĩnh theo ô B s: log TB 13 nhóm sóng mang con (biên độ chia mức gói) → (tâm ô (k,), X (k, 13)); ô trống lấp bằng ô trước."""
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


TH = np.array(["FALL", "LIE_DOWN", "NONE", "BEND", "SIT_DOWN", "STAND_UP"])   # thứ tự cột mà các hàm trên dùng


def ap_dung(p, ws, hinh, classes, **kw):
    """p (n, 6) theo thứ tự `classes` (vd dong_tac.CLASSES), ws: win_start, hinh: hinh_tinh(tt, amp) của cả buổi → p sau luật Δ."""
    classes = list(classes)
    di = np.array([classes.index(c) for c in TH])
    return loc_delta(p[:, di], ws, hinh, **kw)[:, np.argsort(di)]


# tự kiểm: đang đứng, sự kiện mơ hồ STAND_UP/SIT_DOWN → luật chọn SIT_DOWN; sau đó sự kiện mơ hồ → STAND_UP; P(FALL), P(NONE) giữ nguyên
_p = np.full((4, 6), 0.0); _p[:, 2] = 0.1; _p[:, 0] = 0.05
_p[0:2, [4, 5]] = [0.35, 0.50]; _p[2:4, [4, 5]] = [0.50, 0.35]
_h = (np.arange(0, 20, 0.25), np.zeros((80, 13)))
_r = ap_dung(_p[:, [3, 0, 1, 2, 4, 5]], np.array([0, 0.5, 5, 5.5]), _h, ["BEND", "FALL", "LIE_DOWN", "NONE", "SIT_DOWN", "STAND_UP"])
assert _r[0].argmax() == 4 and _r[2].argmax() == 5 and np.allclose(_r[:, [1, 3]], _p[:, [0, 2]]) and np.allclose(_r.sum(1), 1), _r
