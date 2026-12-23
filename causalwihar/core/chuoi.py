"""CNN 1D nhẹ cho phát hiện ngã trên chuỗi biên độ CSI của MỘT board (window 3 s). Dùng chung cho wifall_chuoi.py
(so sánh trên WiFall) và danh_gia_canh_bao.py (gộp với XGBoost ở tầng động tác bằng soft voting, mặc định).

Đầu vào (bền với AGC, cùng ý robust_features): bỏ sóng mang con rỗng (CSI 128 byte của S3: 64 → 52, như
window_features), bỏ gói hỏng, bỏ sóng mang con có NaN (first_word_invalid, như robust_features), chia mỗi gói cho biên độ TB của nó, gộp sóng mang con kề
nhau thành 13 kênh log; thêm 1 kênh log biên độ TB gói (người che sóng). Gộp về lưới 25 Hz × 3 s = 75 bước, trừ trung
bình theo thời gian của từng kênh → (14, 75).
Căn cứ chọn: WiFall, chia theo người, 5 seed – CNN 0,828, XGBoost 0,822, gộp hai mô hình 0,868 (hơn XGBoost 5/5 seed),
results/wifall_chuoi, bao_cao/ghi_chu_bai_bao/2a_RT-Fall2017.md. Siêu tham số chọn trước, không dò.
"""
import numpy as np
import torch
from torch import nn

from features import good_packets, kept_subcarriers

FS, DUR, N_GROUP = 25, 3.0, 13
T = int(FS * DUR)
EPOCHS, BATCH, LR, WD = 60, 32, 3e-3, 1e-3


def to_sequence(amp, t):
    """amp (gói, sóng mang con), t giây tính từ đầu window -> (14, 75). Window quá ít gói -> toàn 0."""
    amp = np.asarray(amp, float)
    amp, t = amp[:, kept_subcarriers(amp.shape[1])], np.asarray(t)
    if len(amp) < 20:
        return np.zeros((N_GROUP + 1, T), np.float32)
    g = good_packets(amp)
    amp, t = amp[g], t[g]
    amp = amp[:, np.all(np.isfinite(amp), axis=0)]    # trước 04/12 bỏ cả gói có NaN: cờ first_word_invalid → window rỗng
    lvl = np.maximum(amp.mean(axis=1), 1e-9)
    shape = np.column_stack([c.mean(axis=1) for c in np.array_split(amp / lvl[:, None], N_GROUP, axis=1)])
    x = np.log(np.maximum(np.column_stack([shape, lvl]), 1e-9))
    keep = (t >= 0) & (t < DUR)
    b = (t[keep] * FS).astype(int)
    s, n = np.zeros((T, x.shape[1])), np.zeros(T)
    np.add.at(s, b, x[keep]); np.add.at(n, b, 1)
    have = n > 0
    if not have.any():
        return np.zeros((N_GROUP + 1, T), np.float32)
    s = s[have] / n[have, None]
    grid = np.arange(T)
    seq = np.column_stack([np.interp(grid, grid[have], s[:, j]) for j in range(s.shape[1])])   # ô trống -> nội suy
    return (seq - seq.mean(axis=0)).T.astype(np.float32)


def window_seq(t, amp, a):
    """Chuỗi của window [a, a + 3 s) từ dữ liệu thô một board (t: host_time tăng dần)."""
    i, j = np.searchsorted(t, [a, a + DUR])
    return to_sequence(amp[i:j], t[i:j] - a)


class DSBlock(nn.Sequential):
    def __init__(self, cin, cout, stride):
        super().__init__(nn.Conv1d(cin, cin, 5, stride, 2, groups=cin, bias=False), nn.Conv1d(cin, cout, 1, bias=False),
                         nn.BatchNorm1d(cout), nn.ReLU())


class CNN(nn.Module):
    """3 khối tích chập tách theo kênh, pool trung bình + max. 14 kênh vào, 2 lớp ra: 8 170 tham số."""
    def __init__(self, cin=N_GROUP + 1, n_tab=0, n_out=2):
        super().__init__()
        self.body = nn.Sequential(nn.Conv1d(cin, 24, 5, 1, 2, bias=False), nn.BatchNorm1d(24), nn.ReLU(),
                                  DSBlock(24, 32, 2), DSBlock(32, 48, 2), DSBlock(48, 64, 2))
        self.drop = nn.Dropout(0.3)
        self.head = nn.Linear(128 + n_tab, n_out)

    def forward(self, x, tab=None):
        h = self.body(x)
        h = torch.cat([h.mean(2), h.amax(2)] + ([tab] if tab is not None else []), 1)
        return self.head(self.drop(h))


def augment(x, rng):
    """Dịch thời gian ±0,32 s (lặp mép), co giãn ±20 %, nhiễu nhỏ, che 0,2 s – không đổi nhãn ngã."""
    b, c, t = x.shape
    out = np.empty_like(x)
    for i in range(b):
        k = rng.integers(-8, 9)
        idx = np.clip(np.arange(t) - k, 0, t - 1)
        out[i] = x[i][:, idx] * rng.uniform(0.8, 1.2) + rng.normal(0, 0.01, (c, t))
        m = rng.integers(0, t - 5)
        out[i][:, m:m + 5] = 0
    return out


def fit(model, X, y, seed, epochs=EPOCHS, tab=None, balanced=False, aug=None):
    """Train model (nhãn 0..K-1) trên X (n, 14, 75); tab: cột bảng đã chuẩn hoá (chỉ cho mô hình lai).
    balanced: trọng số mỗi lớp tỉ lệ nghịch số mẫu (như train.fit cho XGBoost), để xác suất hai mô hình cùng thang.
    aug: hàm tăng cường (x, rng) → x; mặc định augment (chuỗi biên độ)."""
    aug = aug or augment
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    n_batch = int(np.ceil(len(X) / BATCH))
    opt = torch.optim.AdamW(model.parameters(), LR, weight_decay=WD)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, LR, total_steps=epochs * n_batch)
    w = None
    if balanced:
        n = np.bincount(y, minlength=model.head.out_features).astype(float)
        w = torch.tensor(np.where(n > 0, len(y) / (len(n) * np.maximum(n, 1)), 0.0), dtype=torch.float32)
    lossf = nn.CrossEntropyLoss(weight=w)
    model.train()
    for _ in range(epochs):
        for bi in np.array_split(rng.permutation(len(X)), n_batch):
            tb = torch.from_numpy(tab[bi]).float() if tab is not None else None
            loss = lossf(model(torch.from_numpy(aug(X[bi], rng)), tb), torch.from_numpy(y[bi].astype(np.int64)))
            opt.zero_grad(); loss.backward(); opt.step(); sched.step()
    return model.eval()


def _out(model, X, tab=None):
    with torch.no_grad():
        return model(torch.from_numpy(np.ascontiguousarray(X, np.float32)),
                     torch.from_numpy(tab).float() if tab is not None else None)


def logit(model, X, tab=None):
    """log-odds của lớp 1 (ngã) cho X (n, 14, 75) – mô hình 2 lớp."""
    z = _out(model, X, tab)
    return (z[:, 1] - z[:, 0]).numpy()


def proba(model, X, tab=None):
    """Xác suất từng lớp (n, số lớp) – mô hình nhiều lớp."""
    return _out(model, X, tab).softmax(1).numpy()


def _check():
    """Kênh hình dạng không đổi khi nhân cả gói với một hằng số (AGC); window rỗng -> 0; CNN ra đúng cỡ."""
    rng = np.random.default_rng(0)
    a, t = rng.uniform(5, 15, (250, 52)), np.linspace(0, 2.99, 250)
    s1, s2 = to_sequence(a, t), to_sequence(a * 3, t)
    assert s1.shape == (14, T) and np.allclose(s1[:13], s2[:13], atol=1e-5)
    assert not to_sequence(a[:5], t[:5]).any()
    a64 = np.zeros((250, 64))                                    # CSI 128 byte: 12 sóng mang con rỗng xen vào
    a64[:, kept_subcarriers(64)] = a
    assert np.allclose(to_sequence(a64, t), s1, atol=1e-6)
    a[:, :2] = np.nan                                            # first_word_invalid ở mọi gói: không được thành rỗng
    assert np.abs(to_sequence(a, t)).sum() > 0
    assert CNN()(torch.zeros(2, 14, T)).shape == (2, 2) and CNN(n_out=5)(torch.zeros(2, 14, T)).shape == (2, 5)


_check()
