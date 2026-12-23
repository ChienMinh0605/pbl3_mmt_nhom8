"""15/12 hậu xử lý theo TƯ THẾ (không train): xác suất window (LOSO đã có) → sự kiện (chuỗi window P(NONE) < 0,5 liền nhau)
→ lọc tiến (nhân quả, chỉ dùng sự kiện đã qua) trạng thái tư thế {ĐỨNG, NGỒI, NẰM/SÀN} với luật vật lý:
SIT_DOWN: đứng→ngồi | LIE_DOWN: đứng/ngồi→nằm | STAND_UP: ngồi/nằm→đứng | BEND: đứng→đứng | FALL: mọi tư thế→sàn
(FALL không bao giờ bị luật chặn, để không mất báo ngã). Luật sai không cấm hẳn: nhân EPS. Sau mỗi sự kiện trộn GAMMA đều
(phòng bỏ sót sự kiện). Window trong sự kiện: phần động tác (1 − P(NONE)) chia theo xác suất lớp sau lọc của sự kiện.
Căn cứ: huong_chan_doan.log – trong buổi Δ hình phổ nằm ≈ −Δ đứng dậy, nhưng dấu đổi giữa các buổi → mô hình không học được hướng.
    TN_PREP=tn_prep14.pkl TN_P=P14 PYTHONPATH=.:<thi_nghiem> python tu_the.py x_env_spec c_esd"""
import pickle
import sys

import numpy as np
from sklearn.metrics import f1_score

import tn

AC = ["FALL", "LIE_DOWN", "BEND", "SIT_DOWN", "STAND_UP"]          # cột 0, 1, 3, 4, 5 của tn.CLASSES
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


def loc(p, ws, eps=0.05, gamma=0.05, hinh=None, alpha=0.3, tin=0.6, giu_nga=True, hs=0.5, tra_b=False):
    """hinh = (tc, X) hình phổ tĩnh của buổi (hinh13.py) → tự học tâm hình phổ từng tư thế trong buổi (không nhãn).
    giu_nga: giữ nguyên P(FALL) từng window, chỉ chia lại phần LIE/BEND/SIT/STAND."""
    p = p.copy(); b = np.array([1.0, 0, 0])                               # vào phòng: đang đứng
    tam, dlon = [None, None, None], []
    moc = []                                                              # (đầu, cuối sự kiện, b trước, b sau)
    for ix in su_kien(p, ws):
        q = p[ix][:, COT].mean(0); q /= q.sum()
        eb, ea, xb, xa = np.ones(3), np.ones(3), None, None
        if hinh is not None:
            w0, w1 = ws[ix].min(), ws[ix].max()
            xb, xa = tb_hinh(*hinh, w0 - 1.5, w0 + 0.5), tb_hinh(*hinh, w1 + 2.5, w1 + 4.5)
            if xb is not None and xa is not None:
                if len(dlon) >= 3:
                    sg = hs * np.median(dlon)
                    for k in range(3):
                        if tam[k] is not None:
                            eb[k] = max(np.exp(-np.sum((xb - tam[k]) ** 2) / (2 * sg ** 2)), 1e-3)
                            ea[k] = max(np.exp(-np.sum((xa - tam[k]) ** 2) / (2 * sg ** 2)), 1e-3)
                        else:
                            eb[k] = ea[k] = np.exp(-0.5)
                dlon.append(np.linalg.norm(xa - xb))
                if tam[DUNG] is None:
                    tam[DUNG] = xb.copy()                                   # trước sự kiện đầu: đang đứng
        bb = b * eb; bb /= bb.sum()
        w = np.zeros((3, 5))
        for s in range(3):
            for j, c in enumerate(AC):
                w[s, j] = bb[s] * q[j] * (1.0 if s in DEN[c] else eps) * ea[DEN[c].get(s, DICH[c])]
        pi = w.sum(0); pi /= pi.sum()
        nb = np.zeros(3)
        for s in range(3):
            for j, c in enumerate(AC):
                nb[DEN[c].get(s, DICH[c])] += w[s, j]
        nb /= nb.sum()
        if xa is not None:                                                  # cập nhật tâm khi chắc
            for x, post in ((xb, bb), (xa, nb)):
                k = int(post.argmax())
                if post[k] > tin:
                    tam[k] = x.copy() if tam[k] is None else (1 - alpha) * tam[k] + alpha * x
        moc.append((ws[ix].min(), ws[ix].max(), bb, nb))
        b = (1 - gamma) * nb + gamma / 3
        for i in ix:
            if giu_nga:
                r = pi[[1, 2, 3, 4]]; p[i, NF] = (1 - p[i, 2] - p[i, 0]) * r / r.sum()
            else:
                p[i, COT] = (1 - p[i, 2]) * pi
    if not tra_b:
        return p
    Bw = np.tile([1.0, 0, 0], (len(ws), 1))                             # tư thế tin được tại mỗi window (chỉ quá khứ)
    for a0, a1, bt, bs in moc:
        Bw[ws > a1] = bs
        Bw[(ws >= a0) & (ws <= a1)] = bt
    return p, Bw


def _chuyen(eps):
    """T[s, j] = hệ số luật, N[s, j] = tư thế sau sự kiện j khi đang ở s."""
    T, N = np.zeros((3, 5)), np.zeros((3, 5), int)
    for s in range(3):
        for j, c in enumerate(AC):
            T[s, j] = 1.0 if s in DEN[c] else eps
            N[s, j] = DEN[c].get(s, DICH[c])
    return T, N


def loc_fb(p, ws, eps=0.05, gamma=0.05, tre=1, giu_nga=True):
    """16/12: như loc() nhưng xác suất lớp của sự kiện k dùng thêm `tre` sự kiện SAU nó (forward-backward trên chuỗi
    sự kiện k−∞ … k+tre; tre=None = cả buổi, chỉ để tham khảo). Báo động tác (trừ ngã) trễ tới khi có sự kiện kế."""
    p = p.copy(); T, N = _chuyen(eps)
    ev = su_kien(p, ws)
    Q = [p[ix][:, COT].mean(0) / p[ix][:, COT].mean(0).sum() for ix in ev]
    K = len(ev)
    A = np.zeros((K + 1, 3)); A[0] = [1.0, 0, 0]                         # niềm tin tư thế TRƯỚC sự kiện k (chỉ quá khứ)
    for k in range(K):
        w = A[k][:, None] * Q[k][None, :] * T
        nb = np.zeros(3); np.add.at(nb, N.ravel(), w.ravel()); nb /= nb.sum()
        A[k + 1] = (1 - gamma) * nb + gamma / 3
    for k in range(K):
        e = K - 1 if tre is None else min(K - 1, k + tre)
        bp = np.ones(3)                                                   # β sau sự kiện k (trước trộn gamma ở k+1)
        for m in range(e, k, -1):                                         # lùi từ e về k+1
            pre = (T * Q[m][None, :] * bp[N]).sum(1)                       # β trước sự kiện m
            bp = (1 - gamma) * pre + gamma * pre.mean()
        pi = (A[k][:, None] * Q[k][None, :] * T * bp[N]).sum(0); pi /= pi.sum()
        for i in ev[k]:
            if giu_nga:
                r = pi[[1, 2, 3, 4]]; p[i, NF] = (1 - p[i, 2] - p[i, 0]) * r / r.sum()
            else:
                p[i, COT] = (1 - p[i, 2]) * pi
    return p


def delta_su_kien(ev, ws, hinh):
    """Δ hình phổ tĩnh (13 nhóm, log) quanh mỗi sự kiện: TB [đầu − 1,5; đầu + 0,5] → TB [cuối + 2,5; cuối + 4,5] (như loc)."""
    D = []
    for ix in ev:
        w0, w1 = ws[ix].min(), ws[ix].max()
        xb, xa = tb_hinh(*hinh, w0 - 1.5, w0 + 0.5), tb_hinh(*hinh, w1 + 2.5, w1 + 4.5)
        D.append(None if xb is None or xa is None else xa - xb)
    return D


def loc_delta(p, ws, hinh, eps=0.05, gamma=0.05, lam=0.1, vong=4, online=True, tre=1, giu_nga=True, cheo=False, sau=None, beta=1.0, truoc=None, Qn=None):
    """16/12: luật tư thế + Δ hình phổ quanh sự kiện, TÂM TƯ THẾ HỌC TRONG BUỔI (không nhãn): Δ_k ~ N(μ[sau] − μ[trước], σ²),
    μ[ĐỨNG] = 0, μ[NGỒI], μ[NẰM] ước từ hậu nghiệm cặp (tư thế trước, lớp) của chính buổi đó. Dấu Δ đổi giữa buổi không
    còn là vấn đề vì μ học riêng từng buổi. online=True: hậu nghiệm sự kiện k = EM + forward-backward CHỈ trên sự kiện 0 … k+tre (có tới lúc quyết định) → dùng thật được
    (báo trễ tre sự kiện như loc_fb);
    online=False: EM cả buổi `vong` vòng + forward-backward (tham khảo). lam: trọng số (mũ) của điểm Δ (0,1 chọn trên LOSO 14). cheo: σ² riêng từng chiều (cần khi thêm cột mức).
    sau (17/12): danh sách theo sự kiện (như su_kien(p, ws)) – khả năng tư thế SAU sự kiện (3,) [đứng, ngồi, nằm] từ nguồn khác (vd. cột
    trạng thái ACTIVE / STILL / DOWN của mô hình 9 lớp trong đoạn yên sau sự kiện, trước sự kiện kế → không trễ thêm khi tre ≥ 1);
    nhân vào khả năng mỗi (tư thế trước, lớp) theo tư thế đích N, mũ beta. None = như cũ.
    Qn (17/12): danh sách (5,) theo sự kiện thay cho Q (TB xác suất 5 lớp động tác của sự kiện), vd. từ bộ phân loại theo sự kiện.
    truoc (17/12): như sau nhưng là tư thế TRƯỚC sự kiện (đoạn yên trước sự kiện, sau sự kiện trước) → nhân theo hàng (tư thế trước)."""
    p = p.copy(); T, N = _chuyen(eps)
    ev = su_kien(p, ws)
    Q = [p[ix][:, COT].mean(0) / p[ix][:, COT].mean(0).sum() for ix in ev]
    if Qn is not None:
        assert len(Qn) == len(ev)
        Q = [np.maximum(np.asarray(v, float), 1e-6) / np.maximum(np.asarray(v, float), 1e-6).sum() for v in Qn]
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

    assert sau is None or len(sau) == K, (len(sau), K)

    def gs(k):                                                            # khả năng tư thế đích (3, 5) từ nguồn ngoài
        g = np.ones((3, 5)) if sau is None or sau[k] is None else np.maximum(np.asarray(sau[k], float), 1e-6)[N] ** beta
        if truoc is not None and truoc[k] is not None:
            g = g * (np.maximum(np.asarray(truoc[k], float), 1e-6)[:, None] ** beta)
        return g

    def em(idx):                                                          # EM forward-backward trên các sự kiện idx → μ, σ², Xi
        E = {k: gs(k) for k in idx}; mu = s2 = None; Xi = {}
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
            E = {k: diem(k, mu, s2) * gs(k) for k in idx}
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
            w = float(giu_nga)                                            # 17/12: số thực 0…1 = trộn P(ngã) window (1) với của chuỗi (0)
            p[i, 0] = w * p[i, 0] + (1 - w) * (1 - p[i, 2]) * pi[0]
            r = pi[[1, 2, 3, 4]]; p[i, NF] = (1 - p[i, 2] - p[i, 0]) * r / max(r.sum(), 1e-12)
    return p


# tự kiểm: đang đứng, sự kiện mơ hồ STAND_UP/SIT_DOWN → luật chọn SIT_DOWN; sau đó sự kiện mơ hồ → STAND_UP
_p = np.full((4, 6), 0.0); _p[:, 2] = 0.1
_p[0:2, [4, 5]] = [0.40, 0.50]; _p[2:4, [4, 5]] = [0.50, 0.40]
_r = loc(_p, np.array([0, 0.5, 5, 5.5]), giu_nga=False)
assert _r[0].argmax() == 4 and _r[2].argmax() == 5, _r
assert np.allclose(loc_fb(_p, np.array([0, 0.5, 5, 5.5]), tre=0, giu_nga=False), _r)   # tre=0 ≡ loc()
# nhìn sau: sự kiện 1 mơ hồ SIT/LIE (0,5/0,5), sự kiện 2 chắc LIE_DOWN → chỉ đúng nếu 1 là SIT (đứng→ngồi→nằm)
_p = np.full((4, 6), 0.0); _p[:, 2] = 0.1
_p[0:2, [1, 4]] = [0.45, 0.45]; _p[2:4, 1] = 0.9
assert loc_fb(_p, np.array([0, 0.5, 5, 5.5]), tre=1, giu_nga=False)[0].argmax() == 4
_q = np.full((2, 6), 0.01); _q[:, 1] = 0.45; _q[:, 4] = 0.45; _q[:, 2] = 0.08                 # 1 sự kiện mơ hồ nằm / ngồi
_h = (np.arange(0, 20, 0.25), np.zeros((80, 13)))
assert np.allclose(loc_delta(_q, np.array([5, 5.5]), _h), loc_delta(_q, np.array([5, 5.5]), _h, sau=[None]))
assert loc_delta(_q, np.array([5, 5.5]), _h, sau=[[0.1, 0.8, 0.1]])[0].argmax() == 4
assert loc_delta(_q, np.array([5, 5.5]), _h, sau=[[0.1, 0.1, 0.8]])[0].argmax() == 1
assert loc_delta(_q, np.array([5, 5.5]), _h, truoc=[[0.05, 0.9, 0.05]])[0].argmax() == 1      # đang ngồi → không thể "ngồi xuống"
assert loc_delta(_q, np.array([5, 5.5]), _h, Qn=[[0.01, 0.01, 0.01, 0.9, 0.07]])[0].argmax() == 4
assert np.allclose(loc_delta(_q, np.array([5, 5.5]), _h, Qn=[_q[:, COT].mean(0)]), loc_delta(_q, np.array([5, 5.5]), _h))
_pi = loc_delta(_q, np.array([5, 5.5]), _h, giu_nga=False)                                     # False ≡ dùng hẳn hậu nghiệm chuỗi
assert np.allclose(_pi[:, COT].sum(1) + _pi[:, 2], 1) and np.allclose(loc_delta(_q, np.array([5, 5.5]), _h)[:, 0], _q[:, 0])
assert np.allclose(loc_delta(_q, np.array([5, 5.5]), _h, giu_nga=0.5)[:, 0], (_q[:, 0] + _pi[:, 0]) / 2)


def danh_gia(R, sids, P, sd):
    yt, yp, bat, tong, nf = [], [], 0, 0, 0
    for s in sids:
        y = tn.nhan(R[s]); m = y != None  # noqa: E711
        ya, pa = y[m].astype(str), tn.CLASSES[P[s][m].argmax(1)]
        yt.append(ya); yp.append(pa)
        ws = R[s]["df"]["win_start"].to_numpy()[m]; idx = np.where(ya == "FALL")[0]
        runs = np.split(idx, np.where(np.diff(ws[idx]) > 0.51)[0] + 1)
        bat += sum(bool((pa[r] == "FALL").any()) for r in runs); tong += len(runs)
        nf += int(((pa == "FALL") & (ya == "NONE")).sum())
    yt, yp = np.concatenate(yt), np.concatenate(yp)
    return f1_score(yt, yp, average="macro"), f1_score(yt, yp, labels=tn.CLASSES, average=None), bat, nf


if __name__ == "__main__":
    a, b = sys.argv[1:3]
    R = pickle.load(open(tn.PREP, "rb")); sids = [s for s in R if not s.startswith("_")]
    A = pickle.load(open(tn.PDIR / f"{a}.pkl", "rb"))["P"]; B = pickle.load(open(tn.PDIR / f"{b}.pkl", "rb"))["P"]
    H = pickle.load(open(tn.HERE / "hinh13.pkl", "rb"))
    CFG = [("không luật", None), ("luật, giữ ngã", {})] + [(f"luật + tâm tư thế, σ×{h}", {"hinh": True, "hs": h}) for h in (1.0, 2.0)]
    for j in (0,):
        for ten, cfg in CFG:
            kq = []
            for sd in (0, 1, 2):
                P = {}
                for s in sids:
                    ws = R[s]["df"]["win_start"].to_numpy()
                    p = (A[(sd, s)] + B[(sd, s)]) / 2
                    if cfg is None:
                        P[s] = p
                    else:
                        c = dict(cfg); c["hinh"] = H[s] if c.get("hinh") else None
                        P[s] = loc(p, ws, **c)
                kq.append(danh_gia(R, sids, P, sd))
            print(f"KQ mượt ±{j} {ten:30s} F1 {np.mean([k[0] for k in kq]):.3f} ± {np.std([k[0] for k in kq]):.3f} | lớp "
                  + " ".join(f"{v:.2f}" for v in np.mean([k[1] for k in kq], 0))
                  + f" | ngã {'/'.join(str(k[2]) for k in kq)} | NONE→FALL {'/'.join(str(k[3]) for k in kq)}", flush=True)
