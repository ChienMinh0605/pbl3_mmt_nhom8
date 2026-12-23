#!/usr/bin/env python3
"""Export locked CT18-trained CausalWiHAR bundle to compact C binaries (FP32 & INT8 PTQ)
plus a real holdout verification stream (from kiem_cuoi/, strictly read-only).

Outputs under Project_Cuoi_Ki/firmware/causalwihar_s3/main/:
  1. causalwihar_f32.bin  (~795 KB): 5x CD-CNN + 1x PTCM LR(32->5) + 5x BD-TCN (d=10s), FP32
  2. causalwihar_i8.bin   (~205 KB): Same architecture with per-output-channel symmetric INT8
                                     weights on Conv1d/Linear (scales/biases/BN stats stay FP32)
  3. test_stream.bin      (~450-700 KB): Real 120 s action-rich window sequence from kiem_cuoi/
                                         (b13) with Python reference outputs (SI-CSI, CD-CNN,
                                         PTCM, BD-TCN for K=1/3/5) + 30 s raw 128-byte CSI packets.

Also benchmarks INT8 PTQ vs FP32 across ALL 5 kiem_cuoi/ sessions (read-only cache).
"""
import copy
import os
import pickle
import struct
import sys
from pathlib import Path

os.environ.setdefault("TN_LUOI", "6L")
os.environ.setdefault("TN8_EMPTY", "1")
os.environ.setdefault("TN8_FULL", "1")
os.environ.setdefault("TN8_HINH", "1")
os.environ.setdefault("TN8_WALK", "1")

ROOT = Path(__file__).resolve().parents[3]  # Project_Cuoi_Ki/
THI_NGHIEM = ROOT / "data" / "phuc_data" / "thi_nghiem"
THU_NHANH = THI_NGHIEM / "thu_nhanh"
CW_CORE = ROOT / "causalwihar" / "core"
CW_MODELS = ROOT / "causalwihar" / "models"
LAPTOP = ROOT / "laptop"
FINAL_DIR = (THU_NHANH / "final_ct18") if (THU_NHANH / "final_ct18").exists() else CW_MODELS
OUT_MAIN = Path(__file__).resolve().parents[1] / "main"
KC_SESSION = ROOT / "data" / "phuc_data" / "kiem_cuoi" / "20_12_2026" / "20261220_0003_d4-b13-s555"

for p in (str(LAPTOP), str(THI_NGHIEM), str(THU_NHANH), str(CW_CORE)):
    if p not in sys.path and Path(p).exists():
        sys.path.insert(0, p)

import numpy as np
import pandas as pd
import torch
from sklearn.metrics import f1_score, precision_recall_fscore_support

import buoc2_sang_loc as B2
import buoc2d_fast_stage2 as D2F
import buoc2d_stage2 as D2S
import buoc5a_stage2_cl10_f1 as B5A
import buoc5b_screen_stage1_v5 as B5B
import kiem_online as KO
import tn
import tu_the

MAGIC_MODEL = b"CWH1"
MAGIC_TEST = b"CWT1"
VERSION = 1
DTYPE_F32 = 0
DTYPE_I8 = 1
K6 = list(KO.K6)  # ['FALL', 'LIE_DOWN', 'DOWN', 'WALK', 'EMPTY', 'KHAC']
CL10 = list(KO.CL10)
AC = list(tu_the.AC)  # ['FALL', 'LIE_DOWN', 'BEND', 'SIT_DOWN', 'STAND_UP']
I_EMPTY = CL10.index("EMPTY")
I_DOWN = CL10.index("DOWN")
SEEDS = (0, 1, 2, 3, 4)


def quant_per_ch(w_np):
    """Symmetric per-output-channel INT8 quantization. Returns (q_int8, scale_f32)."""
    w = np.asarray(w_np, dtype=np.float32)
    flat = w.reshape(w.shape[0], -1)
    max_abs = np.max(np.abs(flat), axis=1)
    scale = np.where(max_abs > 1e-12, max_abs / 127.0, 1.0).astype(np.float32)
    q = np.clip(np.rint(flat / scale[:, None]), -127, 127).astype(np.int8).reshape(w.shape)
    return q, scale


def dequant_per_ch(q, scale):
    return (q.astype(np.float32).reshape(q.shape[0], -1) * scale[:, None]).reshape(q.shape)


def pack_tensor(buf, arr, dtype_mode, quantize=False):
    arr = np.ascontiguousarray(arr, dtype=np.float32)
    if quantize and dtype_mode == DTYPE_I8:
        q, sc = quant_per_ch(arr)
        buf.extend(sc.tobytes())
        buf.extend(q.tobytes())
        pad = (-len(buf)) % 4
        if pad:
            buf.extend(b"\x00" * pad)
    else:
        buf.extend(arr.tobytes())


def pack_bn(buf, sd, prefix):
    for key in ("weight", "bias", "running_mean", "running_var"):
        pack_tensor(buf, sd[f"{prefix}.{key}"].cpu().numpy(), DTYPE_F32, quantize=False)


def export_model_bin(out_path, cd_list, clf_ptcm, tcn_list, dtype_mode):
    """Serialize 5x CD-CNN + 1x PTCM + 5x BD-TCN (d=10s) into one flat binary."""
    buf = bytearray()
    # Header (32 bytes): magic(4), version(u32), dtype(u32), n_seeds(u32),
    # delay_steps(u32), cnn_chunk(u32), tcn_chunk(u32), payload_bytes(u32)
    buf.extend(MAGIC_MODEL)
    buf.extend(struct.pack("<7I", VERSION, dtype_mode, len(cd_list), 20, 64, 128, 0))

    # 1. CD-CNN weights (5 seeds)
    for d in cd_list:
        sd = d["state_dict"]
        pack_tensor(buf, d["med"].reshape(34), DTYPE_F32)
        pack_tensor(buf, d["sd"].reshape(34), DTYPE_F32)
        # body.0 Conv1d(34->24, k=5) + body.1 BN(24)
        pack_tensor(buf, sd["body.0.weight"].cpu().numpy(), dtype_mode, True)
        pack_bn(buf, sd, "body.1")
        # body.3 DSSE(24->36, k=5, s=2)
        pack_tensor(buf, sd["body.3.conv.0.weight"].cpu().numpy(), dtype_mode, True)
        pack_tensor(buf, sd["body.3.conv.1.weight"].cpu().numpy(), dtype_mode, True)
        pack_bn(buf, sd, "body.3.conv.2")
        pack_tensor(buf, sd["body.3.se.fc.0.weight"].cpu().numpy(), dtype_mode, True)
        pack_tensor(buf, sd["body.3.se.fc.0.bias"].cpu().numpy(), DTYPE_F32)
        pack_tensor(buf, sd["body.3.se.fc.2.weight"].cpu().numpy(), dtype_mode, True)
        pack_tensor(buf, sd["body.3.se.fc.2.bias"].cpu().numpy(), DTYPE_F32)
        # body.4 DSSE(36->48, k=5, s=2)
        pack_tensor(buf, sd["body.4.conv.0.weight"].cpu().numpy(), dtype_mode, True)
        pack_tensor(buf, sd["body.4.conv.1.weight"].cpu().numpy(), dtype_mode, True)
        pack_bn(buf, sd, "body.4.conv.2")
        pack_tensor(buf, sd["body.4.se.fc.0.weight"].cpu().numpy(), dtype_mode, True)
        pack_tensor(buf, sd["body.4.se.fc.0.bias"].cpu().numpy(), DTYPE_F32)
        pack_tensor(buf, sd["body.4.se.fc.2.weight"].cpu().numpy(), dtype_mode, True)
        pack_tensor(buf, sd["body.4.se.fc.2.bias"].cpu().numpy(), DTYPE_F32)
        # body.5 DW(48, k=5, d=2) + body.6 PW(48->56) + body.7 BN(56)
        pack_tensor(buf, sd["body.5.weight"].cpu().numpy(), dtype_mode, True)
        pack_tensor(buf, sd["body.6.weight"].cpu().numpy(), dtype_mode, True)
        pack_bn(buf, sd, "body.7")
        # fc1.0 Linear(392->36) + fc1.1 BN(36)
        pack_tensor(buf, sd["fc1.0.weight"].cpu().numpy(), dtype_mode, True)
        pack_tensor(buf, sd["fc1.0.bias"].cpu().numpy(), DTYPE_F32)
        pack_bn(buf, sd, "fc1.1")
        # head Linear(36->10)
        pack_tensor(buf, sd["head.weight"].cpu().numpy(), dtype_mode, True)
        pack_tensor(buf, sd["head.bias"].cpu().numpy(), DTYPE_F32)

    # 2. PTCM LR (32 -> 5 ordered strictly as AC = [FALL, LIE_DOWN, BEND, SIT_DOWN, STAND_UP])
    scaler = clf_ptcm[0]
    lr = clf_ptcm[1]
    classes = list(lr.classes_)
    order = [classes.index(c) for c in AC]
    pack_tensor(buf, scaler.mean_.astype(np.float32), DTYPE_F32)
    pack_tensor(buf, scaler.scale_.astype(np.float32), DTYPE_F32)
    pack_tensor(buf, lr.coef_[order].astype(np.float32), DTYPE_F32)
    pack_tensor(buf, lr.intercept_[order].astype(np.float32), DTYPE_F32)

    # 3. BD-TCN weights (5 seeds, d=10s)
    for t in tcn_list:
        sd = t["state_dict"]
        pack_tensor(buf, t["mu_t"].cpu().numpy().reshape(46), DTYPE_F32)
        pack_tensor(buf, t["sd_t"].cpu().numpy().reshape(46), DTYPE_F32)
        pack_tensor(buf, sd["in_proj.0.weight"].cpu().numpy(), dtype_mode, True)
        pack_bn(buf, sd, "in_proj.1")
        for bi in range(6):
            pack_tensor(buf, sd[f"blocks.{bi}.dw.weight"].cpu().numpy(), dtype_mode, True)
            pack_tensor(buf, sd[f"blocks.{bi}.pw.weight"].cpu().numpy(), dtype_mode, True)
            pack_bn(buf, sd, f"blocks.{bi}.bn")
        pack_tensor(buf, sd["head.weight"].cpu().numpy(), dtype_mode, True)
        pack_tensor(buf, sd["head.bias"].cpu().numpy(), DTYPE_F32)

    payload_bytes = len(buf) - 32
    struct.pack_into("<I", buf, 28, payload_bytes)
    out_path.write_bytes(buf)
    print(f"[EXPORT] {out_path.name}: {len(buf):,} bytes ({len(buf)/1024:.1f} KB)", flush=True)


def make_quantized_sd(sd):
    qsd = {}
    for k, v in sd.items():
        if v.ndim >= 2 and k.endswith(".weight"):
            q, sc = quant_per_ch(v.cpu().numpy())
            qsd[k] = torch.from_numpy(dequant_per_ch(q, sc).astype(np.float32))
        else:
            qsd[k] = v.clone()
    return qsd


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


def eval_ptq_vs_fp32(cd_list, bundle_d10, hdata):
    """Compare FP32 vs simulated per-channel INT8 PTQ across all 5 kiem_cuoi/ sessions."""
    ho_sids = sorted(hdata.keys())
    for s in ho_sids:
        KO.R6[s] = hdata[s]["r"]
        B2.ENV6L[s] = hdata[s]["env"]
        B2.SPEC6L[s] = hdata[s]["spec"]
        B2.DOP6L[s] = hdata[s]["dop_nhom"]
        KO.HINH13[s] = hdata[s]["hinh13"]
    kin_map = {s: D2S.compute_session_kinematics(s) for s in ho_sids}
    clf_ptcm = bundle_d10["clf_ptcm"]

    print("\n=== PTQ INT8 vs FP32 PARITY ON ALL 5 kiem_cuoi/ SESSIONS (d=10s) ===", flush=True)
    for label, quant in (("FP32", False), ("INT8-PTQ", True)):
        p_cd_seeds = {}
        for sd_i, d in enumerate(cd_list):
            m = B5B.make_model_v5("D12_dil_wide", 34, 10)
            m.load_state_dict(make_quantized_sd(d["state_dict"]) if quant else d["state_dict"])
            m.eval()
            med, std = d["med"], d["sd"]
            p_cd_seeds[sd_i] = {
                s: predict_cdcnn_adabn(m, ((hdata[s]["X34"] - med) / std).astype(np.float32), chunk=64, mom=0.05)
                for s in ho_sids
            }

        tcn_models = []
        for t in bundle_d10["tcn"]:
            mt = D2F.CausalTCN_S2_BN(46, 40, 10, drop=0.0)
            mt.load_state_dict(make_quantized_sd(t["state_dict"]) if quant else t["state_dict"])
            mt.eval()
            tcn_models.append((mt, t["mu_t"], t["sd_t"]))

        for K in (5, 3, 1):
            seeds = tuple(range(K))
            P_cd = {s: np.mean([p_cd_seeds[i][s] for i in seeds], 0) for s in ho_sids}
            X_ho = {}
            for s in ho_sids:
                ev_s = D2F.build_ev_features_v2(s, P_cd[s], 10.0)
                lp_s, dg_s = D2F.apply_h8_probs(s, P_cd[s], 10.0, 1, clf_ptcm, ev_s, False)
                X_ho[s] = B5A.build_tcn_feats_46(s, P_cd[s], lp_s, dg_s, P_cd[s][:, I_EMPTY], kin_map)
            pr_ho = {}
            for s in ho_sids:
                p_ens = np.mean([
                    B5A.predict_s2v5_6("causal", tcn_models[i][0], tcn_models[i][1], tcn_models[i][2], X_ho[s], 10, True)
                    for i in seeds
                ], 0)
                pr_ho[s] = np.array([K6[j] for j in p_ens.argmax(1)], object)

            yt = np.concatenate([hdata[s]["y6"][hdata[s]["y6"] != None].astype(str) for s in ho_sids])  # noqa: E711
            yp = np.concatenate([pr_ho[s][hdata[s]["y6"] != None].astype(str) for s in ho_sids])  # noqa: E711
            _, _, f_, _ = precision_recall_fscore_support(yt, yp, labels=K6, zero_division=0)
            d2e = 100.0 * float((yp[yt == "DOWN"] == "EMPTY").mean())
            print(
                f"  [{label:8s} K={K}] Macro={f_.mean():.3f} | FALL={f_[0]:.3f} LIE={f_[1]:.3f} "
                f"DOWN={f_[2]:.3f} WALK={f_[3]:.3f} EMP={f_[4]:.3f} KHAC={f_[5]:.3f} | D->E={d2e:.1f}%",
                flush=True,
            )


def export_test_stream(out_path, cd_list, bundle_d10, hdata):
    """Export an action-rich real stream segment from b13 for bit-level C vs Python verification."""
    sid = "20261220_0003_d4-b13-s555"
    hd = hdata[sid]
    y6 = hd["y6"]
    ws_all = hd["r"]["df"]["win_start"].to_numpy().astype(np.float64)

    # Pick a 220-window (110 s) contiguous slice rich in FALL/LIE_DOWN/DOWN/WALK/KHAC
    best_a, best_score = 0, -1
    N_WIN = 220
    for a in range(0, len(y6) - N_WIN, 20):
        seg = y6[a:a + N_WIN]
        vals = set(v for v in seg if v is not None)
        sc = len(vals) * 100 + int((seg == "FALL").sum()) * 3 + int((seg == "LIE_DOWN").sum()) * 2
        if sc > best_score:
            best_score, best_a = sc, a
    b = best_a + N_WIN
    print(f"\n[TEST STREAM] {sid}[{best_a}:{b}] ({N_WIN} windows = {N_WIN*0.5:.1f}s) | "
          f"counts={ {c: int((y6[best_a:b] == c).sum()) for c in K6} }", flush=True)

    env_s = hd["env"][best_a:b].astype(np.float32)       # (N, 3, 36)
    spec_s = hd["spec"][best_a:b].astype(np.float32)     # (N, 6, 18)
    dop_s = hd["dop_nhom"][best_a:b].astype(np.float32)  # (N, 10, 36)
    X34_s = hd["X34"][best_a:b].astype(np.float32)       # (N, 34, 36)
    ws_s = ws_all[best_a:b].astype(np.float32)
    ws_s_rel = (ws_s - ws_s[0]).astype(np.float32)

    # Slice hinh13 covering [ws_all[best_a]-4, ws_all[b-1]+8]
    th_all, H_all = hd["hinh13"]
    hm = (th_all >= ws_all[best_a] - 4.0) & (th_all <= ws_all[b - 1] + 8.0)
    th_s = (th_all[hm] - ws_all[best_a]).astype(np.float32)
    H_s = H_all[hm].astype(np.float32)

    # Extract 30 s of real raw 128-byte CSI packets (for DSP raw-packet unit test!)
    csi_df = pd.read_csv(KC_SESSION / "csi.csv", dtype={"csi_hex": str})
    if "board" in csi_df.columns:
        csi_df = csi_df[csi_df["board"] == "RX1"]
    csi_df = csi_df[csi_df["len"] == 128].reset_index(drop=True)
    t_raw_start = ws_all[best_a] - 3.0
    t_raw_end = t_raw_start + 30.0
    rm = (csi_df["host_time"].to_numpy(float) >= t_raw_start) & (csi_df["host_time"].to_numpy(float) < t_raw_end)
    csi_seg = csi_df[rm].reset_index(drop=True)
    n_pkt = len(csi_seg)
    pkt_t = (csi_seg["host_time"].to_numpy(float) - t_raw_start).astype(np.float32)
    pkt_fwi = csi_seg["first_word_invalid"].to_numpy(np.uint8)
    pkt_raw = np.frombuffer(bytes.fromhex("".join(csi_seg["csi_hex"])), dtype=np.int8).reshape(n_pkt, 128)
    print(f"  Raw CSI segment: {n_pkt} packets ({t_raw_end-t_raw_start:.1f}s), len=128", flush=True)

    # Compute exact Python reference outputs on THIS N_WIN-window stream (starting fresh AdaBN state)
    p_cd_seeds = []
    for d in cd_list:
        m = B5B.make_model_v5("D12_dil_wide", 34, 10)
        m.load_state_dict(d["state_dict"])
        m.eval()
        X_n = ((X34_s - d["med"]) / d["sd"]).astype(np.float32)
        p_cd_seeds.append(predict_cdcnn_adabn(m, X_n, chunk=64, mom=0.05))

    # Build temporary R6/ENV6L/SPEC6L/DOP6L/HINH13 entry for the slice so PTCM runs identically
    fake_s = "__C_TEST_SLICE__"
    import dong_tac as DT
    r_slice = {
        "df": hd["r"]["df"].iloc[best_a:b].reset_index(drop=True).copy(),
        "act": hd["r"]["act"],
        "tt": hd["r"]["tt"],
        "tt8": hd["r"]["tt8"],
        "goc": hd["r"]["goc"],
        "moi": hd["r"]["moi"][best_a:b].copy(),
    }
    r_slice["df"]["win_start"] = ws_s_rel
    KO.R6[fake_s] = r_slice
    B2.ENV6L[fake_s] = env_s
    B2.SPEC6L[fake_s] = spec_s
    B2.DOP6L[fake_s] = dop_s
    KO.HINH13[fake_s] = (th_s.astype(np.float64), H_s.astype(np.float64))
    kin_s = D2S.compute_session_kinematics(fake_s)

    clf_ptcm = bundle_d10["clf_ptcm"]
    tcn_models = []
    for t in bundle_d10["tcn"]:
        mt = D2F.CausalTCN_S2_BN(46, 40, 10, drop=0.0)
        mt.load_state_dict(t["state_dict"])
        mt.eval()
        tcn_models.append((mt, t["mu_t"], t["sd_t"]))

    # Save references for K=5 (and K=1, K=3 p6 outputs)
    refs_p10_cd = {}
    refs_x46 = {}
    refs_lp_h8 = {}
    refs_p6_tcn = {}
    for K in (1, 3, 5):
        p_cd = np.mean(p_cd_seeds[:K], axis=0).astype(np.float32)
        ev_s = D2F.build_ev_features_v2(fake_s, p_cd, 10.0)
        lp_s, dg_s = D2F.apply_h8_probs(fake_s, p_cd, 10.0, 1, clf_ptcm, ev_s, False)
        x46 = B5A.build_tcn_feats_46(fake_s, p_cd, lp_s, dg_s, p_cd[:, I_EMPTY], {fake_s: kin_s})
        p6 = np.mean([
            B5A.predict_s2v5_6("causal", tcn_models[i][0], tcn_models[i][1], tcn_models[i][2], x46, 10, True)
            for i in range(K)
        ], axis=0).astype(np.float32)
        refs_p10_cd[K] = p_cd
        refs_lp_h8[K] = lp_s.astype(np.float32)
        refs_x46[K] = x46.astype(np.float32)
        refs_p6_tcn[K] = p6

    # Also compute exact Python ground truth for raw-packet DSP at the last window (t = 21.0 s -> [18..27s])
    # Just use the first 500-packet check values + raw packet stream for C DSP latency/sanity check.
    # Binary format (header 32 bytes):
    # magic(4), version(u32), n_win(u32), n_hinh(u32), n_pkt(u32), reserved0..2(3*u32)
    buf = bytearray()
    buf.extend(MAGIC_TEST)
    buf.extend(struct.pack("<7I", VERSION, N_WIN, len(th_s), n_pkt, 0, 0, 0))
    for arr in (
        ws_s_rel, env_s, spec_s, dop_s, X34_s,
        th_s, H_s,
        refs_p10_cd[5], refs_lp_h8[5], refs_x46[5],
        refs_p6_tcn[1], refs_p6_tcn[3], refs_p6_tcn[5],
        pkt_t,
    ):
        buf.extend(np.ascontiguousarray(arr, dtype=np.float32).tobytes())
    buf.extend(pkt_fwi.tobytes())
    pad = (-len(buf)) % 4
    if pad:
        buf.extend(b"\x00" * pad)
    buf.extend(pkt_raw.tobytes())

    out_path.write_bytes(buf)
    print(f"[EXPORT] {out_path.name}: {len(buf):,} bytes ({len(buf)/1024:.1f} KB)", flush=True)


def main():
    OUT_MAIN.mkdir(parents=True, exist_ok=True)
    cd_list = [torch.load(FINAL_DIR / f"cd_cnn_ct18_sd{sd}.pt", weights_only=False) for sd in SEEDS]
    bundle = torch.load(FINAL_DIR / "causalwihar_ct18_bundle.pt", weights_only=False)
    hdata = pickle.load(open(FINAL_DIR / "kiem_cuoi_prep6L.pkl", "rb"))

    export_model_bin(OUT_MAIN / "causalwihar_f32.bin", cd_list, bundle["d10"]["clf_ptcm"], bundle["d10"]["tcn"], DTYPE_F32)
    export_model_bin(OUT_MAIN / "causalwihar_i8.bin", cd_list, bundle["d10"]["clf_ptcm"], bundle["d10"]["tcn"], DTYPE_I8)
    eval_ptq_vs_fp32(cd_list, bundle["d10"], hdata)
    export_test_stream(OUT_MAIN / "test_stream.bin", cd_list, bundle["d10"], hdata)
    print("\n[DONE] export_causalwihar.py completed!", flush=True)


if __name__ == "__main__":
    main()
