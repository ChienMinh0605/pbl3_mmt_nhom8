#!/usr/bin/env python3
"""Local zero-dependency real-time web dashboard server for CausalWiHAR ESP32-S3.

Reads live serial lines from /dev/ttyACM0 (115200 8N1, raw mode, ~HUPCL so it never
resets the ESP32-S3), broadcasts parsed events over Server-Sent Events (/events),
supports whitelisted board commands (/api/cmd), user timeline markers (/api/marker),
and CSV recording (/api/record).
"""

import argparse
import collections
import csv
import datetime
import http.server
import json
import os
import queue
import re
import select
import sys
import termios
import threading
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
INDEX_HTML = BASE_DIR / "index.html"
REC_DIR = BASE_DIR / "recordings"

ALLOWED_CMDS = {"bench", "live", "reset", "k1", "k3", "k5", "f32", "i8", "help"}

RE_STAT = re.compile(
    r"^STAT,(\d+),([^,]+),(\d+),(\d+),(\d+),(\d+),"
    r"sram=(\d+)KB,(?:min=(\d+)KB,)?"
    r"psram=(\d+)KB,(?:stk=(\d+)B,)?"
    r"avg_ms=([\d.]+),max_ms=([\d.]+),"
    r"(?:cd=([\d.]+),pt=([\d.]+),tc=([\d.]+),)?"
    r"K=(\d+),([A-Za-z0-9]+)"
)
RE_PRED = re.compile(
    r"^PRED,([\d.]+),([A-Z_]+),"
    r"([\d.]+),([\d.]+),([\d.]+),([\d.]+),([\d.]+),([\d.]+),"
    r"([A-Z_]+),([\d.]+),d=(\d+)"
)
RE_ALERT = re.compile(r"^ALERT,FALL,([\d.]+),p_fall=([\d.]+)")
RE_BOOT = re.compile(
    r"^BOOT,([^,]+),([^,]+),([^,]+),([^,]+),(\d+),K=(\d+),([A-Za-z0-9]+)"
)

CLASSES = ["FALL", "LIE_DOWN", "DOWN", "WALK", "EMPTY", "KHAC"]


def now_ms() -> int:
    return int(time.time() * 1000)


class Hub:
    def __init__(self, port: str, baud: int, replay: str | None = None):
        self.port = port
        self.baud = baud
        self.replay = replay
        self.lock = threading.Lock()
        self.clients: list[queue.Queue] = []

        self.preds = collections.deque(maxlen=140)
        self.stats = collections.deque(maxlen=60)
        self.alerts = collections.deque(maxlen=30)
        self.markers = collections.deque(maxlen=30)
        self.raw_lines = collections.deque(maxlen=120)
        self.last_boot = None
        self.last_stat = None
        self.conn = {
            "type": "conn",
            "connected": False,
            "port": replay if replay else port,
            "error": "",
            "mode": "replay" if replay else "serial",
        }

        self.serial_fd = None
        self.serial_write_lock = threading.Lock()

        self.rec_active = False
        self.rec_file = None
        self.rec_writer = None
        self.rec_filename = ""
        self.rec_rows = 0

        self.stop_event = threading.Event()

    def broadcast(self, event: dict, store_raw: bool = False):
        payload = json.dumps(event, ensure_ascii=False)
        with self.lock:
            if store_raw:
                self.raw_lines.append(event)
            dead = []
            for q in self.clients:
                try:
                    q.put_nowait(payload)
                except queue.Full:
                    dead.append(q)
            for q in dead:
                try:
                    self.clients.remove(q)
                except ValueError:
                    pass

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=256)
        with self.lock:
            snap = {
                "type": "snapshot",
                "conn": self.conn,
                "boot": self.last_boot,
                "stat": self.last_stat,
                "preds": list(self.preds),
                "stats": list(self.stats),
                "alerts": list(self.alerts),
                "markers": list(self.markers),
                "raw": list(self.raw_lines),
                "rec": self._rec_status_unlocked(),
            }
            q.put_nowait(json.dumps(snap, ensure_ascii=False))
            self.clients.append(q)
        return q

    def unsubscribe(self, q: queue.Queue):
        with self.lock:
            try:
                self.clients.remove(q)
            except ValueError:
                pass

    def _rec_status_unlocked(self) -> dict:
        return {
            "type": "rec",
            "active": self.rec_active,
            "filename": self.rec_filename,
            "rows": self.rec_rows,
        }

    def start_recording(self) -> dict:
        REC_DIR.mkdir(parents=True, exist_ok=True)
        with self.lock:
            if self.rec_active:
                return self._rec_status_unlocked()
            stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            fname = f"live_{stamp}.csv"
            fpath = REC_DIR / fname
            f = open(fpath, "w", newline="", encoding="utf-8")
            w = csv.writer(f)
            w.writerow(
                [
                    "wall_iso",
                    "kind",
                    "ws_s",
                    "c_d10",
                    "p_FALL",
                    "p_LIE_DOWN",
                    "p_DOWN",
                    "p_WALK",
                    "p_EMPTY",
                    "p_KHAC",
                    "c_fast",
                    "ms",
                    "delay_s",
                    "marker",
                ]
            )
            f.flush()
            self.rec_file = f
            self.rec_writer = w
            self.rec_filename = fname
            self.rec_rows = 0
            self.rec_active = True
            st = self._rec_status_unlocked()
        self.broadcast(st)
        return st

    def stop_recording(self) -> dict:
        with self.lock:
            if self.rec_file:
                try:
                    self.rec_file.flush()
                    self.rec_file.close()
                except OSError:
                    pass
            self.rec_file = None
            self.rec_writer = None
            self.rec_active = False
            st = self._rec_status_unlocked()
        self.broadcast(st)
        return st

    def add_marker(self, label: str) -> dict:
        clean = (label or "").strip()[:48]
        if not clean:
            clean = "Mốc"
        ev = {"type": "marker", "ts": now_ms(), "label": clean}
        with self.lock:
            self.markers.append(ev)
            if self.rec_active and self.rec_writer:
                iso = datetime.datetime.now().isoformat(timespec="milliseconds")
                self.rec_writer.writerow(
                    [iso, "MARKER", "", "", "", "", "", "", "", "", "", "", "", clean]
                )
                self.rec_file.flush()
                self.rec_rows += 1
                rec_st = self._rec_status_unlocked()
            else:
                rec_st = None
        self.broadcast(ev)
        if rec_st:
            self.broadcast(rec_st)
        return ev

    def handle_line(self, raw: str):
        line = raw.strip("\r\n")
        if not line:
            return
        ts = now_ms()
        self.broadcast({"type": "raw", "ts": ts, "line": line}, store_raw=True)

        m = RE_PRED.match(line)
        if m:
            probs = [float(m.group(i)) for i in range(3, 9)]
            ev = {
                "type": "pred",
                "ts": ts,
                "ws": float(m.group(1)),
                "c_d10": m.group(2),
                "probs": probs,
                "c_fast": m.group(9),
                "ms": float(m.group(10)),
                "delay_s": int(m.group(11)),
            }
            rec_st = None
            with self.lock:
                self.preds.append(ev)
                if self.rec_active and self.rec_writer:
                    iso = datetime.datetime.now().isoformat(timespec="milliseconds")
                    self.rec_writer.writerow(
                        [
                            iso,
                            "PRED",
                            f"{ev['ws']:.1f}",
                            ev["c_d10"],
                            *[f"{p:.3f}" for p in probs],
                            ev["c_fast"],
                            f"{ev['ms']:.1f}",
                            ev["delay_s"],
                            "",
                        ]
                    )
                    self.rec_rows += 1
                    if self.rec_rows % 2 == 0:
                        self.rec_file.flush()
                    rec_st = self._rec_status_unlocked()
            self.broadcast(ev)
            if rec_st:
                self.broadcast(rec_st)
            return

        m = RE_STAT.match(line)
        if m:
            ev = {
                "type": "stat",
                "ts": ts,
                "uptime_s": int(m.group(1)) / 1e6,
                "board": m.group(2),
                "n_rx": int(m.group(3)),
                "n_filtered": int(m.group(4)),
                "qdrop": int(m.group(5)),
                "ch": int(m.group(6)),
                "sram_kb": int(m.group(7)),
                "sram_min_kb": int(m.group(8)) if m.group(8) is not None else None,
                "psram_kb": int(m.group(9)),
                "stk_b": int(m.group(10)) if m.group(10) is not None else None,
                "avg_ms": float(m.group(11)),
                "max_ms": float(m.group(12)),
                "cd_ms": float(m.group(13)) if m.group(13) is not None else None,
                "pt_ms": float(m.group(14)) if m.group(14) is not None else None,
                "tc_ms": float(m.group(15)) if m.group(15) is not None else None,
                "K": int(m.group(16)),
                "dtype": m.group(17),
            }
            with self.lock:
                self.stats.append(ev)
                self.last_stat = ev
            self.broadcast(ev)
            return

        m = RE_ALERT.match(line)
        if m:
            ev = {
                "type": "alert",
                "ts": ts,
                "ws": float(m.group(1)),
                "p_fall": float(m.group(2)),
            }
            rec_st = None
            with self.lock:
                self.alerts.append(ev)
                if self.rec_active and self.rec_writer:
                    iso = datetime.datetime.now().isoformat(timespec="milliseconds")
                    self.rec_writer.writerow(
                        [
                            iso,
                            "ALERT_FALL",
                            f"{ev['ws']:.1f}",
                            "FALL",
                            f"{ev['p_fall']:.3f}",
                            "",
                            "",
                            "",
                            "",
                            "",
                            "",
                            "",
                            10,
                            "",
                        ]
                    )
                    self.rec_file.flush()
                    self.rec_rows += 1
                    rec_st = self._rec_status_unlocked()
            self.broadcast(ev)
            if rec_st:
                self.broadcast(rec_st)
            return

        m = RE_BOOT.match(line)
        if m:
            ev = {
                "type": "boot",
                "ts": ts,
                "board": m.group(1),
                "fw": m.group(2),
                "mac_rx": m.group(3),
                "mac_tx": m.group(4),
                "ch": int(m.group(5)),
                "K": int(m.group(6)),
                "dtype": m.group(7),
            }
            with self.lock:
                self.last_boot = ev
            self.broadcast(ev)

    def send_cmd(self, cmd: str) -> tuple[bool, str]:
        c = (cmd or "").strip().lower()
        if c not in ALLOWED_CMDS:
            return False, f"Lệnh không hợp lệ: {cmd}"
        if self.replay:
            self.broadcast(
                {"type": "raw", "ts": now_ms(), "line": f"# [REPLAY] Bỏ qua lệnh: {c}"},
                store_raw=True,
            )
            return True, f"Đang chạy chế độ replay (bỏ qua {c})"
        with self.serial_write_lock:
            fd = self.serial_fd
            if fd is None:
                return False, f"Chưa kết nối cổng {self.port}"
            try:
                os.write(fd, (c + "\r\n").encode("ascii"))
                return True, f"Đã gửi: {c}"
            except OSError as e:
                return False, f"Lỗi ghi serial: {e}"

    def _set_conn(self, connected: bool, error: str = ""):
        ev = {
            "type": "conn",
            "connected": connected,
            "port": self.replay if self.replay else self.port,
            "error": error,
            "mode": "replay" if self.replay else "serial",
        }
        with self.lock:
            changed = ev != self.conn
            self.conn = ev
        if changed:
            self.broadcast(ev)

    def _open_serial(self) -> int:
        fd = os.open(self.port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        attrs = termios.tcgetattr(fd)
        baud_const = getattr(termios, f"B{self.baud}", termios.B115200)
        attrs[0] = 0
        attrs[1] = 0
        attrs[2] = (termios.CS8 | termios.CREAD | termios.CLOCAL) & ~termios.HUPCL
        attrs[3] = 0
        attrs[4] = baud_const
        attrs[5] = baud_const
        attrs[6][termios.VMIN] = 0
        attrs[6][termios.VTIME] = 0
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
        return fd

    def run_reader(self):
        if self.replay:
            self._run_replay()
            return
        buf = b""
        while not self.stop_event.is_set():
            if self.serial_fd is None:
                try:
                    fd = self._open_serial()
                except OSError as e:
                    self._set_conn(False, str(e))
                    time.sleep(2.0)
                    continue
                with self.serial_write_lock:
                    self.serial_fd = fd
                buf = b""
                self._set_conn(True, "")
                print(f"[SERIAL] Connected to {self.port} ({self.baud} baud, ~HUPCL)", flush=True)

            try:
                r, _, _ = select.select([self.serial_fd], [], [], 0.5)
                if not r:
                    continue
                chunk = os.read(self.serial_fd, 4096)
                if not chunk:
                    raise OSError("EOF from serial port")
                buf += chunk
                while b"\n" in buf:
                    raw_line, buf = buf.split(b"\n", 1)
                    self.handle_line(raw_line.decode("utf-8", errors="replace"))
            except BlockingIOError:
                continue
            except OSError as e:
                print(f"[SERIAL] Disconnected: {e}", flush=True)
                with self.serial_write_lock:
                    fd = self.serial_fd
                    self.serial_fd = None
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                self._set_conn(False, str(e))
                time.sleep(2.0)

    def _run_replay(self):
        self._set_conn(True, "")
        try:
            with open(self.replay, "r", encoding="utf-8", errors="replace") as f:
                lines = [l for l in f.read().splitlines() if l.strip()]
        except OSError as e:
            self._set_conn(False, str(e))
            return
        idx = 0
        while not self.stop_event.is_set() and lines:
            line = lines[idx]
            idx = (idx + 1) % len(lines)
            self.handle_line(line)
            time.sleep(0.35 if line.startswith("PRED,") else 0.08)


def make_handler(hub: Hub):
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):
            pass

        def _send_json(self, code: int, obj: dict):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict:
            try:
                ln = int(self.headers.get("Content-Length", "0"))
                if ln <= 0 or ln > 16384:
                    return {}
                return json.loads(self.rfile.read(ln).decode("utf-8"))
            except (ValueError, json.JSONDecodeError):
                return {}

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                try:
                    data = INDEX_HTML.read_bytes()
                except OSError:
                    self._send_json(404, {"ok": False, "error": "index.html missing"})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                return

            if path == "/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.send_header("X-Accel-Buffering", "no")
                self.end_headers()
                q = hub.subscribe()
                try:
                    while not hub.stop_event.is_set():
                        try:
                            payload = q.get(timeout=10.0)
                            chunk = f"data: {payload}\n\n".encode("utf-8")
                        except queue.Empty:
                            chunk = b": ping\n\n"
                        self.wfile.write(chunk)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    hub.unsubscribe(q)
                return

            self._send_json(404, {"ok": False, "error": "Not found"})

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            body = self._read_json()

            if path == "/api/cmd":
                ok, msg = hub.send_cmd(str(body.get("cmd", "")))
                self._send_json(200 if ok else 400, {"ok": ok, "message": msg})
                return

            if path == "/api/record":
                action = str(body.get("action", "")).lower()
                if action == "start":
                    st = hub.start_recording()
                elif action == "stop":
                    st = hub.stop_recording()
                else:
                    self._send_json(400, {"ok": False, "error": "action must be start|stop"})
                    return
                self._send_json(200, {"ok": True, **st})
                return

            if path == "/api/marker":
                ev = hub.add_marker(str(body.get("label", "")))
                self._send_json(200, {"ok": True, "marker": ev})
                return

            self._send_json(404, {"ok": False, "error": "Not found"})

    return Handler


def main():
    ap = argparse.ArgumentParser(description="CausalWiHAR ESP32-S3 Live Dashboard Server")
    ap.add_argument("--port", default="/dev/ttyACM0", help="Serial port path (default: /dev/ttyACM0)")
    ap.add_argument("--baud", type=int, default=115200, help="Serial baud rate (default: 115200)")
    ap.add_argument("--host", default="127.0.0.1", help="HTTP bind host (default: 127.0.0.1)")
    ap.add_argument("--http-port", type=int, default=8765, help="HTTP port (default: 8765)")
    ap.add_argument("--replay", default=None, help="Optional log file to replay instead of opening serial")
    args = ap.parse_args()

    hub = Hub(args.port, args.baud, replay=args.replay)
    t = threading.Thread(target=hub.run_reader, daemon=True)
    t.start()

    server = http.server.ThreadingHTTPServer((args.host, args.http_port), make_handler(hub))
    server.daemon_threads = True
    url = f"http://{args.host}:{args.http_port}"
    print(f"[HTTP] CausalWiHAR dashboard running at {url} (source={args.replay or args.port})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[EXIT] Stopping server...", flush=True)
    finally:
        hub.stop_event.set()
        hub.stop_recording()
        server.server_close()


if __name__ == "__main__":
    main()
