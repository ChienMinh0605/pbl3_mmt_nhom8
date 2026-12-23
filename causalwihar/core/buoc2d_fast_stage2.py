"""Bước 2D-v2 (Nhanh ~10x, 0% rò rỉ):
  - Phần 1: EMPTY_v2 (LR 25 đặc trưng đa thang nhân quả, W & tau chọn OOF, D->E <= 2.5%)
            + Split-Head D1-EMPTY (dùng D1 cho EMPTY_v2, D5/Triple cho động tác -> 0 KB Flash thêm!).
  - Phần 2: H8_v2 (32 đặc trưng vật lý bất biến thang đo) + tùy chọn lọc sự kiện giả H8_v2_none.
  - Phần 3: CausalTCN_S2 v2 (~20 KB Flash, BatchNorm1d nhân quả ở eval(), CÓ đầu vào xác suất H8_v2,
            33 kênh, crop L=512, bs=12, epochs=60, 6 luồng).
Bắt buộc vượt self_test_causality_bn() (max|diff| == 0.0) trước khi chạy.
KHÔNG sửa laptop/, models/, P10L*, kq_sk/*.
"""
import os
import pickle
import time
from collections import Counter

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
import buoc2d_stage2 as D2S
import dong_tac as DT
import kiem_online as KO
import kiem_ttv2 as K2
import tn
import tn8
import trong
from tu_the import AC, su_kien

OUT_DIR = tn.HERE / "thu_nhanh"
K6 = KO.K6
CL10 = KO.CL10
DT6 = KO.DT6
R6 = KO.R6
Y6 = KO.Y6
HINH13 = KO.HINH13
ENV6L = B2.ENV6L
SPEC6L = B2.SPEC6L
DOP6L = B2.DOP6L

I_FALL = CL10.index("FALL")
I_LIE = CL10.index("LIE_DOWN")
I_WALK = CL10.index("WALK")
I_DOWN = CL10.index("DOWN")
I_EMPTY = CL10.index("EMPTY")
DT_IDX = D2S.DT_IDX
K6_TO_IDX = D2S.K6_TO_IDX


# --------------------------------------------------------------------------- Phần 2: H8_v2 (32 đặc trưng)
def build_ev_features_v2(s, p10, wait_s=6.0):
    ws = R6[s]["df"]["win_start"].to_numpy()
    p6 = tn8.sang6(tn8.ve9(p10))
    ev = su_kien(p6, ws)
    p9 = tn8.ve9(p10)
    pr = p9[:, [2, 6, 7]]

    D = np.nan_to_num(DOP6L[s].astype(np.float32), nan=-20.0)
    d_rat = (D[:, 4:8, 12:24].mean(1) - D[:, 0:2, 12:24].mean(1)).max(1)

    S = np.nan_to_num(SPEC6L[s].astype(np.float32), nan=-20.0)
    spec_rat = (S[:, 3:5, 6:12].mean(1) - S[:, 0:2, 6:12].mean(1)).max(1)

    E_raw = ENV6L[s].astype(np.float32)
    E = np.log(np.where(np.isfinite(E_raw), np.maximum(E_raw, 1e-5), np.nan))
    e_pre = np.nanmean(E[:, 0, 0:12], axis=1)
    e_mid_slice = E[:, 0, 12:24]
    e_mid_max = np.nanmax(e_mid_slice, axis=1)
    e_aft = np.nanmean(E[:, 0, 24:36], axis=1)
    e_aft_std_arr = np.nan_to_num(np.nanstd(E[:, 0, 24:36], axis=1), nan=0.0, posinf=0.0, neginf=0.0)
    e_drop = np.nan_to_num(e_mid_max - e_aft, nan=0.0, posinf=0.0, neginf=0.0)
    e_rise = np.nan_to_num(e_mid_max - e_pre, nan=0.0, posinf=0.0, neginf=0.0)
    e_mid_safe = np.where(np.isfinite(e_mid_slice), e_mid_slice, -1e9)
    e_pk_pos = np.argmax(e_mid_safe, axis=1).astype(np.float32) / 11.0

    sau_list, truoc_list, F32 = [], [], []
    for k, e in enumerate(ev):
        a = ws[e[-1]] + 3.0
        b = min(a + wait_s, ws[ev[k + 1][0]] if k + 1 < len(ev) else np.inf)
        m_s = (ws >= a) & (ws + 3.0 <= b)
        vs = pr[m_s].mean(0) if m_s.any() and pr[m_s].mean(0).sum() > 1e-12 else None
        if vs is not None:
            vs = vs / vs.sum()
        sau_list.append(vs)

        b_t = ws[e[0]]
        a_t = max(b_t - 10.0, ws[ev[k - 1][-1]] + 3.0 if k else -np.inf)
        m_t = (ws >= a_t) & (ws + 3.0 <= b_t)
        vt = pr[m_t].mean(0) if m_t.any() and pr[m_t].mean(0).sum() > 1e-12 else None
        if vt is not None:
            vt = vt / vt.sum()
        truoc_list.append(vt)

        m_wb = (ws >= b_t - 5.0) & (ws + 3.0 <= b_t)
        p_walk_bef = float(p10[m_wb, I_WALK].mean()) if m_wb.any() else 0.0
        p_down_aft = float(p10[m_s, I_DOWN].mean()) if m_s.any() else 0.0
        p_fl_rat = float(np.log((p6[e, 0].mean() + 1e-4) / (p6[e, 1].mean() + 1e-4)))
        pk_i = e[int(np.argmax(e_rise[e]))]
        f = [
            p6[e].mean(0),
            p6[e].max(0),
            [np.log(len(e))],
            np.ones(3) / 3 if vs is None else vs, [0.0 if vs is None else 1.0],
            np.ones(3) / 3 if vt is None else vt, [0.0 if vt is None else 1.0],
            [float(d_rat[e].max()), float(d_rat[e].mean()), float(e_drop[e].max())],
            [
                float(e_rise[e].max()),
                float(e_aft_std_arr[e].mean()),
                float(e_pk_pos[pk_i]),
                float(spec_rat[e].max()),
                p_fl_rat,
                p_walk_bef,
                p_down_aft,
                float(p6[e, 2].min()),
            ],
        ]
        F32.append(np.concatenate(f))

    yR = DT.nhan_dong_tac(R6[s])
    Y, Y6_ev = [], []
    for e in ev:
        c = Counter(v for v in yR[e] if v not in (None, "NONE"))
        lab = c.most_common(1)[0][0] if c else None
        Y.append(lab)
        Y6_ev.append("NONE" if lab is None else lab)
    F_arr = np.nan_to_num(np.array(F32, dtype=np.float32).reshape(len(ev), 32), nan=0.0, posinf=0.0, neginf=0.0)
    return p6, ws, ev, sau_list, truoc_list, F_arr, Y, Y6_ev


def fit_ev_lr_5(feats_list):
    X = np.vstack([F[[i for i, y in enumerate(Y) if y is not None]] for F, Y in feats_list if any(y is not None for y in Y)])
    y = np.concatenate([[v for v in Y if v is not None] for _, Y in feats_list if any(y is not None for y in Y)])
    return make_pipeline(StandardScaler(), LogisticRegression(max_iter=3000, class_weight="balanced")).fit(X, y)


def fit_ev_lr_6(feats_list):
    X = np.vstack([F for F, _ in feats_list if len(F)])
    y = np.concatenate([Y for _, Y in feats_list if len(Y)])
    return make_pipeline(StandardScaler(), LogisticRegression(max_iter=3000, class_weight="balanced")).fit(X, y)


def apply_h8_probs(s, p10, wait_s=6.0, tre=0, clf=None, pre_ev=None, use_v1_24=False):
    p6, ws, ev, sau_list, _, F, *_ = pre_ev
    F_use = F[:, :24] if use_v1_24 else F
    Qn = None
    if clf is not None and len(ev):
        pr = clf.predict_proba(F_use)
        ci = list(clf.classes_)
        Qn = [np.array([pr[i][ci.index(c)] if c in ci else 1e-6 for c in AC]) for i in range(len(pr))]
    lp = B2.loc_delta_fast(p6, ws, HINH13[s], tre=tre, giu_nga=0.5, sau=sau_list, Qn=Qn, win_ev=20)
    return lp, DT6[lp.argmax(1)]


def apply_none_reject(ev, p6, dg_base, p_none_ev, none_tau):
    if none_tau >= 1.0 or not len(ev):
        return dg_base
    dg = dg_base.copy()
    for k, e in enumerate(ev):
        if p_none_ev[k] > none_tau and p6[e, 0].max() < 0.55:
            dg[e] = "NONE"
    return dg


def select_none_tau_oof(P, ev_map, dg_map, pnone_map, pe_map, tr_fn, dg_tr_fn, pnone_tr_fn, pe_tr_fn):
    out, taus = {}, []
    for s in P:
        q_keys = list(tr_fn(s).keys())
        yt_q = np.concatenate([Y6[x][Y6[x] != None].astype(str) for x in q_keys])  # noqa: E711
        best_tau, best_mac = 1.01, -1.0
        for tau in (0.60, 0.70, 0.80, 0.90, 1.01):
            yp_list = []
            for x in q_keys:
                p6x, _, evx, *_ = ev_map[x] if len(q_keys) > 10 else tr_fn(s)[x]
                dgx = apply_none_reject(evx, p6x, dg_tr_fn(s)[x], pnone_tr_fn(s)[x], tau)
                prx = D2S.gop_online_v3(tr_fn(s)[x][0] if False else (P[x] if len(q_keys) > 10 else P_tr_lookup(s, x)), dgx, pe_tr_fn(s)[x], eta=0.0)
                yp_list.append(prx[Y6[x] != None].astype(str))  # noqa: E711
            mac = float(f1_score(yt_q, np.concatenate(yp_list), labels=K6, average="macro", zero_division=0))
            if mac > best_mac:
                best_mac, best_tau = mac, tau
        taus.append(best_tau)
        p6s, _, evs, *_ = ev_map[s]
        dgs = apply_none_reject(evs, p6s, dg_map[s], pnone_map[s], best_tau)
        out[s] = dgs
    return out, float(np.median(taus))


def P_tr_lookup(s, x):
    return None


def eval_none_reject_split(P, ev_te, dg_te, pnone_te, pe_te, Q_map, ev_q, dg_q, pnone_q, pe_q, split):
    out, taus = {}, []
    for s in P:
        q_keys = [x for x in CT.CT18 if x != s] if split == "LOSO" else (CT.GHE9 if s in CT.NEM9 else CT.NEM9)
        yt_q = np.concatenate([Y6[x][Y6[x] != None].astype(str) for x in q_keys])  # noqa: E711
        best_tau, best_mac = 1.01, -1.0
        for tau in (0.60, 0.70, 0.80, 0.90, 1.01):
            yp_list = []
            for x in q_keys:
                p6x, _, evx, *_ = ev_q[x]
                dgx = apply_none_reject(evx, p6x, dg_q[x], pnone_q[x], tau)
                prx = D2S.gop_online_v3(Q_map[x], dgx, pe_q[x], eta=0.0)
                yp_list.append(prx[Y6[x] != None].astype(str))  # noqa: E711
            mac = float(f1_score(yt_q, np.concatenate(yp_list), labels=K6, average="macro", zero_division=0))
            if mac > best_mac:
                best_mac, best_tau = mac, tau
        taus.append(best_tau)
        p6s, _, evs, *_ = ev_te[s]
        out[s] = apply_none_reject(evs, p6s, dg_te[s], pnone_te[s], best_tau)
    return out, float(np.median(taus))


# --------------------------------------------------------------------------- Phần 3: CausalTCN_S2 v2 (BatchNorm1d, 33 ch)
class CausalDSBlockBN(nn.Module):
    def __init__(self, ch, d, drop=0.2):
        super().__init__()
        self.pad = 2 * d
        self.dw = nn.Conv1d(ch, ch, 3, dilation=d, groups=ch, bias=False)
        self.pw = nn.Conv1d(ch, ch, 1, bias=False)
        self.bn = nn.BatchNorm1d(ch)
        self.act = nn.ReLU()
        self.drop = nn.Dropout(drop)

    def forward(self, x):
        h = F.pad(x, (self.pad, 0))
        h = self.drop(self.act(self.bn(self.pw(self.dw(h)))))
        return x + h


class CausalTCN_S2_BN(nn.Module):
    def __init__(self, cin=33, ch=24, n_out=6, drop=0.2):
        super().__init__()
        self.in_proj = nn.Sequential(nn.Conv1d(cin, ch, 1, bias=False), nn.BatchNorm1d(ch), nn.ReLU())
        self.blocks = nn.Sequential(*[CausalDSBlockBN(ch, d, drop=drop) for d in (1, 2, 4, 8, 16, 32)])
        self.head = nn.Conv1d(ch, n_out, 1)

    def forward(self, x):
        return self.head(self.blocks(self.in_proj(x)))


def self_test_causality_bn():
    torch.manual_seed(0)
    m = CausalTCN_S2_BN(33, 24, 6)
    m.train()
    _ = m(torch.randn(4, 33, 128))
    bn0 = m.in_proj[1]
    assert float(bn0.running_mean.abs().max()) > 0.0, "BN stats did not update during train!"
    m.eval()
    n_params = sum(p.numel() for p in m.parameters())
    x1 = torch.randn(1, 33, 200)
    for d_steps in (0, 12, 20):
        t0 = 100
        x2 = x1.clone()
        x2[:, :, t0 + d_steps + 1:] += 10.0
        with torch.no_grad():
            y1 = m(D2S.shift_future(x1, d_steps))
            y2 = m(D2S.shift_future(x2, d_steps))
        diff = float((y1[:, :, :t0 + 1] - y2[:, :, :t0 + 1]).abs().max().item())
        assert diff == 0.0, f"Causality violation at delay={d_steps}: {diff}"
    print(f"SELF-TEST CausalTCN_S2_BN PASS! ({n_params} params ≈ {n_params*4/1024:.1f} KB f32, max|diff|=0.0 for delay=0/12/20)", flush=True)


def build_tcn_feats_33(s, p10, lp_h8, dg_h8, kin_map):
    """33 kênh nhân quả: lp_h8 (6) + log(p10) (10) + p10 (10) + state_h8 (3) + kin (4)."""
    lp = np.log(np.maximum(p10.astype(np.float32), 1e-6))
    p = p10.astype(np.float32)
    h8 = np.asarray(lp_h8, dtype=np.float32)
    st3 = D2S.compute_causal_state_feats(p10, dg=dg_h8)
    kin = kin_map[s]
    X = np.hstack([h8, lp, p, st3, kin]).astype(np.float32)
    return np.nan_to_num(X, nan=0.0, posinf=0.0, neginf=0.0)


def fit_tcn_bn_fast(X_list, y_list, seed, delay_steps, crop_len=512, crops_per_ses=2, epochs=60, bs=12):
    torch.set_num_threads(6)
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    model = CausalTCN_S2_BN(33, 24, 6, drop=0.2)

    all_x = np.vstack(X_list)
    mu = all_x.mean(0).astype(np.float32)
    sd = (all_x.std(0) + 1e-6).astype(np.float32)
    mu_t = torch.from_numpy(mu)[None, :, None]
    sd_t = torch.from_numpy(sd)[None, :, None]

    y_valid = np.concatenate([y[y >= 0] for y in y_list])
    cnt = np.bincount(y_valid, minlength=6).astype(np.float64)
    w_raw = np.where(cnt > 0, (len(y_valid) / (6.0 * np.maximum(cnt, 1.0))) ** 0.75, 0.0)
    w = w_raw / max(w_raw[cnt > 0].mean(), 1e-12)
    lossf = nn.CrossEntropyLoss(weight=torch.tensor(w, dtype=torch.float32), ignore_index=-100)

    Xt = [x.T.astype(np.float32) for x in X_list]  # (33, T)
    yt = [y.astype(np.int64) for y in y_list]
    n_ses = len(Xt)
    total_crops = n_ses * crops_per_ses
    n_batch = int(np.ceil(total_crops / bs))
    opt = torch.optim.AdamW(model.parameters(), lr=3e-3, weight_decay=1e-2)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, 3e-3, total_steps=epochs * n_batch)

    model.train()
    for _ in range(epochs):
        samples = []
        for idx in range(n_ses):
            L = Xt[idx].shape[1]
            for _ in range(crops_per_ses):
                if L > crop_len:
                    st = int(rng.integers(0, L - crop_len + 1))
                    xc = Xt[idx][:, st:st + crop_len].copy()
                    yc = yt[idx][st:st + crop_len].copy()
                else:
                    pad_w = crop_len - L
                    xc = np.pad(Xt[idx], ((0, 0), (0, pad_w)), mode="edge")
                    yc = np.pad(yt[idx], (0, pad_w), constant_values=-100)
                samples.append((xc, yc))
        order = rng.permutation(total_crops)
        for bi in np.array_split(order, n_batch):
            bx = np.stack([samples[i][0] for i in bi], axis=0)
            by = np.stack([samples[i][1] for i in bi], axis=0)
            # Augment log(p10) (kênh 6..16) -> cập nhật p10 (16..26)
            sc = rng.uniform(0.85, 1.20, size=(len(bi), 1, 1)).astype(np.float32)
            ns = rng.normal(0.0, 0.12, size=(len(bi), 10, crop_len)).astype(np.float32)
            lp_a = bx[:, 6:16, :] * sc + ns
            lp_m = lp_a - lp_a.max(axis=1, keepdims=True)
            ep = np.exp(lp_m)
            bx[:, 6:16, :] = lp_a
            bx[:, 16:26, :] = ep / ep.sum(axis=1, keepdims=True)

            bxt = (torch.from_numpy(bx) - mu_t) / sd_t
            bxt = D2S.shift_future(bxt, delay_steps)
            byt = torch.from_numpy(by)
            loss = lossf(model(bxt), byt)
            opt.zero_grad()
            loss.backward()
            opt.step()
            sched.step()
    model.eval()
    return model, mu_t, sd_t


def predict_tcn_bn(model, mu_t, sd_t, X_raw, delay_steps):
    with torch.no_grad():
        x = torch.from_numpy(X_raw.T.copy()).unsqueeze(0)
        x = (x - mu_t) / sd_t
        x = D2S.shift_future(x, delay_steps)
        return model(x).softmax(1)[0].T.numpy()


def empty_v2_split_head(P_emp_te, Dg_te, P_emp_tr_fn, Dg_tr_fn, d2e_cap=2.5):
    return D2S.empty_v2_oof(P_emp_te, Dg_te, P_emp_tr_fn, Dg_tr_fn, d2e_cap=d2e_cap)


def main():
    t_all = time.time()
    self_test_causality_bn()
    B2B.check_temp_safe()

    kin_map = {s: D2S.compute_session_kinematics(s) for s in CT.CT18}
    y_idx_map = {}
    for s in CT.CT18:
        y = Y6[s]
        yi = np.full(len(y), -100, dtype=np.int64)
        for i, v in enumerate(y):
            if v is not None:
                yi[i] = K6_TO_IDX[str(v)]
        y_idx_map[s] = yi

    s5, s3 = (0, 1, 2, 3, 4), (0, 1, 2)
    D1_Pl, D1_Pg, D1_Pn, D1_Pc = F18.load_weighted_combo([("D1_c1dom_adabn", s5, 1.0)])

    all_models = [
        ("D1_c1dom 5s adabn (~203K)", [("D1_c1dom_adabn", s5, 1.0)], False, False),
        ("D5_c1dom_mix 5s adabn (~203K)", [("D5_c1dom_mix_adabn", s5, 1.0)], False, False),
        ("Pure-C1 D5+D1 5s (~406K)", [("D5_c1dom_mix_adabn", s5, 0.5), ("D1_c1dom_adabn", s5, 0.5)], True, True),
        ("Dual D5+D2 5s (~431K)", [("D5_c1dom_mix_adabn", s5, 0.5), ("D2_dilated_t_adabn", s5, 0.5)], False, False),
        ("Triple-CNN 5s (~634K)", [("D5_c1dom_mix_adabn", s5, 0.4), ("D1_c1dom_adabn", s5, 0.3), ("D2_dilated_t_adabn", s5, 0.3)], True, True),
        ("Hybrid Triple 5s+3s X3 (~3.1M)", [("D5_c1dom_mix_adabn", s5, 0.30), ("D1_c1dom_adabn", s5, 0.225), ("D2_dilated_t_adabn", s5, 0.225), ("X3_dop_dom", s3, 0.25)], True, True),
    ]

    summary = {"part1": [], "part2": [], "part3": []}

    # ==================== PHẦN 1 & 2 ====================
    print("\n================ PHẦN 1 & 2: EMPTY_v2, SPLIT-HEAD D1-EMPTY, H8_v2 ================", flush=True)
    cache_h8v2 = {}
    for lbl, parts, do_h8v2, do_tcn in all_models:
        Pl, Pg, Pn, Pc = F18.load_weighted_combo(parts)
        print(f"\n--- {lbl} ---", flush=True)
        for split, P, D1P, Poof_fn, D1oof_fn in [
            ("LOSO", Pl, D1_Pl, lambda s: {x: Pl[x] for x in CT.CT18 if x != s}, lambda s: {x: D1_Pl[x] for x in CT.CT18 if x != s}),
            ("CHEO", Pc, D1_Pc, lambda s: Pg if s in CT.NEM9 else Pn, lambda s: D1_Pg if s in CT.NEM9 else D1_Pn),
        ]:
            # Build H8 v1 (24 feat) and v2 (32 feat)
            ev6 = {s: build_ev_features_v2(s, P[s], 6.0) for s in CT.CT18}
            ev10 = {s: build_ev_features_v2(s, P[s], 10.0) for s in CT.CT18}
            if split == "CHEO":
                eg6 = {s: build_ev_features_v2(s, Pg[s], 6.0) for s in CT.GHE9}
                en6 = {s: build_ev_features_v2(s, Pn[s], 6.0) for s in CT.NEM9}
                eg10 = {s: build_ev_features_v2(s, Pg[s], 10.0) for s in CT.GHE9}
                en10 = {s: build_ev_features_v2(s, Pn[s], 10.0) for s in CT.NEM9}
                cg6_1 = fit_ev_lr_5([(eg6[x][5][:, :24], eg6[x][6]) for x in CT.GHE9])
                cn6_1 = fit_ev_lr_5([(en6[x][5][:, :24], en6[x][6]) for x in CT.NEM9])
                cg10_1 = fit_ev_lr_5([(eg10[x][5][:, :24], eg10[x][6]) for x in CT.GHE9])
                cn10_1 = fit_ev_lr_5([(en10[x][5][:, :24], en10[x][6]) for x in CT.NEM9])
                lp6_1, dg6_1 = {}, {}
                lp10_1, dg10_1 = {}, {}
                for s in CT.CT18:
                    lp6_1[s], dg6_1[s] = apply_h8_probs(s, P[s], 6.0, 0, cg6_1 if s in CT.NEM9 else cn6_1, ev6[s], True)
                    lp10_1[s], dg10_1[s] = apply_h8_probs(s, P[s], 10.0, 1, cg10_1 if s in CT.NEM9 else cn10_1, ev10[s], True)
                dg6_g1 = {s: apply_h8_probs(s, Pg[s], 6.0, 0, cg6_1, eg6[s], True)[1] for s in CT.GHE9}
                dg6_n1 = {s: apply_h8_probs(s, Pn[s], 6.0, 0, cn6_1, en6[s], True)[1] for s in CT.NEM9}
                dg10_g1 = {s: apply_h8_probs(s, Pg[s], 10.0, 1, cg10_1, eg10[s], True)[1] for s in CT.GHE9}
                dg10_n1 = {s: apply_h8_probs(s, Pn[s], 10.0, 1, cn10_1, en10[s], True)[1] for s in CT.NEM9}
                dg6_tr = lambda s: dg6_g1 if s in CT.NEM9 else dg6_n1
                dg10_tr = lambda s: dg10_g1 if s in CT.NEM9 else dg10_n1
            else:
                c6_1 = {s: fit_ev_lr_5([(ev6[x][5][:, :24], ev6[x][6]) for x in CT.CT18 if x != s]) for s in CT.CT18}
                c10_1 = {s: fit_ev_lr_5([(ev10[x][5][:, :24], ev10[x][6]) for x in CT.CT18 if x != s]) for s in CT.CT18}
                lp6_1, dg6_1, lp10_1, dg10_1 = {}, {}, {}, {}
                for s in CT.CT18:
                    lp6_1[s], dg6_1[s] = apply_h8_probs(s, P[s], 6.0, 0, c6_1[s], ev6[s], True)
                    lp10_1[s], dg10_1[s] = apply_h8_probs(s, P[s], 10.0, 1, c10_1[s], ev10[s], True)
                dg6_tr = lambda s: {x: dg6_1[x] for x in CT.CT18 if x != s}
                dg10_tr = lambda s: {x: dg10_1[x] for x in CT.CT18 if x != s}

            # Part 1: Baseline PT0cal vs EMPTY_v2 vs Split-Head D1-EMPTY
            pe_pt0, _ = F18.pt0_cal_preds(P, Poof_fn)
            pe_ev2, _ = D2S.empty_v2_oof(P, dg6_1, Poof_fn, dg6_tr, d2e_cap=2.5)
            pe_d1, _ = empty_v2_split_head(D1P, dg6_1, D1oof_fn, dg6_tr, d2e_cap=2.5)

            pr_b6 = {s: K2.gop_online_v2(P[s], R6[s]["df"]["win_start"].to_numpy(), dg6_1[s], pe_pt0[s]) for s in CT.CT18}
            pr_b10 = {s: K2.gop_online_v2(P[s], R6[s]["df"]["win_start"].to_numpy(), dg10_1[s], pe_pt0[s]) for s in CT.CT18}
            pr_e6 = {s: D2S.gop_online_v3(P[s], dg6_1[s], pe_ev2[s], eta=0.0) for s in CT.CT18}
            pr_e10 = {s: D2S.gop_online_v3(P[s], dg10_1[s], pe_ev2[s], eta=0.0) for s in CT.CT18}
            pr_sp6 = {s: D2S.gop_online_v3(P[s], dg6_1[s], pe_d1[s], eta=0.0) for s in CT.CT18}
            pr_sp10 = {s: D2S.gop_online_v3(P[s], dg10_1[s], pe_d1[s], eta=0.0) for s in CT.CT18}

            summary["part1"].append(dict(label=lbl, split=split, **D2S.print_row(f"{split} Base t0_s6+PT0", pr_b6)))
            summary["part1"].append(dict(label=lbl, split=split, **D2S.print_row(f"{split} Base t1_s10+PT0", pr_b10)))
            summary["part1"].append(dict(label=lbl, split=split, **D2S.print_row(f"{split} P1 t0_s6+EV2", pr_e6)))
            summary["part1"].append(dict(label=lbl, split=split, **D2S.print_row(f"{split} P1 t1_s10+EV2", pr_e10)))
            if "D1_c1dom 5s" not in lbl:
                summary["part1"].append(dict(label=lbl, split=split, **D2S.print_row(f"{split} P1 t0_s6+D1-EV2", pr_sp6)))
                summary["part1"].append(dict(label=lbl, split=split, **D2S.print_row(f"{split} P1 t1_s10+D1-EV2", pr_sp10)))

            # Part 2: H8_v2 (32 feat) + H8_v2_none
            if do_h8v2:
                if split == "CHEO":
                    cg6_2 = fit_ev_lr_5([(eg6[x][5], eg6[x][6]) for x in CT.GHE9])
                    cn6_2 = fit_ev_lr_5([(en6[x][5], en6[x][6]) for x in CT.NEM9])
                    cg10_2 = fit_ev_lr_5([(eg10[x][5], eg10[x][6]) for x in CT.GHE9])
                    cn10_2 = fit_ev_lr_5([(en10[x][5], en10[x][6]) for x in CT.NEM9])
                    cg6_n = fit_ev_lr_6([(eg6[x][5], eg6[x][7]) for x in CT.GHE9])
                    cn6_n = fit_ev_lr_6([(en6[x][5], en6[x][7]) for x in CT.NEM9])
                    lp6_2, dg6_2, pn6 = {}, {}, {}
                    lp10_2, dg10_2 = {}, {}
                    for s in CT.CT18:
                        lp6_2[s], dg6_2[s] = apply_h8_probs(s, P[s], 6.0, 0, cg6_2 if s in CT.NEM9 else cn6_2, ev6[s], False)
                        lp10_2[s], dg10_2[s] = apply_h8_probs(s, P[s], 10.0, 1, cg10_2 if s in CT.NEM9 else cn10_2, ev10[s], False)
                        cn_use = cg6_n if s in CT.NEM9 else cn6_n
                        ni = list(cn_use.classes_).index("NONE")
                        pn6[s] = cn_use.predict_proba(ev6[s][5])[:, ni] if len(ev6[s][5]) else np.zeros(0)

                    lp6_g2, dg6_g2 = {}, {}
                    lp6_n2, dg6_n2 = {}, {}
                    lp10_g2, dg10_g2 = {}, {}
                    lp10_n2, dg10_n2 = {}, {}
                    for s in CT.GHE9:
                        lp6_g2[s], dg6_g2[s] = apply_h8_probs(s, Pg[s], 6.0, 0, cg6_2, eg6[s], False)
                        lp10_g2[s], dg10_g2[s] = apply_h8_probs(s, Pg[s], 10.0, 1, cg10_2, eg10[s], False)
                    for s in CT.NEM9:
                        lp6_n2[s], dg6_n2[s] = apply_h8_probs(s, Pn[s], 6.0, 0, cn6_2, en6[s], False)
                        lp10_n2[s], dg10_n2[s] = apply_h8_probs(s, Pn[s], 10.0, 1, cn10_2, en10[s], False)

                    ev_q6 = {**eg6, **en6}
                    dg_q6 = {**dg6_g2, **dg6_n2}
                    Q_map = {**Pg, **Pn}
                    pe_q6_g = {s: pe_d1[s] if False else (trong.tbnq(Pg[s][:, I_EMPTY], 20) > 0.35) for s in CT.GHE9}
                    pe_q6_n = {s: (trong.tbnq(Pn[s][:, I_EMPTY], 20) > 0.35) for s in CT.NEM9}
                    pe_q6 = {**pe_q6_g, **pe_q6_n}
                    pn_q6 = {
                        **{s: (cg6_n.predict_proba(eg6[s][5])[:, list(cg6_n.classes_).index("NONE")] if len(eg6[s][5]) else np.zeros(0)) for s in CT.GHE9},
                        **{s: (cn6_n.predict_proba(en6[s][5])[:, list(cn6_n.classes_).index("NONE")] if len(en6[s][5]) else np.zeros(0)) for s in CT.NEM9},
                    }
                    cache_h8v2[(lbl, split)] = dict(
                        P=P, Pg=Pg, Pn=Pn, lp6=lp6_2, dg6=dg6_2, lp10=lp10_2, dg10=dg10_2,
                        lp6_g=lp6_g2, dg6_g=dg6_g2, lp6_n=lp6_n2, dg6_n=dg6_n2,
                        lp10_g=lp10_g2, dg10_g=dg10_g2, lp10_n=lp10_n2, dg10_n=dg10_n2,
                        pe_use=pe_d1,
                    )
                else:
                    c6_2 = {s: fit_ev_lr_5([(ev6[x][5], ev6[x][6]) for x in CT.CT18 if x != s]) for s in CT.CT18}
                    c10_2 = {s: fit_ev_lr_5([(ev10[x][5], ev10[x][6]) for x in CT.CT18 if x != s]) for s in CT.CT18}
                    c6_n = {s: fit_ev_lr_6([(ev6[x][5], ev6[x][7]) for x in CT.CT18 if x != s]) for s in CT.CT18}
                    lp6_2, dg6_2, pn6, lp10_2, dg10_2 = {}, {}, {}, {}, {}
                    for s in CT.CT18:
                        lp6_2[s], dg6_2[s] = apply_h8_probs(s, P[s], 6.0, 0, c6_2[s], ev6[s], False)
                        lp10_2[s], dg10_2[s] = apply_h8_probs(s, P[s], 10.0, 1, c10_2[s], ev10[s], False)
                        ni = list(c6_n[s].classes_).index("NONE")
                        pn6[s] = c6_n[s].predict_proba(ev6[s][5])[:, ni] if len(ev6[s][5]) else np.zeros(0)
                    ev_q6, dg_q6, Q_map, pe_q6, pn_q6 = ev6, dg6_2, P, pe_d1, pn6
                    cache_h8v2[(lbl, split)] = dict(
                        P=P, lp6=lp6_2, dg6=dg6_2, lp10=lp10_2, dg10=dg10_2, pe_use=pe_d1,
                    )

                dg6_nr, tau_n = eval_none_reject_split(P, ev6, dg6_2, pn6, pe_d1, Q_map, ev_q6, dg_q6, pn_q6, pe_q6, split)
                pr_h2_6 = {s: D2S.gop_online_v3(P[s], dg6_2[s], pe_d1[s], eta=0.0) for s in CT.CT18}
                pr_h2n_6 = {s: D2S.gop_online_v3(P[s], dg6_nr[s], pe_d1[s], eta=0.0) for s in CT.CT18}
                pr_h2_10 = {s: D2S.gop_online_v3(P[s], dg10_2[s], pe_d1[s], eta=0.0) for s in CT.CT18}
                summary["part2"].append(dict(label=lbl, split=split, **D2S.print_row(f"{split} P2 H8v2 t0_s6+D1E", pr_h2_6)))
                summary["part2"].append(dict(label=lbl, split=split, **D2S.print_row(f"{split} P2 H8v2_none(t={tau_n:.2f})", pr_h2n_6)))
                summary["part2"].append(dict(label=lbl, split=split, **D2S.print_row(f"{split} P2 H8v2 t1_s10+D1E", pr_h2_10)))
                cache_h8v2[(lbl, split)]["pr_h2_6"] = pr_h2_6
                cache_h8v2[(lbl, split)]["pr_h2_10"] = pr_h2_10

    # ==================== PHẦN 3: CausalTCN_S2 v2 (~20 KB, BatchNorm1d, 33 kênh) ====================
    print("\n================ PHẦN 3: CausalTCN_S2 v2 (33 kênh + H8_v2, BatchNorm1d) ================", flush=True)
    B2B.check_temp_safe()
    for lbl, _, _, do_tcn in all_models:
        if not do_tcn:
            continue
        print(f"\n--- TCN-S2 v2 on {lbl} ---", flush=True)
        for split in ("LOSO", "CHEO"):
            C = cache_h8v2[(lbl, split)]
            P = C["P"]
            for delay_s in (6, 10):
                d_steps = int(round(delay_s / 0.5))
                lp_te = C["lp6"] if delay_s == 6 else C["lp10"]
                dg_te = C["dg6"] if delay_s == 6 else C["dg10"]
                ref_pr = C["pr_h2_6"] if delay_s == 6 else C["pr_h2_10"]

                X_te = {s: build_tcn_feats_33(s, P[s], lp_te[s], dg_te[s], kin_map) for s in CT.CT18}
                ts = time.time()
                P_tcn = {}
                P_oof_g, P_oof_n = {}, {}
                if split == "CHEO":
                    lp_g = C["lp6_g"] if delay_s == 6 else C["lp10_g"]
                    dg_g = C["dg6_g"] if delay_s == 6 else C["dg10_g"]
                    lp_n = C["lp6_n"] if delay_s == 6 else C["lp10_n"]
                    dg_n = C["dg6_n"] if delay_s == 6 else C["dg10_n"]
                    X_g = {s: build_tcn_feats_33(s, C["Pg"][s], lp_g[s], dg_g[s], kin_map) for s in CT.GHE9}
                    X_n = {s: build_tcn_feats_33(s, C["Pn"][s], lp_n[s], dg_n[s], kin_map) for s in CT.NEM9}
                    for tr_ds, te_ds, X_tr_m, tag_o in [
                        (CT.GHE9, CT.NEM9, X_g, "g"),
                        (CT.NEM9, CT.GHE9, X_n, "n"),
                    ]:
                        Xl = [X_tr_m[x] for x in tr_ds]
                        yl = [y_idx_map[x] for x in tr_ds]
                        models = [fit_tcn_bn_fast(Xl, yl, sd, d_steps, crop_len=512, crops_per_ses=4, epochs=60, bs=12) for sd in (0, 1, 2)]
                        for te in te_ds:
                            P_tcn[te] = np.mean([predict_tcn_bn(m, mt, st, X_te[te], d_steps) for m, mt, st in models], 0)
                        for x in tr_ds:
                            px = np.mean([predict_tcn_bn(m, mt, st, X_tr_m[x], d_steps) for m, mt, st in models], 0)
                            if tag_o == "g":
                                P_oof_g[x] = px
                            else:
                                P_oof_n[x] = px
                    oof_fn = lambda s: P_oof_g if s in CT.NEM9 else P_oof_n
                else:
                    for te in CT.CT18:
                        tr_ds = [x for x in CT.CT18 if x != te]
                        Xl = [X_te[x] for x in tr_ds]
                        yl = [y_idx_map[x] for x in tr_ds]
                        models = [fit_tcn_bn_fast(Xl, yl, sd, d_steps, crop_len=512, crops_per_ses=2, epochs=60, bs=12) for sd in (0, 1, 2)]
                        P_tcn[te] = np.mean([predict_tcn_bn(m, mt, st, X_te[te], d_steps) for m, mt, st in models], 0)
                    oof_fn = lambda s: {x: P_tcn[x] for x in CT.CT18 if x != s}
                el = time.time() - ts

                pr_raw = {s: np.array([K6[i] for i in P_tcn[s].argmax(1)], object) for s in CT.CT18}
                pr_cal, t_med = D2S.decode_with_empty_cal(P_tcn, oof_fn, d2e_cap=2.5)
                P_mix = {}
                for s in CT.CT18:
                    oh = np.full((len(ref_pr[s]), 6), 0.03, np.float32)
                    for i, c in enumerate(ref_pr[s]):
                        oh[i, K6_TO_IDX[c]] = 0.85
                    P_mix[s] = 0.5 * P_tcn[s] + 0.5 * oh
                pr_mix = {s: np.array([K6[i] for i in P_mix[s].argmax(1)], object) for s in CT.CT18}

                r1 = D2S.print_row(f"{split} TCN d={delay_s}s raw ({el:.0f}s)", pr_raw)
                r2 = D2S.print_row(f"{split} TCN d={delay_s}s cal(t={t_med:.2f})", pr_cal)
                r3 = D2S.print_row(f"{split} Mix50 TCN+H8v2 d={delay_s}s", pr_mix)
                for r in (r1, r2, r3):
                    summary["part3"].append(dict(label=lbl, split=split, delay=delay_s, **r))
                if delay_s == 6:
                    best_pr, best_name = max([(pr_cal, r2["mac"], "TCN cal"), (pr_mix, r3["mac"], "Mix50"), (ref_pr, K2.score_full(ref_pr)[1], "H8v2+D1E")], key=lambda z: z[1])[0::2]
                    D2S.print_cm(f"{lbl} | {split} | d=6s {best_name}", best_pr)
        B2B.check_temp_safe()

    pickle.dump(summary, open(OUT_DIR / "buoc2d_fast_summary.pkl", "wb"))
    print(f"\n[ALL DONE] buoc2d_fast_stage2.py xong sau {time.time()-t_all:.1f}s! Đã lưu buoc2d_fast_summary.pkl", flush=True)


if __name__ == "__main__":
    main()
