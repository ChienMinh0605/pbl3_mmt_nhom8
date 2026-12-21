"""Shared data loader, metrics evaluator, and utilities for Stage 2 baselines (B1-B4).
Strictly read-only on Room-A, Test-A (kiem_cuoi/), and Room-B (data/raw/).
"""
import os
import pickle
from pathlib import Path

os.environ.setdefault("TN_LUOI", "6L")
os.environ.setdefault("TN8_EMPTY", "1")
os.environ.setdefault("TN8_FULL", "1")
os.environ.setdefault("TN8_HINH", "1")
os.environ.setdefault("TN8_WALK", "1")

import numpy as np
from sklearn.metrics import confusion_matrix, f1_score, precision_recall_fscore_support

import bo_ct18 as CT
import buoc2_sang_loc as B2
import buoc2b_tinh_chinh as B2B
import cham_kiem_cuoi_causalwihar as KC
import kiem_online as KO
import tn

OUT_DIR = tn.HERE / "baselines"
FINAL_DIR = tn.HERE / "thu_nhanh" / "final_ct18"
K6 = KO.K6
K6_TO_IDX = {c: i for i, c in enumerate(K6)}


def build_x19(env_a, spec_a, dop_a):
    X19 = np.concatenate(
        [
            KC.nap_arr(env_a, "env"),
            KC.nap_arr(spec_a, "spec"),
            KC.nap_arr(dop_a, "dop_nhom"),
        ],
        axis=1,
    ).astype(np.float32)
    return np.nan_to_num(X19, nan=0.0, posinf=0.0, neginf=0.0)


def load_all_datasets():
    """Returns dict containing Room-A (Loc-A1, Loc-A2), Test-A (5s), and Room-B (13s)."""
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    hdata = pickle.load(open(FINAL_DIR / "kiem_cuoi_prep6L.pkl", "rb"))
    rbdata = pickle.load(open(FINAL_DIR / "room_b_prep6L.pkl", "rb"))

    loc_a1 = list(CT.GHE9)
    loc_a2 = list(CT.NEM9)
    room_a = list(CT.CT18)
    test_a = sorted(hdata.keys())
    room_b = sorted(rbdata.keys())

    r_map, y6_map, env_map, spec_map, dop_map, hinh_map, x19_map, x34_map = {}, {}, {}, {}, {}, {}, {}, {}

    for s in room_a:
        r_map[s] = KO.R6[s]
        y6_map[s] = KO.Y6[s]
        env_map[s] = B2.ENV6L[s]
        spec_map[s] = B2.SPEC6L[s]
        dop_map[s] = B2.DOP6L[s]
        hinh_map[s] = KO.HINH13[s]
        x19_map[s] = build_x19(env_map[s], spec_map[s], dop_map[s])
        x34_map[s] = KC.build_sicsi_from_arrays(env_map[s], spec_map[s], dop_map[s])

    for dmap in (hdata, rbdata):
        for s, info in dmap.items():
            r_map[s] = info["r"]
            y6_map[s] = info["y6"]
            env_map[s] = info["env"]
            spec_map[s] = info["spec"]
            dop_map[s] = info["dop_nhom"]
            hinh_map[s] = info["hinh13"]
            x19_map[s] = build_x19(env_map[s], spec_map[s], dop_map[s])
            x34_map[s] = info["X34"]

    return dict(
        loc_a1=loc_a1,
        loc_a2=loc_a2,
        room_a=room_a,
        test_a=test_a,
        room_b=room_b,
        r_map=r_map,
        y6_map=y6_map,
        env_map=env_map,
        spec_map=spec_map,
        dop_map=dop_map,
        hinh_map=hinh_map,
        x19_map=x19_map,
        x34_map=x34_map,
    )


def eval_k6(tag, sids, preds, r_map, y6_map, mask_map=None, show_cm=False, binary_fall=False):
    yt_l, yp_l, yt3_l, yp3_l = [], [], [], []
    bat = tong = nham = n_win = 0
    for s in sids:
        y = y6_map[s]
        r = r_map[s]
        ws = r["df"]["win_start"].to_numpy()
        m = y != None  # noqa: E711
        if mask_map is not None and s in mask_map:
            m = m & mask_map[s]
        if not m.any():
            continue
        ya = y[m].astype(str)
        pa = preds[s][m].astype(str)
        yt_l.append(ya)
        yp_l.append(pa)
        n_win += len(ya)

        t0, t1, gv = r["goc"]
        k = np.searchsorted(t0, ws, "right") - 1
        k_safe = np.maximum(k, 0)
        hc = (k >= 0) & (gv[k_safe] == "STILL") & ((t1 - t0)[k_safe] >= 50)
        gan = np.zeros(len(ws), bool)
        for e in np.where(gv == "EMPTY")[0]:
            gan |= ((ws >= t0[e]) & (ws < t0[e] + 20)) | ((ws >= t1[e]) & (ws < t1[e] + 20))
        m3 = m & ~hc & ~gan
        if m3.any():
            yt3_l.append(y[m3] == "EMPTY")
            yp3_l.append(preds[s][m3] == "EMPTY")

        i = 0
        while i < len(pa):
            j = i
            while j < len(pa) and (pa[j] == "FALL") == (pa[i] == "FALL"):
                j += 1
            if pa[i] == "FALL" and not (ya[i:j] == "FALL").any():
                nham += 1
            i = j
        i = 0
        while i < len(ya):
            j = i
            while j < len(ya) and ya[j] == ya[i]:
                j += 1
            if ya[i] == "FALL":
                tong += 1
                bat += int((pa[i:j] == "FALL").any())
            i = j

    yt, yp = np.concatenate(yt_l), np.concatenate(yp_l)
    p_, r_, f_, _ = precision_recall_fscore_support(yt, yp, labels=K6, zero_division=0)
    mac = float(f_.mean())
    d2e = 100.0 * float((yp[yt == "DOWN"] == "EMPTY").mean()) if (yt == "DOWN").any() else 0.0
    ec = float(f1_score(np.concatenate(yt3_l), np.concatenate(yp3_l), zero_division=0)) if yt3_l else 0.0
    gio = n_win * 0.5 / 3600.0
    fa_h = nham / max(gio, 1e-6)
    print(
        f"  {tag:36s} | " + " ".join(f"{c[:4]} {v:.3f}" for c, v in zip(K6, f_))
        + f" | mac {mac:.3f} | D->E {d2e:.1f}% | EMP(c) {ec:.3f} | FALL {bat}/{tong} nhầm {nham} ({fa_h:.1f}/h)",
        flush=True,
    )
    print(
        f"    PR {tag:33s} : FALL P={p_[0]:.3f} R={r_[0]:.3f} F={f_[0]:.3f} | LIE P={p_[1]:.3f} R={r_[1]:.3f} F={f_[1]:.3f}",
        flush=True,
    )
    if binary_fall:
        yb = (yt == "FALL").astype(int)
        pb = (yp == "FALL").astype(int)
        bp, br, bf, _ = precision_recall_fscore_support(yb, pb, average="binary", zero_division=0)
        print(f"    BIN-FALL {tag:27s} : P={bp:.3f} R={br:.3f} F1={bf:.3f} | {bat}/{tong} FA={fa_h:.1f}/h", flush=True)
    if show_cm:
        cm = confusion_matrix(yt, yp, labels=K6)
        print(f"  [CM] {tag}:", flush=True)
        print("    TRUE\\PRED " + " ".join(f"{c[:5]:>6s}" for c in K6), flush=True)
        for i, c in enumerate(K6):
            print(f"    {c[:9]:9s} " + " ".join(f"{cm[i, j]:6d}" for j in range(6)), flush=True)
    return dict(tag=tag, f=f_, p=p_, r=r_, mac=mac, d2e=d2e, emp_c=ec, bat=bat, tong=tong, nham=nham, fa_h=fa_h, hours=gio)


def save_result(name, obj):
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    p = OUT_DIR / f"results_{name}.pkl"
    tmp = p.with_suffix(".tmp")
    with open(tmp, "wb") as f:
        pickle.dump(obj, f)
    tmp.rename(p)
    print(f"Saved -> {p}", flush=True)


def temp_guard():
    B2B.check_temp_safe()
