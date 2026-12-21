"""Single final holdout evaluation of locked CausalWiHAR on all 5 sessions in ../kiem_cuoi/.
- Strictly read-only on ../kiem_cuoi/ (maps PICK_UP -> BEND in-RAM only; zero files written inside kiem_cuoi/).
- Step 1: Mandatory causality self-test (max|diff| == 0.0) + exact preprocessing parity assert against CT18.
- Step 2: Train final locked CausalWiHAR on ALL 18 CT18 sessions (zero hyperparameter tuning):
    * Block 1: CD-CNN (D12_dil_wide, dom34/SI-CSI, 5 seeds 0..4) saved to final_ct18/
    * Block 2: PTCM (H8_v2, 32-D event LR fit on all 18 CT18 sessions from leak-free LOSO CD-CNN probs)
    * Block 3: BD-TCN (CausalTCN_10, 46->40->10, RF=63s, d=10s & d=6s) fit on all 18 CT18 sessions
      (CausalWiHAR-Ens5 K=5, -Ens3 K=3, and -Single K=1 across 5 seeds 0..4)
- Step 3: Evaluate ONCE on all 5 holdout sessions (zero tuning), printing full metrics (overall 5,
  by distance 3.0m vs 4.0m, and per-session) + confusion matrix.
"""
import copy
import os
import pickle
import tempfile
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
KC_ROOT = tn.HERE.parent / "kiem_cuoi"
HOLDOUT_RELS = [
    "18_12_2026/20261218_0903_d4-b10-s1",
    "18_12_2026/20261218_1001_d4-b11-s212",
    "18_12_2026/20261218_1236_d4-b12-s1812",
    "20_12_2026/20261220_0003_d4-b13-s555",
    "20_12_2026/20261220_0851_d4-b14-s1912",
]
K6 = KO.K6
CL10 = KO.CL10
R6 = KO.R6
R8 = B2.R8
Y6 = KO.Y6
HINH13 = KO.HINH13
ENV6L = B2.ENV6L
SPEC6L = B2.SPEC6L
DOP6L = B2.DOP6L
I_EMPTY = CL10.index("EMPTY")
SEEDS_5 = (0, 1, 2, 3, 4)


def nap_arr(arr, ten):
    E = arr.astype(float)
    if ten in ("spec", "spec_dai"):
        E = np.repeat(E, 2, axis=2)
    elif ten != "spec2" and not ten.startswith("dop"):
        E = np.log(np.maximum(E, 1e-5))
    mn = float(np.nanmin(E)) if np.isfinite(E).any() else 0.0
    return np.nan_to_num(E, nan=mn)


def build_sicsi_from_arrays(env_a, spec_a, dop_a):
    """Exact parity with tn.env_cnn('env+spec+dop_nhom') -> B2.build_inputs(dom24) -> B5B.build_dom34()."""
    X19 = np.concatenate([
        nap_arr(env_a, "env"),
        nap_arr(spec_a, "spec"),
        nap_arr(dop_a, "dop_nhom"),
    ], axis=1).astype(np.float32)

    E = X19[:, 0:3, :]
    S = X19[:, 3:9, :]
    D = X19[:, 9:19, :]
    env_rel = E - E.min(axis=2, keepdims=True)
    dop_rat = D[:, 4:8, :].mean(axis=1, keepdims=True) - D[:, 0:2, :].mean(axis=1, keepdims=True)
    spec_rat = S[:, 3:5, :].mean(axis=1, keepdims=True) - S[:, 0:2, :].mean(axis=1, keepdims=True)
    X24 = np.concatenate([X19, env_rel, dop_rat, spec_rat], axis=1).astype(np.float32)
    X24 = np.nan_to_num(X24, nan=0.0, posinf=0.0, neginf=0.0)

    E2 = X24[:, 0:3, :]
    S2 = X24[:, 3:9, :]
    D2 = X24[:, 9:19, :]
    env_z = np.clip((E2 - E2.mean(axis=2, keepdims=True)) / (E2.std(axis=2, keepdims=True) + 1e-4), -5.0, 5.0)
    env_dt = np.diff(E2, axis=2, prepend=E2[:, :, :1])
    d_hi = D2[:, 5:9, :].mean(axis=1, keepdims=True)
    d_mid = D2[:, 2:5, :].mean(axis=1, keepdims=True)
    d_lo = D2[:, 1:4, :].mean(axis=1, keepdims=True)
    dop_z_hi = np.clip((d_hi - d_hi.mean(axis=2, keepdims=True)) / (d_hi.std(axis=2, keepdims=True) + 1e-4), -5.0, 5.0)
    dop_z_mid = np.clip((d_mid - d_mid.mean(axis=2, keepdims=True)) / (d_mid.std(axis=2, keepdims=True) + 1e-4), -5.0, 5.0)
    dop_asym = d_hi - d_lo
    s_hi = S2[:, 3:5, :].mean(axis=1, keepdims=True)
    spec_z_hi = np.clip((s_hi - s_hi.mean(axis=2, keepdims=True)) / (s_hi.std(axis=2, keepdims=True) + 1e-4), -5.0, 5.0)

    X34 = np.concatenate([X24, env_z, env_dt, dop_z_hi, dop_z_mid, dop_asym, spec_z_hi], axis=1).astype(np.float32)
    return np.nan_to_num(X34, nan=0.0, posinf=0.0, neginf=0.0)


def verify_sicsi_parity():
    s0 = CT.CT18[0]
    ref = B5B.build_dom34()[s0]
    got = build_sicsi_from_arrays(ENV6L[s0], SPEC6L[s0], DOP6L[s0])
    diff = float(np.max(np.abs(ref - got)))
    assert ref.shape == got.shape and diff < 1e-6, f"SI-CSI parity mismatch: {ref.shape} vs {got.shape}, diff={diff}"
    print(f"PARITY CHECK SI-CSI vs B5B.build_dom34({s0}) PASS! shape={got.shape}, max|diff|={diff:.3e}", flush=True)


def prep_holdout_5():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    cache_p = OUT_DIR / "kiem_cuoi_prep6L.pkl"
    if cache_p.exists():
        print(f"Loading cached holdout prep from {cache_p}", flush=True)
        return pickle.load(open(cache_p, "rb"))

    R0 = pickle.load(open(tn.HERE / "tn_prep6L_ct18.pkl", "rb"))
    cols = list(R0[CT.CT18[0]]["df"].columns[4:])
    data = {}

    for rel in HOLDOUT_RELS:
        d = KC_ROOT / rel
        assert (d / "csi.csv").exists(), f"Missing csi.csv in {d}"
        meta, boards, lab = F.load_session(d)
        sid = meta["session_id"]
        dist = float(meta.get("tx_rx_distance_m", -1))

        # Strictly in-RAM PICK_UP -> BEND mapping (NEVER write inside kiem_cuoi/)
        lab_map = lab.copy()
        m_pu = lab_map["event"].isin(["ACTION", "ACTION_PREP", "ACTION_END"]) & (lab_map["value"] == "PICK_UP")
        n_pu = int(m_pu.sum())
        lab_map.loc[m_pu, "value"] = "BEND"

        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as tf:
            tmp_lab = tf.name
            lab_raw = (d / "labels.csv").read_bytes()
            for ev in (b"ACTION", b"ACTION_PREP", b"ACTION_END"):
                lab_raw = lab_raw.replace(b"," + ev + b",PICK_UP\r\n", b"," + ev + b",BEND\r\n")
                lab_raw = lab_raw.replace(b"," + ev + b",PICK_UP\n", b"," + ev + b",BEND\n")
            tf.write(lab_raw.decode("utf-8"))
        try:
            tt_seg = PM.doan_tu_the(tmp_lab)
            goc = tn6k.doan_goc(tmp_lab)
        finally:
            os.unlink(tmp_lab)

        t0_tt, t1_tt, v_tt = tt_seg
        tt8_seg = (t0_tt, t1_tt, np.array([DT.TT.get(x) for x in v_tt], dtype=object))

        # Exact 6L continuous window grid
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

        X34 = build_sicsi_from_arrays(env_a, spec_a, dop_a)
        assert np.isfinite(X34).all(), f"Non-finite X34 in {sid}"

        act = DT.doc_act(lab_map, None)
        # Verify unexpected ACTION labels don't slip through silently
        raw_acts = set(lab_map[lab_map["event"] == "ACTION"]["value"].astype(str))
        unknown_acts = raw_acts - set(DT.DONG_TAC)
        assert not unknown_acts, f"Unknown ACTION labels in {sid}: {unknown_acts}"

        r = {"df": df, "act": act, "tt": tt_seg, "tt8": tt8_seg, "goc": goc, "moi": moi}
        y6 = tn6k.nhan6k(r)
        cnt = {c: int((y6 == c).sum()) for c in K6}
        print(
            f"  [PREP] {sid} | dist={dist:.1f}m | pick_up_mapped={n_pu} | wins={len(df)} (moi={int(moi.sum())}) | "
            f"K6={cnt} | None={int((y6 == None).sum())}",  # noqa: E711
            flush=True,
        )
        data[sid] = {
            "sid": sid,
            "dist_m": dist,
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
    print(f"Saved holdout prep cache -> {cache_p}", flush=True)
    return data


def predict_cdcnn_adabn(model, Xte_n, chunk=64, mom=0.05):
    ma = copy.deepcopy(model).eval()
    bns = [mod for mod in ma.modules() if isinstance(mod, torch.nn.BatchNorm1d)]
    for bn in bns:
        bn.momentum = mom
    outs = []
    with torch.no_grad():
        for i in range(0, len(Xte_n), chunk):
            xb = torch.from_numpy(np.ascontiguousarray(Xte_n[i:i + chunk], np.float32))
            for bn in bns:
                bn.eval()
            outs.append(ma(xb).softmax(1).numpy())
            if len(xb) >= 2:
                for bn in bns:
                    bn.train()
                _ = ma(xb)
    return np.vstack(outs).astype(np.float32)


def train_or_load_cdcnn_all18(Xs34_ct18, y10_raw_ct18):
    torch.set_num_threads(6)
    Xtr = np.concatenate([Xs34_ct18[s][y10_raw_ct18[s] != None] for s in CT.CT18])  # noqa: E711
    ytr = tn.chi_so(np.concatenate([y10_raw_ct18[s][y10_raw_ct18[s] != None] for s in CT.CT18]).astype(str))  # noqa: E711
    print(f"\n=== STEP 2A: CD-CNN on ALL 18 CT18 sessions | Xtr={Xtr.shape} ===", flush=True)
    models = {}
    for sd in SEEDS_5:
        ckpt = OUT_DIR / f"cd_cnn_ct18_sd{sd}.pt"
        if ckpt.exists():
            d = torch.load(ckpt, weights_only=False)
            m = B5B.make_model_v5("D12_dil_wide", 34, 10)
            m.load_state_dict(d["state_dict"])
            m.eval()
            models[sd] = (m, d["med"], d["sd"])
            print(f"  [LOAD] {ckpt.name}", flush=True)
        else:
            ts = time.time()
            m, med, std, _, _, np_ = B5B.fit_v5("D12_dil_wide", 34, 10, Xtr, None, ytr, sd)
            torch.set_num_threads(6)
            torch.save({"state_dict": m.state_dict(), "med": med, "sd": std, "n_params": np_}, ckpt)
            models[sd] = (m, med, std)
            print(f"  [TRAIN] CD-CNN seed={sd} done in {time.time()-ts:.1f}s ({np_} params ≈ {np_*4/1024:.1f} KB)", flush=True)
            B2B.check_temp_safe()
    return models


def eval_holdout_subset(tag, sids, preds, hdata, show_cm=False):
    yt_l, yp_l = [], []
    yt3_l, yp3_l = [], []
    bat = tong = nham = n_win = 0
    for s in sids:
        y = hdata[s]["y6"]
        r = hdata[s]["r"]
        ws = r["df"]["win_start"].to_numpy()
        m = y != None  # noqa: E711
        ya = y[m].astype(str)
        pa = preds[s][m].astype(str)
        yt_l.append(ya)
        yp_l.append(pa)
        n_win += len(ya)

        # EMP(c)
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

        # FALL event metrics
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
        f"  {tag:34s} | " + " ".join(f"{c[:4]} {v:.3f}" for c, v in zip(K6, f_))
        + f" | mac {mac:.3f} | D->E {d2e:.1f}% | EMP(c) {ec:.3f} | FALL {bat}/{tong} nhầm {nham} ({fa_h:.1f}/h)",
        flush=True,
    )
    print(
        f"    PR {tag:31s} : FALL P={p_[0]:.3f} R={r_[0]:.3f} F={f_[0]:.3f} | LIE P={p_[1]:.3f} R={r_[1]:.3f} F={f_[1]:.3f}",
        flush=True,
    )
    if show_cm:
        cm = confusion_matrix(yt, yp, labels=K6)
        print(f"  [CM] {tag}:", flush=True)
        print("    TRUE\\PRED " + " ".join(f"{c[:5]:>6s}" for c in K6), flush=True)
        for i, c in enumerate(K6):
            print(f"    {c[:9]:9s} " + " ".join(f"{cm[i, j]:6d}" for j in range(6)), flush=True)
    return dict(tag=tag, f=f_, p=p_, r=r_, mac=mac, d2e=d2e, emp_c=ec, bat=bat, tong=tong, nham=nham, fa_h=fa_h, hours=gio)


def build_h8_ct18_and_clf(Pl_ct18, delay_s, kin_map):
    tre = 0 if delay_s == 6 else 1
    wait_s = float(delay_s)
    ev_ct18 = {s: D2F.build_ev_features_v2(s, Pl_ct18[s], wait_s) for s in CT.CT18}
    clf_all18 = D2F.fit_ev_lr_5([(ev_ct18[x][5], ev_ct18[x][6]) for x in CT.CT18])
    clfs_loo = {s: D2F.fit_ev_lr_5([(ev_ct18[x][5], ev_ct18[x][6]) for x in CT.CT18 if x != s]) for s in CT.CT18}
    X_ct18 = {}
    for s in CT.CT18:
        lp_s, dg_s = D2F.apply_h8_probs(s, Pl_ct18[s], wait_s, tre, clfs_loo[s], ev_ct18[s], False)
        X_ct18[s] = B5A.build_tcn_feats_46(s, Pl_ct18[s], lp_s, dg_s, Pl_ct18[s][:, I_EMPTY], kin_map)
    return X_ct18, clf_all18


def build_holdout_feats(sids, P_ho, clf_all18, delay_s, kin_map):
    tre = 0 if delay_s == 6 else 1
    wait_s = float(delay_s)
    X_ho = {}
    for s in sids:
        ev_s = D2F.build_ev_features_v2(s, P_ho[s], wait_s)
        lp_s, dg_s = D2F.apply_h8_probs(s, P_ho[s], wait_s, tre, clf_all18, ev_s, False)
        x = B5A.build_tcn_feats_46(s, P_ho[s], lp_s, dg_s, P_ho[s][:, I_EMPTY], kin_map)
        assert np.isfinite(x).all(), f"Non-finite 46-ch features for holdout {s}"
        X_ho[s] = x
    return X_ho


def main():
    torch.set_num_threads(6)
    t_all = time.time()

    # Step 1: Mandatory causality test & SI-CSI parity check
    PA2.self_test_pa2_causal()
    verify_sicsi_parity()
    B2B.check_temp_safe()

    print("\n=== STEP 1: Read-only preprocessing of 5 kiem_cuoi/ sessions ===", flush=True)
    hdata = prep_holdout_5()
    ho_sids = sorted(hdata.keys())
    sids_3m = [s for s in ho_sids if abs(hdata[s]["dist_m"] - 3.0) < 0.1]
    sids_4m = [s for s in ho_sids if abs(hdata[s]["dist_m"] - 4.0) < 0.1]

    # Register holdout sessions in-RAM into module dicts (never writes to CT18 pickles!)
    for s in ho_sids:
        R6[s] = hdata[s]["r"]
        ENV6L[s] = hdata[s]["env"]
        SPEC6L[s] = hdata[s]["spec"]
        DOP6L[s] = hdata[s]["dop_nhom"]
        HINH13[s] = hdata[s]["hinh13"]

    kin_map = {s: D2S.compute_session_kinematics(s) for s in CT.CT18 + ho_sids}

    # Build CT18 labels
    y10_raw_ct18 = {s: tn8.nhan8(R8[s]) for s in CT.CT18}
    y10_idx_ct18 = {}
    for s in CT.CT18:
        y10_raw = y10_raw_ct18[s]
        y6_raw = Y6[s]
        yi = np.full(len(y10_raw), -100, dtype=np.int64)
        for i in range(len(y10_raw)):
            if y10_raw[i] is not None and y6_raw[i] is not None:
                yi[i] = B5A.CL10_TO_IDX[str(y10_raw[i])]
        y10_idx_ct18[s] = yi

    # Step 2A: Train final CD-CNN (5 seeds) on ALL 18 CT18 sessions
    Xs34_ct18 = B5B.build_dom34()
    cd_models = train_or_load_cdcnn_all18(Xs34_ct18, y10_raw_ct18)

    # Compute CD-CNN predictions on all 5 holdout sessions (Causal AdaBN, chunk=64, mom=0.05)
    P_ho_cd_per_seed = {}
    for sd in SEEDS_5:
        m, med, std = cd_models[sd]
        P_ho_cd_per_seed[sd] = {}
        for s in ho_sids:
            Xte_n = ((hdata[s]["X34"] - med) / std).astype(np.float32)
            p = predict_cdcnn_adabn(m, Xte_n, chunk=64, mom=0.05)
            assert np.isfinite(p).all(), f"Non-finite CD-CNN output for {s} sd={sd}"
            P_ho_cd_per_seed[sd][s] = p

    # Step 2B + Step 3: Train BD-TCN on all 18 CT18 sessions (from leak-free LOSO CD-CNN probs) & evaluate ONCE
    results = {"summary": [], "preds": {}, "sids": ho_sids, "sids_3m": sids_3m, "sids_4m": sids_4m}
    bundle = {"d10": {}, "d6": {}, "cd_cnn_paths": [f"cd_cnn_ct18_sd{sd}.pt" for sd in SEEDS_5]}

    for delay_s in (10, 6):
        print(f"\n==================== FINAL HOLDOUT EVAL | d={delay_s}s ====================", flush=True)
        # K=5 (CausalWiHAR-Ens5) & K=3 (CausalWiHAR-Ens3)
        seed_groups = (5, 3)
        for n_s in seed_groups:
            seeds = tuple(range(n_s))
            Pl_ct18, _, _, _ = F18.load_weighted_combo([("D12_dil_wide_adabn", seeds, 1.0)])
            P_ho_cd = {s: np.mean([P_ho_cd_per_seed[sd][s] for sd in seeds], 0) for s in ho_sids}

            X_ct18, clf_all18 = build_h8_ct18_and_clf(Pl_ct18, delay_s, kin_map)
            X_ho = build_holdout_feats(ho_sids, P_ho_cd, clf_all18, delay_s, kin_map)

            Xl = [X_ct18[x] for x in CT.CT18]
            yl = [y10_idx_ct18[x] for x in CT.CT18]
            tcn_models = [PA2.fit_tcn46_fold(Xl, yl, sd, delay_s, crops_per_ses=2) for sd in seeds]

            if n_s == 5:
                bundle[f"d{delay_s}"] = {
                    "clf_ptcm": clf_all18,
                    "tcn": [{"state_dict": m.state_dict(), "mu_t": mt, "sd_t": st} for m, mt, st in tcn_models],
                }

            P_ens = {}
            for s in ho_sids:
                p_l = [B5A.predict_s2v5_6("causal", m, mt, st, X_ho[s], delay_s, True) for m, mt, st in tcn_models]
                P_ens[s] = np.mean(p_l, 0)
            pr_ens = {s: np.array([K6[i] for i in P_ens[s].argmax(1)], object) for s in ho_sids}

            lbl = f"CausalWiHAR-Ens{n_s} d={delay_s}s"
            r_all = eval_holdout_subset(f"{lbl} (ALL5)", ho_sids, pr_ens, hdata, show_cm=(n_s == 5 and delay_s == 10))
            r_3m = eval_holdout_subset(f"{lbl} (3m x4)", sids_3m, pr_ens, hdata)
            r_4m = eval_holdout_subset(f"{lbl} (4m b14)", sids_4m, pr_ens, hdata)
            results["summary"].extend([r_all, r_3m, r_4m])
            results["preds"][(f"Ens{n_s}", delay_s)] = P_ens

            if n_s == 5 and delay_s == 10:
                print(f"  [PER-SESSION] {lbl}:", flush=True)
                for s in ho_sids:
                    eval_holdout_subset(f"  {s[4:13]} ({hdata[s]['dist_m']:.0f}m)", [s], pr_ens, hdata)
            B2B.check_temp_safe()

        # K=1 (CausalWiHAR-Single, 5 seeds mean±std) at d=10s
        if delay_s == 10:
            arr = []
            p_s0 = None
            for sd in SEEDS_5:
                Pl_ct18, _, _, _ = F18.load_weighted_combo([("D12_dil_wide_adabn", (sd,), 1.0)])
                X_ct18, clf_all18 = build_h8_ct18_and_clf(Pl_ct18, delay_s, kin_map)
                X_ho = build_holdout_feats(ho_sids, P_ho_cd_per_seed[sd], clf_all18, delay_s, kin_map)
                m, mt, st = PA2.fit_tcn46_fold([X_ct18[x] for x in CT.CT18], [y10_idx_ct18[x] for x in CT.CT18], sd, delay_s, crops_per_ses=2)
                P_s = {s: B5A.predict_s2v5_6("causal", m, mt, st, X_ho[s], delay_s, True) for s in ho_sids}
                pr_s = {s: np.array([K6[i] for i in P_s[s].argmax(1)], object) for s in ho_sids}
                yt = np.concatenate([hdata[s]["y6"][hdata[s]["y6"] != None].astype(str) for s in ho_sids])  # noqa: E711
                yp = np.concatenate([pr_s[s][hdata[s]["y6"] != None].astype(str) for s in ho_sids])  # noqa: E711
                _, _, f_, _ = precision_recall_fscore_support(yt, yp, labels=K6, zero_division=0)
                arr.append((float(f_.mean()), float(f_[0]), float(f_[1]), float(f_[2]), float(f_[3]), float(f_[4]), float(f_[5])))
                if sd == 0:
                    p_s0 = P_s
            arr = np.array(arr)
            print(
                f"  [Single K=1 mean±std across 5 seeds | 156.5 KB] "
                f"mac={arr[:,0].mean():.3f}±{arr[:,0].std():.3f} | "
                f"FALL={arr[:,1].mean():.3f}±{arr[:,1].std():.3f} | "
                f"LIE={arr[:,2].mean():.3f}±{arr[:,2].std():.3f} | "
                f"DOWN={arr[:,3].mean():.3f} WALK={arr[:,4].mean():.3f} EMP={arr[:,5].mean():.3f} KHAC={arr[:,6].mean():.3f}",
                flush=True,
            )
            pr_s0 = {s: np.array([K6[i] for i in p_s0[s].argmax(1)], object) for s in ho_sids}
            r_s0 = eval_holdout_subset("CausalWiHAR-Single(sd0) d=10s", ho_sids, pr_s0, hdata)
            results["summary"].append(r_s0)
            results["single_meanstd"] = arr
            results["preds"][("Single_sd0", 10)] = p_s0

    torch.save(bundle, OUT_DIR / "causalwihar_ct18_bundle.pt")
    with open(OUT_DIR / "kiem_cuoi_results.pkl", "wb") as f:
        pickle.dump(results, f)
    print(f"\n[ALL DONE] cham_kiem_cuoi_causalwihar.py finished in {time.time()-t_all:.1f}s!", flush=True)


if __name__ == "__main__":
    main()
