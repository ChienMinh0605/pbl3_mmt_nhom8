"""Baseline B4: Global MK-MMD (0-shot trans.) & KNN-MMD (1-shot trans., Zhao et al., IEEE TMC 2025).
Uses a compact ResNet1D(19->64-D embedding) + 3-layer MLP(64->64->6) matching KNN-MMD's design
(original ResNet18 = 44.8 MB is reported in complexity table).
  - B4a: Global MK-MMD (sigma in {0.5, 1.0}) with unlabeled target domain windows.
  - B4b: KNN-MMD (1-shot transductive UDA): 1 labeled support segment per class from target
         (STRICTLY EXCLUDED from evaluation mask), PCA(64) + 1-NN Euclidean pseudo-labels ->
         top-50% confidence Help Set -> L_cls + 0.5*L_local_MMD + 0.5*L_global_MMD.
Evaluates on: Cross-Location (Loc-A1 <-> Loc-A2) and Room-B (Cross-Room, 13 sessions).
"""
import time

import numpy as np
import torch
from sklearn.decomposition import PCA
from sklearn.preprocessing import StandardScaler
from torch import nn

import common_eval as CE
from run_b2_sensefi_resnet1d import ResBlock1D


class MMDResNet1D(nn.Module):
    def __init__(self, c_in=19, emb_dim=64, n_cls=6):
        super().__init__()
        self.stem = nn.Sequential(
            nn.Conv1d(c_in, 32, 5, padding=2, bias=False),
            nn.BatchNorm1d(32),
            nn.ReLU(inplace=True),
        )
        self.b1 = ResBlock1D(32, 32, stride=1)
        self.b2 = ResBlock1D(32, 64, stride=2)
        self.b3 = ResBlock1D(64, 64, stride=2)
        self.pool = nn.AdaptiveAvgPool1d(1)
        self.emb = nn.Linear(64, emb_dim)
        self.mlp = nn.Sequential(
            nn.ReLU(inplace=True),
            nn.Dropout(0.2),
            nn.Linear(emb_dim, 64),
            nn.ReLU(inplace=True),
            nn.Linear(64, n_cls),
        )

    def forward(self, x):
        h = self.pool(self.b3(self.b2(self.b1(self.stem(x))))).flatten(1)
        z = self.emb(h)
        return self.mlp(z), z


def mk_mmd_loss(xs, xt, sigmas=(0.5, 1.0)):
    """Unbiased-style multi-kernel Gaussian RBF MMD^2 between batches xs, xt."""
    if len(xs) < 2 or len(xt) < 2:
        return xs.new_tensor(0.0)
    # Normalize pairwise distance scale by feature dim for stable RBF kernels
    xs_n = xs / (xs.norm(dim=1, keepdim=True) + 1e-6)
    xt_n = xt / (xt.norm(dim=1, keepdim=True) + 1e-6)
    dss = torch.cdist(xs_n, xs_n).pow(2)
    dtt = torch.cdist(xt_n, xt_n).pow(2)
    dst = torch.cdist(xs_n, xt_n).pow(2)
    loss = 0.0
    for s in sigmas:
        g = 1.0 / (2.0 * s * s)
        loss = loss + torch.exp(-g * dss).mean() + torch.exp(-g * dtt).mean() - 2.0 * torch.exp(-g * dst).mean()
    return loss / len(sigmas)


def local_mmd_loss(xs, ys, xt, yt, n_cls=6, sigmas=(0.5, 1.0)):
    total, cnt = 0.0, 0
    for c in range(n_cls):
        ms = ys == c
        mt = yt == c
        if ms.sum() >= 2 and mt.sum() >= 2:
            total = total + mk_mmd_loss(xs[ms], xt[mt], sigmas)
            cnt += 1
    return total / cnt if cnt > 0 else xs.new_tensor(0.0)


def build_help_set_1shot(te_sids, x19_map, y6_map, support_sid):
    """Select 1 contiguous event/segment per class from support_sid ONLY (excluded from eval mask)."""
    ys = y6_map[support_sid]
    Xs = x19_map[support_sid]
    sup_idx, sup_y = [], []
    sup_mask = np.zeros(len(ys), dtype=bool)
    for ci, cls in enumerate(CE.K6):
        hits = np.where(ys == cls)[0]
        if len(hits) == 0:
            continue
        # First contiguous block of that class (1-shot event/segment, capped at 12 windows = 6s)
        s0 = int(hits[0])
        take = [s0]
        for k in hits[1:]:
            if int(k) == take[-1] + 1 and len(take) < 12:
                take.append(int(k))
            else:
                break
        sup_idx.extend(take)
        sup_y.extend([ci] * len(take))
        sup_mask[take] = True

    X_sup = Xs[sup_idx].reshape(len(sup_idx), -1)
    y_sup = np.array(sup_y, dtype=np.int64)

    # All unlabeled target windows (excluding support_mask)
    X_u_flat, meta = [], []
    for s in te_sids:
        X = x19_map[s]
        for i in range(len(X)):
            if s == support_sid and sup_mask[i]:
                continue
            X_u_flat.append(X[i].reshape(-1))
            meta.append((s, i))
    X_u_flat = np.stack(X_u_flat).astype(np.float32)

    sc = StandardScaler()
    Z_sup = sc.fit_transform(X_sup)
    Z_u = sc.transform(X_u_flat)
    n_comp = min(64, Z_sup.shape[0] - 1, Z_sup.shape[1])
    pca = PCA(n_components=max(4, n_comp), random_state=0)
    P_sup = pca.fit_transform(Z_sup)
    P_u = pca.transform(Z_u)

    # 1-NN Euclidean pseudo-labels + top-50% confidence Help Set
    dists = np.linalg.norm(P_u[:, None, :] - P_sup[None, :, :], axis=2)
    nn_i = dists.argmin(axis=1)
    nn_d = dists[np.arange(len(P_u)), nn_i]
    pseudo_y = y_sup[nn_i]
    thr = np.median(nn_d)
    keep = nn_d <= thr

    X_help = np.stack([x19_map[meta[k][0]][meta[k][1]] for k in np.where(keep)[0]])
    y_help = pseudo_y[keep]
    X_help = np.concatenate([Xs[sup_idx], X_help], axis=0)
    y_help = np.concatenate([y_sup, y_help], axis=0)

    eval_mask_map = {s: np.ones(len(y6_map[s]), dtype=bool) for s in te_sids}
    eval_mask_map[support_sid] = ~sup_mask
    return X_help, y_help, eval_mask_map


def stack_labeled(sids, x_map, y6_map):
    Xs, ys = [], []
    for s in sids:
        m = y6_map[s] != None  # noqa: E711
        Xs.append(x_map[s][m])
        ys.append(np.array([CE.K6_TO_IDX[c] for c in y6_map[s][m].astype(str)], dtype=np.int64))
    return np.concatenate(Xs), np.concatenate(ys)


def fit_predict_mmd(X_tr, y_tr, X_tgt_u, y_tgt_u, X_te_dict, use_local=False, seed=0, epochs=25, bs=256):
    torch.set_num_threads(6)
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)

    mu = X_tr.mean(axis=(0, 2), keepdims=True).astype(np.float32)
    sd = (X_tr.std(axis=(0, 2), keepdims=True) + 1e-6).astype(np.float32)
    Xs = ((X_tr - mu) / sd).astype(np.float32)
    Xt = ((X_tgt_u - mu) / sd).astype(np.float32)

    cnt = np.bincount(y_tr, minlength=6).astype(np.float64)
    w_raw = np.where(cnt > 0, (len(y_tr) / (6.0 * np.maximum(cnt, 1.0))) ** 0.35, 0.0)
    w = w_raw / max(w_raw[cnt > 0].mean(), 1e-12)
    crit = nn.CrossEntropyLoss(weight=torch.tensor(w, dtype=torch.float32))

    model = MMDResNet1D(19, 64, 6)
    n_steps = int(np.ceil(len(Xs) / bs))
    opt = torch.optim.AdamW(model.parameters(), lr=1.5e-3, weight_decay=1e-3)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, 1.5e-3, total_steps=epochs * n_steps)

    model.train()
    for _ in range(epochs):
        ps = rng.permutation(len(Xs))
        pt = rng.permutation(len(Xt))
        for si, i in enumerate(range(0, len(Xs), bs)):
            is_ = ps[i : i + bs]
            j0 = (si * 128) % max(1, len(Xt) - 128)
            it_ = pt[j0 : j0 + 128]
            xs_b = torch.from_numpy(Xs[is_])
            ys_b = torch.from_numpy(y_tr[is_])
            xt_b = torch.from_numpy(Xt[it_])

            ls, zs = model(xs_b)
            _, zt = model(xt_b)
            loss_cls = crit(ls, ys_b)
            loss_g = mk_mmd_loss(zs, zt)
            loss = loss_cls + 0.5 * loss_g
            if use_local and y_tgt_u is not None:
                yt_b = torch.from_numpy(y_tgt_u[it_])
                loss = loss + 0.5 * local_mmd_loss(zs, ys_b, zt, yt_b)
            if not torch.isfinite(loss):
                raise ValueError("Non-finite loss in B4 MMD")
            opt.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            sched.step()

    model.eval()
    preds = {}
    with torch.no_grad():
        for s, Xd in X_te_dict.items():
            Xdn = ((Xd - mu) / sd).astype(np.float32)
            out = []
            for i in range(0, len(Xdn), 512):
                lg, _ = model(torch.from_numpy(Xdn[i : i + 512]))
                out.append(lg.argmax(1).numpy())
            preds[s] = np.array([CE.K6[j] for j in np.concatenate(out)], object)
    return preds


def main():
    t0 = time.time()
    ds = CE.load_all_datasets()
    m_tmp = MMDResNet1D(19, 64, 6)
    n_p = sum(p.numel() for p in m_tmp.parameters())
    print(f"=== B4: Global MK-MMD (0-shot) & KNN-MMD (1-shot trans.) ({n_p} params ≈ {n_p*4/1024:.1f} KB FP32) ===", flush=True)
    rows = []

    # 1. Cross-Location (Loc-A1 <-> Loc-A2)
    pr_g_cl, pr_k_cl, mask_k_cl = {}, {}, {}
    for tr_ds, te_ds in [(ds["loc_a1"], ds["loc_a2"]), (ds["loc_a2"], ds["loc_a1"])]:
        Xtr, ytr = stack_labeled(tr_ds, ds["x19_map"], ds["y6_map"])
        Xtgt_all = np.concatenate([ds["x19_map"][s] for s in te_ds])
        # B4a: Global MK-MMD (0-shot unlabeled target)
        pr_g_cl.update(fit_predict_mmd(Xtr, ytr, Xtgt_all, None, {s: ds["x19_map"][s] for s in te_ds}, use_local=False, seed=0))
        # B4b: KNN-MMD (1-shot transductive, support from first target session, excluded from eval)
        Xh, yh, mm = build_help_set_1shot(te_ds, ds["x19_map"], ds["y6_map"], te_ds[0])
        mask_k_cl.update(mm)
        pr_k_cl.update(fit_predict_mmd(Xtr, ytr, Xh, yh, {s: ds["x19_map"][s] for s in te_ds}, use_local=True, seed=0))
    rows.append(CE.eval_k6("B4a MK-MMD(0s) | Cross-Loc", ds["room_a"], pr_g_cl, ds["r_map"], ds["y6_map"]))
    rows.append(CE.eval_k6("B4b KNN-MMD(1s) | Cross-Loc", ds["room_a"], pr_k_cl, ds["r_map"], ds["y6_map"], mask_map=mask_k_cl))
    CE.temp_guard()

    # 2. Room-B (Cross-Room, 13 sessions)
    Xtr_all, ytr_all = stack_labeled(ds["room_a"], ds["x19_map"], ds["y6_map"])
    Xrb_all = np.concatenate([ds["x19_map"][s] for s in ds["room_b"]])
    pr_g_rb = fit_predict_mmd(Xtr_all, ytr_all, Xrb_all, None, {s: ds["x19_map"][s] for s in ds["room_b"]}, use_local=False, seed=0)
    rows.append(CE.eval_k6("B4a MK-MMD(0s) | Room-B (13s)", ds["room_b"], pr_g_rb, ds["r_map"], ds["y6_map"]))

    Xh_rb, yh_rb, mm_rb = build_help_set_1shot(ds["room_b"], ds["x19_map"], ds["y6_map"], ds["room_b"][0])
    pr_k_rb = fit_predict_mmd(Xtr_all, ytr_all, Xh_rb, yh_rb, {s: ds["x19_map"][s] for s in ds["room_b"]}, use_local=True, seed=0)
    rows.append(CE.eval_k6("B4b KNN-MMD(1s) | Room-B (13s)", ds["room_b"], pr_k_rb, ds["r_map"], ds["y6_map"], mask_map=mm_rb, show_cm=True))

    CE.save_result("b4_mmd", {"rows": rows, "n_params": n_p, "preds": {"g_cl": pr_g_cl, "k_cl": pr_k_cl, "g_rb": pr_g_rb, "k_rb": pr_k_rb}})
    print(f"[B4 DONE] {time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
