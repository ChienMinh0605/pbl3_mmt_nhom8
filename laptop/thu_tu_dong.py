#!/usr/bin/env python3
"""Thu dữ liệu TỰ ĐỘNG cho một người: máy đọc lệnh bằng giọng nói, tự ghi nhãn, người thu không phải bấm phím.

Dùng chung SessionLogger của logger.py nên buổi thu có đúng định dạng v0.3 (csi.csv, labels.csv, stat.csv, meta.json)
và chạy được kiem_tra_buoi_thu.py, features.py, train.py, danh_gia_canh_bao.py như buổi bấm phím.

    python thu_tu_dong.py --thu-giong                                   # nghe thử giọng nói
    python thu_tu_dong.py --rx-port /dev/ttyACM0 --tag d4-b1 --data-dir ../data/d4_1rx \\
        --room "Phong A" --distance 3 --channel 6 --members "Phuc"     # kịch bản mặc định ~32 phút
    python thu_tu_dong.py --in-ke-hoach                                 # in kịch bản, không thu
    python thu_tu_dong.py --simulate --tag thu --plan "S:20@G:dung,G*2@G,F*1@G" --data-dir ../data/thu

Kịch bản (--plan), các bước cách nhau bằng dấu phẩy:
    E:180               phòng trống 180 s (máy bảo ra ngoài, tự ghi COUNT -1 / +1 khi ra / vào)
    A:180[@G]           đi lại, xen việc tại chỗ
    S:180@X:ngoi        yên 180 s ở điểm X; tư thế dung | ngoi | nam; thêm ":dt" = yên tự nhiên (xem điện thoại)
    G*8@G               ngồi xuống ghế 8 lần (mỗi lần kèm một lần đứng dậy U)
    C*8@X               cúi nhặt đồ 8 lần
    L*5@G               nằm xuống nệm 5 lần (mỗi lần kèm đứng dậy từ nệm U)
    F*6@G               ngã lên nệm 6 lần, lần lượt từ tư thế đứng / đang đi / từ ghế; sau ngã nằm yên DOWN 20 s
    Fg*2@G              như F nhưng giãy vài giây sau ngã (ghi NOTE "giay")

Mỗi động tác: "Ba – Hai – Một – <lệnh>". Nhãn ACTION ghi ở lúc đọc lệnh + --tre-phan-ung (mặc định 0,5 s) ≈ lúc người
bắt đầu làm; động tác được dành 4 s, rồi máy ghi trạng thái sau động tác. Trước và sau mỗi động tác luôn có một trạng
thái thật (STILL / ACTIVE / DOWN), không phải PAUSE, vì features.action_windows bỏ window rơi vào PAUSE. Chỉ lúc di
chuyển giữa các bước mới ghi PAUSE.

Ngã: sau F luôn có DOWN ≥ 20 s rồi mới đứng dậy. Ngã rồi đứng dậy trong 10 s bị danh_gia_canh_bao.py coi là "tự đứng
dậy, không cần báo" và không tính vào độ nhạy.

Bàn phím (tuỳ chọn): Space tạm dừng / chạy tiếp (lặp lại lần đang làm dở), T ghi chú, Q kết thúc.
Chấm buổi thu này bằng danh_gia_canh_bao.py thì đặt trễ bấm phím = 0 (nhãn do máy ghi): --nhan tre_bam_s=0.
"""
import argparse
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import logger as LG  # noqa: E402

KE_HOACH_MAC_DINH = ("E:180,A:180,S:180@G:dung,S:180@S:ngoi,S:180@X:ngoi:dt,S:180@G:nam,"
                     "G*8@G,C*8@X,L*5@G,F*6@G,Fg*2@G,E:60")

TU_THE = {"dung": "đứng", "ngoi": "ngồi ghế", "nam": "nằm trên nệm"}
DONG_TAC = {"G": "SIT_DOWN", "C": "PICK_UP", "L": "LIE_DOWN", "F": "FALL", "Fg": "FALL"}
BUOC_RE = re.compile(r"^(?:(?P<st>[EAS]):(?P<giay>\d+(?:\.\d+)?)|(?P<dt>Fg|[GCLF])\*(?P<lan>\d+))"
                     r"(?:@(?P<vt>[GSX]))?(?::(?P<tt>dung|ngoi|nam))?(?::(?P<kieu>dt))?$")


# --------------------------------------------------------------------------- giọng nói
class Giong:
    """Đọc tiếng Việt bằng espeak-ng (hoặc spd-say); không có thì chỉ in chữ lớn và kêu bíp."""

    def __init__(self, tat=False, toc_do=150):
        self.lenh = None
        if not tat:
            if shutil.which("espeak-ng"):
                self.lenh = ["espeak-ng", "-v", "vi", "-s", str(toc_do)]
            elif shutil.which("spd-say"):
                self.lenh = ["spd-say", "-l", "vi", "-w"]
        self.p = None

    def noi(self, chu):
        print(f"\n  >>> {chu.upper()}")
        if self.lenh is None:
            sys.stdout.write("\a")
            sys.stdout.flush()
            return
        if self.p and self.p.poll() is None:             # câu trước chưa xong: cắt, lệnh mới quan trọng hơn
            self.p.terminate()
        self.p = subprocess.Popen(self.lenh + [chu], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# --------------------------------------------------------------------------- kịch bản
def doc_ke_hoach(s):
    buoc = []
    for tok in [x.strip() for x in s.split(",") if x.strip()]:
        m = BUOC_RE.match(tok)
        if not m:
            raise ValueError(f"bước '{tok}' sai cú pháp (xem --help)")
        d = m.groupdict()
        if d["st"]:
            buoc.append({"loai": d["st"], "giay": float(d["giay"]), "vt": d["vt"], "tt": d["tt"] or "dung",
                         "dt": bool(d["kieu"])})
        else:
            buoc.append({"loai": d["dt"], "lan": int(d["lan"]), "vt": d["vt"] or "G"})
    return buoc


def thoi_luong(buoc, a):
    """Ước lượng số giây của một bước (để in kế hoạch)."""
    if buoc["loai"] == "E":
        return a.chuyen + 15 + buoc["giay"] + 15
    if buoc["loai"] in "AS":
        return a.chuyen + buoc["giay"]
    mot = {"G": 3 + 3 + 4 + 4 + 3 + 4, "C": 3 + 3 + 4, "L": 3 + 3 + 4 + 4 + 3 + 4,
           "F": 4 + 3 + 4 + a.nam_sau_nga + 3 + 4 + 3 + a.nghi_sau_nga}
    return a.chuyen + buoc["lan"] * mot[buoc["loai"][0]]


# --------------------------------------------------------------------------- chạy
class TamDung(Exception):
    pass


class KetThuc(Exception):
    pass


class Chay:
    def __init__(self, log, giong, kb, a):
        self.log, self.g, self.kb, self.a = log, giong, kb, a
        self.t0 = time.time()
        self.prev, self.prev_t = {}, self.t0
        self.dem = {}

    # ---- chờ, vẫn đọc bàn phím và in dòng trạng thái
    def cho(self, giay):
        het = time.time() + giay
        while True:
            con = het - time.time()
            if con <= 0:
                return
            key = self.kb.get_key(min(0.2, con)) if self.kb else time.sleep(min(0.2, con))
            if key:
                k = key.lower()
                if k == "q":
                    raise KetThuc
                if k == " ":
                    raise TamDung
                if k == "t":
                    self.kb.restore()
                    note = input("\nGhi chú: ").replace(",", ";")
                    self.kb.resume()
                    if note:
                        self.log.add_label("NOTE", note)
            now = time.time()
            if now - self.prev_t >= 2:
                snap = self.log.snapshot()
                line = LG.status_line(snap, now - self.t0, self.prev, now - self.prev_t)
                width = max(20, shutil.get_terminal_size((100, 20)).columns - 1)
                sys.stdout.write("\r" + line[:width].ljust(width))
                sys.stdout.flush()
                self.prev, self.prev_t = snap["counts"], now

    def nhan(self, ev, val, t=None):
        self.log.add_label(ev, val, t)

    def trang_thai(self, val, loi=None, giay=0):
        if loi:
            self.g.noi(loi)
        self.nhan("STATE", val)
        self.cho(giay)

    def dong_tac(self, val, lenh):
        """Đếm ngược rồi đọc lệnh; ACTION ghi ở lúc đọc lệnh + trễ phản ứng; dành 4 s cho động tác."""
        for so in ("Ba", "Hai", "Một"):
            self.g.noi(so)
            self.cho(1.0)
        t = time.time()
        self.g.noi(lenh)
        self.nhan("ACTION", val, t + self.a.tre_phan_ung)
        self.dem[val] = self.dem.get(val, 0) + 1
        self.cho(4.0)

    def chuyen(self, loi):
        """Di chuyển / sắp xếp: PAUSE (bị bỏ khi train và khi chấm)."""
        self.nhan("STATE", "PAUSE")
        self.g.noi(loi)
        self.cho(self.a.chuyen)

    # ---- từng loại bước; mỗi hàm là MỘT lần, tạm dừng thì làm lại lần đó
    def lan_trong(self, b):
        self.nhan("STATE", "PAUSE")
        self.g.noi("Ra khỏi phòng và đóng cửa")
        self.cho(15)
        self.nhan("COUNT", "-1")
        self.trang_thai("EMPTY", None, b["giay"])
        self.nhan("STATE", "PAUSE")
        self.g.noi("Vào phòng")
        self.nhan("COUNT", "+1")
        self.cho(15)

    def lan_yen_di(self, b):
        vt = f"điểm {b['vt']}" if b["vt"] else "trong phòng"
        if b["loai"] == "A":
            self.chuyen(f"Chuẩn bị đi lại {vt}, xen dọn đồ, vươn vai, vẫy tay")
            self.trang_thai("ACTIVE", "Bắt đầu đi lại", b["giay"])
        else:
            kieu = "xem điện thoại, yên tự nhiên" if b["dt"] else "giữ yên, thở đều"
            self.chuyen(f"Đến {vt}, {TU_THE[b['tt']]}")
            self.trang_thai("STILL", f"Bắt đầu, {kieu}", b["giay"])
        self.g.noi("Xong")

    def lan_dong_tac(self, b, i):
        loai = b["loai"]
        if loai == "G":
            self.trang_thai("STILL", "Đứng trước ghế, giữ yên", 3)
            self.dong_tac("SIT_DOWN", "Ngồi xuống" if i % 2 == 0 else "Ngồi phịch xuống, tựa lưng")
            self.trang_thai("STILL", "Ngồi yên", 4)
            self.dong_tac("STAND_UP", "Đứng dậy")
        elif loai == "C":
            self.trang_thai("STILL", "Đứng yên", 3)
            self.dong_tac("PICK_UP", "Cúi nhặt đồ" if i % 2 == 0 else "Ngồi xổm nhặt đồ")
        elif loai == "L":
            self.trang_thai("STILL", "Đứng cạnh nệm, giữ yên", 3)
            self.dong_tac("LIE_DOWN", "Nằm xuống nệm" if i % 2 == 0 else "Nằm xuống nhanh")
            self.trang_thai("STILL", "Nằm yên", 4)
            self.dong_tac("STAND_UP", "Đứng dậy khỏi nệm")
        else:                                            # F, Fg
            kieu = i % 3
            if kieu == 0:
                self.trang_thai("STILL", "Đứng cạnh nệm, giữ yên", 4)
            elif kieu == 1:
                self.trang_thai("ACTIVE", "Đi chậm về phía nệm", 4)
            else:
                self.trang_thai("STILL", "Ngồi ghế cạnh nệm", 4)
            self.dong_tac("FALL", "Ngã")
            if loai == "Fg":
                self.nhan("NOTE", "giay")
                self.trang_thai("DOWN", "Giãy vài giây rồi nằm yên", self.a.nam_sau_nga)
            else:
                self.trang_thai("DOWN", "Nằm yên", self.a.nam_sau_nga)
            self.trang_thai("STILL", "Chuẩn bị đứng dậy", 3)
            self.dong_tac("STAND_UP", "Đứng dậy")
            self.trang_thai("STILL", "Đứng yên", 3)
            self.chuyen("Nghỉ, chuẩn bị lần sau")
            self.cho(max(0.0, self.a.nghi_sau_nga - self.a.chuyen))

    def lam(self, buoc):
        tong = len(buoc)
        for k, b in enumerate(buoc, 1):
            if b["loai"] == "E":
                ds = [lambda b=b: self.lan_trong(b)]
            elif b["loai"] in "AS":
                ds = [lambda b=b: self.lan_yen_di(b)]
            else:
                ten = {"G": "ngồi xuống", "C": "cúi nhặt", "L": "nằm xuống", "F": "ngã", "Fg": "ngã rồi giãy"}
                self.chuyen(f"Phần {ten[b['loai']]}, {b['lan']} lần, đến điểm {b['vt']}")
                ds = [lambda b=b, i=i: self.lan_dong_tac(b, i) for i in range(b["lan"])]
            print(f"\n=== Bước {k}/{tong}: {b}")
            for j, d in enumerate(ds):
                while True:
                    try:
                        d()
                        break
                    except TamDung:
                        self.nhan("STATE", "PAUSE")
                        self.nhan("NOTE", "tam-dung")
                        self.g.noi("Tạm dừng. Bấm phím cách để làm lại lần này")
                        while True:
                            key = self.kb.get_key(0.2) if self.kb else None
                            if key == " ":
                                break
                            if key and key.lower() == "q":
                                raise KetThuc
                        self.g.noi("Làm lại")
                        self.cho(2)
        self.nhan("STATE", "PAUSE")
        self.g.noi("Hết kịch bản. Cảm ơn")
        self.cho(2)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rx-port", action="append", default=[])
    ap.add_argument("--baud", type=int, default=921600)
    ap.add_argument("--simulate", action="store_true")
    ap.add_argument("--tag")
    ap.add_argument("--room", default="")
    ap.add_argument("--distance", type=float)
    ap.add_argument("--channel", type=int)
    ap.add_argument("--members", default="")
    ap.add_argument("--notes", default="")
    ap.add_argument("--data-dir", default=str(LG.DEFAULT_DATA_DIR))
    ap.add_argument("--plan", default=KE_HOACH_MAC_DINH, help="kịch bản (mặc định: %(default)s)")
    ap.add_argument("--tre-phan-ung", type=float, default=0.5,
                    help="giây từ lúc máy đọc lệnh tới lúc người bắt đầu làm; nhãn ACTION ghi ở mốc này")
    ap.add_argument("--chuyen", type=float, default=8, help="giây để di chuyển giữa các bước (ghi PAUSE)")
    ap.add_argument("--nam-sau-nga", type=float, default=20, help="giây nằm sau ngã (DOWN), nên ≥ 20")
    ap.add_argument("--nghi-sau-nga", type=float, default=12, help="giây nghỉ sau mỗi lần ngã (PAUSE)")
    ap.add_argument("--khong-giong", action="store_true", help="không đọc, chỉ in chữ và kêu bíp")
    ap.add_argument("--toc-do-doc", type=int, default=150, help="tốc độ đọc của espeak-ng (từ/phút)")
    ap.add_argument("--thu-giong", action="store_true", help="đọc thử một câu rồi thoát")
    ap.add_argument("--in-ke-hoach", action="store_true", help="in các bước và thời lượng rồi thoát")
    a = ap.parse_args()

    g = Giong(a.khong_giong, a.toc_do_doc)
    if a.thu_giong:
        if g.lenh is None:
            print("Không có espeak-ng / spd-say. Cài: sudo apt install espeak-ng")
        g.noi("Ba. Hai. Một. Ngã")
        if g.p:
            g.p.wait()
        return
    try:
        buoc = doc_ke_hoach(a.plan)
    except ValueError as e:
        ap.error(str(e))
    if a.nam_sau_nga < 10:
        ap.error("--nam-sau-nga phải ≥ 10 s (đứng dậy trong 10 s thì cú ngã không được chấm)")
    if a.in_ke_hoach:
        tong = 0
        for b in buoc:
            t = thoi_luong(b, a)
            tong += t
            print(f"{tong / 60:6.1f} phút  {b}")
        print(f"Tổng khoảng {tong / 60:.0f} phút")
        return
    if not (a.rx_port or a.simulate):
        ap.error("cần --rx-port hoặc --simulate")
    if not a.tag or not re.match(r"^[A-Za-z0-9-]+$", a.tag):
        ap.error("--tag bắt buộc, chỉ gồm chữ không dấu, số và dấu '-'")
    if g.lenh is None and not a.khong_giong:
        print("[!] Không có espeak-ng / spd-say: chỉ in chữ. Cài: sudo apt install espeak-ng")

    cfg = LG.load_config()
    sid = datetime.now().strftime("%Y%m%d_%H%M") + "_" + a.tag
    meta = {"session_id": sid, "room": a.room, "tx_rx_distance_m": a.distance, "channel": a.channel,
            "members": [m.strip() for m in a.members.split(",") if m.strip()], "simulated": a.simulate,
            "ports": {f"RX{i + 1}": p for i, p in enumerate(a.rx_port)}, "notes": a.notes,
            "tu_dong": {"plan": a.plan, "tre_phan_ung_s": a.tre_phan_ung, "nam_sau_nga_s": a.nam_sau_nga,
                        "ghi_chu": "nhãn do thu_tu_dong.py ghi; chấm với --nhan tre_bam_s=0"}}
    log = LG.SessionLogger(Path(a.data_dir) / "raw" / sid, cfg["salt"], cfg["exclude_macs"], meta)
    stop = threading.Event()
    src = [LG.SerialSource(f"RX{i + 1}", p, a.baud, log.on_line, stop) for i, p in enumerate(a.rx_port)]
    if a.simulate:
        src.append(LG.SimSource("RX", log.on_line, stop, lambda: log.label))
    print(f"Buổi thu: {sid}\nThư mục: {log.dir}\nSpace tạm dừng / làm lại | T ghi chú | Q kết thúc")
    for s in src:
        s.start()
    chay = None
    try:
        with LG.Keyboard() as kb:
            chay = Chay(log, g, kb if kb.enabled else None, a)
            chay.nhan("COUNT", "+1")                     # người thu ở trong phòng (cần cho window động tác)
            chay.nhan("STATE", "PAUSE")
            chay.g.noi("Bắt đầu sau năm giây")
            chay.cho(5)
            chay.lam(buoc)
    except (KetThuc, KeyboardInterrupt):
        print("\nDừng giữa chừng.")
    finally:
        if chay:
            chay.nhan("STATE", "PAUSE")
            if log.people > 0:
                chay.nhan("COUNT", "-1")
        stop.set()
        for s in src:
            s.join(timeout=2)
        log.close()
        snap = log.snapshot()
        print(f"\n\nĐã lưu {log.dir}")
        print(f"Số dòng: {snap['counts']} | mất theo seq: {snap['lost']} | sai định dạng: {snap['bad']}")
        if chay:
            print(f"Số động tác đã ghi: {chay.dem}")


if __name__ == "__main__":
    main()
