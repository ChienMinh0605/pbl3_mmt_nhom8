"""18/12 tối: gộp đầu ra thuật toán chính (A9 + H8 + PT-5) về 6 lớp user chốt: FALL, LIE_DOWN, DOWN, WALK, EMPTY, KHAC (không train lại).
Mỗi window trên lưới đầy đủ (tn_prep6k_ct18), nhãn thật = tn6k.nhan6k:
  1. PT-5 báo trống → EMPTY
  2. H8 (trên tập window nó chấm) ra FALL / LIE_DOWN → giữ; BEND / SIT_DOWN / STAND_UP → KHAC
  3. còn lại theo tư thế lớn nhất của A9 trong {ACTIVE, STILL, DOWN}: DOWN → DOWN, ACTIVE → WALK, STILL → KHAC
     (window ngoài tập H8: lấy argmax 8 lớp A9 rồi ánh xạ như trên)
A9: ACTIVE gồm cả đứng yên → đứng yên bị gọi WALK. A10 (tn8 TN8_WALK=1, 10 cột): tư thế WALK → WALK, STAND → KHAC.
19/12 TT (chuoi=True, đã nhận): nằm / không nằm theo chuỗi sự kiện H8 (chuoi_tu_the) thay tư thế từng window; đang nằm thì không báo trống.
Bản tốt nhất lưới hở (cũ): python gop6.py P10w. 19/12 user chốt chấm theo DÒNG LIÊN TỤC: thuật toán chính = A10 + PT-5w bỏ PT-3 + TT
→ TN_LUOI=6L python chuoi/b3.py (KET_QUA 19/12 chiều).
So với bản 6k V1 (kq_sk/k6.pkl) trên đúng cùng window.
    PYTHONPATH=.:<thi_nghiem> python gop6.py      (từ laptop/)"""
import pickle
import sys

import numpy as np
from sklearn.metrics import f1_score

import bo_ct18 as CT
import cham6k as C
import tn6k
import tn8
import trong

K6 = ["FALL", "LIE_DOWN", "DOWN", "WALK", "EMPTY", "KHAC"]
SANG = {"FALL": "FALL", "LIE_DOWN": "LIE_DOWN", "ACTIVE": "WALK", "BEND": "KHAC", "SIT_DOWN": "KHAC", "STAND_UP": "KHAC",
        "STILL": "KHAC", "DOWN": "DOWN", "WALK": "WALK", "STAND": "KHAC"}


DICH = {"FALL": "N", "LIE_DOWN": "N", "SIT_DOWN": "S", "STAND_UP": "D", "BEND": "D"}   # tư thế sau động tác: nằm / ngồi / đứng


def chuoi_tu_the(s, h8):
    """TT: tư thế mỗi window (lưới đầy đủ) = tư thế sau sự kiện H8 cuối cùng đã KẾT THÚC trước window (nhân quả); đầu buổi = đứng."""
    ws = C.R6[s]["df"]["win_start"].to_numpy(); t = ws[C.mat_na_cu(s)]; d = np.asarray(h8[1]).astype(str)
    het, moi = [], []                                                  # thời điểm (window cuối) kết thúc sự kiện, tư thế mới
    for i in range(len(d)):
        if d[i] in DICH and (i + 1 == len(d) or d[i + 1] != d[i]):
            het.append(t[i]); moi.append(DICH[d[i]])
    k = np.searchsorted(np.array(het), ws, "left") - 1                 # sự kiện kết thúc TRƯỚC win_start
    return np.where(k >= 0, np.array(["D"] + moi, object)[k + 1], "D")


def gop(s, p9, h8, pe, chuoi=False):
    """p9: xác suất A9 (n, 9) hoặc A10 (n, 10); h8: (nhãn, đoán) H8 trên tập mat_na_cu; pe: bool PT-5.
    chuoi=True: nằm / không nằm theo chuỗi sự kiện (chuoi_tu_the) thay cho tư thế từng window; đang nằm thì không báo trống."""
    cl = list(tn8.CL10) if p9.shape[1] == 10 else trong.CL8
    dt = [i for i, c in enumerate(cl) if c != "EMPTY"]               # trống do PT-5 quyết
    TT = [cl.index(c) for c in ("ACTIVE", "WALK", "STAND", "STILL", "DOWN") if c in cl]
    out = np.array([SANG[cl[dt[i]]] for i in p9[:, dt].argmax(1)], object)
    tt = np.array([SANG[cl[TT[i]]] for i in p9[:, TT].argmax(1)], object)
    mc = C.mat_na_cu(s); d = np.asarray(h8[1]).astype(str)
    o = out[mc]; o[:] = tt[mc]
    o[np.isin(d, ["FALL", "LIE_DOWN"])] = d[np.isin(d, ["FALL", "LIE_DOWN"])]
    o[np.isin(d, ["BEND", "SIT_DOWN", "STAND_UP"])] = "KHAC"
    out[mc] = o; out[pe] = "EMPTY"
    if chuoi:
        nam = chuoi_tu_the(s, h8) == "N"
        dg = np.full(len(out), "NONE", object); dg[mc] = d
        dung = [i for i in TT if cl[i] != "DOWN"]
        kn = np.array([SANG[cl[dung[i]]] for i in p9[:, dung].argmax(1)], object)
        yen = np.isin(out, ["DOWN", "KHAC", "WALK"]) & ~np.isin(dg, list(DICH))
        out[yen] = np.where(nam, "DOWN", kn)[yen]
        out[(out == "EMPTY") & nam] = "DOWN"
    return out


# tự kiểm: trống thắng tất cả; H8 ngã giữ; NONE → theo tư thế
_m = np.ones(3, bool)
_C = C.mat_na_cu
C.mat_na_cu = lambda s: _m
_p = np.zeros((3, 9)); _p[:, 7] = 1; _p[2, 2] = 2
assert list(gop("x", _p, (None, np.array(["FALL", "NONE", "NONE"])), np.array([0, 0, 0], bool))) == ["FALL", "DOWN", "WALK"]
assert list(gop("x", _p, (None, np.array(["FALL", "BEND", "NONE"])), np.array([1, 0, 0], bool))) == ["EMPTY", "KHAC", "WALK"]
_p = np.zeros((3, 10)); _p[:, 7] = 1; _p[1, 9] = 2; _p[2, 2] = 2; _p[0, 8] = 5   # A10: DOWN / STAND / WALK; EMPTY cột 8 bị bỏ qua
assert list(gop("x", _p, (None, np.array(["NONE"] * 3)), np.zeros(3, bool))) == ["DOWN", "KHAC", "WALK"]
_R6 = C.R6; C.R6 = {"x": {"df": __import__("pandas").DataFrame({"win_start": np.arange(6.)})}}; C.mat_na_cu = lambda s: np.ones(6, bool)
assert list(chuoi_tu_the("x", (None, np.array(["NONE", "LIE_DOWN", "LIE_DOWN", "NONE", "STAND_UP", "NONE"])))) == list("DDDNND")
_p = np.zeros((6, 9)); _p[:, 7] = 1; _p[:, 2] = .5                  # tư thế window luôn DOWN
assert list(gop("x", _p, (None, np.array(["NONE", "LIE_DOWN", "LIE_DOWN", "NONE", "STAND_UP", "NONE"])), np.array([0, 0, 0, 1, 0, 1], bool), chuoi=True)) \
    == ["WALK", "LIE_DOWN", "LIE_DOWN", "DOWN", "KHAC", "EMPTY"]
C.R6 = _R6; C.mat_na_cu = _C


def bang(ten, P, H8, PE, K, tt=False):
    Y, A, B = [], [], []
    for s in CT.CT18:
        y = tn6k.nhan6k(C.R6[s]); m = y != None  # noqa: E711
        k1 = np.asarray(K[s][1], object)
        if "moi" in C.R6[s]:                                              # lưới liên tục: bản 6k V1 chỉ có trên window cũ
            k1 = np.full(len(y), None, object); k1[~C.R6[s]["moi"]] = np.asarray(K[s][1], object)
        Y.append(y[m]); A.append(gop(s, P[s], H8[s], PE[s], tt)[m]); B.append(k1[m])
    Y, A, B = (np.concatenate(v).astype(str) for v in (Y, A, B))
    fa, fb = f1_score(Y, A, labels=K6, average=None), f1_score(Y, B, labels=K6, average=None)
    print(f"{ten}{' TT' if tt else ''}: " + " | ".join(f"{c} {a:.2f} ({b:.2f})" for c, a, b in zip(K6, fa, fb)) + f" | macro {fa.mean():.3f} ({fb.mean():.3f})")
    return fa


if __name__ == "__main__":
    L = lambda f: pickle.load(open(C.H / "kq_sk" / f, "rb"))
    k6 = L("k6.pkl")
    for N in sys.argv[1:] or ["P9"]:                              # python gop6.py P9 P10 P10w (w: PT-5 trên đủ 10 cột, trong_P10w.pkl)
        pe = L(f"trong_{N}.pkl"); N = N.rstrip("w"); a = "a" + N[1:]   # P9 → a9_*.pkl
        print(f"{N} + H8 + PT-5 gộp 6 lớp (trong ngoặc: bản 6k V1 cùng window)")
        Pl, Pc = trong.xs(f"{N}ct18", CT.CT18, ve=False), {**trong.xs(f"{N}_cheo_ghe9_nem9", CT.NEM9, ve=False), **trong.xs(f"{N}_cheo_nem9_ghe9", CT.GHE9, ve=False)}
        Hl, Hc = L(f"{a}_loso.pkl")["H8 ngã nửa"], {**L(f"{a}_cheo_ghe9_nem9.pkl")["H8 ngã nửa"], **L(f"{a}_cheo_nem9_ghe9.pkl")["H8 ngã nửa"]}
        for tt in (False, True):
            bang("LOSO CT18", Pl, Hl, pe["loso"]["PT-5"], k6["loso"]["V1"], tt)
            bang("chéo gộp", Pc, Hc, pe["cheo"]["PT-5"], k6["cheo"]["V1"], tt)
