"""Pha 5B (Wave 5): Sàng lọc kiến trúc Stage-1 vật lý mạnh hơn (Pure-CNN, 95-130 KB/seed)
trên CHÉO 2 chiều (ghe9->nem9 & nem9->ghe9, 3 seed 0,1,2):
  - Tensor đầu vào dom34 = dom24 + 10 kênh bất biến thang đo (env_znorm, env_dt, dop_z_hi, dop_z_mid, dop_asym, spec_z_hi)
  - aug_domain_v5 + FULL Mixup (alpha=0.25, gồm cả EMPTY)
  - 3 ứng viên:
      D10_ms_phys:     CNN_MS_Phys (multi-scale stem k=3||7 + SE + Contrastive Temporal Pooling 7x96 -> 128 -> 10)
      D11_ms_phys_tab: CNN_MS_Phys + tab4 nhân quả [e_shift, e_width, e_aft_std, d_prev3] chuẩn hóa theo train
      D12_dil_wide:    CNN_T_Dil rộng c=(32,48,64,96) + Contrastive Temporal Pooling trên dom34
Chấm sạch TT_v2 + EMPTY-t35/t30, so solo & ensemble với D8+D5+D1 (0.778, FALL 0.722, LIE 0.634).
KHÔNG sửa laptop/, models/, P10L*, kq_sk/*, kiem_cuoi/.
"""
import copy
import os
import pickle
import time

os.environ.setdefault("TN_LUOI", "6L")
os.environ.setdefault("TN8_EMPTY", "1")
os.environ.setdefault("TN8_FULL", "1")
os.environ.setdefault("TN8_HINH", "1")
os.environ.setdefault("TN8_WALK", "1")

import numpy as np
import torch
from torch import nn

import bo_ct18 as CT
import buoc2_sang_loc as B2
import buoc2b_full_ct18 as F18
import buoc2b_tinh_chinh as B2B
import kiem_online as KO
import tn
import tn8

OUT_DIR = tn.HERE / "thu_nhanh"
PID = os.getpid()
R6 = KO.R6
HINH13 = KO.HINH13
ENV6L = B2.ENV6L


def atomic_dump_pid(obj, path):
    tmp = path.with_suffix(f".tmp.{PID}")
    with open(tmp, "wb") as f:
        pickle.dump(obj, f)
    tmp.rename(path)


# --------------------------------------------------------------------------- dom34 & tab4 (100% nhân quả)
def build_dom34():
    Xs24 = B2.build_inputs(use_dom24=True)
    Xs34 = {}
    for s, X24 in Xs24.items():
        X24 = np.nan_to_num(X24.astype(np.float32), nan=0.0, posinf=0.0, neginf=0.0)
        E = X24[:, 0:3, :]
        S = X24[:, 3:9, :]
        D = X24[:, 9:19, :]

        env_z = np.clip((E - E.mean(axis=2, keepdims=True)) / (E.std(axis=2, keepdims=True) + 1e-4), -5.0, 5.0)
        env_dt = np.diff(E, axis=2, prepend=E[:, :, :1])

        d_hi = D[:, 5:9, :].mean(axis=1, keepdims=True)
        d_mid = D[:, 2:5, :].mean(axis=1, keepdims=True)
        d_lo = D[:, 1:4, :].mean(axis=1, keepdims=True)
        dop_z_hi = np.clip((d_hi - d_hi.mean(axis=2, keepdims=True)) / (d_hi.std(axis=2, keepdims=True) + 1e-4), -5.0, 5.0)
        dop_z_mid = np.clip((d_mid - d_mid.mean(axis=2, keepdims=True)) / (d_mid.std(axis=2, keepdims=True) + 1e-4), -5.0, 5.0)
        dop_asym = d_hi - d_lo

        s_hi = S[:, 3:5, :].mean(axis=1, keepdims=True)
        spec_z_hi = np.clip((s_hi - s_hi.mean(axis=2, keepdims=True)) / (s_hi.std(axis=2, keepdims=True) + 1e-4), -5.0, 5.0)

        X34 = np.concatenate([X24, env_z, env_dt, dop_z_hi, dop_z_mid, dop_asym, spec_z_hi], axis=1).astype(np.float32)
        Xs34[s] = np.nan_to_num(X34, nan=0.0, posinf=0.0, neginf=0.0)
    return Xs34


def build_tab4():
    """4 scalar vật lý nhân quả không phụ thuộc nhãn/p10: [e_shift, e_width, e_aft_std, d_prev3]."""
    tabs = {}
    for s in CT.CT18:
        ws = R6[s]["df"]["win_start"].to_numpy()
        E_raw = ENV6L[s].astype(np.float32)
        E = np.log(np.where(np.isfinite(E_raw), np.maximum(E_raw, 1e-5), np.nan))
        e0 = np.nan_to_num(E[:, 0, :], nan=0.0, posinf=0.0, neginf=0.0)
        e_pre = e0[:, 0:12].mean(1)
        e_mid = e0[:, 12:24]
        e_aft_s = e0[:, 24:36]
        e_shift = e_aft_s.mean(1) - e_pre
        e_rise = e_mid.max(1) - e_pre
        e_aft_std = e_aft_s.std(1)
        thr = e_pre[:, None] + 0.5 * np.maximum(e_rise[:, None], 1e-4)
        e_width = (e_mid > thr).mean(1).astype(np.float32)

        th, H = HINH13[s]
        idx = np.clip(np.searchsorted(th, ws + 1.5), 0, len(th) - 1)
        Hw = np.nan_to_num(H[idx].astype(np.float32), nan=0.0, posinf=0.0, neginf=0.0)
        Hw_n = Hw / (np.linalg.norm(Hw, axis=1, keepdims=True) + 1e-8)
        d_prev3 = np.array([1.0 - float(np.dot(Hw_n[t], Hw_n[max(0, t - 6)])) for t in range(len(ws))], dtype=np.float32)

        T4 = np.column_stack([e_shift, e_width, e_aft_std, d_prev3]).astype(np.float32)
        tabs[s] = np.nan_to_num(T4, nan=0.0, posinf=0.0, neginf=0.0)
    return tabs


def aug_domain_v5(x, rng):
    b, c, t = x.shape
    k = rng.integers(-2, 3, size=b)
    idx = np.clip(np.arange(t)[None, :] - k[:, None], 0, t - 1)
    out = np.take_along_axis(x, idx[:, None, :], axis=2).copy()

    sc = rng.uniform(0.70, 1.30, size=(b, 1, 1)).astype(np.float32)
    sh_base = rng.uniform(-0.60, 0.60, size=(b, 1, 1)).astype(np.float32)
    out[:, :19, :] *= sc
    for a, z in ((0, 3), (3, 9), (9, 19)):
        out[:, a:z, :] += sh_base + rng.uniform(-0.18, 0.18, size=(b, 1, 1)).astype(np.float32)
    if c > 19:
        out[:, 19:24, :] *= rng.uniform(0.85, 1.15, size=(b, 1, 1)).astype(np.float32)
    out += rng.normal(0.0, 0.05, size=(b, c, t)).astype(np.float32)
    return out


# --------------------------------------------------------------------------- Kiến trúc CNN-1D v5 (Pure CNN, 95-130 KB/s)
class SEBlock(nn.Module):
    def __init__(self, c, r=4):
        super().__init__()
        mid = max(c // r, 4)
        self.fc = nn.Sequential(nn.Linear(c, mid), nn.ReLU(), nn.Linear(mid, c), nn.Sigmoid())

    def forward(self, x):
        return x * self.fc(x.mean(2)).unsqueeze(2)


class DSSEBlock(nn.Module):
    def __init__(self, cin, cout, k=5, stride=2, dilation=1):
        super().__init__()
        pad = (k - 1) // 2 * dilation
        self.conv = nn.Sequential(
            nn.Conv1d(cin, cin, k, stride=stride, padding=pad, dilation=dilation, groups=cin, bias=False),
            nn.Conv1d(cin, cout, 1, bias=False),
            nn.BatchNorm1d(cout),
            nn.ReLU(),
        )
        self.se = SEBlock(cout, r=4)

    def forward(self, x):
        return self.se(self.conv(x))


def contrastive_pool9(h):
    """Physics-Aware Contrastive Temporal Pooling trên 9 bước (0:3=bef, 3:6=mid, 6:9=aft) -> 7*C."""
    bef = h[:, :, 0:3].mean(2)
    mid = h[:, :, 3:6].mean(2)
    mid_max = h[:, :, 3:6].amax(2)
    aft = h[:, :, 6:9].mean(2)
    aft_std = h[:, :, 6:9].std(2, unbiased=False)
    return torch.cat([bef, mid, mid_max, aft, aft_std, aft - bef, mid_max - aft], dim=1)


class CNN_MS_Phys(nn.Module):
    def __init__(self, cin=34, n_out=10, use_tab=0, drop=0.35):
        super().__init__()
        self.use_tab = use_tab
        self.s3 = nn.Conv1d(cin, 20, 3, 1, 1, bias=False)
        self.s7 = nn.Conv1d(cin, 20, 7, 1, 3, bias=False)
        self.bn0 = nn.BatchNorm1d(40)
        self.act0 = nn.ReLU()
        self.b1 = DSSEBlock(40, 40, k=5, stride=2, dilation=1)   # 36 -> 18
        self.b2 = DSSEBlock(40, 48, k=5, stride=2, dilation=1)   # 18 -> 9
        self.b3 = DSSEBlock(48, 56, k=5, stride=1, dilation=2)   # 9 -> 9
        self.fc1 = nn.Sequential(nn.Linear(7 * 56, 36), nn.BatchNorm1d(36), nn.ReLU(), nn.Dropout(drop))
        self.head = nn.Linear(36 + use_tab, n_out)

    def forward(self, x, tab=None):
        h = self.act0(self.bn0(torch.cat([self.s3(x), self.s7(x)], dim=1)))
        h = self.b3(self.b2(self.b1(h)))
        z = self.fc1(contrastive_pool9(h))
        if self.use_tab > 0:
            z = torch.cat([z, tab], dim=1)
        return self.head(z)


class CNN_Dil_Wide(nn.Module):
    def __init__(self, cin=34, n_out=10, drop=0.35):
        super().__init__()
        self.body = nn.Sequential(
            nn.Conv1d(cin, 24, 5, 1, 2, bias=False), nn.BatchNorm1d(24), nn.ReLU(),
            DSSEBlock(24, 36, k=5, stride=2, dilation=1),  # 36 -> 18
            DSSEBlock(36, 48, k=5, stride=2, dilation=1),  # 18 -> 9
            nn.Conv1d(48, 48, 5, stride=1, padding=4, dilation=2, groups=48, bias=False),
            nn.Conv1d(48, 56, 1, bias=False), nn.BatchNorm1d(56), nn.ReLU(),
        )
        self.fc1 = nn.Sequential(nn.Linear(7 * 56, 36), nn.BatchNorm1d(36), nn.ReLU(), nn.Dropout(drop))
        self.head = nn.Linear(36, n_out)

    def forward(self, x, tab=None):
        return self.head(self.fc1(contrastive_pool9(self.body(x))))


def make_model_v5(kind, cin=34, n_out=10):
    if kind == "D10_ms_phys":
        return CNN_MS_Phys(cin=cin, n_out=n_out, use_tab=0, drop=0.35)
    if kind == "D11_ms_phys_tab":
        return CNN_MS_Phys(cin=cin, n_out=n_out, use_tab=4, drop=0.35)
    if kind == "D12_dil_wide":
        return CNN_Dil_Wide(cin=cin, n_out=n_out, drop=0.35)
    raise ValueError(kind)


def fit_v5(kind, cin, n_out, Xtr, Ttr, ytr, seed):
    torch.set_num_threads(4)
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    model = make_model_v5(kind, cin, n_out)
    use_tab = (kind == "D11_ms_phys_tab")

    med = np.median(Xtr, axis=(0, 2))[None, :, None].astype(np.float32)
    sd = (Xtr.std(axis=(0, 2))[None, :, None] + 1e-6).astype(np.float32)
    Xtr_n = ((Xtr - med) / sd).astype(np.float32)
    if use_tab:
        t_mu = Ttr.mean(0, keepdims=True).astype(np.float32)
        t_sd = (Ttr.std(0, keepdims=True) + 1e-6).astype(np.float32)
        Ttr_n = ((Ttr - t_mu) / t_sd).astype(np.float32)
    else:
        t_mu = t_sd = Ttr_n = None

    epochs, bs = 50, 256
    n_batch = int(np.ceil(len(Xtr_n) / bs))
    opt = torch.optim.AdamW(model.parameters(), 3e-3, weight_decay=2e-3)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, 3e-3, total_steps=epochs * n_batch)

    n = np.bincount(ytr, minlength=n_out).astype(np.float64)
    w_raw = np.where(n > 0, (len(ytr) / (n_out * np.maximum(n, 1.0))) ** 0.80, 0.0)
    w = w_raw / max(w_raw[n > 0].mean(), 1e-12)
    lossf = nn.CrossEntropyLoss(weight=torch.tensor(w, dtype=torch.float32))

    model.train()
    for _ in range(epochs):
        perm = rng.permutation(len(Xtr_n))
        for bi in np.array_split(perm, n_batch):
            xb = torch.from_numpy(aug_domain_v5(Xtr_n[bi], rng))
            yb = torch.from_numpy(ytr[bi].astype(np.int64))
            tb = torch.from_numpy(Ttr_n[bi]) if use_tab else None
            if rng.random() < 0.5:
                lam = float(rng.beta(0.25, 0.25))
                idx2 = torch.from_numpy(rng.permutation(len(xb)))
                xb_m = lam * xb + (1.0 - lam) * xb[idx2]
                tb_m = (lam * tb + (1.0 - lam) * tb[idx2]) if use_tab else None
                out = model(xb_m, tb_m)
                loss = lam * lossf(out, yb) + (1.0 - lam) * lossf(out, yb[idx2])
            else:
                loss = lossf(model(xb, tb), yb)
            opt.zero_grad()
            loss.backward()
            opt.step()
            sched.step()
    model.eval()
    return model, med, sd, t_mu, t_sd, sum(p.numel() for p in model.parameters())


def predict_v5_3modes(model, Xte_n, Tte_n=None, chunk=64, mom=0.05, alpha=0.8, var_floor=0.25, bs=512):
    # frozen
    p_frz_l = []
    with torch.no_grad():
        for i in range(0, len(Xte_n), bs):
            xb = torch.from_numpy(np.ascontiguousarray(Xte_n[i:i + bs], np.float32))
            tb = torch.from_numpy(np.ascontiguousarray(Tte_n[i:i + bs], np.float32)) if Tte_n is not None else None
            p_frz_l.append(model(xb, tb).softmax(1).numpy())
    p_frz = np.vstack(p_frz_l)

    # causal adabn
    ma = copy.deepcopy(model).eval()
    bns_a = [mod for mod in ma.modules() if isinstance(mod, nn.BatchNorm1d)]
    for bn in bns_a:
        bn.momentum = mom
    p_ada_l = []
    with torch.no_grad():
        for i in range(0, len(Xte_n), chunk):
            xb = torch.from_numpy(np.ascontiguousarray(Xte_n[i:i + chunk], np.float32))
            tb = torch.from_numpy(np.ascontiguousarray(Tte_n[i:i + chunk], np.float32)) if Tte_n is not None else None
            for bn in bns_a:
                bn.eval()
            p_ada_l.append(ma(xb, tb).softmax(1).numpy())
            if len(xb) >= 2:
                for bn in bns_a:
                    bn.train()
                _ = ma(xb, tb)
    p_ada = np.vstack(p_ada_l)

    # anchored causal adabn
    mn = copy.deepcopy(model).eval()
    bns_n = [mod for mod in mn.modules() if isinstance(mod, nn.BatchNorm1d)]
    mu0s = [bn.running_mean.clone() for bn in bns_n]
    var0s = [bn.running_var.clone() for bn in bns_n]
    mu_e = [u.clone() for u in mu0s]
    var_e = [v.clone() for v in var0s]
    for bn in bns_n:
        bn.momentum = mom
    p_anc_l = []
    with torch.no_grad():
        for i in range(0, len(Xte_n), chunk):
            xb = torch.from_numpy(np.ascontiguousarray(Xte_n[i:i + chunk], np.float32))
            tb = torch.from_numpy(np.ascontiguousarray(Tte_n[i:i + chunk], np.float32)) if Tte_n is not None else None
            for bn, u0, v0, ue, ve in zip(bns_n, mu0s, var0s, mu_e, var_e):
                bn.running_mean.copy_((1.0 - alpha) * u0 + alpha * ue)
                bn.running_var.copy_((1.0 - alpha) * v0 + alpha * torch.maximum(ve, var_floor * v0))
                bn.eval()
            p_anc_l.append(mn(xb, tb).softmax(1).numpy())
            if len(xb) >= 2:
                for bn, ue, ve in zip(bns_n, mu_e, var_e):
                    bn.running_mean.copy_(ue)
                    bn.running_var.copy_(ve)
                    bn.train()
                _ = mn(xb, tb)
                for j, bn in enumerate(bns_n):
                    mu_e[j] = bn.running_mean.clone()
                    var_e[j] = bn.running_var.clone()
    p_anc = np.vstack(p_anc_l)
    return p_frz, p_ada, p_anc


def main():
    torch.set_num_threads(4)
    print(f"[START] buoc5b_screen_stage1_v5.py | PID={PID}", flush=True)
    B2B.check_temp_safe()

    for kind in ("D10_ms_phys", "D11_ms_phys_tab", "D12_dil_wide"):
        m = make_model_v5(kind, 34, len(tn.CLASSES))
        np_ = sum(p.numel() for p in m.parameters())
        tb = torch.zeros(2, 4) if kind == "D11_ms_phys_tab" else None
        assert m(torch.zeros(2, 34, 36), tb).shape == (2, len(tn.CLASSES))
        print(f"  [ARCH] {kind:18s}: {np_:6d} params ≈ {np_*4/1024:.1f} KB f32/seed", flush=True)

    Ys = {s: tn8.nhan8(B2.R8[s]) for s in CT.CT18}
    Xs34 = build_dom34()
    Tabs = build_tab4()

    saved = {}
    for kind in ("D10_ms_phys", "D11_ms_phys_tab", "D12_dil_wide"):
        f_frz = OUT_DIR / f"P_{kind}_frz_cheo.pkl"
        f_ada = OUT_DIR / f"P_{kind}_adabn_cheo.pkl"
        f_anc = OUT_DIR / f"P_{kind}_anc80_cheo.pkl"
        if f_frz.exists() and f_ada.exists() and f_anc.exists():
            print(f"  [SKIP] {kind}", flush=True)
            saved[kind] = (
                pickle.load(open(f_frz, "rb"))["P"],
                pickle.load(open(f_ada, "rb"))["P"],
                pickle.load(open(f_anc, "rb"))["P"],
            )
            continue

        use_tab = (kind == "D11_ms_phys_tab")
        P_frz, P_ada, P_anc = {}, {}, {}
        t0 = time.time()
        n_params = 0
        for tr_ds, te_ds, tag in [(CT.GHE9, CT.NEM9, "ghe9->nem9"), (CT.NEM9, CT.GHE9, "nem9->ghe9")]:
            Xtr = np.concatenate([Xs34[s][Ys[s] != None] for s in tr_ds])  # noqa: E711
            Ttr = np.concatenate([Tabs[s][Ys[s] != None] for s in tr_ds])  # noqa: E711
            ytr = tn.chi_so(np.concatenate([Ys[s][Ys[s] != None] for s in tr_ds]).astype(str))  # noqa: E711
            for sd in (0, 1, 2):
                ts = time.time()
                model, med, sd_arr, t_mu, t_sd, n_params = fit_v5(kind, 34, len(tn.CLASSES), Xtr, Ttr, ytr, sd)
                for s in te_ds:
                    Xte_n = ((Xs34[s] - med) / sd_arr).astype(np.float32)
                    Tte_n = ((Tabs[s] - t_mu) / t_sd).astype(np.float32) if use_tab else None
                    pf, pa, pn = predict_v5_3modes(model, Xte_n, Tte_n)
                    assert np.isfinite(pf).all() and np.isfinite(pa).all() and np.isfinite(pn).all()
                    P_frz[(sd, s)], P_ada[(sd, s)], P_anc[(sd, s)] = pf, pa, pn
                print(f"  {kind} {tag} s={sd}: {time.time()-ts:.1f}s", flush=True)
            B2B.check_temp_safe()
        el = time.time() - t0
        for pth, P in ((f_frz, P_frz), (f_ada, P_ada), (f_anc, P_anc)):
            atomic_dump_pid({"P": P, "n_params": n_params, "elapsed": el}, pth)
        print(f"[DONE] {kind}: {n_params} params ({n_params*4/1024:.1f} KB/seed), tổng {el:.1f}s", flush=True)
        saved[kind] = (P_frz, P_ada, P_anc)

    print("\n================ BẢNG CHÉO PHA 5B (TT_v2 + EMPTY-t35/t30) ================", flush=True)
    for kind in ("D10_ms_phys", "D11_ms_phys_tab", "D12_dil_wide"):
        pf, pa, pn = saved[kind]
        B2.eval_p(f"{kind} frozen", pf)
        B2.eval_p(f"{kind} adabn(0.05)", pa, also_t30=True)
        B2.eval_p(f"{kind} anc80(0.8)", pn, also_t30=True)

    def load_cheo_3s(nm):
        P = {}
        for sp, ds in [("cheo_ghe9_nem9", CT.NEM9), ("cheo_nem9_ghe9", CT.GHE9)]:
            d = OUT_DIR / "full_ct18" / nm / sp
            for sd in (0, 1, 2):
                for s in ds:
                    P[(sd, s)] = pickle.load(open(d / f"{s}_{sd}.pkl", "rb"))
        return P

    d8a = load_cheo_3s("D8_dil_mix_adabn")
    d5a = load_cheo_3s("D5_c1dom_mix_adabn")
    d1a = load_cheo_3s("D1_c1dom_adabn")

    print("\n--- TỔ HỢP ADABN VỚI D8+D5+D1 (3 seed) ---", flush=True)
    B2.eval_p("Ref: D8+D5+D1 (35/35/30)", {k: 0.35 * d8a[k] + 0.35 * d5a[k] + 0.30 * d1a[k] for k in d5a}, also_t30=True)
    for kind in ("D10_ms_phys", "D11_ms_phys_tab", "D12_dil_wide"):
        qa = saved[kind][1]
        B2.eval_p(f"{kind} + D5 + D1 (40/30/30)", {k: 0.40 * qa[k] + 0.30 * d5a[k] + 0.30 * d1a[k] for k in d5a}, also_t30=True)
        B2.eval_p(f"{kind} + D8 + D5 + D1 (25 each)", {k: 0.25 * (qa[k] + d8a[k] + d5a[k] + d1a[k]) for k in d5a}, also_t30=True)
    # Gợi ý tổ hợp 2 kiến trúc tốt nhất
    p10, p11, p12 = saved["D10_ms_phys"][1], saved["D11_ms_phys_tab"][1], saved["D12_dil_wide"][1]
    B2.eval_p("D10 + D12 + D8 + D5 + D1 (20 each)", {k: 0.20 * (p10[k] + p12[k] + d8a[k] + d5a[k] + d1a[k]) for k in d5a}, also_t30=True)
    B2.eval_p("D11 + D12 + D8 + D5 + D1 (20 each)", {k: 0.20 * (p11[k] + p12[k] + d8a[k] + d5a[k] + d1a[k]) for k in d5a}, also_t30=True)

    print("\n[ALL DONE] buoc5b_screen_stage1_v5.py hoàn tất!", flush=True)


if __name__ == "__main__":
    main()
