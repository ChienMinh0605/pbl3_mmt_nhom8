"""16/12: chạy ĐÚNG mô hình phòng mình (laptop/dong_tac.py: 9 lớp = 5 động tác + EMPTY / ACTIVE / STILL / DOWN, XGB + CNN
nhìn rộng 12 s, luật Δ, luật trang_thai) trên dữ liệu Phúc – KHÔNG sửa gì trong laptop/, chỉ import.
Khác nghĩa nhãn: Phúc ghi STATE STILL cho MỌI lúc yên (đứng / ngồi / nằm), DOWN chỉ 20 s nằm sau ngã. Phòng mình: ACTIVE = đi lại
kể cả đứng yên, STILL = ngồi yên, DOWN = nằm yên → tách STILL của Phúc theo tư thế = động tác (hoặc NOTE dung / ngoi) gần nhất
trước đó: đứng dậy / cúi / dung / đầu buổi → ACTIVE, ngồi xuống / ngoi → STILL, nằm xuống / ngã → DOWN.
    PYTHONPATH=.:<thi_nghiem> python phong_minh_9lop.py prep            # 26 buổi → C9/<buổi>.pkl   (chạy từ laptop/)
    PYTHONPATH=.:<thi_nghiem> python phong_minh_9lop.py loso [seed ...]  # 24 buổi (giữ riêng 1523/1621) → C9/kq/<buổi>_<seed>.pkl
    PYTHONPATH=.:<thi_nghiem> python phong_minh_9lop.py kiem [seed ...]  # train 24 → 1523/1621 → C9/kiem/
    PYTHONPATH=.:<thi_nghiem> python phong_minh_9lop.py cham [loso|kiem]
Luồng: TN_W tiến trình (mặc định 3) × XGB TN_XGB_JOBS (4); CNN 1 luồng (dong_tac đặt sẵn)."""
import csv
import json
import re
import multiprocessing as mp
import os
import pickle
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

import dong_tac as DT

HERE = Path(__file__).resolve().parent
G = HERE.parent / "giai_nen"
C9 = HERE / "C9"
KIEM = ("20261214_1523", "20261214_1621")
W, XJ = int(os.environ.get("TN_W", 3)), int(os.environ.get("TN_XGB_JOBS", 4))
TU_THE = {"STAND_UP": "ACTIVE", "BEND": "ACTIVE", "dung": "ACTIVE", "SIT_DOWN": "STILL", "ngoi": "STILL",
          "LIE_DOWN": "DOWN", "FALL": "DOWN", "nam": "DOWN"}


def buoi():
    return sorted((p.parent for p in G.glob("**/labels.csv")), key=lambda d: d.name)


def doan_tu_the(f, ke=()):
    """labels.csv Phúc → (t0, t1, v) đoạn trạng thái theo nghĩa phòng mình (xem đầu file). ke = tư thế các đoạn STILL đầu buổi
    theo kịch bản (buổi b2: "S:180@G:dung, S:180@S:ngoi, ..." không ghi NOTE) – gán lần lượt cho các dòng STATE STILL trước động tác đầu."""
    L = [r for r in csv.reader(open(f)) if len(r) > 2 and r[0] != "host_time"]
    # Sau PAUSE (đang sắp xếp) không biết người đứng hay ngồi → chờ: động tác kế là đứng dậy thì vẫn tư thế trước PAUSE, động tác
    # khác (ngồi / nằm / cúi / ngã đều bắt đầu từ đứng) thì là đứng; NOTE tư thế hay kịch bản (ke) thì theo đó.
    cut, tu_the, out, ke, co_dt, cho = [], "ACTIVE", [], list(ke), False, None

    def giai(tt):
        nonlocal cho
        if cho is not None:
            for i in range(len(cut)):
                if cut[i][2] == "?":
                    cut[i] = (cut[i][0], cut[i][1], tt)
            cho = None
    for r in L:
        t, e, v = float(r[0]), r[1], r[2]
        k = v.split(";")[-1].strip() if e == "NOTE" else v
        if e in ("ACTION", "NOTE") and k in TU_THE:
            if e == "ACTION":
                co_dt = True
                giai(cho if k == "STAND_UP" else "ACTIVE")
                cut.append((t, None, TU_THE[k]))
            else:
                giai(TU_THE[k])
            tu_the = TU_THE[k]
        elif e == "STATE":
            if v == "STILL" and ke and not co_dt:
                tu_the = TU_THE[ke.pop(0)]
                giai(tu_the)
            elif v == "PAUSE" and cho is None:
                cho = tu_the
            cut.append((t, v, "?" if cho is not None else tu_the))
    giai("ACTIVE")
    t_end = float(L[-1][0])
    st = None
    for (t, v, tt), (t2, *_) in zip(cut, cut[1:] + [(t_end,)]):
        st = v if v is not None else st
        lop = tt if st == "STILL" else st
        if out and out[-1][2] == lop and abs(out[-1][1] - t) < 1e-9:
            out[-1][1] = t2
        else:
            out.append([t, t2, lop])
    a = np.array(out, dtype=object)
    return a[:, 0].astype(float), a[:, 1].astype(float), a[:, 2].astype(str)


def _tu_kiem():
    import tempfile
    rows = ["host_time,event,value", "0,STATE,EMPTY", "10,STATE,ACTIVE", "20,STATE,STILL", "30,ACTION,SIT_DOWN", "33,STATE,STILL",
            "50,ACTION,STAND_UP", "53,STATE,STILL", "60,ACTION,FALL", "63,STATE,DOWN", "83,STATE,STILL", "90,ACTION,STAND_UP",
            "93,STATE,PAUSE", "95,STATE,STILL", "100,ACTION,SIT_DOWN", "103,STATE,STILL", "113,STATE,PAUSE",
            "115,STATE,STILL", "120,ACTION,STAND_UP", "123,STATE,STILL", "130,COUNT,-1"]
    with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as fh:
        fh.write("\n".join(rows) + "\n")
    t0, t1, v = doan_tu_the(fh.name)
    t0k, t1k, vk = doan_tu_the(fh.name, ke=["nam"])      # kịch bản: đoạn STILL đầu (20–30 s) là nằm
    os.unlink(fh.name)
    assert list(zip(t0k, t1k, vk))[:3] == [(0, 10, "EMPTY"), (10, 20, "ACTIVE"), (20, 30, "DOWN")], list(zip(t0k, t1k, vk))
    exp = [(0, 10, "EMPTY"), (10, 30, "ACTIVE"), (30, 50, "STILL"), (50, 60, "ACTIVE"), (60, 90, "DOWN"), (90, 93, "ACTIVE"),
           (93, 95, "PAUSE"), (95, 100, "ACTIVE"), (100, 113, "STILL"), (113, 115, "PAUSE"), (115, 120, "STILL"), (120, 130, "ACTIVE")]
    assert list(zip(t0, t1, v)) == exp, list(zip(t0, t1, v))


_tu_kiem()


def nap(d):
    r = pickle.load(open(C9 / f"{d.name}.pkl", "rb"))
    td = json.load(open(d / "meta.json")).get("tu_dong")
    r["tt"] = doan_tu_the(d / "labels.csv", re.findall(r"S:\d+@\w:(dung|ngoi|nam)", str(td)))
    return r


def _prep(d):
    f = C9 / f"{d.name}.pkl"
    if not f.exists():
        r = DT.chuan_bi(d)
        pickle.dump(r, open(f.with_suffix(".tmp"), "wb"))
        f.with_suffix(".tmp").rename(f)
    return d.name


RS = {}


def _luot(job):
    sids, test, seed, out = job
    f = Path(out) / f"{test}_{seed}.pkl"
    if f.exists():
        return str(f)
    bo = DT.train_bo([RS[s] for s in sids if s != test], seed, n_jobs=XJ)
    r = RS[test]
    p = (bo["xgb"].predict_proba(DT.bang(r, bo["cols"])) + DT.p_cnn(bo["cnn"], DT.vao_cnn(r))) / 2
    pickle.dump(p, open(f.with_suffix(".tmp"), "wb"))
    f.with_suffix(".tmp").rename(f)
    print("xong", test, seed, flush=True)
    return str(f)


def _luot_nhieu(job):
    """Train 1 lần (seed) trên sids → dự đoán NHIỀU buổi test (không có trong sids)."""
    sids, tests, seed, out = job
    if all((Path(out) / f"{t}_{seed}.pkl").exists() for t in tests):
        return
    assert not set(sids) & set(tests)
    bo = DT.train_bo([RS[s] for s in sids], seed, n_jobs=XJ)
    for t in tests:
        r = RS[t]
        p = (bo["xgb"].predict_proba(DT.bang(r, bo["cols"])) + DT.p_cnn(bo["cnn"], DT.vao_cnn(r))) / 2
        f = Path(out) / f"{t}_{seed}.pkl"
        pickle.dump(p, open(f.with_suffix(".tmp"), "wb")); f.with_suffix(".tmp").rename(f)
    print("xong seed", seed, flush=True)


def delta(p, r):
    """Như dong_tac.du_doan(delta=True) nhưng trên xác suất đã có (để TB nhiều seed trước luật Δ như phòng mình)."""
    p = p.copy()
    q = DT.LD.ap_dung(DT.gop6(p), r["df"]["win_start"].to_numpy(), r["hinh_t"], DT.DONG_TAC)
    for j, c in enumerate(DT.CLASSES):
        if c not in DT.TRANG_THAI:
            p[:, j] = q[:, list(DT.DONG_TAC).index(c)]
    return p


def cham(R, P, seeds):
    """In: động tác 6 lớp (+ Δ), trạng thái 4 lớp (luật trang_thai), có người / trống, 9 lớp – như data/phan_tich/loso_pham_vi.py."""
    from sklearn.metrics import f1_score
    for ten, sd in [(f"seed {s}", [s]) for s in seeds] + ([(f"TB {len(seeds)} seed", seeds)] if len(seeds) > 1 else []):
        for dl in (False, True):
            yt, yp, Y, Ys, Y9, P9, tong, bat, nf, bb = [], [], [], [], [], [], 0, 0, 0, []
            for s, r in R.items():
                p = np.mean([P[(s, x)] for x in sd], 0)
                p = delta(p, r) if dl else p
                ya, pa, n, b, f = DT.cham(r, p)
                yt.append(ya); yp.append(pa); tong += n; bat += b; nf += f
                bb.append(f"{s[9:13]} {f1_score(ya, pa, average='macro'):.2f}")
                st = DT.trang_thai(p); y = DT.nhan(r).astype(str); m = np.isin(y, DT.TRANG_THAI)
                Y.append(y[m]); Ys.append(st[m])
                d6 = DT.DONG_TAC[DT.gop6(p).argmax(1)]; pr = np.where(d6 == "NONE", st, d6); m = y != "None"
                Y9.append(y[m]); P9.append(pr[m])
            yt, yp, Y, Ys, Y9, P9 = map(np.concatenate, (yt, yp, Y, Ys, Y9, P9))
            print(f"{ten:9s} {'+ Δ' if dl else 'không Δ'}: động tác {f1_score(yt, yp, average='macro'):.3f} | "
                  + " ".join(f"{c[:4]} {v:.2f}" for c, v in zip(DT.DONG_TAC, f1_score(yt, yp, labels=DT.DONG_TAC, average=None)))
                  + f" | ngã {bat}/{tong} NONE→FALL {nf} | trạng thái {f1_score(Y, Ys, average='macro'):.3f} ("
                  + " ".join(f"{c[:3]} {v:.2f}" for c, v in zip(DT.TRANG_THAI, f1_score(Y, Ys, labels=DT.TRANG_THAI, average=None)))
                  + f") có người/trống {f1_score(Y == 'EMPTY', Ys == 'EMPTY', average='macro'):.3f} | 9 lớp {f1_score(Y9, P9, average='macro'):.3f}",
                  flush=True)
        print("   buổi (+ Δ):", " ".join(bb), flush=True)


def them_phong():
    """TN_THEM=phong: thêm 13 buổi phòng mình (data/phan_tich/cache/rs13p.pkl – dong_tac.chuan_bi, nhãn đã theo nghĩa phòng mình,
    phạm vi BEND chốt 16/12) vào TẬP TRAIN mọi lượt (không bao giờ test) → tên các buổi thêm."""
    if os.environ.get("TN_THEM") != "phong":
        return []
    them = pickle.load(open(HERE.parent.parent / "phan_tich" / "cache" / "rs13p.pkl", "rb"))
    for r in them:
        assert r["sid"] not in RS
        RS[r["sid"]] = r
    return [r["sid"] for r in them]


def chay(train, test, seeds, out):
    out.mkdir(parents=True, exist_ok=True)
    for d in train + test:
        RS[d.name] = nap(d)
    sids = [d.name for d in train] + them_phong()
    jobs = []
    for s in seeds:
        for d in test:
            jobs.append((sids, d.name, s, str(out)))
    with ProcessPoolExecutor(W, mp_context=mp.get_context("fork")) as ex:
        list(ex.map(_luot, jobs))


if __name__ == "__main__":
    a = sys.argv[1:]
    B = buoi()
    tr = [d for d in B if not d.name.startswith(KIEM)]
    ki = [d for d in B if d.name.startswith(KIEM)]
    seeds = [int(x) for x in a[1:] if x.isdigit()] or [0, 1]
    # TN_TAP=18: chỉ 18 buổi train của bản chốt Phúc (bỏ 6 buổi 16/12) – để so công bằng với LOSO 18 của bản chốt; kết quả → C9/kq18
    T18 = os.environ.get("TN_TAP") == "18"
    if T18:
        tr = [d for d in tr if d.name < "20261216"]
        assert len(tr) == 18, len(tr)
    if a[0] == "prep":
        C9.mkdir(exist_ok=True)
        print(len(B), "buổi:", " ".join(d.name[:13] for d in B), flush=True)
        with ProcessPoolExecutor(W, mp_context=mp.get_context("fork")) as ex:
            for x in ex.map(_prep, B):
                print("chuẩn bị xong", x, flush=True)
        for d in B:
            r = nap(d); y = DT.nhan(r)
            import pandas as pd
            print(d.name[:13], len(y), "window |", pd.Series(y[y != None]).value_counts().to_dict(), flush=True)  # noqa: E711
    elif a[0] == "loso":
        # mỗi lượt LOSO: train trên 23 buổi còn lại của tập 24, test 1 buổi
        RS.clear()
        for d in tr:
            RS[d.name] = nap(d)
        them = them_phong()
        out = C9 / (("kq18" if T18 else "kq") + ("_them" if them else "")); out.mkdir(parents=True, exist_ok=True)
        jobs = [([x.name for x in tr] + them, d.name, s, str(out)) for s in seeds for d in tr]
        with ProcessPoolExecutor(W, mp_context=mp.get_context("fork")) as ex:
            list(ex.map(_luot, jobs))
    elif a[0] == "kiem_moi6":
        # 17/12: train 18 buổi (trước 16/12) → dự đoán 6 buổi 16/12 = bộ kiểm thứ hai, sạch cho mô hình train 18 → C9/kiem18_moi6
        t18 = [d for d in tr if d.name < "20261216"]; moi = [d for d in tr if d.name >= "20261216"]
        assert len(t18) == 18 and len(moi) == 6
        for d in t18 + moi:
            RS[d.name] = nap(d)
        out = C9 / "kiem18_moi6"; out.mkdir(parents=True, exist_ok=True)
        with ProcessPoolExecutor(len(seeds), mp_context=mp.get_context("fork")) as ex:
            list(ex.map(_luot_nhieu, [([d.name for d in t18], [d.name for d in moi], s, str(out)) for s in seeds]))
    elif a[0] == "kiem":
        chay(tr, ki, seeds, C9 / (("kiem18" if T18 else "kiem") + ("_them" if os.environ.get("TN_THEM") == "phong" else "")))
    elif a[0] == "cham":
        loai = a[1] if len(a) > 1 else "loso"
        tap, thu = (tr, C9 / ("kq18" if T18 else "kq")) if loai == "loso" else (ki, C9 / ("kiem18" if T18 else "kiem"))
        R = {d.name: nap(d) for d in tap}
        P = {}
        for f in thu.glob("*.pkl"):
            s, sd = f.stem.rsplit("_", 1); P[(s, int(sd))] = pickle.load(open(f, "rb"))
        sds = sorted({k[1] for k in P if all((s, k[1]) in P for s in R)})
        print(loai, len(R), "buổi, seed đủ:", sds)
        cham(R, P, sds)
