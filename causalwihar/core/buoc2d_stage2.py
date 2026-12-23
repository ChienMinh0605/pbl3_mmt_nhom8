"""Bước 2D: Tối ưu tầng 2 nhân quả (0% rò rỉ) trên top mô hình Pha 2C:
  - Nhánh A: TT_v3 (lọc tư thế mềm b_down) + EMPTY_v2 (LR 25 đặc trưng đa thang nhân quả, W & tau chọn OOF).
  - Nhánh B: CausalTCN_S2 (TCN nhân quả 6 tầng dilation 1..32, ch=24, ~23 KB Flash, thuần CNN-1D)
             trên 27 đặc trưng nhân quả, kèm delay=0s/6s/10s và tổ hợp với H8o+TT_v3+EMPTY_v2.
Bắt buộc vượt self-test nhân quả (max|diff| == 0.0) trước khi chạy.
KHÔNG sửa laptop/, models/, P10L*, kq_sk/*.
"""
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
import torch.nn.functional as F
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import confusion_matrix, f1_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from torch import nn

import bo_ct18 as CT
import buoc2_sang_loc as B2
import buoc2b_full_ct18 as F18
import buoc2b_tinh_chinh as B2B
import kiem_online as KO
import kiem_ttv2 as K2
import tn
import tn8
import trong

OUT_DIR = tn.HERE / "thu_nhanh"
K6 = KO.K6
CL10 = KO.CL10
Y6 = KO.Y6
R6 = KO.R6
ENV6L = B2.ENV6L
SPEC6L = B2.SPEC6L
DOP6L = B2.DOP6L

# Chỉ số lớp động từ CL10 (không hardcode!)
I_FALL = CL10.index("FALL")
I_LIE = CL10.index("LIE_DOWN")
I_WALK = CL10.index("WALK")
I_BEND = CL10.index("BEND")
I_SIT = CL10.index("SIT_DOWN")
I_STAND_UP = CL10.index("STAND_UP")
I_STAND = CL10.index("STAND")
I_STILL = CL10.index("STILL")
I_DOWN = CL10.index("DOWN")
I_EMPTY = CL10.index("EMPTY")
DT_IDX = [I_FALL, I_LIE, I_BEND, I_SIT, I_STAND_UP]
TT_COLS = [I_WALK, I_STAND, I_STILL, I_DOWN]
DUNG_COLS = [I_WALK, I_STAND, I_STILL]
K6_TO_IDX = {c: i for i, c in enumerate(K6)}


# --------------------------------------------------------------------------- Tiện ích nhân quả
def causal_ema(x, tau_s, dt=0.5):
    """EMA 100% nhân quả trên trục thời gian (axis=0)."""
    alpha = 1.0 - float(np.exp(-dt / tau_s))
    out = np.empty_like(x, dtype=np.float32)
    cur = x[0].copy()
    out[0] = cur
    for i in range(1, len(x)):
        cur = (1.0 - alpha) * cur + alpha * x[i]
        out[i] = cur
    return out


def compute_session_kinematics(s):
    """4 đặc trưng động học bất biến thang đo, NaN-safe, hình dạng (T, 4)."""
    E_raw = ENV6L[s].astype(np.float32)
    E = np.log(np.where(np.isfinite(E_raw), np.maximum(E_raw, 1e-5), np.nan))
    env_rel_max = np.nan_to_num(np.nanmax(E[:, 0, :], axis=1) - np.nanmin(E[:, 0, :], axis=1), nan=0.0, posinf=0.0, neginf=0.0)
    env_drop = np.nan_to_num(np.nanmax(E[:, 0, 12:24], axis=1) - np.nanmean(E[:, 0, 24:36], axis=1), nan=0.0, posinf=0.0, neginf=0.0)

    D = np.nan_to_num(DOP6L[s].astype(np.float32), nan=-20.0)
    dop_rat = (D[:, 4:8, 12:24].mean(1) - D[:, 0:2, 12:24].mean(1)).max(1)

    S = np.nan_to_num(SPEC6L[s].astype(np.float32), nan=-20.0)
    spec_rat = (S[:, 3:5, 6:12].mean(1) - S[:, 0:2, 6:12].mean(1)).max(1)

    return np.stack([env_rel_max, env_drop, dop_rat, spec_rat], axis=1).astype(np.float32)


def compute_causal_state_feats(p10, dg=None):
    """3 đặc trưng tư thế & thời gian nhân quả: [b_down_raw, log1p(t_since_act), log1p(t_since_walk)]."""
    n = len(p10)
    am = p10.argmax(1)
    p_act_max = p10[:, DT_IDX].max(1)
    p_walk = p10[:, I_WALK]
    b = 0.0
    t_act = 0.0
    t_walk = 0.0
    walk_run = 0
    b_arr = np.zeros(n, np.float32)
    ta_arr = np.zeros(n, np.float32)
    tw_arr = np.zeros(n, np.float32)
    for i in range(n):
        b_arr[i] = b
        ta_arr[i] = np.log1p(t_act)
        tw_arr[i] = np.log1p(t_walk)
        if dg is not None:
            if dg[i] in ("FALL", "LIE_DOWN"):
                b = 1.0
                walk_run = 0
            elif dg[i] in ("SIT_DOWN", "STAND_UP", "BEND"):
                b = 0.0
                walk_run = 0
            else:
                walk_run = walk_run + 1 if am[i] == I_WALK else 0
                if walk_run >= 3:
                    b = 0.0
        else:
            if p10[i, I_FALL] + p10[i, I_LIE] >= 0.5:
                b = 1.0
                walk_run = 0
            elif p10[i, I_SIT] + p10[i, I_STAND_UP] + p10[i, I_BEND] >= 0.5:
                b = 0.0
                walk_run = 0
            else:
                walk_run = walk_run + 1 if am[i] == I_WALK else 0
                if walk_run >= 3:
                    b = 0.0
        is_act_now = (p_act_max[i] >= 0.5) or (dg is not None and dg[i] in ("FALL", "LIE_DOWN", "SIT_DOWN", "STAND_UP", "BEND"))
        t_act = 0.0 if is_act_now else (t_act + 0.5)
        t_walk = 0.0 if p_walk[i] >= 0.5 else (t_walk + 0.5)
    return np.stack([b_arr, ta_arr, tw_arr], axis=1).astype(np.float32)


def gop_online_v3(p10, dg, pe, eta=0.0):
    """TT_v3 (100% online nhân quả): lọc tư thế mềm b_down(t) kết hợp chuyển trạng thái dg và P(DOWN)."""
    n = len(p10)
    out = np.array([KO.SANG[CL10[TT_COLS[i]]] for i in p10[:, TT_COLS].argmax(1)], object)
    kn = np.array([KO.SANG[CL10[DUNG_COLS[i]]] for i in p10[:, DUNG_COLS].argmax(1)], object)
    q_down = p10[:, I_DOWN] / (p10[:, I_DOWN] + p10[:, I_STAND] + p10[:, I_STILL] + 1e-6)
    am = p10.argmax(1)

    b_arr = np.zeros(n, dtype=np.float32)
    b = 0.0
    walk_run = 0
    emp_run = 0
    for i in range(n):
        b_arr[i] = b
        if dg[i] in ("FALL", "LIE_DOWN"):
            b = 1.0
            walk_run = 0
            emp_run = 0
        elif dg[i] in ("SIT_DOWN", "STAND_UP", "BEND"):
            b = 0.0
            walk_run = 0
            emp_run = 0
        else:
            walk_run = walk_run + 1 if am[i] == I_WALK else 0
            emp_run = emp_run + 1 if pe[i] else 0
            if walk_run >= 3 or emp_run >= 10:
                b = 0.0
            elif eta > 0.0:
                b = (1.0 - eta) * b + eta * float(q_down[i])

    is_act = np.isin(dg, list(KO.DICH))
    yen = np.isin(out, ["DOWN", "KHAC", "WALK"]) & ~is_act
    keep_walk = p10[:, I_WALK] >= 0.5
    post = np.where(keep_walk, "WALK", np.where(b_arr >= 0.5, "DOWN", kn))
    out[yen] = post[yen]
    out[np.isin(dg, ["FALL", "LIE_DOWN"])] = dg[np.isin(dg, ["FALL", "LIE_DOWN"])]
    out[np.isin(dg, ["BEND", "SIT_DOWN", "STAND_UP"])] = "KHAC"
    out[pe] = "EMPTY"
    return out


# --------------------------------------------------------------------------- Nhánh A: EMPTY_v2 (25 đặc trưng)
def build_empty_v2_feats(p10, dg=None):
    lp = np.log(np.maximum(p10.astype(np.float32), 1e-6))
    base4 = np.stack([p10[:, I_EMPTY], p10[:, I_DOWN], p10[:, DT_IDX].max(1), p10[:, I_WALK]], axis=1).astype(np.float32)
    emas = [causal_ema(base4, t_s) for t_s in (5.0, 15.0, 30.0)]
    st3 = compute_causal_state_feats(p10, dg=dg)
    F25 = np.hstack([lp, *emas, st3]).astype(np.float32)
    return np.nan_to_num(F25, nan=0.0, posinf=0.0, neginf=0.0)


def empty_v2_oof(P, Dg_map, Ptr_fn, Dgtr_fn, d2e_cap=2.5):
    F_te = {s: build_empty_v2_feats(P[s], Dg_map[s]) for s in P}
    F_tr_cache = {}
    out, choices = {}, []
    for s in P:
        Q = Ptr_fn(s)
        DQ = Dgtr_fn(s)
        q_keys = list(Q.keys())
        group_key = "ct18" if len(q_keys) > 10 else ("g" if s in CT.NEM9 else "n")
        for x in q_keys:
            if (group_key, x) not in F_tr_cache:
                F_tr_cache[(group_key, x)] = build_empty_v2_feats(Q[x], DQ[x])
        Xt = np.vstack([F_tr_cache[(group_key, x)][Y6[x] != None] for x in q_keys])  # noqa: E711
        yt = np.concatenate([Y6[x][Y6[x] != None] == "EMPTY" for x in q_keys])  # noqa: E711
        clf = make_pipeline(StandardScaler(), LogisticRegression(max_iter=3000, class_weight="balanced")).fit(Xt, yt)
        p_te = clf.predict_proba(F_te[s])[:, 1]
        q_probs = {x: clf.predict_proba(F_tr_cache[(group_key, x)])[:, 1] for x in q_keys}
        yt_q = np.concatenate([Y6[x][Y6[x] != None].astype(str) for x in q_keys])  # noqa: E711

        best = None  # (ef, W, tau)
        fb = None    # (d2e, -ef, W, tau)
        for W in (10, 20, 30):
            sm_q = {x: trong.tbnq(q_probs[x], W) for x in q_keys}
            gate_q = {x: (Q[x][:, DT_IDX].max(1) >= 0.5) | (q_probs[x] < 0.15) for x in q_keys}
            for tau in (0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70, 0.75):
                ep_q = np.concatenate([((sm_q[x] > tau) & ~gate_q[x])[Y6[x] != None] for x in q_keys])  # noqa: E711
                d2e = 100.0 * ep_q[yt_q == "DOWN"].mean()
                ef = f1_score(yt_q == "EMPTY", ep_q, zero_division=0)
                if fb is None or (d2e, -ef) < (fb[0], fb[1]):
                    fb = (d2e, -ef, W, tau)
                if d2e <= d2e_cap and (best is None or ef > best[0]):
                    best = (ef, W, tau)
        if best is not None:
            _, W_u, tau_u = best
        else:
            _, _, W_u, tau_u = fb
        choices.append((W_u, tau_u))
        out[s] = (trong.tbnq(p_te, W_u) > tau_u) & ~((P[s][:, DT_IDX].max(1) >= 0.5) | (p_te < 0.15))
    return out, choices


def select_eta_oof(P, Dg_map, Pe_map, Ptr_fn, Dgtr_fn, Petr_fn):
    out, etas = {}, []
    for s in P:
        Q = Ptr_fn(s)
        DQ = Dgtr_fn(s)
        PQ = Petr_fn(s)
        q_keys = list(Q.keys())
        yt_q = np.concatenate([Y6[x][Y6[x] != None].astype(str) for x in q_keys])  # noqa: E711
        best_eta, best_mac = 0.0, -1.0
        for eta in (0.0, 0.02, 0.05, 0.10):
            yp_q = np.concatenate([gop_online_v3(Q[x], DQ[x], PQ[x], eta=eta)[Y6[x] != None].astype(str) for x in q_keys])  # noqa: E711
            mac = float(f1_score(yt_q, yp_q, labels=K6, average="macro", zero_division=0))
            if mac > best_mac:
                best_mac, best_eta = mac, eta
        etas.append(best_eta)
        out[s] = gop_online_v3(P[s], Dg_map[s], Pe_map[s], eta=best_eta)
    return out, etas


# --------------------------------------------------------------------------- Nhánh B: CausalTCN_S2 (~23 KB Flash)
class ChannelLayerNorm(nn.Module):
    """Chuẩn hóa theo từng bước thời gian t (chỉ trên trục kênh C) -> 100% nhân quả tuyệt đối."""
    def __init__(self, ch, eps=1e-5):
        super().__init__()
        self.ln = nn.LayerNorm(ch, eps=eps)

    def forward(self, x):
        return self.ln(x.transpose(1, 2)).transpose(1, 2)


class CausalDSBlock(nn.Module):
    def __init__(self, ch, d, drop=0.2):
        super().__init__()
        self.pad = 2 * d
        self.dw = nn.Conv1d(ch, ch, 3, dilation=d, groups=ch, bias=False)
        self.pw = nn.Conv1d(ch, ch, 1, bias=False)
        self.norm = ChannelLayerNorm(ch)
        self.act = nn.ReLU()
        self.drop = nn.Dropout(drop)

    def forward(self, x):
        h = F.pad(x, (self.pad, 0))
        h = self.drop(self.act(self.norm(self.pw(self.dw(h)))))
        return x + h


class CausalTCN_S2(nn.Module):
    def __init__(self, cin=27, ch=24, n_out=6, drop=0.2):
        super().__init__()
        self.in_proj = nn.Sequential(nn.Conv1d(cin, ch, 1, bias=False), ChannelLayerNorm(ch), nn.ReLU())
        self.blocks = nn.Sequential(*[CausalDSBlock(ch, d, drop=drop) for d in (1, 2, 4, 8, 16, 32)])
        self.head = nn.Conv1d(ch, n_out, 1)

    def forward(self, x):
        return self.head(self.blocks(self.in_proj(x)))


def shift_future(x, delay_steps):
    """Đưa x[:, :, min(t + delay_steps, T-1)] vào bước t -> đầu ra t chỉ phụ thuộc x[0 .. t+delay_steps]."""
    if delay_steps <= 0:
        return x
    pad = x[:, :, -1:].expand(-1, -1, delay_steps)
    return torch.cat([x[:, :, delay_steps:], pad], dim=2)


def self_test_causality():
    torch.manual_seed(0)
    m = CausalTCN_S2(27, 24, 6).eval()
    n_params = sum(p.numel() for p in m.parameters())
    x1 = torch.randn(1, 27, 200)
    for d_steps in (0, 12, 20):
        t0 = 100
        x2 = x1.clone()
        x2[:, :, t0 + d_steps + 1:] += 10.0
        with torch.no_grad():
            y1 = m(shift_future(x1, d_steps))
            y2 = m(shift_future(x2, d_steps))
        diff = float((y1[:, :, :t0 + 1] - y2[:, :, :t0 + 1]).abs().max().item())
        assert diff == 0.0, f"Causality violation at delay={d_steps}: {diff}"
    print(f"SELF-TEST CausalTCN_S2 PASS! ({n_params} params ≈ {n_params*4/1024:.1f} KB f32, max|diff|=0.0 for delay=0/12/20)", flush=True)


def build_tcn_raw_feats(s, p10, kin_map):
    lp = np.log(np.maximum(p10.astype(np.float32), 1e-6))
    p = p10.astype(np.float32)
    st3 = compute_causal_state_feats(p10, dg=None)
    kin = kin_map[s]
    X = np.hstack([lp, p, st3, kin]).astype(np.float32)  # (T, 27)
    return np.nan_to_num(X, nan=0.0, posinf=0.0, neginf=0.0)


def fit_tcn_fold(X_list, y_list, seed, delay_steps, epochs=80, bs=6):
    torch.set_num_threads(4)
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    model = CausalTCN_S2(27, 24, 6, drop=0.2)

    all_x = np.vstack(X_list)
    mu = all_x.mean(0).astype(np.float32)
    sd = (all_x.std(0) + 1e-6).astype(np.float32)
    mu_t = torch.from_numpy(mu)[None, :, None]
    sd_t = torch.from_numpy(sd)[None, :, None]

    # Tính trọng số lớp (w_exp = 0.75)
    y_valid = np.concatenate([y[y >= 0] for y in y_list])
    cnt = np.bincount(y_valid, minlength=6).astype(np.float64)
    w_raw = np.where(cnt > 0, (len(y_valid) / (6.0 * np.maximum(cnt, 1.0))) ** 0.75, 0.0)
    w = w_raw / max(w_raw[cnt > 0].mean(), 1e-12)
    lossf = nn.CrossEntropyLoss(weight=torch.tensor(w, dtype=torch.float32), ignore_index=-100)

    n_ses = len(X_list)
    n_batch = int(np.ceil(n_ses / bs))
    opt = torch.optim.AdamW(model.parameters(), lr=3e-3, weight_decay=1e-2)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, 3e-3, total_steps=epochs * n_batch)

    Xt = [torch.from_numpy(x.T.copy()) for x in X_list]  # (27, T)
    yt = [torch.from_numpy(y.astype(np.int64)) for y in y_list]

    model.train()
    for _ in range(epochs):
        perm = rng.permutation(n_ses)
        for bi in np.array_split(perm, n_batch):
            ml = max(Xt[i].shape[1] for i in bi)
            bx = torch.zeros((len(bi), 27, ml), dtype=torch.float32)
            by = torch.full((len(bi), ml), -100, dtype=torch.long)
            for j, idx in enumerate(bi):
                L = Xt[idx].shape[1]
                x_s = Xt[idx].clone()
                if L < ml:
                    x_s = F.pad(x_s, (0, ml - L), mode="replicate")
                # Augment kênh log(p10) (0..10) rồi cập nhật lại p10 (10..20)
                scale = float(rng.uniform(0.8, 1.25))
                noise = torch.randn(10, ml) * 0.15
                lp_aug = x_s[:10] * scale + noise
                p_aug = torch.softmax(lp_aug, dim=0)
                x_s[:10] = lp_aug
                x_s[10:20] = p_aug
                bx[j] = x_s
                by[j, :L] = yt[idx]
            bx = (bx - mu_t) / sd_t
            bx = shift_future(bx, delay_steps)
            out = model(bx)
            loss = lossf(out, by)
            opt.zero_grad()
            loss.backward()
            opt.step()
            sched.step()
    model.eval()
    return model, mu_t, sd_t


def predict_tcn(model, mu_t, sd_t, X_raw, delay_steps):
    with torch.no_grad():
        x = torch.from_numpy(X_raw.T.copy()).unsqueeze(0)
        x = (x - mu_t) / sd_t
        x = shift_future(x, delay_steps)
        p = model(x).softmax(1)[0].T.numpy()
    return p


def decode_with_empty_cal(p6_map, p6_oof_fn, d2e_cap=2.5):
    """Nếu P(EMPTY) > tau và P(FALL)+P(LIE_DOWN) < 0.35 -> chọn EMPTY; tau chọn trên OOF train."""
    out, taus = {}, []
    for s, p in p6_map.items():
        Q = p6_oof_fn(s)
        q_keys = list(Q.keys())
        yt_q = np.concatenate([Y6[x][Y6[x] != None].astype(str) for x in q_keys])  # noqa: E711
        best_tau, best_ef = None, -1.0
        fb_tau, fb_d2e = 0.70, 100.0
        for tau in (0.35, 0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70, 0.75):
            ep_list = []
            for x in q_keys:
                qx = Q[x]
                epx = (qx[:, 4] > tau) & ((qx[:, 0] + qx[:, 1]) < 0.35)
                ep_list.append(epx[Y6[x] != None])  # noqa: E711
            ep_q = np.concatenate(ep_list)
            d2e = 100.0 * ep_q[yt_q == "DOWN"].mean()
            ef = f1_score(yt_q == "EMPTY", ep_q, zero_division=0)
            if d2e < fb_d2e:
                fb_d2e, fb_tau = d2e, tau
            if d2e <= d2e_cap and ef > best_ef:
                best_ef, best_tau = ef, tau
        tu = best_tau if best_tau is not None else fb_tau
        taus.append(tu)
        pr = np.array([K6[i] for i in p.argmax(1)], object)
        emp_on = (p[:, 4] > tu) & ((p[:, 0] + p[:, 1]) < 0.35)
        pr[emp_on] = "EMPTY"
        out[s] = pr
    return out, float(np.median(taus))


def print_row(tag, preds):
    f, mac, fp, fr, d2e, _ = K2.score_full(preds)
    ec = F18.empty_c_f1(preds)
    bat, tong, nham, nh_gio = F18.fall_events_metrics(preds)
    print(
        f"  {tag:30s} | " + " ".join(f"{c[:4]} {v:.3f}" for c, v in zip(K6, f))
        + f" | mac {mac:.3f} | D->E {d2e:.1f}% | EMP(c) {ec:.3f} | FALL {bat}/{tong} nhầm {nham} ({nh_gio:.1f}/h)",
        flush=True,
    )
    return dict(tag=tag, f=f, mac=mac, d2e=d2e, emp_c=ec, bat=bat, tong=tong, nham=nham, nh_gio=nh_gio)


def print_cm(title, preds):
    y_all = np.concatenate([Y6[s][Y6[s] != None].astype(str) for s in CT.CT18])  # noqa: E711
    p_all = np.concatenate([preds[s][Y6[s] != None].astype(str) for s in CT.CT18])  # noqa: E711
    cm = confusion_matrix(y_all, p_all, labels=K6)
    print(f"  [CM] {title}:", flush=True)
    print("    TRUE\\PRED " + " ".join(f"{c[:5]:>6s}" for c in K6), flush=True)
    for i, c in enumerate(K6):
        print(f"    {c[:9]:9s} " + " ".join(f"{cm[i,j]:6d}" for j in range(6)), flush=True)


def run_config(label, parts, kin_map, y_idx_map, run_delays=(6, 10)):
    print(f"\n==================== {label} ====================", flush=True)
    Pl, Pg, Pn, Pc = F18.load_weighted_combo(parts)
    rows = []

    for split, P, Poof_fn in [
        ("LOSO", Pl, lambda s: {x: Pl[x] for x in CT.CT18 if x != s}),
        ("CHEO", Pc, lambda s: Pg if s in CT.NEM9 else Pn),
    ]:
        print(f"--- {split} CT18 ---", flush=True)
        # Chuẩn bị H8o cho delay=6s và delay=10s
        ev6 = {s: F18.build_ev_features(s, P[s], 6.0) for s in CT.CT18}
        ev10 = {s: F18.build_ev_features(s, P[s], 10.0) for s in CT.CT18}
        if split == "CHEO":
            ev_g6 = {s: F18.build_ev_features(s, Pg[s], 6.0) for s in CT.GHE9}
            ev_n6 = {s: F18.build_ev_features(s, Pn[s], 6.0) for s in CT.NEM9}
            ev_g10 = {s: F18.build_ev_features(s, Pg[s], 10.0) for s in CT.GHE9}
            ev_n10 = {s: F18.build_ev_features(s, Pn[s], 10.0) for s in CT.NEM9}
            cg6 = F18.fit_ev_lr([(ev_g6[x][5], ev_g6[x][6]) for x in CT.GHE9])
            cn6 = F18.fit_ev_lr([(ev_n6[x][5], ev_n6[x][6]) for x in CT.NEM9])
            cg10 = F18.fit_ev_lr([(ev_g10[x][5], ev_g10[x][6]) for x in CT.GHE9])
            cn10 = F18.fit_ev_lr([(ev_n10[x][5], ev_n10[x][6]) for x in CT.NEM9])
            dg6 = {s: F18.apply_h8_online(s, P[s], 6.0, tre=0, clf=(cg6 if s in CT.NEM9 else cn6), pre_ev=ev6[s]) for s in CT.CT18}
            dg10 = {s: F18.apply_h8_online(s, P[s], 10.0, tre=1, clf=(cg10 if s in CT.NEM9 else cn10), pre_ev=ev10[s]) for s in CT.CT18}
            # OOF dg cho Pg/Pn (dùng chính clf đã học trên nhóm đó để chọn W/tau/eta — không chạm test!)
            dg6_g = {s: F18.apply_h8_online(s, Pg[s], 6.0, tre=0, clf=cg6, pre_ev=ev_g6[s]) for s in CT.GHE9}
            dg6_n = {s: F18.apply_h8_online(s, Pn[s], 6.0, tre=0, clf=cn6, pre_ev=ev_n6[s]) for s in CT.NEM9}
            dg10_g = {s: F18.apply_h8_online(s, Pg[s], 10.0, tre=1, clf=cg10, pre_ev=ev_g10[s]) for s in CT.GHE9}
            dg10_n = {s: F18.apply_h8_online(s, Pn[s], 10.0, tre=1, clf=cn10, pre_ev=ev_n10[s]) for s in CT.NEM9}
            dg6_tr_fn = lambda s: dg6_g if s in CT.NEM9 else dg6_n
            dg10_tr_fn = lambda s: dg10_g if s in CT.NEM9 else dg10_n
        else:
            clfs6 = {s: F18.fit_ev_lr([(ev6[x][5], ev6[x][6]) for x in CT.CT18 if x != s]) for s in CT.CT18}
            clfs10 = {s: F18.fit_ev_lr([(ev10[x][5], ev10[x][6]) for x in CT.CT18 if x != s]) for s in CT.CT18}
            dg6 = {s: F18.apply_h8_online(s, P[s], 6.0, tre=0, clf=clfs6[s], pre_ev=ev6[s]) for s in CT.CT18}
            dg10 = {s: F18.apply_h8_online(s, P[s], 10.0, tre=1, clf=clfs10[s], pre_ev=ev10[s]) for s in CT.CT18}
            dg6_tr_fn = lambda s: {x: dg6[x] for x in CT.CT18 if x != s}
            dg10_tr_fn = lambda s: {x: dg10[x] for x in CT.CT18 if x != s}

        # Baseline Pha 2C
        pe_cal, _ = F18.pt0_cal_preds(P, Poof_fn)
        pr_b6 = {s: K2.gop_online_v2(P[s], R6[s]["df"]["win_start"].to_numpy(), dg6[s], pe_cal[s]) for s in CT.CT18}
        pr_b10 = {s: K2.gop_online_v2(P[s], R6[s]["df"]["win_start"].to_numpy(), dg10[s], pe_cal[s]) for s in CT.CT18}
        rows.append(dict(label=label, split=split, **print_row("Base H8o_t0_s6+PT0cal", pr_b6)))
        rows.append(dict(label=label, split=split, **print_row("Base H8o_t1_s10+PT0cal", pr_b10)))

        # Nhánh A: TT_v3 + EMPTY_v2 (cap D->E <= 2.5%)
        pe_v2_6, ch6 = empty_v2_oof(P, dg6, Poof_fn, dg6_tr_fn, d2e_cap=2.5)
        pe_v2_10, ch10 = empty_v2_oof(P, dg10, Poof_fn, dg10_tr_fn, d2e_cap=2.5)
        # Đánh giá TT_v3 (eta = 0.0, 0.02, 0.05) + EMPTY_v2
        pr_a6_0 = {s: gop_online_v3(P[s], dg6[s], pe_v2_6[s], eta=0.0) for s in CT.CT18}
        pr_a6_05 = {s: gop_online_v3(P[s], dg6[s], pe_v2_6[s], eta=0.05) for s in CT.CT18}
        pr_a10_0 = {s: gop_online_v3(P[s], dg10[s], pe_v2_10[s], eta=0.0) for s in CT.CT18}
        pr_a10_05 = {s: gop_online_v3(P[s], dg10[s], pe_v2_10[s], eta=0.05) for s in CT.CT18}
        med_w6, med_t6 = int(np.median([w for w, _ in ch6])), float(np.median([t for _, t in ch6]))
        rows.append(dict(label=label, split=split, **print_row(f"A: t0_s6+EV2(W{med_w6},t{med_t6:.2f})", pr_a6_0)))
        rows.append(dict(label=label, split=split, **print_row("A: t0_s6+TTv3(0.05)+EV2", pr_a6_05)))
        rows.append(dict(label=label, split=split, **print_row("A: t1_s10+EV2", pr_a10_0)))
        rows.append(dict(label=label, split=split, **print_row("A: t1_s10+TTv3(0.05)+EV2", pr_a10_05)))

        # Nhánh B: CausalTCN_S2 (~23 KB, thuần CNN-1D)
        X_te_map = {s: build_tcn_raw_feats(s, P[s], kin_map) for s in CT.CT18}
        X_g_map = {s: build_tcn_raw_feats(s, Pg[s], kin_map) for s in CT.GHE9} if split == "CHEO" else None
        X_n_map = {s: build_tcn_raw_feats(s, Pn[s], kin_map) for s in CT.NEM9} if split == "CHEO" else None

        best_pred_for_cm = ("Base H8o_t1_s10+PT0cal", pr_b10, K2.score_full(pr_b10)[1])
        for delay_s in run_delays:
            d_steps = int(round(delay_s / 0.5))
            ts = time.time()
            P_tcn = {}
            P_oof_g, P_oof_n = {}, {}
            if split == "CHEO":
                # Train 3 seeds trên GHE9 OOF -> test NEM9; NEM9 OOF -> test GHE9
                for tr_ds, te_ds, X_tr_m, tag_o in [
                    (CT.GHE9, CT.NEM9, X_g_map, "g"),
                    (CT.NEM9, CT.GHE9, X_n_map, "n"),
                ]:
                    Xl = [X_tr_m[x] for x in tr_ds]
                    yl = [y_idx_map[x] for x in tr_ds]
                    models = [fit_tcn_fold(Xl, yl, sd, d_steps, epochs=80, bs=5) for sd in (0, 1, 2)]
                    for te in te_ds:
                        P_tcn[te] = np.mean([predict_tcn(m, mt, st, X_te_map[te], d_steps) for m, mt, st in models], 0)
                    # Lấy dự đoán trên chính tập train (chỉ để hiệu chuẩn tau EMPTY; không dùng cho test ngoài!)
                    for x in tr_ds:
                        px = np.mean([predict_tcn(m, mt, st, X_tr_m[x], d_steps) for m, mt, st in models], 0)
                        if tag_o == "g":
                            P_oof_g[x] = px
                        else:
                            P_oof_n[x] = px
                oof_fn = lambda s: P_oof_g if s in CT.NEM9 else P_oof_n
            else:
                # LOSO 18-fold trên loso_ct18
                for te in CT.CT18:
                    tr_ds = [x for x in CT.CT18 if x != te]
                    Xl = [X_te_map[x] for x in tr_ds]
                    yl = [y_idx_map[x] for x in tr_ds]
                    models = [fit_tcn_fold(Xl, yl, sd, d_steps, epochs=80, bs=6) for sd in (0, 1, 2)]
                    P_tcn[te] = np.mean([predict_tcn(m, mt, st, X_te_map[te], d_steps) for m, mt, st in models], 0)
                oof_fn = lambda s: {x: P_tcn[x] for x in CT.CT18 if x != s}
            el = time.time() - ts

            pr_raw = {s: np.array([K6[i] for i in P_tcn[s].argmax(1)], object) for s in CT.CT18}
            pr_cal, t_med = decode_with_empty_cal(P_tcn, oof_fn, d2e_cap=2.5)
            rows.append(dict(label=label, split=split, **print_row(f"B: TCN d={delay_s}s raw ({el:.0f}s)", pr_raw)))
            rows.append(dict(label=label, split=split, **print_row(f"B: TCN d={delay_s}s cal(t={t_med:.2f})", pr_cal)))

            # Trộn xác suất TCN với H8o+TTv3+EV2 (0.5/0.5 one-hot mềm / dùng trực tiếp P_tcn + hard vote hoặc P_tcn + H8o)
            if delay_s in (6, 10):
                ref_pr = pr_a6_05 if delay_s == 6 else pr_a10_05
                # Chuyển ref_pr thành phân phối xác suất mượt (0.85 tại lớp chọn, 0.03 lớp còn lại) để blend nhân quả
                P_mix = {}
                P_mix_g = {}
                for s in CT.CT18:
                    oh = np.full((len(ref_pr[s]), 6), 0.03, np.float32)
                    for i, c in enumerate(ref_pr[s]):
                        oh[i, K6_TO_IDX[c]] = 0.85
                    P_mix[s] = 0.5 * P_tcn[s] + 0.5 * oh
                pr_mix = {s: np.array([K6[i] for i in P_mix[s].argmax(1)], object) for s in CT.CT18}
                r_mix = print_row(f"Mix 50/50 TCN+A (d={delay_s}s)", pr_mix)
                rows.append(dict(label=label, split=split, **r_mix))
                if r_mix["mac"] > best_pred_for_cm[2]:
                    best_pred_for_cm = (f"Mix 50/50 TCN+A (d={delay_s}s)", pr_mix, r_mix["mac"])

            r_c = K2.score_full(pr_cal)[1]
            if r_c > best_pred_for_cm[2]:
                best_pred_for_cm = (f"B: TCN d={delay_s}s cal", pr_cal, r_c)

        print_cm(f"{label} | {split} | {best_pred_for_cm[0]}", best_pred_for_cm[1])
    return rows


def main():
    self_test_causality()
    B2B.check_temp_safe()

    kin_map = {s: compute_session_kinematics(s) for s in CT.CT18}
    y_idx_map = {}
    for s in CT.CT18:
        y = Y6[s]
        yi = np.full(len(y), -100, dtype=np.int64)
        for i, v in enumerate(y):
            if v is not None:
                yi[i] = K6_TO_IDX[str(v)]
        y_idx_map[s] = yi

    s5, s3 = (0, 1, 2, 3, 4), (0, 1, 2)
    configs = [
        ("Pure-C1 D5+D1 5s adabn (~406K)", [("D5_c1dom_mix_adabn", s5, 0.5), ("D1_c1dom_adabn", s5, 0.5)], (0, 6, 10)),
        ("Triple-CNN 5s adabn (~634K)", [("D5_c1dom_mix_adabn", s5, 0.4), ("D1_c1dom_adabn", s5, 0.3), ("D2_dilated_t_adabn", s5, 0.3)], (6, 10)),
        ("Hybrid Triple 5s+3s X3 (~3.1M)", [("D5_c1dom_mix_adabn", s5, 0.30), ("D1_c1dom_adabn", s5, 0.225), ("D2_dilated_t_adabn", s5, 0.225), ("X3_dop_dom", s3, 0.25)], (6, 10)),
    ]
    all_rows = []
    for lbl, parts, delays in configs:
        all_rows += run_config(lbl, parts, kin_map, y_idx_map, run_delays=delays)
        B2B.check_temp_safe()

    pickle.dump({"rows": all_rows}, open(OUT_DIR / "buoc2d_stage2_summary.pkl", "wb"))
    print("\n[ALL DONE] Đã lưu buoc2d_stage2_summary.pkl", flush=True)


if __name__ == "__main__":
    main()
