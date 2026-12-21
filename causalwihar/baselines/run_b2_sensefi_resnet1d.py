"""Baseline B2: SenseFi 1D-CNN / ResNet1D (Yang et al., Patterns 2023).
Standard ResNet1D on 19-ch CSI 9 s windows, trained directly on K6 with CE(w^0.35),
NO Causal AdaBN, NO PTCM, NO BD-TCN.
Evaluates on: Cross-Location (Loc-A1 <-> Loc-A2), LOSO Room-A, Test-A (5s), Room-B (13s).
"""
import time

import numpy as np
import torch
from torch import nn

import common_eval as CE


class ResBlock1D(nn.Module):
    def __init__(self, c_in, c_out, stride=1):
        super().__init__()
        self.net = nn.Sequential(
            nn.Conv1d(c_in, c_out, 3, stride=stride, padding=1, bias=False),
            nn.BatchNorm1d(c_out),
            nn.ReLU(inplace=True),
            nn.Conv1d(c_out, c_out, 3, stride=1, padding=1, bias=False),
            nn.BatchNorm1d(c_out),
        )
        self.skip = (
            nn.Sequential(nn.Conv1d(c_in, c_out, 1, stride=stride, bias=False), nn.BatchNorm1d(c_out))
            if (c_in != c_out or stride != 1)
            else nn.Identity()
        )
        self.relu = nn.ReLU(inplace=True)

    def forward(self, x):
        return self.relu(self.net(x) + self.skip(x))


class SenseFiResNet1D(nn.Module):
    def __init__(self, c_in=19, n_cls=6):
        super().__init__()
        self.stem = nn.Sequential(
            nn.Conv1d(c_in, 32, 5, padding=2, bias=False),
            nn.BatchNorm1d(32),
            nn.ReLU(inplace=True),
        )
        self.b1 = ResBlock1D(32, 32, stride=1)
        self.b2 = ResBlock1D(32, 64, stride=2)
        self.b3 = ResBlock1D(64, 128, stride=2)
        self.head = nn.Sequential(nn.AdaptiveAvgPool1d(1), nn.Flatten(), nn.Dropout(0.3), nn.Linear(128, n_cls))

    def forward(self, x):
        return self.head(self.b3(self.b2(self.b1(self.stem(x)))))


def fit_predict_resnet(X_tr, y_tr, X_te_dict, seed=0, epochs=25, bs=256):
    torch.set_num_threads(6)
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)

    mu = X_tr.mean(axis=(0, 2), keepdims=True).astype(np.float32)
    sd = (X_tr.std(axis=(0, 2), keepdims=True) + 1e-6).astype(np.float32)
    Xn = ((X_tr - mu) / sd).astype(np.float32)

    cnt = np.bincount(y_tr, minlength=6).astype(np.float64)
    w_raw = np.where(cnt > 0, (len(y_tr) / (6.0 * np.maximum(cnt, 1.0))) ** 0.35, 0.0)
    w = w_raw / max(w_raw[cnt > 0].mean(), 1e-12)
    crit = nn.CrossEntropyLoss(weight=torch.tensor(w, dtype=torch.float32))

    model = SenseFiResNet1D(19, 6)
    n_steps = int(np.ceil(len(Xn) / bs))
    opt = torch.optim.AdamW(model.parameters(), lr=2e-3, weight_decay=1e-3)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, 2e-3, total_steps=epochs * n_steps)

    model.train()
    for _ in range(epochs):
        perm = rng.permutation(len(Xn))
        for i in range(0, len(Xn), bs):
            idx = perm[i : i + bs]
            xb = torch.from_numpy(Xn[idx])
            yb = torch.from_numpy(y_tr[idx])
            loss = crit(model(xb), yb)
            if not torch.isfinite(loss):
                raise ValueError("Non-finite loss in B2 ResNet1D")
            opt.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            sched.step()

    model.eval()
    preds = {}
    with torch.no_grad():
        for s, Xt in X_te_dict.items():
            Xtn = ((Xt - mu) / sd).astype(np.float32)
            out = []
            for i in range(0, len(Xtn), 512):
                out.append(model(torch.from_numpy(Xtn[i : i + 512])).argmax(1).numpy())
            preds[s] = np.array([CE.K6[j] for j in np.concatenate(out)], object)
    return preds


def stack_labeled(sids, x_map, y6_map):
    Xs, ys = [], []
    for s in sids:
        m = y6_map[s] != None  # noqa: E711
        Xs.append(x_map[s][m])
        ys.append(np.array([CE.K6_TO_IDX[c] for c in y6_map[s][m].astype(str)], dtype=np.int64))
    return np.concatenate(Xs), np.concatenate(ys)


def main():
    t0 = time.time()
    ds = CE.load_all_datasets()
    m_tmp = SenseFiResNet1D(19, 6)
    n_p = sum(p.numel() for p in m_tmp.parameters())
    print(f"=== B2: SenseFi ResNet1D ({n_p} params ≈ {n_p*4/1024:.1f} KB FP32) ===", flush=True)
    rows = []

    # 1. Cross-Location (Loc-A1 <-> Loc-A2)
    pr_cl = {}
    for tr_ds, te_ds in [(ds["loc_a1"], ds["loc_a2"]), (ds["loc_a2"], ds["loc_a1"])]:
        Xtr, ytr = stack_labeled(tr_ds, ds["x19_map"], ds["y6_map"])
        pr_cl.update(fit_predict_resnet(Xtr, ytr, {s: ds["x19_map"][s] for s in te_ds}, seed=0))
    rows.append(CE.eval_k6("B2 SenseFi-ResNet1D | Cross-Loc", ds["room_a"], pr_cl, ds["r_map"], ds["y6_map"]))
    CE.temp_guard()

    # 2. LOSO Room-A (18 folds)
    pr_lo = {}
    for fi, te in enumerate(ds["room_a"]):
        tr_ds = [x for x in ds["room_a"] if x != te]
        Xtr, ytr = stack_labeled(tr_ds, ds["x19_map"], ds["y6_map"])
        pr_lo.update(fit_predict_resnet(Xtr, ytr, {te: ds["x19_map"][te]}, seed=0))
        if (fi + 1) % 6 == 0:
            print(f"  [B2 LOSO] {fi+1}/18 ({time.time()-t0:.1f}s)", flush=True)
            CE.temp_guard()
    rows.append(CE.eval_k6("B2 SenseFi-ResNet1D | LOSO Room-A", ds["room_a"], pr_lo, ds["r_map"], ds["y6_map"]))

    # 3. Full Room-A -> Test-A (5s) & Room-B (13s)
    Xtr_all, ytr_all = stack_labeled(ds["room_a"], ds["x19_map"], ds["y6_map"])
    ext_map = {s: ds["x19_map"][s] for s in ds["test_a"] + ds["room_b"]}
    pr_ext = fit_predict_resnet(Xtr_all, ytr_all, ext_map, seed=0)
    pr_ta = {s: pr_ext[s] for s in ds["test_a"]}
    pr_rb = {s: pr_ext[s] for s in ds["room_b"]}
    rows.append(CE.eval_k6("B2 SenseFi-ResNet1D | Test-A (5s)", ds["test_a"], pr_ta, ds["r_map"], ds["y6_map"]))
    rows.append(CE.eval_k6("B2 SenseFi-ResNet1D | Room-B (13s)", ds["room_b"], pr_rb, ds["r_map"], ds["y6_map"], show_cm=True))

    CE.save_result("b2_sensefi", {"rows": rows, "n_params": n_p, "preds": {"cl": pr_cl, "lo": pr_lo, "ta": pr_ta, "rb": pr_rb}})
    print(f"[B2 DONE] {time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
