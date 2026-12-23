"""Pha 3B: AlignedTCN_S2 (~35 KB Flash, 100% CNN-1D, căn giữa cửa sổ có giới hạn trễ 6s / 10s).
- Tầng đầu đối xứng (future = +d): d=(1,2,4,5) -> 6.0s; d=(1,2,4,5,8) -> 10.0s.
- Tầng sâu chỉ nhìn trái (future = 0): d=(8,16,32) -> 62s; d=(16,32,64) -> 122s.
- 38 kênh nhân quả: lp_h8 (6) + log(p10) (10) + p10 (10) + p_ev2_d1 inner-OOF (1)
  + EMA(p_ev2_d1, 5/15/30s) (3) + EMA(p_down, 15s) (1) + state_h8 (3) + kin (4).
- 5 seed (0..4), kiểm cả eval BN và Causal AdaBN, kèm trọng số trộn w_tcn chọn OOF.
Bắt buộc vượt self_test_aligned_causality() trước khi chạy!
KHÔNG sửa laptop/, models/, P10L*, kq_sk/*.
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
import torch.nn.functional as F
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import f1_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from torch import nn

import bo_ct18 as CT
import buoc2b_full_ct18 as F18
import buoc2b_tinh_chinh as B2B
import buoc2d_fast_stage2 as D2F
import buoc2d_stage2 as D2S
import kiem_online as KO
import kiem_ttv2 as K2
import tn

OUT_DIR = tn.HERE / "thu_nhanh"
K6 = KO.K6
CL10 = KO.CL10
Y6 = KO.Y6
I_DOWN = CL10.index("DOWN")
K6_TO_IDX = D2S.K6_TO_IDX
SEEDS = (0, 1, 2, 3, 4)


# --------------------------------------------------------------------------- Kiến trúc AlignedTCN_S2
class SymDSBlock(nn.Module):
    def __init__(self, ch, d, drop=0.25):
        super().__init__()
        self.pad = d
        self.dw = nn.Conv1d(ch, ch, 3, dilation=d, groups=ch, bias=False)
        self.pw = nn.Conv1d(ch, ch, 1, bias=False)
        self.bn = nn.BatchNorm1d(ch)
        self.act = nn.ReLU()
        self.drop = nn.Dropout(drop)

    def forward(self, x):
        h = F.pad(x, (self.pad, self.pad))
        return x + self.drop(self.act(self.bn(self.pw(self.dw(h)))))


class LeftDSBlock(nn.Module):
    def __init__(self, ch, d, drop=0.25):
        super().__init__()
        self.pad = 2 * d
        self.dw = nn.Conv1d(ch, ch, 3, dilation=d, groups=ch, bias=False)
        self.pw = nn.Conv1d(ch, ch, 1, bias=False)
        self.bn = nn.BatchNorm1d(ch)
        self.act = nn.ReLU()
        self.drop = nn.Dropout(drop)

    def forward(self, x):
        h = F.pad(x, (self.pad, 0))
        return x + self.drop(self.act(self.bn(self.pw(self.dw(h)))))


class AlignedTCN_S2(nn.Module):
    def __init__(self, cin=38, ch=32, n_out=6, delay_s=6, drop=0.25):
        super().__init__()
        self.delay_s = delay_s
        self.in_proj = nn.Sequential(nn.Conv1d(cin, ch, 1, bias=False), nn.BatchNorm1d(ch), nn.ReLU())
        if delay_s == 6:
            sym_ds, left_ds = (1, 2, 4, 5), (8, 16, 32)       # future = 12 (6.0s), past = 12+112 = 124 (62s)
            self.delay_steps = 12
        elif delay_s == 10:
            sym_ds, left_ds = (1, 2, 4, 5, 8), (16, 32, 64)   # future = 20 (10.0s), past = 20+224 = 244 (122s)
            self.delay_steps = 20
        else:
            raise ValueError(delay_s)
        blocks = [SymDSBlock(ch, d, drop=drop) for d in sym_ds] + [LeftDSBlock(ch, d, drop=drop) for d in left_ds]
        self.blocks = nn.Sequential(*blocks)
        self.head = nn.Conv1d(ch, n_out, 1)

    def forward(self, x):
        return self.head(self.blocks(self.in_proj(x)))


def self_test_aligned_causality():
    for ds, d_steps in ((6, 12), (10, 20)):
        torch.manual_seed(0)
        m = AlignedTCN_S2(38, 32, 6, delay_s=ds, drop=0.0)
        m.train()
        _ = m(torch.randn(4, 38, 160))
        m.eval()
        n_params = sum(p.numel() for p in m.parameters())
        t0, T = 150, 300
        x1 = torch.randn(1, 38, T)
        x2 = x1.clone()
        x2[:, :, t0 + d_steps + 1:] += 10.0
        with torch.no_grad():
            y1 = m(x1)
            y2 = m(x2)
        diff_past = float((y1[:, :, :t0 + 1] - y2[:, :, :t0 + 1]).abs().max().item())
        diff_next = float((y1[:, :, t0 + 1] - y2[:, :, t0 + 1]).abs().max().item())
        assert diff_past == 0.0, f"Leak beyond delay={ds}s ({d_steps}): {diff_past}"
        assert diff_next > 0.0, f"Boundary tap not active at t0+1 for delay={ds}s: {diff_next}"
        print(f"SELF-TEST AlignedTCN_S2(delay={ds}s, {d_steps} steps) PASS! {n_params} params ≈ {n_params*4/1024:.1f} KB f32 | diff_past=0.0, diff_next={diff_next:.3e}", flush=True)


# --------------------------------------------------------------------------- Inner-OOF EMPTY_v2 probability & 38 kênh
def compute_ev2_probs_inner_oof(P_d1_tr, dg_tr):
    """Trả về p_ev2_d1 inner-OOF cho từng buổi train (0% tự khớp) + clf fit trên toàn bộ tập train."""
    keys = list(P_d1_tr.keys())
    F_map = {x: D2S.build_empty_v2_feats(P_d1_tr[x], dg_tr[x]) for x in keys}
    p_oof = {}
    for x in keys:
        other = [k for k in keys if k != x]
        Xt = np.vstack([F_map[k][Y6[k] != None] for k in other])  # noqa: E711
        yt = np.concatenate([Y6[k][Y6[k] != None] == "EMPTY" for k in other])  # noqa: E711
        clf = make_pipeline(StandardScaler(), LogisticRegression(max_iter=3000, class_weight="balanced")).fit(Xt, yt)
        p_oof[x] = clf.predict_proba(F_map[x])[:, 1].astype(np.float32)
    Xt_all = np.vstack([F_map[k][Y6[k] != None] for k in keys])  # noqa: E711
    yt_all = np.concatenate([Y6[k][Y6[k] != None] == "EMPTY" for k in keys])  # noqa: E711
    clf_all = make_pipeline(StandardScaler(), LogisticRegression(max_iter=3000, class_weight="balanced")).fit(Xt_all, yt_all)
    return p_oof, clf_all


def build_tcn_feats_38(s, p10, lp_h8, dg_h8, p_ev2_d1, kin_map):
    lp = np.log(np.maximum(p10.astype(np.float32), 1e-6))                       # 10
    p = p10.astype(np.float32)                                                  # 10
    h8 = np.asarray(lp_h8, dtype=np.float32)                                    # 6
    pe = np.asarray(p_ev2_d1, dtype=np.float32).reshape(-1, 1)                  # 1
    pe_emas = np.hstack([D2S.causal_ema(pe, t_s) for t_s in (5.0, 15.0, 30.0)]) # 3
    pd_ema = D2S.causal_ema(p[:, I_DOWN:I_DOWN + 1], 15.0)                      # 1
    st3 = D2S.compute_causal_state_feats(p10, dg=dg_h8)                         # 3
    kin = kin_map[s]                                                            # 4
    X = np.hstack([h8, lp, p, pe, pe_emas, pd_ema, st3, kin]).astype(np.float32)
    return np.nan_to_num(X, nan=0.0, posinf=0.0, neginf=0.0)


def fit_aligned_fold(X_list, y_list, seed, delay_s, crop_len=512, crops_per_ses=2, epochs=70, bs=12):
    torch.set_num_threads(4)
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    model = AlignedTCN_S2(38, 32, 6, delay_s=delay_s, drop=0.25)

    all_x = np.vstack(X_list)
    mu = all_x.mean(0).astype(np.float32)
    sd = (all_x.std(0) + 1e-6).astype(np.float32)
    mu_t = torch.from_numpy(mu)[None, :, None]
    sd_t = torch.from_numpy(sd)[None, :, None]

    y_valid = np.concatenate([y[y >= 0] for y in y_list])
    cnt = np.bincount(y_valid, minlength=6).astype(np.float64)
    w_raw = np.where(cnt > 0, (len(y_valid) / (6.0 * np.maximum(cnt, 1.0))) ** 0.75, 0.0)
    w = w_raw / max(w_raw[cnt > 0].mean(), 1e-12)
    lossf = nn.CrossEntropyLoss(weight=torch.tensor(w, dtype=torch.float32), label_smoothing=0.02, ignore_index=-100)

    Xt = [x.T.astype(np.float32) for x in X_list]
    yt = [y.astype(np.int64) for y in y_list]
    n_ses = len(Xt)
    total_crops = n_ses * crops_per_ses
    n_batch = int(np.ceil(total_crops / bs))
    opt = torch.optim.AdamW(model.parameters(), lr=3e-3, weight_decay=1.5e-2)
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
            # Augment log(p10) (6..16) -> p10 (16..26)
            sc = rng.uniform(0.85, 1.20, size=(len(bi), 1, 1)).astype(np.float32)
            ns = rng.normal(0.0, 0.12, size=(len(bi), 10, crop_len)).astype(np.float32)
            lp_a = bx[:, 6:16, :] * sc + ns
            lp_m = lp_a - lp_a.max(axis=1, keepdims=True)
            ep = np.exp(lp_m)
            bx[:, 6:16, :] = lp_a
            bx[:, 16:26, :] = ep / ep.sum(axis=1, keepdims=True)
            # Nhiễu nhẹ phần còn lại để tổng quát hóa chéo bố trí
            bx[:, :6, :] += rng.normal(0.0, 0.03, size=(len(bi), 6, crop_len)).astype(np.float32)
            bx[:, 26:, :] += rng.normal(0.0, 0.03, size=(len(bi), 12, crop_len)).astype(np.float32)

            bxt = (torch.from_numpy(bx) - mu_t) / sd_t
            byt = torch.from_numpy(by)
            loss = lossf(model(bxt), byt)
            opt.zero_grad()
            loss.backward()
            opt.step()
            sched.step()
    model.eval()
    return model, mu_t, sd_t


def predict_aligned_eval(model, mu_t, sd_t, X_raw):
    with torch.no_grad():
        x = (torch.from_numpy(X_raw.T.copy()).unsqueeze(0) - mu_t) / sd_t
        return model(x).softmax(1)[0].T.numpy()


def predict_aligned_adabn(model, mu_t, sd_t, X_raw, chunk=128, mom=0.05):
    """Causal AdaBN trên AlignedTCN_S2: dự đoán từng lô 128 bước (64s) với thống kê BN quá khứ,
    sau đó mới cập nhật BN trên dữ liệu <= i+chunk (không rò rỉ tương lai)."""
    m = copy.deepcopy(model).eval()
    bns = [mod for mod in m.modules() if isinstance(mod, nn.BatchNorm1d)]
    for bn in bns:
        bn.momentum = mom
    x_full = (torch.from_numpy(X_raw.T.copy()).unsqueeze(0) - mu_t) / sd_t
    T = x_full.shape[2]
    d_steps = m.delay_steps
    ctx = 256 if d_steps == 20 else 128
    outs = []
    with torch.no_grad():
        for i in range(0, T, chunk):
            j = min(T, i + chunk)
            lo = max(0, i - ctx)
            hi = min(T, j + d_steps)
            for bn in bns:
                bn.eval()
            p_win = m(x_full[:, :, lo:hi]).softmax(1)[0].T.numpy()
            outs.append(p_win[i - lo:j - lo])
            # Cập nhật BN chỉ từ <= j (an toàn nhân quả)
            if j - lo >= 16:
                for bn in bns:
                    bn.train()
                _ = m(x_full[:, :, lo:j])
    return np.vstack(outs)


def oh_from_preds(pr_map):
    out = {}
    for s, arr in pr_map.items():
        oh = np.full((len(arr), 6), 0.03, np.float32)
        for i, c in enumerate(arr):
            oh[i, K6_TO_IDX[c]] = 0.85
        out[s] = oh
    return out


def blend_oof(P_tcn, oh_ref, oof_tcn_fn, oof_oh_fn, keys_fn):
    out, ws = {}, []
    for s in CT.CT18:
        q_keys = keys_fn(s)
        qt = oof_tcn_fn(s)
        qo = oof_oh_fn(s)
        yt_q = np.concatenate([Y6[x][Y6[x] != None].astype(str) for x in q_keys])  # noqa: E711
        best_w, best_mac = 0.5, -1.0
        for w in (0.35, 0.50, 0.65, 0.80, 1.00):
            yp_q = np.concatenate([
                np.array([K6[i] for i in (w * qt[x] + (1.0 - w) * qo[x]).argmax(1)], object)[Y6[x] != None].astype(str)  # noqa: E711
                for x in q_keys
            ])
            mac = float(f1_score(yt_q, yp_q, labels=K6, average="macro", zero_division=0))
            if mac > best_mac:
                best_mac, best_w = mac, w
        ws.append(best_w)
        out[s] = np.array([K6[i] for i in (best_w * P_tcn[s] + (1.0 - best_w) * oh_ref[s]).argmax(1)], object)
    return out, float(np.median(ws))


def main():
    torch.set_num_threads(4)
    t_all = time.time()
    self_test_aligned_causality()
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
    configs = [
        ("Pure-C1 D5+D1 5s (~441K)", [("D5_c1dom_mix_adabn", s5, 0.5), ("D1_c1dom_adabn", s5, 0.5)]),
        ("Triple-CNN 5s (~669K)", [("D5_c1dom_mix_adabn", s5, 0.4), ("D1_c1dom_adabn", s5, 0.3), ("D2_dilated_t_adabn", s5, 0.3)]),
        ("Hybrid Triple 5s+3s X3 (~3.1M)", [("D5_c1dom_mix_adabn", s5, 0.30), ("D1_c1dom_adabn", s5, 0.225), ("D2_dilated_t_adabn", s5, 0.225), ("X3_dop_dom", s3, 0.25)]),
    ]

    summary = {"rows": [], "preds": {}}
    for lbl, parts in configs:
        Pl, Pg, Pn, Pc = F18.load_weighted_combo(parts)
        print(f"\n==================== {lbl} ====================", flush=True)
        for split, P, D1P, D1oof_fn in [
            ("LOSO", Pl, D1_Pl, lambda s: {x: D1_Pl[x] for x in CT.CT18 if x != s}),
            ("CHEO", Pc, D1_Pc, lambda s: D1_Pg if s in CT.NEM9 else D1_Pn),
        ]:
            print(f"--- {split} CT18 ---", flush=True)
            for delay_s in (6, 10):
                tre = 0 if delay_s == 6 else 1
                wait_s = float(delay_s)
                ev_te = {s: D2F.build_ev_features_v2(s, P[s], wait_s) for s in CT.CT18}

                if split == "CHEO":
                    eg = {s: D2F.build_ev_features_v2(s, Pg[s], wait_s) for s in CT.GHE9}
                    en = {s: D2F.build_ev_features_v2(s, Pn[s], wait_s) for s in CT.NEM9}
                    cg = D2F.fit_ev_lr_5([(eg[x][5], eg[x][6]) for x in CT.GHE9])
                    cn = D2F.fit_ev_lr_5([(en[x][5], en[x][6]) for x in CT.NEM9])
                    lp_te, dg_te = {}, {}
                    for s in CT.CT18:
                        lp_te[s], dg_te[s] = D2F.apply_h8_probs(s, P[s], wait_s, tre, cg if s in CT.NEM9 else cn, ev_te[s], False)
                    lp_g, dg_g, lp_n, dg_n = {}, {}, {}, {}
                    for s in CT.GHE9:
                        lp_g[s], dg_g[s] = D2F.apply_h8_probs(s, Pg[s], wait_s, tre, cg, eg[s], False)
                    for s in CT.NEM9:
                        lp_n[s], dg_n[s] = D2F.apply_h8_probs(s, Pn[s], wait_s, tre, cn, en[s], False)
                    dg_tr_fn = lambda s: dg_g if s in CT.NEM9 else dg_n

                    # D1-EMPTY_v2 inner-OOF (0% leakage)
                    pe_g_oof, clf_g_ev = compute_ev2_probs_inner_oof(D1_Pg, dg_g)
                    pe_n_oof, clf_n_ev = compute_ev2_probs_inner_oof(D1_Pn, dg_n)
                    pe_te_prob = {
                        s: (clf_g_ev if s in CT.NEM9 else clf_n_ev).predict_proba(D2S.build_empty_v2_feats(D1P[s], dg_te[s]))[:, 1].astype(np.float32)
                        for s in CT.CT18
                    }
                    pe_bin, _ = D2S.empty_v2_oof(D1P, dg_te, D1oof_fn, dg_tr_fn, d2e_cap=2.5)
                    pr_h8 = {s: D2S.gop_online_v3(P[s], dg_te[s], pe_bin[s], eta=0.0) for s in CT.CT18}
                    pr_h8_g = {s: D2S.gop_online_v3(Pg[s], dg_g[s], pe_g_oof[s] > 0.65, eta=0.0) for s in CT.GHE9}
                    pr_h8_n = {s: D2S.gop_online_v3(Pn[s], dg_n[s], pe_n_oof[s] > 0.65, eta=0.0) for s in CT.NEM9}
                    oh_te = oh_from_preds(pr_h8)
                    oh_g, oh_n = oh_from_preds(pr_h8_g), oh_from_preds(pr_h8_n)

                    X_g = {s: build_tcn_feats_38(s, Pg[s], lp_g[s], dg_g[s], pe_g_oof[s], kin_map) for s in CT.GHE9}
                    X_n = {s: build_tcn_feats_38(s, Pn[s], lp_n[s], dg_n[s], pe_n_oof[s], kin_map) for s in CT.NEM9}
                    X_te = {s: build_tcn_feats_38(s, P[s], lp_te[s], dg_te[s], pe_te_prob[s], kin_map) for s in CT.CT18}

                    ts = time.time()
                    P_eval, P_ada = {}, {}
                    P_oof_g, P_oof_n = {}, {}
                    for tr_ds, te_ds, X_tr_m, tag_o in [(CT.GHE9, CT.NEM9, X_g, "g"), (CT.NEM9, CT.GHE9, X_n, "n")]:
                        Xl = [X_tr_m[x] for x in tr_ds]
                        yl = [y_idx_map[x] for x in tr_ds]
                        models = [fit_aligned_fold(Xl, yl, sd, delay_s, crop_len=512, crops_per_ses=4, epochs=70, bs=12) for sd in SEEDS]
                        for te in te_ds:
                            P_eval[te] = np.mean([predict_aligned_eval(m, mt, st, X_te[te]) for m, mt, st in models], 0)
                            P_ada[te] = np.mean([predict_aligned_adabn(m, mt, st, X_te[te], chunk=128, mom=0.05) for m, mt, st in models], 0)
                        for x in tr_ds:
                            px = np.mean([predict_aligned_eval(m, mt, st, X_tr_m[x]) for m, mt, st in models], 0)
                            if tag_o == "g":
                                P_oof_g[x] = px
                            else:
                                P_oof_n[x] = px
                    el = time.time() - ts
                    oof_tcn_fn = lambda s: P_oof_g if s in CT.NEM9 else P_oof_n
                    oof_oh_fn = lambda s: oh_g if s in CT.NEM9 else oh_n
                    keys_fn = lambda s: CT.GHE9 if s in CT.NEM9 else CT.NEM9
                else:
                    clfs = {s: D2F.fit_ev_lr_5([(ev_te[x][5], ev_te[x][6]) for x in CT.CT18 if x != s]) for s in CT.CT18}
                    lp_te, dg_te = {}, {}
                    for s in CT.CT18:
                        lp_te[s], dg_te[s] = D2F.apply_h8_probs(s, P[s], wait_s, tre, clfs[s], ev_te[s], False)
                    dg_tr_fn = lambda s: {x: dg_te[x] for x in CT.CT18 if x != s}
                    pe_oof_l, _ = compute_ev2_probs_inner_oof(D1P, dg_te)
                    pe_bin, _ = D2S.empty_v2_oof(D1P, dg_te, D1oof_fn, dg_tr_fn, d2e_cap=2.5)
                    pr_h8 = {s: D2S.gop_online_v3(P[s], dg_te[s], pe_bin[s], eta=0.0) for s in CT.CT18}
                    oh_te = oh_from_preds(pr_h8)
                    X_te = {s: build_tcn_feats_38(s, P[s], lp_te[s], dg_te[s], pe_oof_l[s], kin_map) for s in CT.CT18}

                    ts = time.time()
                    P_eval, P_ada = {}, {}
                    for te in CT.CT18:
                        tr_ds = [x for x in CT.CT18 if x != te]
                        Xl = [X_te[x] for x in tr_ds]
                        yl = [y_idx_map[x] for x in tr_ds]
                        models = [fit_aligned_fold(Xl, yl, sd, delay_s, crop_len=512, crops_per_ses=2, epochs=70, bs=12) for sd in SEEDS]
                        P_eval[te] = np.mean([predict_aligned_eval(m, mt, st, X_te[te]) for m, mt, st in models], 0)
                        P_ada[te] = np.mean([predict_aligned_adabn(m, mt, st, X_te[te], chunk=128, mom=0.05) for m, mt, st in models], 0)
                    el = time.time() - ts
                    oof_tcn_fn = lambda s: {x: P_eval[x] for x in CT.CT18 if x != s}
                    oof_oh_fn = lambda s: {x: oh_te[x] for x in CT.CT18 if x != s}
                    keys_fn = lambda s: [x for x in CT.CT18 if x != s]

                pr_ev = {s: np.array([K6[i] for i in P_eval[s].argmax(1)], object) for s in CT.CT18}
                pr_ad = {s: np.array([K6[i] for i in P_ada[s].argmax(1)], object) for s in CT.CT18}
                pr_m50 = {s: np.array([K6[i] for i in (0.5 * P_eval[s] + 0.5 * oh_te[s]).argmax(1)], object) for s in CT.CT18}
                pr_m50a = {s: np.array([K6[i] for i in (0.5 * P_ada[s] + 0.5 * oh_te[s]).argmax(1)], object) for s in CT.CT18}
                pr_boof, w_med = blend_oof(P_eval, oh_te, oof_tcn_fn, oof_oh_fn, keys_fn)

                r0 = D2S.print_row(f"d={delay_s}s H8v2+D1E (ref)", pr_h8)
                r1 = D2S.print_row(f"d={delay_s}s AlignTCN eval ({el:.0f}s)", pr_ev)
                r2 = D2S.print_row(f"d={delay_s}s AlignTCN adabn", pr_ad)
                r3 = D2S.print_row(f"d={delay_s}s Mix50 eval+H8v2", pr_m50)
                r4 = D2S.print_row(f"d={delay_s}s Mix50 adabn+H8v2", pr_m50a)
                r5 = D2S.print_row(f"d={delay_s}s MixOOF(w={w_med:.2f})", pr_boof)
                for r in (r0, r1, r2, r3, r4, r5):
                    summary["rows"].append(dict(label=lbl, split=split, delay=delay_s, **r))

                best_tag, best_pr, _ = max(
                    [("eval", pr_ev, r1["mac"]), ("adabn", pr_ad, r2["mac"]), ("Mix50e", pr_m50, r3["mac"]), ("Mix50a", pr_m50a, r4["mac"]), ("MixOOF", pr_boof, r5["mac"])],
                    key=lambda z: z[2],
                )
                if "Hybrid" not in lbl and delay_s == 10:
                    D2S.print_cm(f"{lbl} | {split} | d=10s {best_tag}", best_pr)
                summary["preds"][(lbl, split, delay_s)] = {"P_eval": P_eval, "P_ada": P_ada, "pr_h8": pr_h8, "best": (best_tag, best_pr)}
            B2B.check_temp_safe()

    pickle.dump(summary, open(OUT_DIR / "buoc3b_aligned_summary.pkl", "wb"))
    print(f"\n[ALL DONE] buoc3b_aligned_tcn.py xong sau {time.time()-t_all:.1f}s! Đã lưu buoc3b_aligned_summary.pkl", flush=True)


if __name__ == "__main__":
    main()
