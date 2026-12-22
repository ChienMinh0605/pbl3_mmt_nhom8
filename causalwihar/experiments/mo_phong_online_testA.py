"""Mô phỏng online đúng nghĩa trên Test-A: để ra nhãn cho t, CHỈ dùng cửa sổ 0..t+20 (d=10s), cho cả PTCM lẫn BD-TCN. Chỉ đọc mô hình đã khóa.
Chạy (từ laptop/, biến môi trường như BAN_GIAO.md, thêm ../data/phan_tich vào PYTHONPATH): mo_phong_online_testA.py BUOI(0-4) MANH SO_MANH(2) [GIOI_HAN]; xong chạy cham_online_testA.py"""
import os, sys, pickle, copy, inspect, time, warnings
warnings.filterwarnings("ignore")
import numpy as np, torch
torch.set_num_threads(1)
import types; sys.modules.setdefault("phong_minh_9lop", types.ModuleType("phong_minh_9lop"))
import cham_kiem_cuoi_causalwihar as C
D2F, D2S, B5A, B2, KO, PA2 = C.D2F, C.D2S, C.B5A, C.B2, C.KO, C.PA2
import buoc3b_aligned_tcn as B3B
OUT = C.OUT_DIR / "online_testA"; OUT.mkdir(exist_ok=True); si, SH, NS = map(int, sys.argv[1:4]); LIM = int(sys.argv[4]) if len(sys.argv) > 4 else None
h = pickle.load(open(C.OUT_DIR / "kiem_cuoi_prep6L.pkl", "rb")); s = sorted(h)[si]; H = h[s]
def reg(k, n):
    ws = H["r"]["df"]["win_start"].to_numpy(); th, X = H["hinh13"]
    C.R6[k] = {**H["r"], "df": H["r"]["df"].iloc[:n]}
    C.ENV6L[k], C.SPEC6L[k], C.DOP6L[k] = H["env"][:n], H["spec"][:n], H["dop_nhom"][:n]
    m = th <= ws[n - 1] + 6.0
    C.HINH13[k] = (th[m], X[m]) if n < len(ws) else (th, X)
# nhãn không dùng khi suy luận
D2F.DT.nhan_dong_tac = lambda r: np.full(len(r["df"]), None, object)
# nhớ kết quả EM theo đầu vào (không đổi kết quả)
src = inspect.getsource(B2.loc_delta_fast)
a = "        Xi = em(list(range(lo, hi)))\n        pi = Xi[k].sum(0)\n"; assert a in src
src = src.replace(a, "        key = (k - lo,) + tuple(x.tobytes() if x is not None else b'-' for q in range(lo, hi) for x in (np.asarray(Q[q]), gs_all[q], D[q]))\n"
 "        if key not in _MEMO: _MEMO[key] = em(list(range(lo, hi)))[k].sum(0)\n        pi = _MEMO[key].copy()\n")
B2._MEMO = {}; exec(src, B2.__dict__)
bd = torch.load(C.OUT_DIR / "causalwihar_ct18_bundle.pt", weights_only=False)["d10"]
T = []
for d in bd["tcn"]:
    m = D2F.CausalTCN_S2_BN(46, 40, 10, drop=0.25); m.load_state_dict(d["state_dict"]); m.eval(); T.append((m, d["mu_t"], d["sd_t"]))
P = []
for sd in range(5):
    d = torch.load(C.OUT_DIR / f"cd_cnn_ct18_sd{sd}.pt", weights_only=False); m = C.B5B.make_model_v5("D12_dil_wide", 34, 10); m.load_state_dict(d["state_dict"]); m.eval()
    P.append(C.predict_cdcnn_adabn(m, ((H["X34"] - d["med"]) / d["sd"]).astype(np.float32)))
p10 = np.mean(P, 0); N = len(p10)
def feats(n):
    k = "_p"; reg(k, n); q = p10[:n]
    ev = D2F.build_ev_features_v2(k, q, 10.0)
    lp, dg = D2F.apply_h8_probs(k, q, 10.0, 1, bd["clf_ptcm"], ev, False)
    x38 = B3B.build_tcn_feats_38(k, q, lp, dg, q[:, C.I_EMPTY], {k: kin[:n]})
    return np.nan_to_num(np.hstack([x38, ph8[:n]]).astype(np.float32))
reg("_f", N); kin = D2S.compute_session_kinematics("_f"); ph8 = B5A.compute_phys8("_f", p10)   # đều nhân quả theo window
Xf = feats(N); off = np.mean([B5A.predict_s2v5_6("causal", m, a, b, Xf, 10, True) for m, a, b in T], 0)
ref = pickle.load(open(C.OUT_DIR / "kiem_cuoi_results.pkl", "rb"))["preds"][("Ens5", 10)][s]
print(s, "tái lập offline: khác nhãn", int((off.argmax(1) != ref.argmax(1)).sum()), "/", N, "max|dP|", float(np.abs(off - ref).max()), flush=True)
L = [(copy.deepcopy(m).eval(), a, b) for m, a, b in T]
for m, _, _ in L:
    for q in m.modules():
        if isinstance(q, torch.nn.BatchNorm1d): q.momentum = 0.05
on = off.copy(); t0 = time.time(); END = min(N - 20, LIM or N); A0, A1 = END * SH // NS, END * (SH + 1) // NS
with torch.no_grad():
    for t in range(A1):
        up = t and t % 128 == 0
        if t < A0 and not up: continue
        X = feats(t + 21)
        if up:                           # cập nhật AdaBN của lô vừa xong, chỉ bằng đặc trưng biết đến lúc này
            for m, a, b in L:
                m.train(); [q.eval() for q in m.modules() if isinstance(q, torch.nn.Dropout)]
                m((torch.from_numpy(X[max(0, t - 256):t].T.copy())[None] - a) / b); m.eval()
        if t < A0: continue
        x = torch.from_numpy(X[max(0, t - 127) + 20:t + 21].T.copy())[None]
        on[t] = np.mean([m((x - a) / b).softmax(1)[0, :, -1].numpy() for m, a, b in L], 0) @ B5A.M_10TO6_NP
        if t % 500 == 0: print(si, t, f"{time.time()-t0:.0f}s", flush=True)
pickle.dump(dict(s=s, on=on, off=off, ref=ref, y=H["y6"], moi=H["r"]["moi"], A0=A0, A1=A1, END=END), open(f"{OUT}/on_{si}_{SH}.pkl", "wb"))
print("DONE", si, "khác nhãn online/offline", int((on[A0:A1].argmax(1) != off[A0:A1].argmax(1)).sum()), "/", A1 - A0, f"{time.time()-t0:.0f}s", flush=True)
