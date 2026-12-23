"""19/12 "LT": lưới 0,5 s LIÊN TỤC. Lưới 6k (features.action_windows) bỏ mọi window PAUSE → hậu xử lý nhân quả không thấy cú ngồi xuống /
lúc đi ra (trên board dòng CSI liên tục). LT = lưới 6k + mọi window hợp lệ còn lại; window cũ giữ NGUYÊN đặc trưng (copy), window mới tính
bằng đúng hàm cũ; r["moi"] đánh dấu window mới → nhãn None (tn6k.nhan6k / tn8.nhan8): không train, không chấm. Khai báo: KET_QUA.md 19/12.
    PYTHONPATH=.:<thi_nghiem> python luoi_lt.py prep    # (từ laptop/) → tn_prep6L_*.pkl, tn_prep8fL_*.pkl, {env,spec,dop_nhom,hinh}6L.pkl
Sau đó dùng TN_LUOI=6L (tn6k / tn8 / cham6k / trong đọc file 6L)."""
import pickle

import numpy as np
import pandas as pd

import tn

KHO6 = ("env", "spec", "dop_nhom", "hinh")


def moi_window(d, cu, cols):
    """Window 3 s / 0,5 s trên cùng lưới action_windows nhưng KHÔNG lọc trạng thái / số người; chỉ trả window chưa có trong cu."""
    import features as F
    meta, boards, labels = F.load_session(d)
    L = F.Labels(labels)
    t0, t1 = min(v[0][0] for v in boards.values()), max(v[0][-1] for v in boards.values())
    cu = set(np.round(cu, 2)); rows = []
    for a in np.arange(t0, t1 - 3.0 + 1e-9, 0.5):
        if round(a, 2) in cu:
            continue
        b = a + 3.0; row = {"session_id": meta["session_id"], "win_start": round(a, 4), "win_end": round(b, 4)}; ok = True
        for name, (t, amp, rssi) in boards.items():
            i, j = F._cut(t, a, b); ok &= (j - i) >= 0.7 * 100 * 3.0
            if j - i >= 20:
                row.update(F.window_features(amp[i:j], rssi[i:j], prefix=name.lower() + "_", shape=True, rate=100.0))
        if ok:
            row["n_people"] = L.people((a + b) / 2); rows.append(row)
    df = pd.DataFrame(rows)
    return df.dropna(subset=cols)[["session_id", "win_start", "win_end", "n_people"] + cols] if len(df) else df


def prep():
    import bo_ct18 as CT
    import doppler, duongbao, duongbao2, tinh_hinh
    import features as F
    import phong_minh_9lop as M
    R6 = pickle.load(open(tn.HERE / "tn_prep6k_ct18.pkl", "rb")); cu = {k: pickle.load(open(tn.HERE / f"{k}6k.pkl", "rb")) for k in KHO6}
    D = {d.name: d for d in M.buoi()}
    R, K = {"_cols_all": R6["_cols_all"]}, {k: {} for k in KHO6}
    for s in CT.CT18:
        r = R6[s]; df0 = r["df"]; cols = list(df0.columns[4:])
        dn = moi_window(D[s], df0["win_start"].to_numpy(), cols)
        _, boards, _ = F.load_session(D[s]); tt, amp, _ = boards["RX1"]; wn = dn["win_start"].to_numpy()
        kn = {"env": duongbao.env_cua(tt, amp, wn), "spec": duongbao2.spec_cua(tt, amp, wn),
              "dop_nhom": doppler.dop_cua(tt, amp, wn, "nhom"), "hinh": tinh_hinh.hinh_doan6(tt, amp, wn)}
        df = pd.concat([df0, dn], ignore_index=True); o = np.argsort(df["win_start"].to_numpy(), kind="stable")
        df = df.iloc[o].reset_index(drop=True); moi = (np.arange(len(o)) >= len(df0))[o]
        for k in KHO6:
            K[k][s] = np.concatenate([cu[k][s], kn[k]])[o]
            assert np.array_equal(K[k][s][~moi], cu[k][s], equal_nan=True)
        assert np.array_equal(df[~moi].to_numpy(), df0.to_numpy()) or df[~moi].reset_index(drop=True).equals(df0)
        R[s] = {"df": df, "act": r["act"], "tt": r["tt"], "goc": r["goc"], "moi": moi}
        import tn6k
        y0, y = tn6k.nhan6k(r), tn6k.nhan6k(R[s])
        assert np.array_equal(y[~moi], y0) and (y[moi] == None).all()  # noqa: E711
        print(s[:13], len(df0), "→", len(df), "window (thêm", int(moi.sum()), ")", flush=True)
    for k in KHO6:
        pickle.dump(K[k], open(tn.HERE / f"{k}6L.pkl", "wb"))
    import dong_tac as DT
    for tap, ds in (("ct18", CT.CT18), ("ghe9", CT.GHE9), ("nem9", CT.NEM9)):
        pickle.dump({"_cols_all": R["_cols_all"], **{s: R[s] for s in ds}}, open(tn.HERE / f"tn_prep6L_{tap}.pkl", "wb"))
        R8 = {"_cols_all": R["_cols_all"]}
        for s in ds:
            t0, t1, v = R[s]["tt"]
            R8[s] = {**R[s], "tt8": (t0, t1, np.array([DT.TT.get(x) for x in v], dtype=object))}
        pickle.dump(R8, open(tn.HERE / f"tn_prep8fL_{tap}.pkl", "wb"))


if __name__ == "__main__":
    import sys
    if sys.argv[1] == "prep":
        prep()
