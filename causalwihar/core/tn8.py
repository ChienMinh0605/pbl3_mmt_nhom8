"""17/12 – thu gọn cách 2 ("A8"): MỘT mô hình Phúc (x_env_spec + c_esd, không đổi đặc trưng / kiến trúc / tham số) học 8 lớp =
5 động tác + ACTIVE / STILL / DOWN (đứng-đi / ngồi yên / nằm yên, nghĩa phòng mình như phong_minh_9lop.doan_tu_the) thay cho NONE,
để tự cho bằng chứng tư thế → bỏ mô hình phòng mình. Window NONE không nằm trọn trong một đoạn tư thế (hoặc EMPTY) → None (không train).
Chạy từ laptop/ (PYTHONPATH=.:<thi_nghiem>):
    python tn8.py prep ct18|ghe9|nem9                                 # tn_prep_<tập>.pkl → tn_prep8_<tập>.pkl (+ đoạn tư thế)
    TN_PREP=tn_prep8_ct18.pkl TN_P=P8ct18 python tn8.py loso          # LOSO x_env_spec + c_esd, seed 0 1 2
    TN_PREP=tn_prep8_ghe9.pkl TN_HOLD=<nem9> TN_PH=P8_cheo_ghe9_nem9 python tn8.py cheo   # train cả tập → dự đoán TN_HOLD"""
import os
import pickle
import sys

import numpy as np

import tn
import tn6k   # import trước khi bat() thay tn.nhan (tn6k tự kiểm lúc import)

CL8 = np.array(["FALL", "LIE_DOWN", "ACTIVE", "BEND", "SIT_DOWN", "STAND_UP", "STILL", "DOWN"])   # ACTIVE ở cột 2 (chỗ NONE)
TT8 = {"ACTIVE", "STILL", "DOWN"}
CL9 = np.r_[CL8, ["EMPTY"]]                 # 18/12 tối "A9": + lớp phòng trống (TN8_EMPTY=1, cần lưới đầy đủ TN8_FULL=1)
CL10 = np.r_[["FALL", "LIE_DOWN", "WALK"], CL9[3:], ["STAND"]]   # 18/12 khuya "A10" (TN8_WALK=1): ACTIVE → WALK (STATE ACTIVE gốc) / STAND
_nhan6 = tn.nhan


def nhan8(r, nguong=2.0):
    y = _nhan6(r, nguong).copy()
    t0, t1, v = r["tt8"]
    ws, we = r["df"]["win_start"].to_numpy(), r["df"]["win_end"].to_numpy()
    for i in np.where(y == "NONE")[0]:
        k = np.searchsorted(t0, ws[i], "right") - 1
        y[i] = v[k] if k >= 0 and we[i] <= t1[k] and v[k] in TT8 else None
    if tn.CLASSES is CL10:                   # đứng: nằm trọn trong đoạn STATE ACTIVE gốc (đi lại) → WALK, còn lại → STAND
        a = y == "ACTIVE"
        y[a] = np.where(tn6k._trong(r["goc"], ws, we, "ACTIVE")[a], "WALK", "STAND")
    if "moi" in r:                           # lưới liên tục (luoi_lt.py): window thêm vào → không train / chấm
        y[r["moi"]] = None
    return y


def ve9(p):
    """A10 (10 cột) → 9 cột A9 (ACTIVE = WALK + STAND) để H8 / PT-5 dùng y nguyên; 8 / 9 cột giữ nguyên."""
    return np.c_[p[:, :2], p[:, 2] + p[:, 9], p[:, 3:9]] if p.shape[1] == 10 else p


def sang6(p8):
    """8 lớp → 6 lớp tn.CLASSES (FALL LIE_DOWN NONE BEND SIT_DOWN STAND_UP): NONE = ACTIVE + STILL + DOWN."""
    return np.c_[p8[:, :2], p8[:, [2, 6, 7, 8][:p8.shape[1] - 5]].sum(1), p8[:, 3:6]]   # 9 lớp: + EMPTY vào NONE


def bat():
    CL = CL9 if os.environ.get("TN8_EMPTY") == "1" else CL8
    if os.environ.get("TN8_WALK") == "1":
        assert CL is CL9
        CL = CL10
    if CL is not CL8:
        TT8.add("EMPTY")
    tn.CLASSES = CL; tn._CI = {c: i for i, c in enumerate(CL)}; tn.nhan = nhan8
    if os.environ.get("TN8_HINH") == "1":   # 18/12 hướng 1 (A8h): XGB + 75 cột tư thế; lưu cùng tên x_env_spec.pkl ở thư mục P riêng
        tn.TAB["x_env_spec"] = tn.TAB["x_es_hinh"]
        bo = os.environ.get("TN8_XBO", "")                           # 19/12 ablation: "lag" bỏ cột trễ, "hinh" bỏ hình tư thế (có thể "lag,hinh")
        if bo:
            b, ch, lags, xp, ex = tn.TAB["x_env_spec"]
            tn.TAB["x_env_spec"] = (b, ch, () if "lag" in bo else lags, xp, {k: v for k, v in ex.items() if not ("hinh" in bo and k == "hinh")})
    if os.environ.get("TN8_FULL") == "1":   # 18/12: lưới đầy đủ (có window phòng trống, tn6k.py) – window trống nhãn None (không train), chỉ dự đoán
        for k in ("env", "spec", "dop_nhom", "hinh"):
            tn.KHO[k] = pickle.load(open(tn.HERE / f"{k}{tn6k.LUOI}.pkl", "rb"))


# tự kiểm: sang6 giữ tổng, NONE = tổng 3 tư thế, cột động tác đúng chỗ
_p = np.arange(1, 9, dtype=float)[None] / 36
_q = np.arange(1, 10, dtype=float)[None] / 45
assert np.isclose(sang6(_q)[0, 2], (3 + 7 + 8 + 9) / 45) and np.isclose(sang6(_q).sum(), 1)
assert np.allclose(ve9(np.arange(10.)[None]), [[0, 1, 2 + 9, 3, 4, 5, 6, 7, 8]]) and ve9(_q) is _q
assert np.allclose(sang6(_p).sum(), 1) and np.isclose(sang6(_p)[0, 2], (3 + 7 + 8) / 36) and np.allclose(sang6(_p)[0, [0, 1, 3, 4, 5]], np.array([1, 2, 4, 5, 6]) / 36)

if __name__ == "__main__":
    lenh = sys.argv[1]
    if lenh == "prep":
        import dong_tac as DT
        import phong_minh_9lop as M
        R = pickle.load(open(tn.HERE / f"tn_prep_{sys.argv[2]}.pkl", "rb"))
        D = {d.name: d for d in M.buoi()}
        for s in [k for k in R if not k.startswith("_")]:
            t0, t1, v = M.nap(D[s])["tt"]
            R[s]["tt8"] = (t0, t1, np.array([DT.TT.get(x) for x in v], dtype=object))
            y = nhan8(R[s])
            import pandas as pd
            print(s[:13], pd.Series(y[y != None]).value_counts().to_dict(), flush=True)  # noqa: E711
        pickle.dump(R, open(tn.HERE / f"tn_prep8_{sys.argv[2]}.pkl", "wb"))
    elif lenh == "prep_full":                                          # tn_prep6k_<tập> (lưới đầy đủ) → tn_prep8f_<tập> (+ tt8)
        import dong_tac as DT
        R = pickle.load(open(tn.HERE / f"tn_prep6k_{sys.argv[2]}.pkl", "rb"))
        for s in [k for k in R if not k.startswith("_")]:
            t0, t1, v = R[s]["tt"]
            R[s]["tt8"] = (t0, t1, np.array([DT.TT.get(x) for x in v], dtype=object))
        pickle.dump(R, open(tn.HERE / f"tn_prep8f_{sys.argv[2]}.pkl", "wb"))
    elif lenh == "loso":
        bat()
        if not (tn.PDIR / "x_env_spec.pkl").exists():
            tn.chay_tab("x_env_spec", [0, 1, 2])
        if not (tn.PDIR / "c_esd.pkl").exists():
            tn.chay_cnn("c_esd", [0, 1, 2])
    elif lenh == "cheo":
        bat()
        import holdout as HO
        if os.environ.get("TN8_FULL") == "1":                         # buổi để riêng lấy từ tn_prep8f_ct18 (cùng lưới đầy đủ), không dùng cache holdout_*
            R = pickle.load(open(tn.PREP, "rb")); tr = [s for s in R if not s.startswith("_")]
            R.update({s: v for s, v in pickle.load(open(tn.HERE / f"tn_prep8f{'L' if tn6k.LUOI == '6L' else ''}_ct18.pkl", "rb")).items() if s in HO.HOLDS})
            assert not set(tr) & set(HO.HOLDS) and all(s in R for s in HO.HOLDS)
        else:
            R, tr = HO.nap()
        for ten in ("x_env_spec", "c_esd"):
            HO.thanh_phan(ten, R, tr)
        print("xong", flush=True)
