"""18/12 – thu gọn phạm vi (user chốt): MỘT mô hình (như A8h: XGB x_es_hinh 416 cột + CNN c_esd, không đổi đặc trưng / kiến trúc /
tham số) học 6 lớp K6 = FALL, LIE_DOWN, DOWN (đang nằm), WALK (đi lại), EMPTY (phòng trống), KHAC (ngồi xuống, đứng dậy, cúi, đang ngồi,
đứng yên – chỉ để mô hình không nhầm, không phải đầu ra).
Khác A8h: lưới window = lưới phòng mình (C9/, GIỮ window phòng trống mà tn_prep Phúc đã bỏ); đặc trưng env / spec / dop_nhom / hinh
tính lại bằng đúng hàm Phúc trên lưới mới (tự kiểm: trùng pkl cũ trên window chung).
Nhãn window: động tác (tn.nhan, ≥ 2 s) FALL / LIE_DOWN giữ, SIT_DOWN / STAND_UP / BEND → KHAC; window NONE nằm TRỌN trong đoạn
STATE EMPTY gốc → EMPTY, trong đoạn STATE ACTIVE gốc (đi lại) → WALK, không thì theo tư thế (phong_minh_9lop.doan_tu_the): nằm → DOWN,
ngồi / đứng → KHAC; còn lại (vắt qua đoạn, PAUSE) → None (không train, không chấm).
Chạy từ laptop/ (PYTHONPATH=.:<thi_nghiem>):
    python tn6k.py prep                                              # → tn_prep6k_{ct18,ghe9,nem9}.pkl + {env,spec,dop_nhom,hinh}6k.pkl
    TN_PREP=tn_prep6k_ct18.pkl TN_P=P6kct18 python tn6k.py loso      # LOSO, seed 0 1 2
    TN_PREP=tn_prep6k_ghe9.pkl TN_HOLD=<nem9> TN_PH=P6k_cheo_ghe9_nem9 python tn6k.py cheo"""
import csv
import os
import pickle
import sys

import numpy as np

import tn

LUOI = os.environ.get("TN_LUOI", "6k")      # 19/12: "6L" = lưới liên tục (luoi_lt.py)
K6 = np.array(["FALL", "LIE_DOWN", "DOWN", "WALK", "EMPTY", "KHAC"])
KHO6 = ("env", "spec", "dop_nhom", "hinh")
_nhan_dt = tn.nhan


def doan_goc(f):
    """labels.csv → (t0, t1, v) các đoạn STATE gốc (từ dòng STATE tới dòng STATE kế)."""
    L = [(float(r[0]), r[2]) for r in csv.reader(open(f)) if len(r) > 2 and r[1] == "STATE"]
    return (np.array([a for a, _ in L]), np.array([a for a, _ in L[1:]] + [np.inf]), np.array([v for _, v in L], dtype=object))


def _trong(seg, ws, we, ten):
    t0, t1, v = seg
    k = np.searchsorted(t0, ws, "right") - 1
    return (k >= 0) & (we <= t1[np.maximum(k, 0)]) & (v[np.maximum(k, 0)] == ten)


def nhan6k(r, nguong=2.0):
    y = _nhan_dt(r, nguong).astype(object)
    ws, we = r["df"]["win_start"].to_numpy(), r["df"]["win_end"].to_numpy()
    out = np.full(len(y), None, dtype=object)
    out[np.isin(y, ["FALL", "LIE_DOWN"])] = y[np.isin(y, ["FALL", "LIE_DOWN"])]
    out[np.isin(y, ["SIT_DOWN", "STAND_UP", "BEND"])] = "KHAC"
    n = y == "NONE"
    tt = r["tt"]                                                          # tư thế (doan_tu_the): ACTIVE (đứng) / STILL / DOWN / EMPTY / PAUSE
    for ten, lop in (("DOWN", "DOWN"), ("STILL", "KHAC"), ("ACTIVE", "KHAC")):
        out[n & _trong(tt, ws, we, ten)] = lop
    out[n & _trong(r["goc"], ws, we, "ACTIVE")] = "WALK"                  # đi lại: đoạn STATE ACTIVE gốc (ưu tiên hơn "đứng")
    out[n & _trong(r["goc"], ws, we, "EMPTY")] = "EMPTY"
    if "moi" in r:                                                        # lưới liên tục: window thêm vào → không train / chấm
        out[r["moi"]] = None
    return out


def bat():
    tn.CLASSES = K6; tn._CI = {c: i for i, c in enumerate(K6)}; tn.nhan = nhan6k
    tn.TAB["x_env_spec"] = tn.TAB["x_es_hinh"]                          # như A8h; lưu cùng tên x_env_spec.pkl ở thư mục P riêng
    for k in KHO6:                                                        # kho tn.kho("env") … trỏ sang bản tính trên lưới mới
        tn.KHO[k] = pickle.load(open(tn.HERE / f"{k}{LUOI}.pkl", "rb"))


# tự kiểm nhãn: 1 window trong đoạn đi lại, 1 trong đoạn trống, 1 nằm, 1 ngồi, 1 vắt qua, 1 ngã
_r = {"df": __import__("pandas").DataFrame({"win_start": [0., 10, 20, 30, 38, 50], "win_end": [3., 13, 23, 33, 41, 53]}),
      "act": [(51.0, "FALL")],
      "tt": (np.array([0., 10, 20, 30, 40]), np.array([10., 20, 30, 40, 60]), np.array(["ACTIVE", "EMPTY", "DOWN", "STILL", "ACTIVE"], dtype=object)),
      "goc": (np.array([0., 10, 20]), np.array([10., 20, np.inf]), np.array(["ACTIVE", "EMPTY", "STILL"], dtype=object))}
assert list(nhan6k(_r)) == ["WALK", "EMPTY", "DOWN", "KHAC", None, "FALL"], list(nhan6k(_r))


def prep():
    import bo_ct18 as CT
    import duongbao, duongbao2, doppler, tinh_hinh
    import features as F
    import phong_minh_9lop as M
    R0 = pickle.load(open(tn.HERE / "tn_prep_ct18.pkl", "rb"))
    cols = tn.cot(R0, "mot")
    D = {d.name: d for d in M.buoi()}
    R, K = {"_cols_all": R0["_cols_all"]}, {k: {} for k in KHO6}
    cu = {k: tn.kho(k) for k in KHO6}
    for s in CT.CT18:
        r = M.nap(D[s])
        df = r["df"][["session_id", "win_start", "win_end", "n_people"] + cols].reset_index(drop=True)
        ws = df["win_start"].to_numpy()
        _, boards, _ = F.load_session(D[s])
        tt, amp, _ = boards["RX1"]
        K["env"][s], K["spec"][s] = duongbao.env_cua(tt, amp, ws), duongbao2.spec_cua(tt, amp, ws)
        K["dop_nhom"][s], K["hinh"][s] = doppler.dop_cua(tt, amp, ws, "nhom"), tinh_hinh.hinh_doan6(tt, amp, ws)
        R[s] = {"df": df, "act": r["act"], "tt": r["tt"], "goc": doan_goc(D[s] / "labels.csv")}
        # tự kiểm: trên window chung với tn_prep cũ, cột mot và 4 kho phải trùng
        w0 = np.round(R0[s]["df"]["win_start"].to_numpy(), 2)
        g = np.searchsorted(np.round(ws, 2), w0); assert np.allclose(np.round(ws, 2)[g], w0)
        a, b = df[cols].to_numpy(float)[g], R0[s]["df"][cols].to_numpy(float)
        assert np.allclose(a, b, equal_nan=True, atol=1e-6), (s, np.nanmax(np.abs(a - b)))
        for k in KHO6:
            assert np.allclose(K[k][s][g], cu[k][s], equal_nan=True, atol=1e-4), (s, k, np.nanmax(np.abs(K[k][s][g] - cu[k][s])))
        y = nhan6k(R[s])
        print(s[:13], len(ws), "window (cũ", len(w0), ") |", {c: int((y == c).sum()) for c in K6}, "| None", int((y == None).sum()), flush=True)  # noqa: E711
    for k in KHO6:
        pickle.dump(K[k], open(tn.HERE / f"{k}6k.pkl", "wb"))
    for tap, ds in (("ct18", CT.CT18), ("ghe9", CT.GHE9), ("nem9", CT.NEM9)):
        pickle.dump({"_cols_all": R["_cols_all"], **{s: R[s] for s in ds}}, open(tn.HERE / f"tn_prep6k_{tap}.pkl", "wb"))


if __name__ == "__main__":
    lenh = sys.argv[1]
    if lenh == "prep":
        prep()
    elif lenh == "loso":
        bat()
        if not (tn.PDIR / "x_env_spec.pkl").exists():
            tn.chay_tab("x_env_spec", [0, 1, 2])
        if not (tn.PDIR / "c_esd.pkl").exists():
            tn.chay_cnn("c_esd", [0, 1, 2])
    elif lenh == "cheo":                                                  # train cả TN_PREP → dự đoán TN_HOLD (đã có trong tn_prep6k_ct18)
        bat()
        import holdout as HO
        R = pickle.load(open(tn.PREP, "rb")); tr = [s for s in R if not s.startswith("_")]
        R.update({s: v for s, v in pickle.load(open(tn.HERE / "tn_prep6k_ct18.pkl", "rb")).items() if s in HO.HOLDS})
        assert not set(tr) & set(HO.HOLDS) and all(s in R for s in HO.HOLDS)
        for ten in ("x_env_spec", "c_esd"):
            HO.thanh_phan(ten, R, tr)
        print("xong", flush=True)
