"""Khung thí nghiệm cải thiện tầng động tác trên 3 buổi Phúc (LOSO, 3 lượt). Chạy trong Project_Cuoi_Ki/laptop, PYTHONPATH=.
    python tn.py prep <buổi...>           # chuỗi, đặc trưng phòng trống (hiệu chuẩn) → tn_prep.pkl
    python tn.py tab <tên> [--seeds ..]   # XGBoost theo cấu hình TAB[tên] → P/<tên>.pkl
    python tn.py cnn <tên> [--seeds ..]   # CNN theo cấu hình CNNS[tên] → P/<tên>.pkl
    python tn.py eval <tên|a+b> ...       # chấm (macro F1, ngã bắt được, NONE→FALL), có làm mượt nhân quả k window
Xác suất lưu cho MỌI window của buổi test (kể cả window trùng một phần động tác, không có nhãn) để làm mượt theo
thời gian; chỉ chấm trên window có nhãn (quy tắc features.action_windows). Không dùng nhãn buổi test để chọn gì cả.
Hiệu chuẩn ("calib"): thống kê trên 180 s phòng trống đầu buổi (STATE EMPTY) – lúc lắp đặt thật cũng làm được."""
import os
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
import argparse, pickle, sys, warnings  # noqa: E402
from concurrent.futures import ProcessPoolExecutor  # noqa: E402
from pathlib import Path  # noqa: E402

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

HERE = Path(__file__).resolve().parent
# TN_PREP / TN_P: đổi bộ dữ liệu và thư mục kết quả (vd. tn_prep4.pkl, P4 cho LOSO 4 buổi)
PREP, PDIR = HERE / os.environ.get("TN_PREP", "tn_prep.pkl"), HERE / os.environ.get("TN_P", "P")
# 15/12: PICK_UP → BEND (cúi xuống). Giữ BEND ở cột 3 (chỗ PICK_UP cũ) nên CLASSES không còn xếp chữ cái → dùng chi_so(),
# không dùng np.searchsorted. Dữ liệu Phúc chỉ có cúi = nhặt nên đây là đổi tên thuần, xác suất cũ (P*/) vẫn đúng cột.
CLASSES = np.array(["FALL", "LIE_DOWN", "NONE", "BEND", "SIT_DOWN", "STAND_UP"])
_CI = {c: i for i, c in enumerate(CLASSES)}


def chi_so(y):
    """Nhãn (chuỗi) → chỉ số cột trong CLASSES."""
    return np.array([_CI[v] for v in y], dtype=int)
FALL = 0


# --------------------------------------------------------------------------- chuỗi
def seq(amp, t, n_group=13, dur=3.0, fs=25):
    """Như chuoi.to_sequence nhưng tuỳ số nhóm sóng mang con (52 = không gộp) và độ dài; → (n_group + 1, dur·fs)."""
    from features import good_packets, kept_subcarriers
    T = int(fs * dur)
    amp = np.asarray(amp, float)
    amp, t = amp[:, kept_subcarriers(amp.shape[1])], np.asarray(t)
    if len(amp) < 20:
        return np.zeros((n_group + 1, T), np.float32)
    g = good_packets(amp)
    amp, t = amp[g], t[g]
    ok = np.all(np.isfinite(amp), axis=0)
    amp = np.where(ok, amp, np.nanmean(amp, 1, keepdims=True))     # giữ đủ cột cho 52 kênh: cột NaN thay bằng TB gói
    lvl = np.maximum(amp.mean(axis=1), 1e-9)
    shape = np.column_stack([c.mean(axis=1) for c in np.array_split(amp / lvl[:, None], n_group, axis=1)])
    x = np.log(np.maximum(np.column_stack([shape, lvl]), 1e-9))
    keep = (t >= 0) & (t < dur)
    b = (t[keep] * fs).astype(int)
    s, n = np.zeros((T, x.shape[1])), np.zeros(T)
    np.add.at(s, b, x[keep]); np.add.at(n, b, 1)
    have = n > 0
    if not have.any():
        return np.zeros((n_group + 1, T), np.float32)
    s = s[have] / n[have, None]
    grid = np.arange(T)
    out = np.column_stack([np.interp(grid, grid[have], s[:, j]) for j in range(s.shape[1])])
    return (out - out.mean(axis=0)).T.astype(np.float32)


def window(tt, amp, a, dur, **kw):
    i, j = np.searchsorted(tt, [a, a + dur])
    return seq(amp[i:j], tt[i:j] - a, dur=dur, **kw)


def prep(sessions):
    import features as F
    import train as T
    D = pickle.load(open(HERE / "cache_phuc.pkl", "rb"))
    out = {}
    for s in map(Path, sessions):
        r = D[s.name]
        meta, boards, lab = F.load_session(s)
        tt, amp, rssi = boards["RX1"]
        df = r["df"]
        ws = df["win_start"].to_numpy()
        L = F.Labels(lab)
        e = [(a, b) for a, b, v in zip(L.state_t, np.append(L.state_t[1:], np.inf), L.state_v) if v == "EMPTY"][0]
        es = np.arange(e[0] + 2, min(e[1], e[0] + 182) - 3 - 2 + 1e-9, 0.5)      # bỏ 2 s mép
        ef = pd.DataFrame([F.window_features(amp[i:j], rssi[i:j], prefix="rx1_", shape=True)
                           for i, j in (np.searchsorted(tt, [a, a + 3]) for a in es)])
        out[s.name] = {
            "df": df.drop(columns=["rx1_seq"]), "act": r["act"],
            "g13": np.stack(df["rx1_seq"].to_numpy()),
            "sc52": np.stack([window(tt, amp, a, 3.0, n_group=52) for a in ws]),
            "g13_6s": np.stack([window(tt, amp, a - 3, 6.0) for a in ws]),       # 6 s kết thúc cùng lúc (nhân quả)
            "empty_feat": ef,
            "empty_g13": np.stack([window(tt, amp, a, 3.0) for a in es]),
            "empty_sc52": np.stack([window(tt, amp, a, 3.0, n_group=52) for a in es]),
            "empty_g13_6s": np.stack([window(tt, amp, a, 6.0) for a in es[::2] if a + 6 <= e[1]]),
        }
        print(s.name, len(ws), "window,", len(es), "window phòng trống", flush=True)
    out["_cols_all"] = sorted(c for c in out[Path(sessions[0]).name]["df"].columns if T.FEATURE_RE.match(c))
    pickle.dump(out, open(PREP, "wb"))


# --------------------------------------------------------------------------- nhãn
# Chỉ cho TRAIN: tên cấu hình → ngưỡng trùng (s) để gán nhãn động tác (mặc định 2,0 như features.action_windows).
# Chấm luôn dùng 2,0.
NGUONG = {}


def nhan(r, nguong=2.0):
    """Nhãn từng window theo quy tắc features.action_windows (None = trùng một phần, không chấm/không train)."""
    from nhan import ACTION_WINDOW
    seg = [(t + ACTION_WINDOW[0], t + ACTION_WINDOW[1], "BEND" if v == "PICK_UP" else v) for t, v in r["act"]]   # cache cũ còn PICK_UP
    out = []
    for s0, s1 in zip(r["df"]["win_start"], r["df"]["win_end"]):
        ov = [(min(s1, e) - max(s0, s), v) for s, e, v in seg if min(s1, e) > max(s0, s)]
        big = [v for o, v in sorted(ov, reverse=True) if o >= nguong]
        out.append(big[0] if big else ("NONE" if not ov else None))
    return np.array(out, dtype=object)


# --------------------------------------------------------------------------- XGBoost
TAB = {   # tên: (bộ cột, chuẩn hoá, độ trễ ngữ cảnh (s), tham số XGB ghi đè)
    "x_mot": ("mot", None, (), {}),
    "x_all": ("all", None, (), {}),
    "x_mot_cal": ("mot", "calib", (), {}),
    "x_all_cal": ("all", "calib", (), {}),
    "x_mot_lag": ("mot", None, (1.5, 3.0), {}),
    "x_mot_cal_lag": ("mot", "calib", (1.5, 3.0), {}),
    "x_all_cal_lag": ("all", "calib", (1.5, 3.0), {}),
    "x_mot_lag3": ("mot", None, (1.5, 3.0, 4.5), {}),
    "x_mot_lag123": ("mot", None, (1.0, 2.0, 3.0), {}),
    "x_ms_lag": ("ms", None, (1.5, 3.0), {}),
    # nhìn sau ("bùng rồi im"): độ trễ âm = window bắt đầu muộn hơn → cảnh báo trễ thêm |độ trễ| giây
    "x_lead3": ("mot", None, (1.5, 3.0, -3.0), {}),
    "x_lead15_3": ("mot", None, (1.5, 3.0, -1.5, -3.0), {}),
    "x_lead3_45": ("mot", None, (1.5, 3.0, -3.0, -4.5), {}),
    # + tư thế: hiệu hình phổ tĩnh sau − trước (sau, trước) tính từ win_start; window [ws, ws+3]
    "x_tt3": ("mot", None, (1.5, 3.0, -1.5, -3.0), {}, ((3.0, 3.0),)),
    "x_tt3_45": ("mot", None, (1.5, 3.0, -1.5, -3.0), {}, ((3.0, 3.0), (4.5, 4.5))),
    "x_tt_doi": ("mot", None, (1.5, 3.0, -1.5, -3.0), {}, ((3.0, 3.0), (3.0, 0.0), (0.0, 3.0))),
    # + đường bao 9 s [ws−3; ws+6] (duongbao.py) → cũng trễ thêm 3 s như x_lead15_3
    "x_env": ("mot", None, (1.5, 3.0, -1.5, -3.0), {}, {"env": "log"}),
    "x_envn": ("mot", None, (1.5, 3.0, -1.5, -3.0), {}, {"env": "lognorm"}),
    "x_env_chi": ("mot", None, (), {}, {"env": "log", "bo_mot": True}),
    "x_env_spec": ("mot", None, (1.5, 3.0, -1.5, -3.0), {}, {"env": "log", "spec": True}),
}
# 13/12: + tư thế / vị trí của model phòng mình (tinh_hinh.py → hinh.pkl, 75 cột), vẫn nhìn sau 6 s
TAB["x_es_hinh"] = ("mot", None, (1.5, 3.0, -1.5, -3.0), {}, {"env": "log", "spec": True, "hinh": True})
# 14/12 thí nghiệm 1: + đường bao pha (tinh_pha.py → envp.pkl)
TAB["x_esp"] = ("mot", None, (1.5, 3.0, -1.5, -3.0), {}, {"env": "log", "spec": True, "envp": True})
TAB["x_esd"] = ("mot", None, (1.5, 3.0, -1.5, -3.0), {}, {"env": "log", "spec": True, "dop": True})   # 15/12: + Doppler
TAB["x_es_n15"] = TAB["x_env_spec"]; NGUONG["x_es_n15"] = 1.5
TAB["x_es_n10"] = TAB["x_env_spec"]; NGUONG["x_es_n10"] = 1.0


def cot(R, bo):
    import train as T
    c = R["_cols_all"]
    if bo == "ms":                                    # mot + shape + rssi, bỏ 208 cột từng sóng mang con
        return [x for x in c if not T.re.search(r"csi_[a-z]+_\d{2}$", x)]
    return T.select_features(c, "mot") if bo == "mot" else c


TUTHE = None


def tuthe(s, ws, cap):
    """Hiệu hình phổ tĩnh (tuthe.py): window bắt đầu ws+sau trừ window bắt đầu ws−truoc, cho từng cặp (sau, truoc)."""
    global TUTHE
    if TUTHE is None:
        TUTHE = pickle.load(open(HERE / "tuthe.pkl", "rb"))
    T = TUTHE[s]
    idx = pd.Index(np.round(ws, 2))
    out = []
    for sau, truoc in cap:
        a, b = idx.get_indexer(np.round(ws + sau, 2)), idx.get_indexer(np.round(ws - truoc, 2))
        d = T[np.maximum(a, 0)] - T[np.maximum(b, 0)]
        d[(a < 0) | (b < 0)] = np.nan
        out += [d, np.linalg.norm(d[:, :13], axis=1, keepdims=True)]
    return np.hstack(out)


KHO = {}


def kho(ten):
    """env / spec / spec2 / env13 .pkl, nạp một lần ({buổi: mảng}); holdout.py thêm buổi mới vào đây."""
    if ten not in KHO:
        KHO[ten] = pickle.load(open(HERE / f"{ten}.pkl", "rb"))
    return KHO[ten]


def duongbao(s, kieu, kho_ten="env"):
    """Đường bao 36 ô × 3 đại lượng (duongbao.py). log: log; lognorm: log trừ trung vị log của buổi (chuẩn hoá theo buổi,
    không dùng nhãn – lúc chạy thật thay bằng trung vị trượt nhiều giờ)."""
    E = np.log(np.maximum(kho(kho_ten)[s].astype(float), 1e-5))
    if kieu == "lognorm":
        E = E - np.nanmedian(E[:, :, 12:24], axis=(0, 2))[None, :, None]
    if kieu == "chi_doi05":
        E = E[:, :1]
    return E.reshape(len(E), -1)


def bang(R, s, cols, chuan, lags, cap=()):
    if isinstance(cap, dict):
        ex = cap
        cap = ex.get("tt", ())
    else:
        ex = {}
    r = R[s]
    X = r["df"][cols].astype(float)
    if chuan == "calib":
        e = r["empty_feat"][cols].astype(float)
        med, iqr = e.median(), (e.quantile(.75) - e.quantile(.25))
        X = (X - med) / (iqr + 1e-6 * (med.abs() + 1e-9))
    ws = r["df"]["win_start"].round(2).to_numpy()
    parts = [X.reset_index(drop=True)]
    for lag in lags:                                  # window kết thúc sớm hơn lag giây (lag < 0: muộn hơn)
        idx = pd.Index(ws).get_indexer((ws - lag).round(2))
        L = X.to_numpy()[np.maximum(idx, 0)].copy()
        L[idx < 0] = np.nan
        parts.append(pd.DataFrame(L, columns=[f"{c}_lag{lag}" for c in cols]))
    X = pd.concat(parts, axis=1).to_numpy(float)
    if ex.get("bo_mot"):
        X = X[:, :0]
    if cap:
        X = np.hstack([X, tuthe(s, ws, cap)])
    if "env" in ex:
        X = np.hstack([X, duongbao(s, ex["env"], ex.get("env_ten", "env"))])
    if ex.get("spec"):
        X = np.hstack([X, kho(ex.get("spec_ten", "spec"))[s].reshape(len(X), -1)])
    if ex.get("dop"):                                 # 15/12: phổ Doppler 100 Hz (doppler.py, 10 dải × 36 ô) gộp ô 0,75 s → 120 cột
        D = kho("dop_nhom")[s].astype(float)
        X = np.hstack([X, D.reshape(len(X), 10, 12, 3).mean(3).reshape(len(X), -1)])
    if ex.get("envp"):                                # đường bao pha (tinh_pha.py, 2 × 36)
        X = np.hstack([X, duongbao(s, "log", "envp")])
    if ex.get("hinh"):                              # tư thế như laptop/dong_tac.bang (tinh_hinh.py, 6 đoạn 1,5 s)
        H = kho("hinh")[s].astype(float)
        g, lv = np.log(np.maximum(H[:, :13], 1e-6)), H[:, 13]
        tl = g[:, :, 1:] - g[:, :, :1]
        X = np.hstack([X, tl.reshape(len(X), -1), np.sqrt((tl ** 2).sum(1)), lv[:, 1:] - lv[:, :1]])
    return X


def cap_train(sids, don):
    """(buổi test, [buổi train], đuôi khoá). don: "" = LOSO thường; "don" = train đúng 1 buổi, test 1 buổi khác;
    "long" = LOSO lồng nhau: với mỗi buổi ngoài T và buổi kiểm V ≠ T, train trên các buổi còn lại, test V (khoá thêm T)."""
    if don == "don" or don is True:
        return [(te, [tr], (tr,)) for te in sids for tr in sids if tr != te]
    if don == "long":
        return [(v, [s for s in sids if s not in (v, t)], (t,)) for t in sids for v in sids if v != t]
    return [(te, [s for s in sids if s != te], ()) for te in sids]


def khoa(seed, te, duoi):
    return (seed, te) + duoi


def duoi_file(don):
    return {"don": "__don", True: "__don", "long": "__long"}.get(don, "")


def chay_tab(ten, seeds, don=False):
    from sklearn.utils.class_weight import compute_sample_weight
    from xgboost import XGBClassifier
    from danh_gia_canh_bao import XGB_DONG_TAC
    R = pickle.load(open(PREP, "rb"))
    bo, chuan, lags, xp, *cap = TAB[ten]
    cols = cot(R, bo)
    sids = [s for s in R if not s.startswith("_")]
    Xs = {s: bang(R, s, cols, chuan, lags, cap[0] if cap else ()) for s in sids}
    Ys = {s: nhan(R[s], NGUONG.get(ten, 2.0)) for s in sids}
    P = {}
    for seed in seeds:
        for te, tr, duoi in cap_train(sids, don):
            X = np.vstack([Xs[s][Ys[s] != None] for s in tr])  # noqa: E711
            y = chi_so(np.concatenate([Ys[s][Ys[s] != None] for s in tr]).astype(str))  # noqa: E711
            m = XGBClassifier(**{"n_estimators": 300, "max_depth": 4, "learning_rate": 0.1, "subsample": 0.9,
                                 "colsample_bytree": 0.5, "eval_metric": "mlogloss",
                                 "n_jobs": int(os.environ.get("TN_XGB_JOBS", 6)),   # 15/12: 16 → 8 cho máy bớt nóng
                                 "random_state": seed, **XGB_DONG_TAC, **xp})
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                m.fit(X, y, sample_weight=compute_sample_weight("balanced", y))
            P[khoa(seed, te, duoi)] = m.predict_proba(Xs[te])
        print(f"{ten} seed {seed} xong", flush=True)
    luu(ten + duoi_file(don), P, {"cot": X.shape[1]})


# --------------------------------------------------------------------------- CNN
CNNS = {  # tên: (đầu vào, chuẩn hoá, kiến trúc, epoch, NONE lấy gấp mấy lần số window động tác (None = tất cả))
    "c_g13": ("g13", None, "cnn", 30, 2),            # = train_cnn hiện tại
    "c_g13_cal": ("g13", "calib", "cnn", 30, 2),
    "c_sc52": ("sc52", None, "cnn", 30, 2),
    "c_sc52_cal": ("sc52", "calib", "cnn", 30, 2),
    "c_g13_6s": ("g13_6s", None, "cnn", 30, 2),
    "c_g13_6s_cal": ("g13_6s", "calib", "cnn", 30, 2),
    "c_g13_rong": ("g13", None, "rong", 30, 2),
    "c_sc52_2d": ("sc52", None, "2d", 30, 2),
    "c_g13_60ep": ("g13", None, "cnn", 60, 2),
    "c_g13_allnone": ("g13", None, "cnn", 30, None),
    "c_rong_allnone": ("g13", None, "rong", 30, None),
    # CNN trên đường bao 9 s (3 × 36 ô, log, chuẩn hoá theo hằng số chung) – trễ thêm 3 s
    "c_env": ("env", None, "cnn", 30, 2),
    "c_env_60": ("env", None, "cnn", 60, 2),
    "c_env_all": ("env", None, "cnn", 30, None),
    "c_env13_all": ("env13", None, "cnn", 30, None),
    "c_spec_all": ("spec", None, "cnn", 30, None),
    "c_es_all": ("env+spec", None, "cnn", 30, None),
    "c_e13s_all": ("env13+spec", None, "cnn", 30, None),
    "c_spec2_all": ("spec2", None, "cnn", 30, None),
    "c_es2_all": ("env+spec2", None, "cnn", 30, None),
    "c_ess2_all": ("env+spec+spec2", None, "cnn", 30, None),
}
CNNS["c_es_rong"] = ("env+spec", None, "rong", 30, None)
# hướng 1 (10/12): CNN env+spec nhận thêm cột bảng của XGB (mot + 4 mốc trước/sau) – một mô hình thay vì TB hai mô hình
CNNS["c_es_tab"] = ("env+spec", None, "cnn", 30, None, "x_lead15_3")
# hướng 2 (10/12): nhìn sau 9 s thay vì 6 s (tinh_dai.py) → báo trễ thêm 6 s
CNNS["c_es_dai"] = ("env_dai+spec_dai", None, "cnn", 30, None)
TAB["x_es_dai"] = ("mot", None, (1.5, 3.0, -1.5, -3.0, -4.5, -6.0), {},
                   {"env": "log", "spec": True, "env_ten": "env_dai", "spec_ten": "spec_dai"})
CNNS["c_es_60"] = ("env+spec", None, "cnn", 60, None)
CNNS["c_esp"] = ("env+spec+envp", None, "cnn", 30, None)        # 14/12 thí nghiệm 1: + đường bao pha
CNNS["c_esd"] = ("env+spec+dop_nhom", None, "cnn", 30, None)    # 14/12 thí nghiệm 2: + phổ Doppler 100 Hz (doppler.py)
CNNS["c_ed"] = ("env+dop_nhom", None, "cnn", 30, None)          # … thay spec bằng phổ Doppler
CNNS["c_esd_sn"] = ("env+spec+dop_nhom", "buoi", "cnn", 30, None)  # 15/12: + chuẩn hoá theo buổi
CNNS["c_esd_rong"] = ("env+spec+dop_nhom", None, "rong", 30, None)  # 15/12: CNN rộng hơn
CNNS["c_esd_abn"] = CNNS["c_esd"]                                  # 15/12: + AdaBN trên buổi test
ADABN = {"c_esd_abn"}
CNNS["c_es_n15"] = CNNS["c_es_all"]; NGUONG["c_es_n15"] = 1.5
CNNS["c_es_n10"] = CNNS["c_es_all"]; NGUONG["c_es_n10"] = 1.0


def aug_env(x, rng):
    """Tăng cường nhẹ cho đường bao: dịch ±0,5 s (2 ô, lặp mép), cộng hằng số ±0,2 (log ≈ ×0,8–1,2), nhiễu nhỏ."""
    out = np.empty_like(x)
    t = x.shape[2]
    for i in range(len(x)):
        k = rng.integers(-2, 3)
        out[i] = x[i][:, np.clip(np.arange(t) - k, 0, t - 1)] + rng.uniform(-0.2, 0.2) + rng.normal(0, 0.05, x[i].shape)
    return out


def _nap(ten, s):
    E = kho(ten)[s].astype(float)
    if ten in ("spec", "spec_dai"):
        E = np.repeat(E, 2, axis=2)
    elif ten != "spec2" and not ten.startswith("dop"):  # spec2, dop_* đã là log
        E = np.log(np.maximum(E, 1e-5))                    # 18 ô 0,5 s → 36 ô 0,25 s cho khớp
    return np.nan_to_num(E, nan=np.nanmin(E))


def env_cnn(s, inp="env"):
    """Ghép các nguồn đường bao theo kênh; chuẩn hoá (trung vị/độ lệch từng kênh) làm trong _mot_cnn bằng thống kê buổi train."""
    return np.concatenate([_nap(t, s) for t in inp.split("+")], axis=1).astype(np.float32)



def mo_hinh(kieu, cin, n_out):
    import torch
    from torch import nn
    from chuoi import CNN, DSBlock
    if kieu == "cnn":
        return CNN(cin=cin, n_out=n_out)
    if kieu == "rong":                                # rộng + sâu hơn: 4 khối, kênh gấp đôi
        m = CNN(cin=cin, n_out=n_out)
        m.body = nn.Sequential(nn.Conv1d(cin, 48, 5, 1, 2, bias=False), nn.BatchNorm1d(48), nn.ReLU(),
                               DSBlock(48, 64, 2), DSBlock(64, 96, 2), DSBlock(96, 128, 2), DSBlock(128, 128, 1))
        m.head = nn.Linear(256, n_out)
        return m

    class C2(nn.Module):                              # 2D: ảnh (sóng mang con × thời gian), kênh mức gói đi riêng 1D
        def __init__(self):
            super().__init__()
            def blk(i, o, s):
                return nn.Sequential(nn.Conv2d(i, o, 3, s, 1, bias=False), nn.BatchNorm2d(o), nn.ReLU())
            self.body = nn.Sequential(blk(1, 16, 1), blk(16, 24, 2), blk(24, 32, 2), blk(32, 48, 2))
            self.lvl = nn.Sequential(nn.Conv1d(1, 16, 5, 2, 2), nn.ReLU(), nn.Conv1d(16, 16, 5, 2, 2), nn.ReLU())
            self.drop = nn.Dropout(0.3)
            self.head = nn.Linear(96 + 32, n_out)

        def forward(self, x, tab=None):
            h = self.body(x[:, None, :-1, :])
            g = self.lvl(x[:, -1:, :])
            h = torch.cat([h.mean((2, 3)), h.amax((2, 3)), g.mean(2), g.amax(2)], 1)
            return self.head(self.drop(h))
    return C2()


def _chuan_tab(Ttr, Tte):
    """Đặc trưng bảng cho CNN: NaN → trung vị train, chuẩn hoá theo TB/độ lệch train, kẹp ±5."""
    med = np.nanmedian(Ttr, 0)
    Ttr, Tte = np.where(np.isnan(Ttr), med, Ttr), np.where(np.isnan(Tte), med, Tte)
    mu, sd = Ttr.mean(0), Ttr.std(0) + 1e-6
    return [np.clip((T - mu) / sd, -5, 5).astype(np.float32) for T in (Ttr, Tte)]


def _mot_cnn(args):
    ten, k, Xtr, ytr, Xte, *tab = args
    Ttr, Tte = _chuan_tab(*tab) if tab else (None, None)
    seed = k[0]
    import torch
    import chuoi
    from chuoi import fit, proba
    if CNNS[ten][0].split("+")[0] in ("env", "env13", "spec", "spec2", "env_dai", "spec_dai"):
        chuoi.augment = aug_env
        med, sd = np.median(Xtr, axis=(0, 2))[None, :, None], Xtr.std(axis=(0, 2))[None, :, None] + 1e-6
        Xtr, Xte = ((Xtr - med) / sd).astype(np.float32), ((Xte - med) / sd).astype(np.float32)
    torch.set_num_threads(1)
    inp, chuan, kieu, ep, k_none, *_ = CNNS[ten]
    rng = np.random.default_rng(seed)
    co, none = np.where(ytr != 2)[0], np.where(ytr == 2)[0]
    idx = np.concatenate([co, none if k_none is None else rng.choice(none, min(len(none), k_none * len(co)), replace=False)])
    net = mo_hinh(kieu, Xtr.shape[1], len(CLASSES))
    if Ttr is not None:                               # đặc trưng bảng nối vào sau pool (chuoi.CNN n_tab)
        net.head = torch.nn.Linear(net.head.in_features + Ttr.shape[1], len(CLASSES))
    m = fit(net, Xtr[idx], ytr[idx], seed, ep, tab=None if Ttr is None else Ttr[idx], balanced=True)
    if ten in ADABN:                                  # 15/12 AdaBN: thống kê BatchNorm tính lại trên dữ liệu buổi test, KHÔNG nhãn
        for mod in m.modules():                       # (chạy thật: thống kê từ vài giờ gần nhất của phòng)
            if isinstance(mod, torch.nn.BatchNorm1d):
                mod.reset_running_stats(); mod.momentum = None   # TB cộng dồn
        m.train()
        with torch.no_grad():
            for i in range(0, len(Xte), 512):
                m.body(torch.from_numpy(np.ascontiguousarray(Xte[i:i + 512], np.float32)))
        m.eval()
    return k, proba(m, Xte, Tte), sum(p.numel() for p in m.parameters())


def chay_cnn(ten, seeds, don=False):
    R = pickle.load(open(PREP, "rb"))
    inp, chuan, kieu, ep, k_none, *tabcfg = CNNS[ten]
    sids = [s for s in R if not s.startswith("_")]
    Ts = {}
    if tabcfg:                                        # tên cấu hình TAB → cột bảng (như XGB) đưa vào CNN
        bo, ch, lags, _, *cap = TAB[tabcfg[0]]
        Ts = {s: bang(R, s, cot(R, bo), ch, lags, cap[0] if cap else ()) for s in sids}
    Xs = {}
    for s in sids:
        X = env_cnn(s, inp) if inp.split("+")[0] in ("env", "env13", "spec", "spec2", "env_dai", "spec_dai") else R[s][inp]
        if chuan == "calib":                          # chia mỗi kênh cho độ lệch chuẩn lúc phòng trống
            X = X / (R[s]["empty_" + inp].std(axis=(0, 2))[None, :, None] + 1e-6)
        elif chuan == "buoi":                         # 15/12: chuẩn hoá theo BUỔI (trung vị / độ lệch mỗi kênh trên cả buổi, không nhãn;
            X = (X - np.median(X, axis=(0, 2))[None, :, None]) / (X.std(axis=(0, 2))[None, :, None] + 1e-6)  # chạy thật: thống kê trượt)
        Xs[s] = X.astype(np.float32)
    Ys = {s: nhan(R[s], NGUONG.get(ten, 2.0)) for s in sids}
    jobs = []
    for seed in seeds:
        for te, tr, duoi in cap_train(sids, don):
            Xtr = np.concatenate([Xs[s][Ys[s] != None] for s in tr])  # noqa: E711
            ytr = chi_so(np.concatenate([Ys[s][Ys[s] != None] for s in tr]).astype(str))  # noqa: E711
            tab = (np.concatenate([Ts[s][Ys[s] != None] for s in tr]), Ts[te]) if Ts else ()  # noqa: E711
            jobs.append((ten, khoa(seed, te, duoi), Xtr, ytr, Xs[te], *tab))
    P = {}
    with ProcessPoolExecutor(min(len(jobs), int(os.environ.get("TN_CPU", 4)))) as ex:  # 15/12: 9 → 6 luồng cho máy bớt nóng
        for k, p, n in ex.map(_mot_cnn, jobs):
            P[k] = p
    luu(ten + duoi_file(don), P, {"tham_so": n})
    print(f"{ten} xong ({n} tham số)", flush=True)


def luu(ten, P, info):
    PDIR.mkdir(exist_ok=True)
    pickle.dump({"P": P, "info": info}, open(PDIR / f"{ten}.pkl", "wb"))


# --------------------------------------------------------------------------- chấm
def muot(p, ws, k):
    """Trung bình xác suất của k window gần nhất (kết thúc lúc t, t − 0,5, ...) – nhân quả, trễ thêm (k−1)·0,5 s."""
    if k <= 1:
        return p
    idx = pd.Index(np.round(ws, 2))
    acc, n = p.copy(), np.ones(len(p))
    for j in range(1, k):
        g = idx.get_indexer(np.round(ws - 0.5 * j, 2))
        ok = g >= 0
        acc[ok] += p[g[ok]]
        n[ok] += 1
    return acc / n[:, None]


def cham(ten, k=1, R=None, chi_tiet=False):
    from sklearn.metrics import confusion_matrix, f1_score
    R = R or pickle.load(open(PREP, "rb"))
    sids = [s for s in R if not s.startswith("_")]
    parts = [pickle.load(open(PDIR / f"{x}.pkl", "rb"))["P"] for x in ten.split("+")]
    seeds = sorted({sd for sd, _ in parts[0]} & set.intersection(*[{sd for sd, _ in p} for p in parts]))
    kq = []
    for sd in seeds:
        yt, yp, bat, tong, nf, fb = [], [], 0, 0, 0, []
        for s in sids:
            p = muot(np.mean([q[(sd, s)] for q in parts], axis=0), R[s]["df"]["win_start"].to_numpy(), k)
            y = nhan(R[s])
            m = y != None  # noqa: E711
            ya, pa = y[m].astype(str), CLASSES[p[m].argmax(1)]
            yt.append(ya); yp.append(pa)
            fb.append(f1_score(ya, pa, average="macro"))
            ws, pf = R[s]["df"]["win_start"].to_numpy()[m], pa == "FALL"
            idx = np.where(ya == "FALL")[0]
            runs = np.split(idx, np.where(np.diff(ws[idx]) > 0.51)[0] + 1)
            bat += sum(bool(pf[r].any()) for r in runs); tong += len(runs)
            nf += int((pf & (ya == "NONE")).sum())
        yt, yp = np.concatenate(yt), np.concatenate(yp)
        kq.append({"f1": f1_score(yt, yp, average="macro"), "buoi": fb, "bat": bat, "tong": tong, "nf": nf,
                   "lop": f1_score(yt, yp, labels=CLASSES, average=None), "cm": confusion_matrix(yt, yp, labels=CLASSES)})
    f = np.array([x["f1"] for x in kq])
    line = (f"{ten + (f' k={k}' if k > 1 else ''):34s} F1 {f.mean():.3f} ± {f.std():.3f} | buổi "
            + ", ".join(f"{v:.2f}" for v in np.mean([x['buoi'] for x in kq], 0))
            + " | lớp " + " ".join(f"{v:.2f}" for v in np.mean([x['lop'] for x in kq], 0))
            + f" | ngã {'/'.join(str(x['bat']) for x in kq)} của {kq[0]['tong']} | NONE→FALL {'/'.join(str(x['nf']) for x in kq)}")
    if chi_tiet:
        line += "\n" + pd.DataFrame(kq[0]["cm"], index=CLASSES, columns=CLASSES).to_string()
    return line, f.mean()


if __name__ == "__main__":
    sys.path.insert(0, os.getcwd())
    ap = argparse.ArgumentParser()
    ap.add_argument("lenh", choices=["prep", "tab", "cnn", "eval"])
    ap.add_argument("ten", nargs="*")
    ap.add_argument("--seeds", type=int, nargs="+", default=[0, 1, 2])
    ap.add_argument("--k", type=int, nargs="+", default=[1])
    ap.add_argument("--cm", action="store_true")
    ap.add_argument("--don", action="store_true", help="train 1 buổi → test 1 buổi khác (cho long_nhau.py)")
    ap.add_argument("--long", action="store_true", help="LOSO lồng nhau: bỏ T và V, test V (cho long_nhau2.py)")
    a = ap.parse_args()
    if a.lenh == "prep":
        prep(a.ten)
    elif a.lenh == "tab":
        for t in a.ten:
            chay_tab(t, a.seeds, "long" if a.long else ("don" if a.don else ""))
    elif a.lenh == "cnn":
        for t in a.ten:
            chay_cnn(t, a.seeds, "long" if a.long else ("don" if a.don else ""))
    else:
        R = pickle.load(open(PREP, "rb"))
        for t in a.ten:
            for k in a.k:
                print(cham(t, k, R, a.cm)[0], flush=True)
