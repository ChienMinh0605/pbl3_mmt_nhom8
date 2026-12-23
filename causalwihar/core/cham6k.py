"""18/12: hậu xử lý gọn + chấm cho mô hình 6 lớp "6k" (tn6k.py). Khai báo trước: KET_QUA.md mục 18/12 "thu gọn phạm vi 6 lớp".
V0 = argmax window. V1 (bản chính) = sự kiện (P(FALL)+P(LIE_DOWN) ≥ 0,5 liền nhau) → LR {FALL, LIE_DOWN, KHAC} train trên buổi khác
→ P'(ngã) = ½ window + ½ (P_F + P_L)·q_F. So ngã với A8h trên đúng tập window A8h đã chấm (kq_sk/tg_A8h_*.pkl).
    PYTHONPATH=.:<thi_nghiem> python cham6k.py      (từ laptop/; cần P6kct18, P6kghe9, P6knem9, P6k_cheo_*)"""
import pickle
from collections import Counter

import numpy as np
from scipy.stats import wilcoxon
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import f1_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

import bo_ct18 as CT
import dong_tac as DT
import tn
import tn6k

K6 = list(tn6k.K6)
F_, L_, KH = K6.index("FALL"), K6.index("LIE_DOWN"), K6.index("KHAC")
H = tn.HERE
R6 = pickle.load(open(H / f"tn_prep{tn6k.LUOI}_ct18.pkl", "rb"))
WS0 = {s: np.round(v["df"]["win_start"].to_numpy(), 2) for s, v in pickle.load(open(H / "tn_prep_ct18.pkl", "rb")).items() if not s.startswith("_")}


def xs(thu, ds):
    A, B = (pickle.load(open(H / thu / f"{t}.pkl", "rb")) for t in ("x_env_spec", "c_esd"))
    A, B = A.get("P", A), B.get("P", B)
    return {s: np.mean([(A[(k, s)] + B[(k, s)]) / 2 for k in (0, 1, 2)], 0) for s in ds}


def su_kien(p):
    on = p[:, F_] + p[:, L_] >= 0.5
    out, i = [], 0
    while i < len(on):
        if on[i]:
            j = i
            while j + 1 < len(on) and on[j + 1]:
                j += 1
            out.append(list(range(i, j + 1))); i = j + 1
        else:
            i += 1
    return out


def dac_trung(s, p):
    ws = R6[s]["df"]["win_start"].to_numpy(); ev = su_kien(p); F = []
    for k, e in enumerate(ev):
        a, b = ws[e[-1]] + 3.0, min(ws[e[-1]] + 13.0, ws[ev[k + 1][0]] if k + 1 < len(ev) else np.inf)
        c, d = max(ws[e[0]] - 10.0, ws[ev[k - 1][-1]] + 3.0 if k else -np.inf), ws[e[0]]
        f = [p[e].mean(0), p[e].max(0), [np.log(len(e))]]
        for lo, hi in ((a, b), (c, d)):
            m = (ws >= lo) & (ws + 3.0 <= hi)
            f += [p[m].mean(0), [1]] if m.any() else [np.ones(6) / 6, [0]]
        F.append(np.concatenate(f))
    y = tn6k.nhan6k(R6[s]); Y = []
    for e in ev:
        c = Counter(v for v in y[e] if v is not None)
        fl = {v: n for v, n in c.items() if v in ("FALL", "LIE_DOWN")}
        Y.append(max(fl, key=fl.get) if fl else ("KHAC" if c else None))
    return ev, np.array(F).reshape(len(ev), -1), Y


def hoc(D):
    X = np.vstack([F[[i for i, y in enumerate(Y) if y is not None]] for _, F, Y in D])
    y = np.concatenate([[v for v in Y if v is not None] for _, _, Y in D])
    return make_pipeline(StandardScaler(), LogisticRegression(max_iter=3000, class_weight="balanced")).fit(X, y)


def v1(p, ev, F, clf):
    p = p.copy()
    if not ev:
        return p
    q = clf.predict_proba(F); ci = list(clf.classes_)
    for e, qq in zip(ev, q):
        g = {c: qq[ci.index(c)] if c in ci else 0.0 for c in ("FALL", "LIE_DOWN", "KHAC")}
        m = p[e, F_] + p[e, L_]
        p[e, F_] = p[e, F_] / 2 + m * g["FALL"] / 2
        p[e, L_] = p[e, L_] / 2 + m * g["LIE_DOWN"] / 2
        p[e, KH] += m * g["KHAC"] / 2
    return p


# tự kiểm v1: tổng xác suất giữ nguyên
class _C:
    classes_ = np.array(["FALL", "KHAC", "LIE_DOWN"])
    predict_proba = staticmethod(lambda F: np.array([[0.2, 0.5, 0.3]]))


_p = np.full((3, 6), 0.05); _p[1, [F_, L_]] = [0.5, 0.25]; _p /= _p.sum(1, keepdims=True)
assert np.allclose(v1(_p, [[1]], np.zeros((1, 27)), _C()).sum(1), 1)


YEN = [K6.index("DOWN"), K6.index("EMPTY")]


def v2(p):
    """Luật ngữ cảnh DOWN ↔ EMPTY (khai báo trước, KET_QUA 18/12): trả về nhãn đoán."""
    pr = np.array(K6)[p.argmax(1)]; am = p.argmax(1); yen = np.isin(am, YEN); i = 0
    while i < len(p):
        if not yen[i]:
            i += 1; continue
        j = i
        while j + 1 < len(p) and yen[j + 1]:
            j += 1
        lop = ["DOWN", "EMPTY"][int(p[i:j + 1][:, YEN].mean(0).argmax())]
        k = i - 1
        while k >= 0 and (yen[k] or am[k] == KH) and p[k, F_] + p[k, L_] < 0.5:
            k -= 1
        if k >= 0:
            lop = "DOWN" if p[k, F_] + p[k, L_] >= 0.5 else ("EMPTY" if am[k] == K6.index("WALK") else lop)
        pr[i:j + 1] = lop; i = j + 1
    return pr


# tự kiểm v2: đi → yên (EMPTY dù mô hình nói DOWN); nằm xuống → yên (DOWN dù mô hình nói EMPTY)
_q = np.zeros((6, 6)); _q[0, K6.index("WALK")] = 1; _q[1:3, K6.index("DOWN")] = 1; _q[3, L_] = 1; _q[4:, K6.index("EMPTY")] = 1
assert list(v2(_q)) == ["WALK", "EMPTY", "EMPTY", "LIE_DOWN", "DOWN", "DOWN"], list(v2(_q))


def mat_na_cu(s):
    """Window A8h đã chấm: nhãn động tác có, 1 người, có trong lưới Phúc (như su_kien_xep.cham)."""
    r = R6[s]; ws = np.round(r["df"]["win_start"].to_numpy(), 2)
    return (DT.nhan_dong_tac(r) != None) & (r["df"]["n_people"].to_numpy() == 1) & np.isin(ws, WS0[s])  # noqa: E711


def dot_nham(y, p):
    """(số đợt báo ngã nhầm, số cú ngã bắt được, tổng cú ngã) – chuỗi liền nhau trên mảng đã lọc như lần đếm trước."""
    nham = bat = tong = 0; i = 0
    while i < len(p):
        j = i
        while j < len(p) and (p[j] == "FALL") == (p[i] == "FALL"):
            j += 1
        if p[i] == "FALL" and not (y[i:j] == "FALL").any():
            nham += 1
        i = j
    i = 0
    while i < len(y):
        j = i
        while j < len(y) and y[j] == y[i]:
            j += 1
        if y[i] == "FALL":
            tong += 1; bat += (p[i:j] == "FALL").any()
        i = j
    return nham, bat, tong


def chay(ten, P, clf_cua, a8h):
    ra = {}
    for bien in ("V0", "V1", "V2"):
        Y6, P6, Yc, Pc, f_s, a_s, nh, bt, tg, nw = [], [], [], [], [], [], 0, 0, 0, 0
        for s, p in P.items():
            if bien != "V0":
                ev, F, _ = dac_trung(s, p); p = v1(p, ev, F, clf_cua(s))
            pr = v2(p) if bien == "V2" else np.array(K6)[p.argmax(1)]
            y = tn6k.nhan6k(R6[s]); m = y != None  # noqa: E711
            Y6.append(y[m]); P6.append(pr[m])
            mc = mat_na_cu(s); yo = DT.nhan_dong_tac(R6[s])[mc].astype(str); po = pr[mc]
            ya, pa = a8h[s]; assert (ya == yo).all(), s
            Yc.append(yo); Pc.append(po)
            f_s.append(f1_score(yo == "FALL", po == "FALL", zero_division=0)); a_s.append(f1_score(ya == "FALL", pa == "FALL", zero_division=0))
            a, b, c = dot_nham(yo, po); nh += a; bt += b; tg += c; nw += mc.sum()
            ra.setdefault(bien, {})[s] = (y, pr)
        Y6, P6, Yc, Pc = map(np.concatenate, (Y6, P6, Yc, Pc))
        f = f1_score(Y6, P6, labels=K6, average=None)
        gio = nw * 0.5 / 3600
        print(f"{ten} {bien}: 6 lớp macro {f.mean():.3f} | " + " ".join(f"{c} {v:.2f}" for c, v in zip(K6, f)), flush=True)
        d = np.array(f_s) - np.array(a_s)
        print(f"   ngã trên tập A8h: F1 {f1_score(Yc == 'FALL', Pc == 'FALL'):.3f} | bắt {bt}/{tg} | đợt báo nhầm {nh} = {nh / gio:.2f}/giờ ({gio:.1f} giờ)"
              f" | so cặp F1 ngã từng buổi − A8h: TB {d.mean():+.3f}, tăng {(d > 0).sum()} / giảm {(d < 0).sum()}, p {wilcoxon(d).pvalue if (d != 0).any() else 1:.3f}", flush=True)
        dn = Y6 == "DOWN"
        ngoi = np.concatenate([(y == "KHAC") & (DT.nhan_dong_tac(R6[s]) == "NONE") & tn6k._trong(R6[s]["tt"], R6[s]["df"]["win_start"].to_numpy(),
                               R6[s]["df"]["win_end"].to_numpy(), "STILL") for s, (y, _) in ra[bien].items()])[np.concatenate([v[0] != None for v in ra[bien].values()])]  # noqa: E711
        print(f"   đang ngồi → EMPTY {100 * (P6[ngoi] == 'EMPTY').mean():.1f} %", end="")
        print(f"   an toàn: đang nằm → EMPTY {100 * (P6[dn] == 'EMPTY').mean():.1f} % | EMPTY → có người {100 * (P6[Y6 == 'EMPTY'] != 'EMPTY').mean():.1f} %"
              f" | KHAC → ngã {100 * (P6[Y6 == 'KHAC'] == 'FALL').mean():.2f} %", flush=True)
    # mốc A8h trên cùng tập
    Ya = np.concatenate([a8h[s][0] for s in P]); Pa = np.concatenate([a8h[s][1] for s in P])
    nh = bt = tg = 0
    for s in P:
        a, b, c = dot_nham(*a8h[s]); nh += a; bt += b; tg += c
    print(f"   MỐC A8h: F1 ngã {f1_score(Ya == 'FALL', Pa == 'FALL'):.3f} | bắt {bt}/{tg} | đợt báo nhầm {nh}", flush=True)
    return ra


def chi_tiet(ra):
    """% cúi / ngồi xuống / đứng yên → ngã; WALK trên đoạn đi ngắn (< 20 s)."""
    for bien, d in ra.items():
        c = Counter(); n = Counter(); wk = [0, 0]
        for s, (y, pr) in d.items():
            r = R6[s]; dt = DT.nhan_dong_tac(r); ws, we = r["df"]["win_start"].to_numpy(), r["df"]["win_end"].to_numpy()
            for ten in ("BEND", "SIT_DOWN", "STAND_UP"):
                m = dt == ten; n[ten] += m.sum(); c[ten] += (pr[m] == "FALL").sum()
            dung = (y == "KHAC") & (dt == "NONE") & tn6k._trong(r["tt"], ws, we, "ACTIVE")
            n["đứng yên"] += dung.sum(); c["đứng yên"] += (pr[dung] == "FALL").sum()
            t0, t1, v = r["goc"]
            for a, b in zip(t0[v == "ACTIVE"], t1[v == "ACTIVE"]):
                if b - a < 20:
                    m = (ws >= a) & (we <= b) & (y == "WALK"); wk[0] += (pr[m] == "WALK").sum(); wk[1] += m.sum()
        print(f"   {bien} → ngã: " + ", ".join(f"{k} {100 * c[k] / max(n[k], 1):.2f} % ({c[k]}/{n[k]})" for k in n)
              + f" | đi ngắn < 20 s nhận WALK {100 * wk[0] / max(wk[1], 1):.0f} % ({wk[1]} window)", flush=True)


if __name__ == "__main__":
    a8 = lambda f: pickle.load(open(H / "kq_sk" / f, "rb"))["H8 ngã nửa"]
    # LOSO: LR sự kiện của buổi s học từ sự kiện các buổi khác (xác suất LOSO của chúng – rò rỉ bậc hai như trước)
    P = xs("P6kct18", CT.CT18); D = {s: dac_trung(s, P[s]) for s in CT.CT18}
    ra = chay("LOSO CT18", P, lambda s: hoc([D[x] for x in CT.CT18 if x != s]), a8("tg_A8h_loso.pkl"))
    chi_tiet(ra)
    clf = {}
    for a, A in (("ghe9", CT.GHE9), ("nem9", CT.NEM9)):                          # LR học từ LOSO trong nhóm train → không rò rỉ
        Pl = xs(f"P6k{a}", A); clf[a] = hoc([dac_trung(s, Pl[s]) for s in A])
    Pc = {**xs("P6k_cheo_ghe9_nem9", CT.NEM9), **xs("P6k_cheo_nem9_ghe9", CT.GHE9)}
    rc = chay("chéo gộp ghế↔nệm", Pc, lambda s: clf["ghe9"] if s in CT.NEM9 else clf["nem9"],
              {**a8("tg_A8h_cheo_ghe9_nem9.pkl"), **a8("tg_A8h_cheo_nem9_ghe9.pkl")})
    chi_tiet(rc)
    pickle.dump({"loso": ra, "cheo": rc}, open(H / "kq_sk" / "k6.pkl", "wb"))
