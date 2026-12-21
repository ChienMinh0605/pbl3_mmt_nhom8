"""Stage 1 Evaluation:
  - A1: CD-CNN only (K=5, CL10->K6 sum + RAW argmax, w/o PTCM & BD-TCN)
        on LOSO Room-A, Cross-Location (Loc-A1 <-> Loc-A2), and Test-A (5 sessions).
  - A2: CausalWiHAR (Frozen BN — w/o Causal AdaBN, K=5, d=10s)
        on Cross-Location (Loc-A1 <-> Loc-A2), LOSO Room-A, and Test-A (5 sessions).
  - Room-B (Cross-Room, 13 sessions in data/raw/, strictly read-only):
        Zero-shot evaluation of locked final_ct18/causalwihar_ct18_bundle.pt for
        CausalWiHAR-Ens5 (d=10s & d=6s), -Ens3 (d=10s), -Single (K=1), A1, and A2.

Zero writes to data/raw/, kiem_cuoi/, laptop/, or models/.
"""
import os
import pickle
import time
from pathlib import Path

os.environ.setdefault("TN_LUOI", "6L")
os.environ.setdefault("TN8_EMPTY", "1")
os.environ.setdefault("TN8_FULL", "1")
os.environ.setdefault("TN8_HINH", "1")
os.environ.setdefault("TN8_WALK", "1")

import numpy as np
import pandas as pd
import torch
from sklearn.metrics import confusion_matrix, f1_score, precision_recall_fscore_support

import bo_ct18 as CT
import buoc2_sang_loc as B2
import buoc2b_full_ct18 as F18
import buoc2b_tinh_chinh as B2B
import buoc2d_fast_stage2 as D2F
import buoc2d_stage2 as D2S
import buoc5a_stage2_cl10_f1 as B5A
import buoc5b_screen_stage1_v5 as B5B
import cham_kiem_cuoi_causalwihar as KC
import dong_tac as DT
import doppler
import duongbao
import duongbao2
import features as F
import hinh13 as H13M
import kiem_online as KO
import luoi_lt
import phong_minh_9lop as PM
import thu_pa2_d12_h8_tcn as PA2
import tn
import tn6k
import tn8

OUT_DIR = tn.HERE / "thu_nhanh" / "final_ct18"
RAW_ROOT = tn.HERE.parent.parent / "raw"
ROOM_B_RELS = [
    "20261210_1343_dong-tac-2",
    "20261211_0857_dong-tac-3b",
    "20261211_1332_dong-tac-4",
    "20261211_1459_dong-tac-5",
    "20261211_2124_dong-tac-6",
    "20261212_2001_dong-tac-xao-1",
    "20261213_1459_dong-tac-xao-2",
    "20261213_1541_dong-tac-xao-3",
    "20261214_1620_dong-tac-b3-1",
    "20261214_1707_dong-tac-b3-2",
    "20261215_0917_dong-tac-b3-3",
    "20261215_1005_dong-tac-b3-4",
    "20261215_1510_dong-tac-b3-5",
]
K6 = KO.K6
R6 = KO.R6
R8 = B2.R8
Y6 = KO.Y6
HINH13 = KO.HINH13
ENV6L = B2.ENV6L
SPEC6L = B2.SPEC6L
DOP6L = B2.DOP6L
SEEDS_5 = (0, 1, 2, 3, 4)


def p10_to_k6_labels(p10_map, sids):
    return {s: np.array([K6[i] for i in (p10_map[s] @ B5A.M_10TO6_NP).argmax(1)], object) for s in sids}


def eval_dataset(tag, sids, preds, r_map, y6_map, show_cm=False):
    yt_l, yp_l, yt3_l, yp3_l = [], [], [], []
    bat = tong = nham = n_win = 0
    for s in sids:
        y = y6_map[s]
        r = r_map[s]
        ws = r["df"]["win_start"].to_numpy()
        m = y != None  # noqa: E711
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
    if show_cm:
        cm = confusion_matrix(yt, yp, labels=K6)
        print(f"  [CM] {tag}:", flush=True)
        print("    TRUE\\PRED " + " ".join(f"{c[:5]:>6s}" for c in K6), flush=True)
        for i, c in enumerate(K6):
            print(f"    {c[:9]:9s} " + " ".join(f"{cm[i, j]:6d}" for j in range(6)), flush=True)
    return dict(tag=tag, f=f_, p=p_, r=r_, mac=mac, d2e=d2e, emp_c=ec, bat=bat, tong=tong, nham=nham, fa_h=fa_h, hours=gio)


def predict_cdcnn_frozen(model, Xte_n):
    with torch.no_grad():
        xb = torch.from_numpy(np.ascontiguousarray(Xte_n, np.float32))
        return model(xb).softmax(1).numpy().astype(np.float32)


def load_bundle_and_cd():
    bundle = torch.load(OUT_DIR / "causalwihar_ct18_bundle.pt", weights_only=False)
    cd_models = {}
    for sd in SEEDS_5:
        d = torch.load(OUT_DIR / f"cd_cnn_ct18_sd{sd}.pt", weights_only=False)
        m = B5B.make_model_v5("D12_dil_wide", 34, 10)
        m.load_state_dict(d["state_dict"])
        m.eval()
        cd_models[sd] = (m, d["med"], d["sd"])
    return bundle, cd_models


def load_tcn_from_bundle(bundle, delay_s):
    out = []
    for td in bundle[f"d{delay_s}"]["tcn"]:
        m = D2F.CausalTCN_S2_BN(46, 40, 10, drop=0.0)
        m.load_state_dict(td["state_dict"])
        m.eval()
        out.append((m, td["mu_t"], td["sd_t"]))
    return out


def prep_room_b():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    cache_p = OUT_DIR / "room_b_prep6L.pkl"
    if cache_p.exists():
        print(f"Loading cached Room-B prep from {cache_p}", flush=True)
        return pickle.load(open(cache_p, "rb"))

    R0 = pickle.load(open(tn.HERE / "tn_prep6L_ct18.pkl", "rb"))
    cols = list(R0[CT.CT18[0]]["df"].columns[4:])
    data = {}

    for rel in ROOM_B_RELS:
        d = RAW_ROOT / rel
        assert (d / "csi.csv").exists(), f"Missing csi.csv in {d}"
        meta, boards, lab = F.load_session(d)
        sid = meta["session_id"]
        lab_p = str(d / "labels.csv")

        tt_seg = PM.doan_tu_the(lab_p)
        goc = tn6k.doan_goc(lab_p)
        t0_tt, t1_tt, v_tt = tt_seg
        tt8_seg = (t0_tt, t1_tt, np.array([DT.TT.get(x) for x in v_tt], dtype=object))

        _, df0 = F.action_windows(d, nhan_dong_tac=False, so_nguoi=(0, 1))
        df0 = df0[df0["valid"] == 1].dropna(subset=cols)[["session_id", "win_start", "win_end", "n_people"] + cols].reset_index(drop=True)
        dn = luoi_lt.moi_window(d, df0["win_start"].to_numpy(), cols)
        df = pd.concat([df0, dn], ignore_index=True)
        o = np.argsort(df["win_start"].to_numpy(), kind="stable")
        df = df.iloc[o].reset_index(drop=True)
        moi = (np.arange(len(o)) >= len(df0))[o]

        tt, amp, _ = boards["RX1"]
        ws = df["win_start"].to_numpy()
        env_a = duongbao.env_cua(tt, amp, ws)
        spec_a = duongbao2.spec_cua(tt, amp, ws)
        dop_a = doppler.dop_cua(tt, amp, ws, "nhom")
        h13 = H13M.hinh_tinh(tt, amp)
        assert np.isfinite(h13[1]).all(), f"Non-finite hinh13 in {sid}"

        X34 = KC.build_sicsi_from_arrays(env_a, spec_a, dop_a)
        assert np.isfinite(X34).all(), f"Non-finite X34 in {sid}"

        act = DT.doc_act(lab, None)
        raw_acts = set(lab[lab["event"] == "ACTION"]["value"].astype(str))
        unknown_acts = raw_acts - set(DT.DONG_TAC)
        assert not unknown_acts, f"Unknown ACTION labels in {sid}: {unknown_acts}"

        r = {"df": df, "act": act, "tt": tt_seg, "tt8": tt8_seg, "goc": goc, "moi": moi}
        y6 = tn6k.nhan6k(r)
        cnt = {c: int((y6 == c).sum()) for c in K6}
        print(
            f"  [PREP Room-B] {sid} | wins={len(df)} (moi={int(moi.sum())}) | K6={cnt} | None={int((y6 == None).sum())}",  # noqa: E711
            flush=True,
        )
        data[sid] = {
            "sid": sid,
            "r": r,
            "y6": y6,
            "env": env_a,
            "spec": spec_a,
            "dop_nhom": dop_a,
            "hinh13": h13,
            "X34": X34,
        }

    tmp_p = cache_p.with_suffix(".tmp")
    with open(tmp_p, "wb") as f:
        pickle.dump(data, f)
    tmp_p.rename(cache_p)
    print(f"Saved Room-B prep cache -> {cache_p}", flush=True)
    return data


def register_sessions(dmap):
    for s, info in dmap.items():
        R6[s] = info["r"]
        ENV6L[s] = info["env"]
        SPEC6L[s] = info["spec"]
        DOP6L[s] = info["dop_nhom"]
        HINH13[s] = info["hinh13"]


def run_frozen_cdcnn_adabn_tcn_eval_on_ext(tag, sids, ext_data, cd_models, bundle, delay_s, use_adabn, show_cm=False, per_ses=False, seed_n=5):
    seeds = tuple(range(seed_n))
    P_cd_per = {}
    for sd in seeds:
        m, med, std = cd_models[sd]
        P_cd_per[sd] = {}
        for s in sids:
            Xn = ((ext_data[s]["X34"] - med) / std).astype(np.float32)
            P_cd_per[sd][s] = KC.predict_cdcnn_adabn(m, Xn, 64, 0.05) if use_adabn else predict_cdcnn_frozen(m, Xn)
    P_cd = {s: np.mean([P_cd_per[sd][s] for sd in seeds], 0) for s in sids}
    kin_map = {s: D2S.compute_session_kinematics(s) for s in sids}
    X_ext = KC.build_holdout_feats(sids, P_cd, bundle[f"d{delay_s}"]["clf_ptcm"], delay_s, kin_map)
    tcn_list = load_tcn_from_bundle(bundle, delay_s)[:seed_n]
    P_out = {}
    for s in sids:
        P_out[s] = np.mean([B5A.predict_s2v5_6("causal", m, mt, st, X_ext[s], delay_s, use_adabn) for m, mt, st in tcn_list], 0)
    pr = {s: np.array([K6[i] for i in P_out[s].argmax(1)], object) for s in sids}
    r_map = {s: ext_data[s]["r"] for s in sids}
    y_map = {s: ext_data[s]["y6"] for s in sids}
    res = eval_dataset(tag, sids, pr, r_map, y_map, show_cm=show_cm)
    if per_ses:
        print(f"  [PER-SESSION] {tag}:", flush=True)
        for s in sids:
            eval_dataset(f"    {s[:20]}", [s], pr, r_map, y_map)
    return res, P_cd, P_out


def main():
    torch.set_num_threads(6)
    t_all = time.time()
    summary = {"rows": []}

    bundle, cd_models = load_bundle_and_cd()

    # Register & prep Test-A (5 sessions) and Room-B (13 sessions)
    print("\n=== PREP: Test-A (5 sessions) & Room-B (13 sessions, read-only) ===", flush=True)
    hdata = KC.prep_holdout_5()
    rbdata = prep_room_b()
    ta_sids = sorted(hdata.keys())
    rb_sids = sorted(rbdata.keys())
    register_sessions(hdata)
    register_sessions(rbdata)

    r_rooma = {s: R6[s] for s in CT.CT18}
    y_rooma = {s: Y6[s] for s in CT.CT18}
    kin_rooma = {s: D2S.compute_session_kinematics(s) for s in CT.CT18}
    y10_map = {}
    for s in CT.CT18:
        y10_raw = tn8.nhan8(R8[s])
        y6_raw = Y6[s]
        yi = np.full(len(y10_raw), -100, dtype=np.int64)
        for i in range(len(y10_raw)):
            if y10_raw[i] is not None and y6_raw[i] is not None:
                yi[i] = B5A.CL10_TO_IDX[str(y10_raw[i])]
        y10_map[s] = yi

    # ------------------------------------------------------------------ A1: CD-CNN only (K=5, Causal AdaBN)
    print("\n=== ABLATION A1: CD-CNN only (K=5, Causal AdaBN, w/o PTCM & BD-TCN) ===", flush=True)
    Pl_a, _, _, Pc_a = F18.load_weighted_combo([("D12_dil_wide_adabn", SEEDS_5, 1.0)])
    summary["rows"].append(eval_dataset("A1 CD-CNN only | LOSO Room-A", CT.CT18, p10_to_k6_labels(Pl_a, CT.CT18), r_rooma, y_rooma))
    summary["rows"].append(eval_dataset("A1 CD-CNN only | Cross-Loc A1<->A2", CT.CT18, p10_to_k6_labels(Pc_a, CT.CT18), r_rooma, y_rooma))

    # A1 on Test-A
    P_ta_cd = {}
    for sd in SEEDS_5:
        m, med, std = cd_models[sd]
        for s in ta_sids:
            p = KC.predict_cdcnn_adabn(m, ((hdata[s]["X34"] - med) / std).astype(np.float32), 64, 0.05)
            P_ta_cd[s] = p if sd == 0 else (P_ta_cd[s] + p)
    P_ta_cd = {s: P_ta_cd[s] / 5.0 for s in ta_sids}
    summary["rows"].append(
        eval_dataset(
            "A1 CD-CNN only | Test-A (5s)",
            ta_sids,
            p10_to_k6_labels(P_ta_cd, ta_sids),
            {s: hdata[s]["r"] for s in ta_sids},
            {s: hdata[s]["y6"] for s in ta_sids},
        )
    )

    # ------------------------------------------------------------------ A2: Frozen BN (w/o Causal AdaBN, K=5, d=10s)
    print("\n=== ABLATION A2: CausalWiHAR Frozen BN (w/o Causal AdaBN, K=5, d=10s) ===", flush=True)
    Pl_f, Pg_f, Pn_f, Pc_f = F18.load_weighted_combo([("D12_dil_wide", SEEDS_5, 1.0)])
    # Also show Frozen CD-CNN only for completeness
    summary["rows"].append(eval_dataset("A2a CD-CNN Frozen | Cross-Loc", CT.CT18, p10_to_k6_labels(Pc_f, CT.CT18), r_rooma, y_rooma))

    # A2 Cross-Location
    t0 = time.time()
    (Xg, Xn, Xte), _ = PA2.build_h8_and_features("CHEO", False, Pl_f, Pg_f, Pn_f, Pc_f, 10, kin_rooma)
    P_list = [{} for _ in SEEDS_5]
    for tr_ds, te_ds, Xm in [(CT.GHE9, CT.NEM9, Xg), (CT.NEM9, CT.GHE9, Xn)]:
        Xl, yl = [Xm[x] for x in tr_ds], [y10_map[x] for x in tr_ds]
        for si, sd in enumerate(SEEDS_5):
            m, mt, st = PA2.fit_tcn46_fold(Xl, yl, sd, 10, crops_per_ses=4)
            for te in te_ds:
                P_list[si][te] = B5A.predict_s2v5_6("causal", m, mt, st, Xte[te], 10, adabn=False)
    P_a2_cl = {s: np.mean([P_list[si][s] for si in range(5)], 0) for s in CT.CT18}
    pr_a2_cl = {s: np.array([K6[i] for i in P_a2_cl[s].argmax(1)], object) for s in CT.CT18}
    summary["rows"].append(eval_dataset("A2 Frozen BN | Cross-Loc (d=10s)", CT.CT18, pr_a2_cl, r_rooma, y_rooma))
    print(f"    (Cross-Location A2 took {time.time()-t0:.1f}s)", flush=True)
    B2B.check_temp_safe()

    # A2 LOSO Room-A
    t0 = time.time()
    Xte_l, _ = PA2.build_h8_and_features("LOSO", False, Pl_f, Pg_f, Pn_f, Pc_f, 10, kin_rooma)
    P_list_l = [{} for _ in SEEDS_5]
    for fi, te in enumerate(CT.CT18):
        tr_ds = [x for x in CT.CT18 if x != te]
        Xl, yl = [Xte_l[x] for x in tr_ds], [y10_map[x] for x in tr_ds]
        for si, sd in enumerate(SEEDS_5):
            m, mt, st = PA2.fit_tcn46_fold(Xl, yl, sd, 10, crops_per_ses=2)
            P_list_l[si][te] = B5A.predict_s2v5_6("causal", m, mt, st, Xte_l[te], 10, adabn=False)
        if (fi + 1) % 6 == 0:
            print(f"    [A2 LOSO] {fi+1}/18 ({time.time()-t0:.1f}s)", flush=True)
            B2B.check_temp_safe()
    P_a2_lo = {s: np.mean([P_list_l[si][s] for si in range(5)], 0) for s in CT.CT18}
    pr_a2_lo = {s: np.array([K6[i] for i in P_a2_lo[s].argmax(1)], object) for s in CT.CT18}
    summary["rows"].append(eval_dataset("A2 Frozen BN | LOSO Room-A (d=10s)", CT.CT18, pr_a2_lo, r_rooma, y_rooma))
    print(f"    (LOSO A2 took {time.time()-t0:.1f}s)", flush=True)

    # A2 on Test-A (pure frozen BN from locked bundle)
    r_ta_a2, _, _ = run_frozen_cdcnn_adabn_tcn_eval_on_ext(
        "A2 Frozen BN | Test-A (5s, d=10s)", ta_sids, hdata, cd_models, bundle, 10, use_adabn=False
    )
    summary["rows"].append(r_ta_a2)

    # ------------------------------------------------------------------ LEVEL 3: Room-B (13 sessions, zero-shot)
    print("\n=== LEVEL 3: Cross-Room ZERO-SHOT (Room-A -> Room-B, 13 sessions) ===", flush=True)
    r_rb5, P_rb_cd, _ = run_frozen_cdcnn_adabn_tcn_eval_on_ext(
        "CausalWiHAR-Ens5 d=10s | Room-B", rb_sids, rbdata, cd_models, bundle, 10, use_adabn=True, show_cm=True, per_ses=True, seed_n=5
    )
    summary["rows"].append(r_rb5)
    summary["rows"].append(
        eval_dataset(
            "A1 CD-CNN only | Room-B (13s)",
            rb_sids,
            p10_to_k6_labels(P_rb_cd, rb_sids),
            {s: rbdata[s]["r"] for s in rb_sids},
            {s: rbdata[s]["y6"] for s in rb_sids},
        )
    )
    r_rb_a2, _, _ = run_frozen_cdcnn_adabn_tcn_eval_on_ext(
        "A2 Frozen BN d=10s | Room-B", rb_sids, rbdata, cd_models, bundle, 10, use_adabn=False, seed_n=5
    )
    summary["rows"].append(r_rb_a2)
    r_rb3, _, _ = run_frozen_cdcnn_adabn_tcn_eval_on_ext(
        "CausalWiHAR-Ens3 d=10s | Room-B", rb_sids, rbdata, cd_models, bundle, 10, use_adabn=True, seed_n=3
    )
    summary["rows"].append(r_rb3)
    r_rb1, _, _ = run_frozen_cdcnn_adabn_tcn_eval_on_ext(
        "CausalWiHAR-Single(sd0) | Room-B", rb_sids, rbdata, cd_models, bundle, 10, use_adabn=True, seed_n=1
    )
    summary["rows"].append(r_rb1)
    r_rb5_6, _, _ = run_frozen_cdcnn_adabn_tcn_eval_on_ext(
        "CausalWiHAR-Ens5 d=6s | Room-B", rb_sids, rbdata, cd_models, bundle, 6, use_adabn=True, seed_n=5
    )
    summary["rows"].append(r_rb5_6)

    out_p = OUT_DIR / "chang1_summary.pkl"
    with open(out_p, "wb") as f:
        pickle.dump(summary, f)
    print(f"\n[ALL DONE] Stage 1 finished in {time.time()-t_all:.1f}s -> {out_p}", flush=True)


if __name__ == "__main__":
    main()
