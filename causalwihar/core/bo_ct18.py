"""17/12: bộ dữ liệu CHÍNH THỨC phòng Phúc CT18 (user chốt; căn cứ: KET_QUA.md mục "ĐỀ XUẤT bộ dữ liệu chính thức", kiem_buoi26.log).
GHE9 = 9 buổi kịch bản mới (11–14/12; tên "GHE" là ghi nhầm, thực tế không có ghế); NEM9 = 9 buổi lệch 1 m, ngồi nệm (15–16/12, bỏ 1524 – động tác yếu ngoại lai).
Loại: 7 buổi b2 (bố trí + kịch bản cũ) và 20261215_1524. Không xoá dữ liệu nào.
    python bo_ct18.py      # (từ thi_nghiem/) tạo tn_prep_ct18.pkl, tn_prep_ghe9.pkl, tn_prep_nem9.pkl"""
GHE9 = ["20261211_1507_buoi-20261211", "20261211_1837_buoi-20261211", "20261213_0846_buoi-20261213", "20261213_1751_buoi-20261213",
        "20261214_0858_buoi-20261214", "20261214_0948_buoi-20261214", "20261214_1228_buoi-20261214", "20261214_1523_buoi-20261214",
        "20261214_1621_buoi-20261214"]
NEM9 = ["20261215_0854_d4-b4", "20261215_1039_d4-b4", "20261215_1615_d4-b4", "20261216_0841_d4-b4", "20261216_0923_d4-b4",
        "20261216_1020_d4-b4", "20261216_1359_d4-b4", "20261216_1453_d4-b4", "20261216_1549_d4-b4"]
CT18 = GHE9 + NEM9
TAP = {"ct18": CT18, "ghe9": GHE9, "nem9": NEM9}
assert len(set(CT18)) == 18 and not any("1215_1524" in s or "-b2" in s for s in CT18)

if __name__ == "__main__":
    import pickle
    R24 = pickle.load(open("tn_prep24.pkl", "rb"))
    s0 = [k for k in R24 if not k.startswith("_")][0]
    for s in CT18:                                   # 1523/1621 không có trong tn_prep24 → lấy từ holdout_<buổi>.pkl như ghep24.py
        if s not in R24:
            h = pickle.load(open(f"holdout_{s}.pkl", "rb"))
            assert list(h["df"].columns) == list(R24[s0]["df"].columns)
            R24[s] = {k: h[k] for k in R24[s0]}
    for ten, ds in TAP.items():
        R = {"_cols_all": R24["_cols_all"], **{s: R24[s] for s in ds}}
        pickle.dump(R, open(f"tn_prep_{ten}.pkl", "wb"))
        print(ten, len(ds), "buổi")
    # kho đường bao / phổ / Doppler dùng chung (tn.kho): thêm 1523/1621 nếu thiếu (chỉ THÊM khoá, không đổi khoá cũ)
    for k in ("env", "spec", "dop_nhom"):
        C = pickle.load(open(f"{k}.pkl", "rb")); n = 0
        for s in CT18:
            if s not in C:
                h = pickle.load(open(f"holdout_{s}.pkl", "rb")); assert len(h[k]) == len(R24[s]["df"]); C[s] = h[k]; n += 1
        if n:
            pickle.dump(C, open(f"{k}.pkl", "wb"))
        print(k, "thêm", n, "buổi →", len(C))
