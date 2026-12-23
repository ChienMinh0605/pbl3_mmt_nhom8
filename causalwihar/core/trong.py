"""18/12: phát hiện PHÒNG TRỐNG cho A8h (window 3 s không tách được người yên với phòng trống – KET_QUA 18/12).
Đặc trưng chậm 30 s nhân quả (kết thúc cùng window) từ hình phổ tĩnh hinh_t (13 nhóm, ô 0,25 s, log): log công suất 13 nhóm dải 0,05–0,15
và 0,15–0,6 Hz (thở), và PC1 dải 0,15–0,6 Hz. Chẩn đoán (scratchpad, AUC nằm / ngồi vs trống cuối buổi): PC1 thở 0,86 / 0,80 từng buổi.
    PYTHONPATH=.:<thi_nghiem> python trong.py tinh        # → tho30.pkl {buổi: (n_window, 3)} trên lưới đầy đủ (tn_prep6k_ct18)
    PYTHONPATH=.:<thi_nghiem> python trong.py cham <nguồn> # nguồn: 6k | a8f – xem cham()"""
import os
import pickle
import sys

import numpy as np

import tn

H = tn.HERE
FS = 4.0
LUOI = os.environ.get("TN_LUOI", "6k"); SUF = "" if LUOI == "6k" else "_" + LUOI   # 19/12: 6L = lưới liên tục (luoi_lt.py)


def tinh():
    import bo_ct18 as CT
    import phong_minh_9lop as M
    D = {d.name: d for d in M.buoi()}
    R6 = pickle.load(open(H / f"tn_prep{LUOI}_ct18.pkl", "rb"))
    out = {}
    for s in CT.CT18:
        tc, X = M.nap(D[s])["hinh_t"]; L = np.log(np.maximum(np.asarray(X, float), 1e-9))
        ws = R6[s]["df"]["win_start"].to_numpy(); F = np.full((len(ws), 3), np.nan)
        lo, hi = np.searchsorted(tc, ws + 3 - 30), np.searchsorted(tc, ws + 3)
        for i in range(len(ws)):
            Z = L[lo[i]:hi[i]]
            if len(Z) < 100 or not np.isfinite(Z).all():
                continue
            Z = Z - Z.mean(0); hn = np.hanning(len(Z))[:, None]
            P = (np.abs(np.fft.rfft(Z * hn, axis=0)) ** 2); fr = np.fft.rfftfreq(len(Z), 1 / FS)
            z = Z @ np.linalg.svd(Z, full_matrices=False)[2][0]
            p1 = np.abs(np.fft.rfft(z * hn[:, 0])) ** 2
            b, c = (fr >= .15) & (fr < .6), (fr >= .05) & (fr < .15)
            F[i] = [np.log(P[c].sum() + 1e-12), np.log(P[b].sum() + 1e-12), np.log(p1[b].sum() + 1e-12)]
        out[s] = F.astype(np.float32)
        print(s[:13], np.isfinite(F[:, 0]).mean().round(3), flush=True)
    pickle.dump(out, open(H / f"tho30{SUF}.pkl", "wb"))


def tinh_sc():
    """18/12 tối: đặc trưng thở từ TỪNG sóng mang con (CSI gốc, nội suy 10 Hz), cửa sổ 30 s kết thúc ở ws + 3, trừ xu hướng tuyến tính:
    hình (chia mức gói): log p90 công suất dải thở 0,15–0,6 Hz | log max (thở / nhanh 0,6–3 Hz) | log đỉnh / nền PC1 dải thở | log p90 nhanh;
    thô: log max (thở / nhanh). Chẩn đoán (soi_trong, 1/4 window): AUC gộp người vs trống 0,84–0,92 (bản 13 nhóm 0,70–0,80). → tho_sc.pkl"""
    import bo_ct18 as CT
    import features as F
    import phong_minh_9lop as M
    D = {d.name: d for d in M.buoi()}
    R6 = pickle.load(open(H / f"tn_prep{LUOI}_ct18.pkl", "rb")); out = {}
    fr = np.fft.rfftfreq(300, 0.1); bt, bh, bn = (fr >= .15) & (fr < .6), (fr >= .6) & (fr < 3), (fr >= .05) & (fr < 3)
    x = np.arange(300) - 149.5; hn = np.hanning(300)[:, None]
    for s in CT.CT18:
        _, b, _ = F.load_session(D[s]); tt, amp, _ = b["RX1"]
        amp = amp[:, F.kept_subcarriers(amp.shape[1])]; g = F.good_packets(amp); tt, amp = tt[g], amp[g]
        amp = amp[:, np.isfinite(amp).all(0)]
        tg = np.arange(tt[0], tt[-1], 0.1); A = np.column_stack([np.interp(tg, tt, amp[:, j]) for j in range(amp.shape[1])])
        S = A / A.mean(1, keepdims=True)
        ws = R6[s]["df"]["win_start"].to_numpy(); lo = np.searchsorted(tg, ws + 3 - 30); Fz = np.full((len(ws), 5), np.nan)
        for i in range(len(ws)):
            if lo[i] < 0 or lo[i] + 300 > len(tg) or tg[lo[i]] > ws[i] + 3 - 29:
                continue
            r = []
            for X in (S[lo[i]:lo[i] + 300], A[lo[i]:lo[i] + 300]):
                X = X - X.mean(0); X = X - np.outer(x, (x[:, None] * X).sum(0) / (x ** 2).sum())
                P = np.abs(np.fft.rfft(X * hn, axis=0)) ** 2
                r.append((P, X))
            (P, X), (Pa, _) = r
            u = np.linalg.svd(X, full_matrices=False)[0][:, 0]; pu = np.abs(np.fft.rfft(u * hn[:, 0])) ** 2
            Fz[i] = [np.log(np.percentile(P[bt].sum(0), 90) + 1e-12), np.log((P[bt].sum(0) / (P[bh].sum(0) + 1e-12)).max()),
                     np.log(pu[bt].max() / np.median(pu[bn])), np.log(np.percentile(P[bh].sum(0), 90) + 1e-12),
                     np.log((Pa[bt].sum(0) / (Pa[bh].sum(0) + 1e-12)).max())]
        out[s] = Fz.astype(np.float32); print(s[:13], np.isfinite(Fz[:, 0]).mean().round(3), flush=True)
    pickle.dump(out, open(H / f"tho_sc{SUF}.pkl", "wb"))


CL8 = ["FALL", "LIE_DOWN", "ACTIVE", "BEND", "SIT_DOWN", "STAND_UP", "STILL", "DOWN"]
DT8 = [0, 1, 3, 4, 5]                                                    # cột động tác
CHAN, NHAN = {"SIT_DOWN", "LIE_DOWN", "FALL"}, {"STAND_UP", "BEND"}


def tbnq(x, k):
    c = np.cumsum(np.r_[0.0, x]); i = np.arange(1, len(x) + 1)
    return (c[i] - c[np.maximum(i - k, 0)]) / np.minimum(i, k)


def ngu_canh(p8, ung):
    """PT-3: giữ đoạn ứng viên (ung = mảng bool) nếu dò ngược gặp STAND_UP / BEND / ACTIVE hoặc không gặp gì; bỏ nếu gặp SIT / LIE / FALL."""
    out = ung.copy(); am = p8.argmax(1); i = 0
    while i < len(ung):
        if not ung[i]:
            i += 1; continue
        j = i
        while j + 1 < len(ung) and ung[j + 1]:
            j += 1
        k = i - 1
        while k >= 0 and p8[k, DT8].max() < 0.5 and am[k] != 2:
            k -= 1
        if k >= 0 and p8[k, DT8].max() >= 0.5 and CL8[DT8[int(p8[k, DT8].argmax())]] in CHAN:
            out[i:j + 1] = False
        i = j + 1
    return out


# tự kiểm: ngồi xuống → yên (bỏ); đi → yên (nhận); đầu buổi yên (nhận)
_p = np.full((7, 8), 0.01); _p[0, 6] = .9; _p[1, 4] = .9; _p[2, 6] = .9; _p[3, 6] = .9; _p[4, 2] = .9; _p[5, 6] = .9; _p[6, 6] = .9
assert list(ngu_canh(_p, np.array([1, 0, 1, 1, 0, 1, 1], bool))) == [True, False, False, False, False, True, True]


def ngu_canh_hoc(p):
    """PT-4, nhân quả: log(1 + giây từ lần cử động cuối: P động tác ≥ 0,5 hoặc ACTIVE lớn nhất) + one-hot loại cử động đó (5 động tác, ACTIVE)."""
    n = len(p); g = np.zeros(n); oh = np.zeros((n, 6)); last, typ = -1, -1; am = p.argmax(1)
    for i in range(n):
        if p[i, DT8].max() >= .5:
            last, typ = i, int(p[i, DT8].argmax())
        elif am[i] == 2:
            last, typ = i, 5
        g[i] = np.log1p((i - last) / 2) if last >= 0 else np.log1p(i / 2 + 600)
        if typ >= 0:
            oh[i, typ] = 1
    return np.c_[g, oh]


def xs(thu, ds, ve=True):
    """ve=True: A10 (10 cột) → 9 cột A9 (tn8.ve9) cho PT-5; gop6 cần bản gốc (ve=False)."""
    import tn8
    A, B = (pickle.load(open(H / thu / f"{t}.pkl", "rb")) for t in ("x_env_spec", "c_esd"))
    A, B = A.get("P", A), B.get("P", B)
    sd = [int(x) for x in os.environ.get("SG_SEEDS", "0,1,2").split(",")]; mo = os.environ.get("SG_MO", "xb")   # 19/12 ablation
    return {s: (tn8.ve9 if ve else np.asarray)(np.mean([np.mean([D_[(k, s)] for D_, c in ((A, "x"), (B, "b")) if c in mo], 0) for k in sd], 0)) for s in ds}


def cham(ten, P, Ptr, nc=True):
    """P: {buổi test: xác suất 8 lớp}; Ptr(s): {buổi train: xác suất (không thấy buổi s)} để học LR. nc=False: PT-5 bỏ luật ngữ cảnh PT-3 (19/12 LT-b3)."""
    import dong_tac as DT
    import tn6k
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import f1_score
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    R6 = pickle.load(open(H / f"tn_prep{LUOI}_ct18.pkl", "rb")); T = pickle.load(open(H / f"tho30{SUF}.pkl", "rb")); T5 = pickle.load(open(H / f"tho_sc{SUF}.pkl", "rb"))

    def X(s, p, nc=False):
        t = T[s].astype(float); t = np.where(np.isfinite(t), t, np.nanmedian(t, 0))
        if nc == "pt5":
            t5 = T5[s].astype(float); t5 = np.where(np.isfinite(t5), t5, np.nanmedian(t5, 0))
            kh = os.environ.get("TR_KHOI", "tho,sc,nc").split(",")     # 19/12 ablation: khối đặc trưng PT-5
            return np.column_stack([np.log(np.maximum(p, 1e-6))] + [v for k, v in (("tho", t), ("sc", t5)) if k in kh] + ([ngu_canh_hoc(p)] if "nc" in kh else []))
        return np.c_[np.log(np.maximum(p, 1e-6)), t] if not nc else np.c_[np.log(np.maximum(p, 1e-6)), t, ngu_canh_hoc(p)]
    Y = {s: tn6k.nhan6k(R6[s]) for s in R6 if not s.startswith("_")}
    kq = {b: {} for b in ("PT-1", "PT-2", "PT-3", "PT-4", "PT-5")}
    for s, p in P.items():
        assert len(p) == len(Y[s]), s
        Q = Ptr(s)
        Xt = np.vstack([X(x, q)[Y[x] != None] for x, q in Q.items()]); yt = np.concatenate([Y[x][Y[x] != None] == "EMPTY" for x in Q])  # noqa: E711
        pe = make_pipeline(StandardScaler(), LogisticRegression(max_iter=2000, class_weight="balanced")).fit(Xt, yt).predict_proba(X(s, p))[:, 1]
        kq["PT-1"][s] = pe > .5; kq["PT-2"][s] = tbnq(pe, 120) > .5; kq["PT-3"][s] = ngu_canh(p, kq["PT-2"][s])
        Xt4 = np.vstack([X(x, q, True)[Y[x] != None] for x, q in Q.items()])  # noqa: E711
        p4 = make_pipeline(StandardScaler(), LogisticRegression(max_iter=3000, class_weight="balanced")).fit(Xt4, yt).predict_proba(X(s, p, True))[:, 1]
        kq["PT-4"][s] = ngu_canh(p, tbnq(p4, 60) > .5)
        Xt5 = np.vstack([X(x, q, "pt5")[Y[x] != None] for x, q in Q.items()])  # noqa: E711
        p5 = make_pipeline(StandardScaler(), LogisticRegression(max_iter=3000, class_weight="balanced")).fit(Xt5, yt).predict_proba(X(s, p, "pt5"))[:, 1]
        u5 = (tbnq(p5, 60) > .5) & ~((p[:, DT8].max(1) >= .5) | (p5 < .2))
        kq["PT-5"][s] = ngu_canh(p, u5) if nc else u5
    for b, d in kq.items():
        yt, yp, lo = [], [], []
        for s, v in d.items():
            r = R6[s]; y = Y[s]; m = y != None; ws, we = r["df"]["win_start"].to_numpy(), r["df"]["win_end"].to_numpy()  # noqa: E711
            dt = DT.nhan_dong_tac(r)
            l = np.where(y == "DOWN", "nằm", "")
            l = np.where((y == "KHAC") & (dt == "NONE") & tn6k._trong(r["tt"], ws, we, "STILL"), "ngồi", l)
            l = np.where((y == "KHAC") & (dt == "NONE") & tn6k._trong(r["tt"], ws, we, "ACTIVE"), "đứng", l)
            yt.append(y[m] == "EMPTY"); yp.append(v[m]); lo.append(l[m])
        yt, yp, lo = map(np.concatenate, (yt, yp, lo))
        yt2, yp2, yt3, yp3, nd, td, sd, gio = [], [], [], [], 0, 0, 0, 0.0
        for s, v in d.items():
            r = R6[s]; y = Y[s]; ws = r["df"]["win_start"].to_numpy(); t0, t1, gv = r["goc"]; k = np.searchsorted(t0, ws, "right") - 1
            hc = (gv[k] == "STILL") & ((t1 - t0)[k] >= 50); gan = np.zeros(len(ws), bool)
            for e in np.where(gv == "EMPTY")[0]:
                gan |= ((ws >= t0[e]) & (ws < t0[e] + 20)) | ((ws >= t1[e]) & (ws < t1[e] + 20))
                td += 1; nd += v[(y == "EMPTY") & (k == e)].mean() > .5
            m2 = (y != None) & ~hc; m3 = m2 & ~gan  # noqa: E711
            yt2.append(y[m2] == "EMPTY"); yp2.append(v[m2]); yt3.append(y[m3] == "EMPTY"); yp3.append(v[m3]); gio += m2.sum() / 7200
            u = v & m2 & (y != "EMPTY"); i = 0
            while i < len(u):
                if u[i]:
                    j = i
                    while j + 1 < len(u) and u[j + 1]:
                        j += 1
                    sd += (j - i + 1) >= 20; i = j + 1
                else:
                    i += 1
        yt2, yp2, yt3, yp3 = map(np.concatenate, (yt2, yp2, yt3, yp3))
        print(f"   {b} (b) bỏ yên ≥ 50 s: F1 {f1_score(yt2, yp2):.3f} | (c) + xác nhận 20 s: F1 {f1_score(yt3, yp3):.3f} (đúng {100 * yt3[yp3].mean():.0f} %, "
              f"bắt {100 * yp3[yt3].mean():.0f} %) | đợt trống nhận {nd}/{td} | đợt báo trống sai ≥ 10 s (b): {sd} = {sd / gio:.1f}/giờ", flush=True)
        print(f"{ten} {b}: F1 trống {f1_score(yt, yp):.3f} | bắt trống {100 * yp[yt].mean():.0f} % | đúng khi báo trống {100 * yt[yp].mean():.0f} %"
              f" | gọi trống khi nằm {100 * yp[lo == 'nằm'].mean():.1f} %, ngồi {100 * yp[lo == 'ngồi'].mean():.1f} %, đứng {100 * yp[lo == 'đứng'].mean():.1f} %", flush=True)
    return kq


if __name__ == "__main__":
    if sys.argv[1] == "tinh":
        tinh()
    elif sys.argv[1] == "tinh_sc":
        tinh_sc()
    elif sys.argv[1] == "cham":                                         # nguồn: P8f (A8h lưới đầy đủ)
        import bo_ct18 as CT
        N = os.environ.get("TR_P", "P8f")                             # 18/12 tối: P9 = A9 (+ lớp EMPTY)
        ve = os.environ.get("TR_VE", "1") == "1"                    # TR_VE=0 (PT-5w): A10 đủ 10 cột – cột 2 = WALK trong luật ngữ cảnh
        P = xs(f"{N}ct18", CT.CT18, ve)
        kq = {"loso": cham("LOSO CT18", P, lambda s: {x: P[x] for x in CT.CT18 if x != s})}
        Pg, Pn = xs(f"{N}ghe9", CT.GHE9, ve), xs(f"{N}nem9", CT.NEM9, ve)
        Pc = {**xs(f"{N}_cheo_ghe9_nem9", CT.NEM9, ve), **xs(f"{N}_cheo_nem9_ghe9", CT.GHE9, ve)}
        kq["cheo"] = cham("chéo gộp", Pc, lambda s: Pg if s in CT.NEM9 else Pn)
        pickle.dump(kq, open(H / "kq_sk" / ("trong_a8f.pkl" if N == "P8f" else f"trong_{N}{'' if ve else 'w'}.pkl"), "wb"))
