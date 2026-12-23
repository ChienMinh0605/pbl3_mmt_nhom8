"""Bước 1A: Đo mốc đánh giá ONLINE thật (không rò rỉ mat_na_cu, tre=0 vs tre=1, EMPTY-0 vs PT-0)
trên xác suất P10L* đã lưu (TN_LUOI=6L, không train lại).
Chạy từ Project_Cuoi_Ki/laptop:
    TN_LUOI=6L PYTHONPATH=.:../data/phuc_data/thi_nghiem ~/.venvs/pbl3/bin/python ../data/phuc_data/thi_nghiem/thu_nhanh/kiem_online.py
"""
import os
import pickle
import sys
from pathlib import Path

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import f1_score, precision_recall_fscore_support
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

os.environ.setdefault("TN_LUOI", "6L")

import bo_ct18 as CT
import cham6k as C
import gop6
import tn
import tn6k
import tn8
import trong
from tu_the import loc_delta, su_kien

H = tn.HERE
OUT_DIR = H / "thu_nhanh"
OUT_DIR.mkdir(exist_ok=True)
K6 = ["FALL", "LIE_DOWN", "DOWN", "WALK", "EMPTY", "KHAC"]
DT6 = np.array(["FALL", "LIE_DOWN", "NONE", "BEND", "SIT_DOWN", "STAND_UP"])
DICH = gop6.DICH
DT_IDX = [0, 1, 3, 4, 5]  # FALL, LIE_DOWN, BEND, SIT_DOWN, STAND_UP in CL10
SANG = gop6.SANG
CL10 = list(tn8.CL10)
HINH13 = pickle.load(open(H / "hinh13.pkl", "rb"))
R6 = C.R6
Y6 = {s: tn6k.nhan6k(R6[s]) for s in CT.CT18}


def load_p(thu, ds, mo="xb", seeds=(0, 1, 2)):
    A, B = (pickle.load(open(H / thu / f"{t}.pkl", "rb")) for t in ("x_env_spec", "c_esd"))
    A, B = A.get("P", A), B.get("P", B)
    out = {}
    for s in ds:
        out[s] = np.mean([np.mean([D_[(k, s)] for D_, c in ((A, "x"), (B, "b")) if c in mo], 0) for k in seeds], 0)
    return out


def tu_the_sau_full(p6, p10, ws):
    """Tư thế sau sự kiện trực tiếp từ toàn bộ lưới 6L (KHÔNG qua mat_na_cu / wsR)."""
    ev = su_kien(p6, ws)
    p9 = tn8.ve9(p10)
    pr = p9[:, [2, 6, 7]]  # ACTIVE (=WALK+STAND), STILL, DOWN
    out = []
    for k, e in enumerate(ev):
        a = ws[e[-1]] + 3.0
        b = min(a + 10.0, ws[ev[k + 1][0]] if k + 1 < len(ev) else np.inf)
        m = (ws >= a) & (ws + 3.0 <= b)
        if m.any():
            v = pr[m].mean(0)
            s = v.sum()
            out.append(None if s <= 1e-12 else v / s)
        else:
            out.append(None)
    return out


def chuoi_tu_the_full(ws, dg):
    """Nhân quả trên toàn bộ lưới 6L (KHÔNG lọc mat_na_cu)."""
    het, moi = [], []
    for i in range(len(dg)):
        if dg[i] in DICH and (i + 1 == len(dg) or dg[i + 1] != dg[i]):
            het.append(ws[i])
            moi.append(DICH[dg[i]])
    if not het:
        return np.full(len(ws), "D", object)
    k = np.searchsorted(np.array(het), ws, "left") - 1
    return np.where(k >= 0, np.array(["D"] + moi, object)[k + 1], "D")


def pt0_preds(P, Ptr_fn):
    """PT-0 (chỉ log 10 xác suất A10, không đặc trưng thở, không PT-3)."""
    out = {}
    for s, p in P.items():
        Q = Ptr_fn(s)
        Xt = np.vstack([np.log(np.maximum(q, 1e-6))[Y6[x] != None] for x, q in Q.items()])  # noqa: E711
        yt = np.concatenate([Y6[x][Y6[x] != None] == "EMPTY" for x in Q])  # noqa: E711
        clf = make_pipeline(StandardScaler(), LogisticRegression(max_iter=3000, class_weight="balanced")).fit(Xt, yt)
        p5 = clf.predict_proba(np.log(np.maximum(p, 1e-6)))[:, 1]
        out[s] = (trong.tbnq(p5, 60) > 0.5) & ~((p[:, DT_IDX].max(1) >= 0.5) | (p5 < 0.2))
    return out


def empty0_preds(P):
    """EMPTY-0: không cần LR, chỉ dùng trực tiếp cột P(EMPTY) (cột 8) của A10."""
    out = {}
    for s, p in P.items():
        pe = p[:, 8]
        out[s] = (trong.tbnq(pe, 60) > 0.5) & ~((p[:, DT_IDX].max(1) >= 0.5) | (pe < 0.2))
    return out


def gop_online(p10, ws, dg, pe):
    """Gộp 6 lớp + TT hoàn toàn online trên toàn lưới 6L (KHÔNG mat_na_cu)."""
    dt_cols = [i for i, c in enumerate(CL10) if c != "EMPTY"]
    tt_cols = [CL10.index(c) for c in ("WALK", "STAND", "STILL", "DOWN")]
    dung_cols = [CL10.index(c) for c in ("WALK", "STAND", "STILL")]
    out = np.array([SANG[CL10[tt_cols[i]]] for i in p10[:, tt_cols].argmax(1)], object)
    out[np.isin(dg, ["FALL", "LIE_DOWN"])] = dg[np.isin(dg, ["FALL", "LIE_DOWN"])]
    out[np.isin(dg, ["BEND", "SIT_DOWN", "STAND_UP"])] = "KHAC"
    out[pe] = "EMPTY"
    nam = chuoi_tu_the_full(ws, dg) == "N"
    kn = np.array([SANG[CL10[dung_cols[i]]] for i in p10[:, dung_cols].argmax(1)], object)
    yen = np.isin(out, ["DOWN", "KHAC", "WALK"]) & ~np.isin(dg, list(DICH))
    out[yen] = np.where(nam, "DOWN", kn)[yen]
    out[(out == "EMPTY") & nam] = "DOWN"
    return out


def run_loc_delta(p10, ws, hinh, tre=1, use_sau=True):
    p6 = tn8.sang6(tn8.ve9(p10))
    sau = tu_the_sau_full(p6, p10, ws) if use_sau else None
    lp = loc_delta(p6, ws, hinh, online=True, tre=tre, giu_nga=0.5, sau=sau)
    return DT6[lp.argmax(1)]


def score_6(preds):
    yt, yp = [], []
    for s in CT.CT18:
        y = Y6[s]
        m = y != None  # noqa: E711
        yt.append(y[m].astype(str))
        yp.append(preds[s][m].astype(str))
    yt, yp = np.concatenate(yt), np.concatenate(yp)
    f = f1_score(yt, yp, labels=K6, average=None)
    fp, fr, ff, _ = precision_recall_fscore_support(yt == "FALL", yp == "FALL", average="binary", zero_division=0)
    return f, f.mean(), (fp, fr, ff)


def count_false_fl(dgs):
    """Đếm số window và sự kiện FALL/LIE_DOWN giả trong PAUSE (moi) và EMPTY gốc."""
    w_pause = w_empty = e_pause = e_empty = 0
    for s in CT.CT18:
        dg = dgs[s]
        moi = R6[s]["moi"]
        y = Y6[s]
        emp = (y == "EMPTY")
        fl = np.isin(dg, ["FALL", "LIE_DOWN"])
        w_pause += int((fl & moi).sum())
        w_empty += int((fl & emp).sum())
        # count contiguous runs starting inside moi / emp
        i = 0
        while i < len(fl):
            if fl[i]:
                j = i
                while j + 1 < len(fl) and fl[j + 1]:
                    j += 1
                if moi[i:j + 1].any():
                    e_pause += 1
                if emp[i:j + 1].any():
                    e_empty += 1
                i = j + 1
            else:
                i += 1
    return w_pause, e_pause, w_empty, e_empty


def fmt_row(tag, f, macro, frf):
    p, r, ff = frf
    return (f"{tag:34s} | " + " ".join(f"{c[:4]} {v:.3f}" for c, v in zip(K6, f))
            + f" | macro {macro:.3f} | FALL P/R {p:.3f}/{r:.3f}")


def eval_suite(label, mo, h8_loso_file=None, h8_cheo_files=None):
    print(f"\n==================== {label} (mo={mo}) ====================", flush=True)
    Pl = load_p("P10Lct18", CT.CT18, mo=mo)
    Pg = load_p("P10Lghe9", CT.GHE9, mo=mo)
    Pn = load_p("P10Lnem9", CT.NEM9, mo=mo)
    Pc = {**load_p("P10L_cheo_ghe9_nem9", CT.NEM9, mo=mo), **load_p("P10L_cheo_nem9_ghe9", CT.GHE9, mo=mo)}

    pe_pt0_l = pt0_preds(Pl, lambda s: {x: Pl[x] for x in CT.CT18 if x != s})
    pe_pt0_c = pt0_preds(Pc, lambda s: Pg if s in CT.NEM9 else Pn)
    pe_e0_l = empty0_preds(Pl)
    pe_e0_c = empty0_preds(Pc)

    for split, P, pe_pt0, pe_e0, h8f in [
        ("LOSO", Pl, pe_pt0_l, pe_e0_l, h8_loso_file),
        ("CHEO", Pc, pe_pt0_c, pe_e0_c, h8_cheo_files),
    ]:
        print(f"--- {split} CT18 ---", flush=True)
        # 1. Original gop6 with mat_na_cu + H8
        if h8f is not None:
            if isinstance(h8f, str):
                H8 = pickle.load(open(H / "kq_sk" / h8f, "rb"))["H8 ngã nửa"]
            else:
                H8 = {**pickle.load(open(H / "kq_sk" / h8f[0], "rb"))["H8 ngã nửa"],
                      **pickle.load(open(H / "kq_sk" / h8f[1], "rb"))["H8 ngã nửa"]}
            pr_goc = {s: gop6.gop(s, P[s], H8[s], pe_pt0[s], chuoi=True) for s in CT.CT18}
            print(fmt_row("1. Goc (mat_na_cu+H8+PT-0)", *score_6(pr_goc)), flush=True)

        # 2. Online-E tre=1 (no mat_na_cu, uses sau_full, tre=1)
        dg1 = {s: run_loc_delta(P[s], R6[s]["df"]["win_start"].to_numpy(), HINH13[s], tre=1, use_sau=True) for s in CT.CT18}
        pr_2a = {s: gop_online(P[s], R6[s]["df"]["win_start"].to_numpy(), dg1[s], pe_pt0[s]) for s in CT.CT18}
        pr_2b = {s: gop_online(P[s], R6[s]["df"]["win_start"].to_numpy(), dg1[s], pe_e0[s]) for s in CT.CT18}
        print(fmt_row("2a. Online-E tre=1 + PT-0", *score_6(pr_2a)), flush=True)
        print(fmt_row("2b. Online-E tre=1 + EMPTY-0", *score_6(pr_2b)), flush=True)

        # 3. Online-E tre=0 (strictly causal, no future event k+1, sau=None)
        dg0 = {s: run_loc_delta(P[s], R6[s]["df"]["win_start"].to_numpy(), HINH13[s], tre=0, use_sau=False) for s in CT.CT18}
        pr_3a = {s: gop_online(P[s], R6[s]["df"]["win_start"].to_numpy(), dg0[s], pe_pt0[s]) for s in CT.CT18}
        pr_3b = {s: gop_online(P[s], R6[s]["df"]["win_start"].to_numpy(), dg0[s], pe_e0[s]) for s in CT.CT18}
        print(fmt_row("3a. Online-E tre=0 + PT-0", *score_6(pr_3a)), flush=True)
        print(fmt_row("3b. Online-E tre=0 + EMPTY-0", *score_6(pr_3b)), flush=True)

        # 4. Online-W (no H8/loc_delta, raw window argmax + TT + EMPTY-0 / PT-0)
        dgw = {s: DT6[tn8.sang6(tn8.ve9(P[s])).argmax(1)] for s in CT.CT18}
        pr_4a = {s: gop_online(P[s], R6[s]["df"]["win_start"].to_numpy(), dgw[s], pe_pt0[s]) for s in CT.CT18}
        pr_4b = {s: gop_online(P[s], R6[s]["df"]["win_start"].to_numpy(), dgw[s], pe_e0[s]) for s in CT.CT18}
        print(fmt_row("4a. Online-W (no H8) + PT-0", *score_6(pr_4a)), flush=True)
        print(fmt_row("4b. Online-W (no H8) + EMPTY-0", *score_6(pr_4b)), flush=True)

        # Check false FALL/LIE_DOWN in PAUSE and EMPTY that mat_na_cu used to hide
        for nm, d in [("tre=1", dg1), ("tre=0", dg0), ("win-W", dgw)]:
            wp, ep, we, ee = count_false_fl(d)
            print(f"    [False F/L in {nm}] PAUSE(moi): {wp} win / {ep} ev | EMPTY: {we} win / {ee} ev", flush=True)


if __name__ == "__main__":
    eval_suite("Ban gon P10L (XGB+CNN)", "xb", "a10L_loso.pkl", ("a10L_cheo_ghe9_nem9.pkl", "a10L_cheo_nem9_ghe9.pkl"))
    eval_suite("Chi CNN P10L (c_esd)", "b", "a10L_b_loso.pkl", ("a10L_b_cheo_ghe9_nem9.pkl", "a10L_b_cheo_nem9_ghe9.pkl"))
