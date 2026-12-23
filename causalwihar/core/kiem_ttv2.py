"""Bước 1A-2: Kiểm TT_v2 (100% online, không mat_na_cu, không để sự kiện giả ở PAUSE khóa cứng EMPTY)
và so sánh các bộ đo EMPTY không cần LR (EMPTY-0, EMPTY-t35, EMPTY-ratio) với PT-0.
Có lưu cache dg từ loc_delta (thu_nhanh/cache_dg_p10l.pkl) để không phải chạy lại EM O(K^2).
Chạy từ Project_Cuoi_Ki/laptop:
    TN_LUOI=6L PYTHONPATH=.:../data/phuc_data/thi_nghiem:../data/phuc_data/thi_nghiem/thu_nhanh \
        ~/.venvs/pbl3/bin/python -W ignore ../data/phuc_data/thi_nghiem/thu_nhanh/kiem_ttv2.py
"""
import os
import pickle

import numpy as np
from sklearn.metrics import f1_score, precision_recall_fscore_support

os.environ.setdefault("TN_LUOI", "6L")

import bo_ct18 as CT
import kiem_online as KO
import tn8
import trong

H = KO.H
OUT_DIR = KO.OUT_DIR
K6 = KO.K6
CL10 = KO.CL10
DT6 = KO.DT6
DICH = KO.DICH
DT_IDX = KO.DT_IDX
SANG = KO.SANG


def empty_t35_preds(P):
    out = {}
    for s, p in P.items():
        pe = p[:, 8]
        out[s] = (trong.tbnq(pe, 60) > 0.35) & ~((p[:, DT_IDX].max(1) >= 0.5) | (pe < 0.15))
    return out


def empty_ratio_preds(P):
    out = {}
    for s, p in P.items():
        r_e = p[:, 8] / (p[:, [6, 7, 8, 9]].sum(1) + 1e-6)
        out[s] = (trong.tbnq(r_e, 60) > 0.5) & ~((p[:, DT_IDX].max(1) >= 0.5) | (r_e < 0.2))
    return out


def gop_online_v2(p10, ws, dg, pe, allow_empty_override=True):
    """TT_v2 (100% online, nhân quả từng window, không mat_na_cu):
    - dg[i] in (FALL, LIE_DOWN) -> nam = True
    - dg[i] in (SIT_DOWN, STAND_UP, BEND) -> nam = False
    - >= 3 window liên tiếp argmax(p10) == 2 (WALK) -> nam = False
    - pe thắng trên EMPTY (không bị nam đè); nếu pe liên tiếp >= 10 window (5 s) -> nam = False
    """
    n = len(p10)
    tt_cols = [CL10.index(c) for c in ("WALK", "STAND", "STILL", "DOWN")]
    dung_cols = [CL10.index(c) for c in ("WALK", "STAND", "STILL")]
    out = np.array([SANG[CL10[tt_cols[i]]] for i in p10[:, tt_cols].argmax(1)], object)
    kn = np.array([SANG[CL10[dung_cols[i]]] for i in p10[:, dung_cols].argmax(1)], object)

    am = p10.argmax(1)
    nam_arr = np.zeros(n, dtype=bool)
    nam = False
    walk_run = 0
    emp_run = 0
    for i in range(n):
        nam_arr[i] = nam  # trạng thái trước window i (nhân quả)
        if dg[i] in ("FALL", "LIE_DOWN"):
            nam = True
            walk_run = 0
            emp_run = 0
        elif dg[i] in ("SIT_DOWN", "STAND_UP", "BEND"):
            nam = False
            walk_run = 0
            emp_run = 0
        else:
            walk_run = walk_run + 1 if am[i] == 2 else 0
            emp_run = emp_run + 1 if pe[i] else 0
            if walk_run >= 3 or emp_run >= 10:
                nam = False

    is_act = np.isin(dg, list(DICH))
    yen = np.isin(out, ["DOWN", "KHAC", "WALK"]) & ~is_act
    out[yen] = np.where(nam_arr, "DOWN", kn)[yen]
    out[np.isin(dg, ["FALL", "LIE_DOWN"])] = dg[np.isin(dg, ["FALL", "LIE_DOWN"])]
    out[np.isin(dg, ["BEND", "SIT_DOWN", "STAND_UP"])] = "KHAC"
    if allow_empty_override:
        out[pe] = "EMPTY"
    else:
        out[pe & ~nam_arr] = "EMPTY"
    return out


def score_full(preds):
    yt, yp = [], []
    for s in CT.CT18:
        y = KO.Y6[s]
        m = y != None  # noqa: E711
        yt.append(y[m].astype(str))
        yp.append(preds[s][m].astype(str))
    yt, yp = np.concatenate(yt), np.concatenate(yp)
    f = f1_score(yt, yp, labels=K6, average=None)
    fp, fr, _, _ = precision_recall_fscore_support(yt == "FALL", yp == "FALL", average="binary", zero_division=0)
    down_to_emp = 100.0 * (yp[yt == "DOWN"] == "EMPTY").mean()
    emp_rec = 100.0 * (yp[yt == "EMPTY"] == "EMPTY").mean()
    return f, f.mean(), fp, fr, down_to_emp, emp_rec


def get_dgs(cache_key, P, use_cache=True):
    cf = OUT_DIR / "cache_dg_p10l.pkl"
    C_dg = pickle.load(open(cf, "rb")) if cf.exists() else {}
    if use_cache and cache_key in C_dg:
        return C_dg[cache_key]
    dg_w = {s: DT6[tn8.sang6(tn8.ve9(P[s])).argmax(1)] for s in CT.CT18}
    dg_0 = {s: KO.run_loc_delta(P[s], KO.R6[s]["df"]["win_start"].to_numpy(), KO.HINH13[s], tre=0, use_sau=False) for s in CT.CT18}
    dg_1 = {s: KO.run_loc_delta(P[s], KO.R6[s]["df"]["win_start"].to_numpy(), KO.HINH13[s], tre=1, use_sau=True) for s in CT.CT18}
    C_dg[cache_key] = {"W": dg_w, "E0": dg_0, "E1": dg_1}
    pickle.dump(C_dg, open(cf, "wb"))
    return C_dg[cache_key]


def run_suite(label, mo, key_prefix):
    print(f"\n==================== {label} (mo={mo}) ====================", flush=True)
    Pl = KO.load_p("P10Lct18", CT.CT18, mo=mo)
    Pg = KO.load_p("P10Lghe9", CT.GHE9, mo=mo)
    Pn = KO.load_p("P10Lnem9", CT.NEM9, mo=mo)
    Pc = {**KO.load_p("P10L_cheo_ghe9_nem9", CT.NEM9, mo=mo), **KO.load_p("P10L_cheo_nem9_ghe9", CT.GHE9, mo=mo)}

    for split, P, ptr_fn in [
        ("LOSO", Pl, lambda s: {x: Pl[x] for x in CT.CT18 if x != s}),
        ("CHEO", Pc, lambda s: Pg if s in CT.NEM9 else Pn),
    ]:
        print(f"--- {split} CT18 (TT_v2) ---", flush=True)
        # Raw window-only first (fast)
        pe_dict = {
            "PT-0": KO.pt0_preds(P, ptr_fn),
            "EMPTY-0": KO.empty0_preds(P),
            "EMPTY-t35": empty_t35_preds(P),
            "EMPTY-ratio": empty_ratio_preds(P),
        }
        # Report raw EMPTY F1 & DOWN->EMPTY before TT
        yt = np.concatenate([KO.Y6[s][KO.Y6[s] != None].astype(str) for s in CT.CT18])  # noqa: E711
        for en, pe in pe_dict.items():
            ep = np.concatenate([pe[s][KO.Y6[s] != None] for s in CT.CT18])  # noqa: E711
            ef = f1_score(yt == "EMPTY", ep)
            d2e = 100.0 * ep[yt == "DOWN"].mean()
            print(f"  [raw {en:11s}] EMPTY F1={ef:.3f} | prec={(yt[ep]=='EMPTY').mean():.3f} rec={ep[yt=='EMPTY'].mean():.3f} | DOWN->EMP={d2e:.2f}%", flush=True)

        dgs = get_dgs(f"{key_prefix}_{split}", P)
        for mname, dg in [("Online-W", dgs["W"]), ("Online-E tre=0", dgs["E0"]), ("Online-E tre=1", dgs["E1"])]:
            for en in ("PT-0", "EMPTY-t35", "EMPTY-ratio"):
                preds = {s: gop_online_v2(P[s], KO.R6[s]["df"]["win_start"].to_numpy(), dg[s], pe_dict[en][s]) for s in CT.CT18}
                f, mac, fp, fr, d2e, erec = score_full(preds)
                print(
                    f"  {mname:14s} + {en:11s} | " + " ".join(f"{c[:4]} {v:.3f}" for c, v in zip(K6, f))
                    + f" | mac {mac:.3f} | FALL P/R {fp:.2f}/{fr:.2f} | D->E {d2e:.1f}%",
                    flush=True,
                )


if __name__ == "__main__":
    run_suite("Ban gon P10L (XGB+CNN)", "xb", "xb")
    run_suite("Chi CNN P10L (c_esd)", "b", "b")
