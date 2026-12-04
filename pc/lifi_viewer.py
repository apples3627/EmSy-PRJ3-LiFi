#!/usr/bin/env python3
"""LiFi 수신 뷰어 — Zybo 콘솔(PS UART1, 921600 bps)을 읽어 그림·통계를 보여 준다.

    pip install pyserial
    python pc/lifi_viewer.py --zybo COM5                 # Windows
    python pc/lifi_viewer.py --zybo /dev/tty.usbserial-XXXX --nucleo /dev/tty.usbmodemYYYY
    python pc/lifi_viewer.py --replay logs/sample.log    # 보드 없이 기록 다시 보기

Zybo 콘솔 줄 형식 (docs/PROTOCOL.md):
    I tag            새 그림 시작
    R row 16hex      64x64 그림의 한 줄 (8 B)
    D tag ms         그림 완성, 걸린 시간
    S k=v ...        1초 통계
    L text           로그
    C n 16x4hex, CE  캡처 덤프 (cap 명령) → captures/ 에 저장, train_perceptron.py 입력
Nucleo VCP(115200)의 "N ..." 줄은 로그 창에 같이 보여 준다.
아래 입력창에 명령을 치면 Zybo로 보낸다 (help, dec nn, w 4, rate 3, selftest 2 1, cap ...).
"""
import argparse
import csv
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk

try:
    import serial  # pyserial
except ImportError:  # --replay 는 pyserial 없이도 된다
    serial = None

IMG = 64
SCALE = 6
HERE = os.path.dirname(os.path.abspath(__file__))


def parse_stats(line):
    """'S ok=1 crc=0 ...' -> dict(str -> int)."""
    out = {}
    for tok in line[2:].split():
        if "=" in tok:
            k, v = tok.split("=", 1)
            try:
                out[k] = int(v)
            except ValueError:
                pass
    return out


def parse_row(line):
    """'R 12 00FF...' -> (12, bytes[8]) 또는 None."""
    p = line.split()
    if len(p) != 3 or len(p[2]) != 16:
        return None
    try:
        return int(p[1]), bytes.fromhex(p[2])
    except ValueError:
        return None


def port_hint():
    """연결된 포트 목록. Zybo(Digilent FTDI)는 두 포트 중 두 번째(맥: ...1, 윈도우: 번호 큰 COM)가 UART."""
    try:
        from serial.tools import list_ports
    except ImportError:
        return ""
    ports = sorted(list_ports.comports(), key=lambda p: p.device)
    lines = ["연결된 포트:"] + [f"  {p.device:40s} {p.description}" for p in ports]
    dig = [p.device for p in ports if "Digilent" in (p.description or "") or p.vid == 0x0403]
    if len(dig) >= 2:
        lines.append(f"Zybo UART 추천: --zybo {dig[-1]}")
    return "\n".join(lines)


class Reader(threading.Thread):
    """시리얼(또는 기록 파일) 한 줄씩 → 큐. src는 'Z'(Zybo) 또는 'N'(Nucleo)."""

    def __init__(self, q, src, port=None, baud=921600, replay=None):
        super().__init__(daemon=True)
        self.q, self.src, self.replay = q, src, replay
        self.ser = None
        if port:
            if serial is None:
                raise SystemExit("pyserial 이 필요하다: pip install pyserial")
            try:
                self.ser = serial.Serial(port, baud, timeout=0.2)
            except serial.SerialException as e:
                raise SystemExit(f"포트를 열 수 없다: {e}\n" + port_hint())

    def write(self, text):
        if self.ser:
            self.ser.write((text.strip() + "\r\n").encode("ascii", "ignore"))

    def run(self):
        if self.replay:
            with open(self.replay, encoding="utf-8", errors="replace") as fp:
                for line in fp:
                    line = line.rstrip("\r\n")
                    src = self.src
                    if line[:2] in ("Z ", "N "):  # 뷰어가 남긴 session_*.log 형식
                        src, line = line[0], line[2:]
                    self.q.put((src, line))
                    time.sleep(0.002 if line.startswith(("R", "C")) else 0.05)
            return
        buf = b""
        while True:
            try:
                buf += self.ser.read(512)
            except Exception as e:  # 케이블 뽑힘 등
                self.q.put((self.src, f"L serial error: {e}"))
                return
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                self.q.put((self.src, raw.decode("ascii", "replace").strip()))


class Viewer:
    GRAPH_KEYS = [("Bps", "#1f77b4", "B/s"), ("fer_ppm", "#d62728", "FER ppm"), ("cpu", "#2ca02c", "CPU %"),
                  ("thr", "#ff7f0e", "thr(빛 평균)"), ("amp", "#9467bd", "amp(깜빡임)")]

    def __init__(self, root, zybo, nucleo, logdir):
        self.root, self.zybo, self.nucleo = root, zybo, nucleo
        self.q = queue.Queue()
        zybo.q = self.q
        if nucleo:
            nucleo.q = self.q
        os.makedirs(logdir, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        self.logdir = logdir
        self.raw_log = open(os.path.join(logdir, f"session_{stamp}.log"), "w", encoding="utf-8")
        self.csv_fp = open(os.path.join(logdir, f"stats_{stamp}.csv"), "w", newline="", encoding="utf-8")
        self.csv = None
        self.history = []
        self.cap_lines = None
        self.img = bytearray(IMG * 8)
        self.rows_seen = set()

        root.title("LiFi viewer")
        left = ttk.Frame(root, padding=6)
        left.grid(row=0, column=0, sticky="n")
        right = ttk.Frame(root, padding=6)
        right.grid(row=0, column=1, sticky="nsew")
        root.columnconfigure(1, weight=1)
        root.rowconfigure(0, weight=1)

        self.canvas = tk.Canvas(left, width=IMG * SCALE, height=IMG * SCALE, bg="black", highlightthickness=0)
        self.canvas.pack()
        self.photo = tk.PhotoImage(width=IMG, height=IMG)
        self.big = self.photo.zoom(SCALE)
        self.canvas_img = self.canvas.create_image(0, 0, anchor="nw", image=self.big)
        self.img_label = ttk.Label(left, text="그림 대기 중", font=("TkDefaultFont", 11, "bold"))
        self.img_label.pack(pady=4)
        self.stat_label = ttk.Label(left, text="", justify="left", font=("Courier", 10))
        self.stat_label.pack(anchor="w")

        self.graph = tk.Canvas(right, height=180, bg="white")
        self.graph.pack(fill="x")
        self.log = tk.Text(right, height=22, width=90, font=("Courier", 9))
        self.log.pack(fill="both", expand=True, pady=4)
        bar = ttk.Frame(right)
        bar.pack(fill="x")
        self.cmd = ttk.Entry(bar)
        self.cmd.pack(side="left", fill="x", expand=True)
        self.cmd.bind("<Return>", self.send_cmd)
        for label, c in [("help", "help"), ("stat", "stat"), ("selftest", "selftest"), ("cap", "cap"), ("clear", "clear")]:
            ttk.Button(bar, text=label, command=lambda c=c: self.send(c)).pack(side="left", padx=2)
        self.redraw_image()
        root.after(30, self.poll)

    # ------------------------------------------------------------ 입출력
    def send(self, text):
        self.append(f"> {text}")
        self.zybo.write(text)

    def send_cmd(self, _evt=None):
        text = self.cmd.get().strip()
        if text:
            self.send(text)
            self.cmd.delete(0, "end")

    def append(self, text):
        self.log.insert("end", text + "\n")
        if int(self.log.index("end-1c").split(".")[0]) > 2000:
            self.log.delete("1.0", "500.0")
        self.log.see("end")

    def poll(self):
        n = 0
        while not self.q.empty() and n < 400:
            src, line = self.q.get()
            n += 1
            if line:
                self.raw_log.write(f"{src} {line}\n")
                self.handle(src, line)
        self.raw_log.flush()
        self.root.after(30, self.poll)

    # ------------------------------------------------------------ 줄 처리
    def handle(self, src, line):
        if src == "N":
            if line.startswith("N "):
                self.append("[nucleo] " + line[2:])
            else:
                self.append("[nucleo] " + line)
            return
        kind = line[:1]
        if self.cap_lines is not None and kind == "C":
            if line.startswith("CE"):
                self.save_capture()
            else:
                self.cap_lines.append(line)
            return
        if kind == "I" and line[1:2] == " ":
            self.img = bytearray(IMG * 8)
            self.rows_seen.clear()
            self.img_label.config(text=f"그림 tag={line[2:]} 받는 중")
            self.redraw_image()
        elif kind == "R":
            r = parse_row(line)
            if r and 0 <= r[0] < IMG:
                row, data = r
                self.img[row * 8:(row + 1) * 8] = data
                self.rows_seen.add(row)
                self.draw_row(row)
        elif kind == "D":
            p = line.split()
            if len(p) >= 3:
                self.img_label.config(text=f"그림 tag={p[1]} 완성: {p[2]} ms ({len(self.rows_seen)}/64 줄)")
        elif kind == "S":
            self.on_stats(parse_stats(line))
        elif kind == "C" and line[1:2] == " ":
            self.cap_lines = [line]
        else:
            self.append(line[2:] if line.startswith("L ") else line)

    def draw_row(self, row):
        data = self.img[row * 8:(row + 1) * 8]
        colors = ["#ffffff" if (data[x // 8] >> (7 - x % 8)) & 1 else "#000000" for x in range(IMG)]
        self.photo.put("{" + " ".join(colors) + "}", to=(0, row))
        self.big = self.photo.zoom(SCALE)
        self.canvas.itemconfig(self.canvas_img, image=self.big)

    def redraw_image(self):
        for r in range(IMG):
            self.draw_row(r)

    def on_stats(self, s):
        if not s:
            return
        s["t"] = round(time.time(), 2)
        if self.csv is None:
            self.csv_keys = ["t"] + [k for k in s if k != "t"]
            self.csv = csv.DictWriter(self.csv_fp, fieldnames=self.csv_keys, extrasaction="ignore")
            self.csv.writeheader()
        self.csv.writerow(s)
        self.csv_fp.flush()
        self.history = (self.history + [s])[-120:]
        dec = {0: "PL", 1: "PS", 2: "NN"}.get(s.get("dec"), s.get("dec"))
        txt = (f"rate   {s.get('rate', 0):>6} bps   dec {dec}\n"
               f"ok     {s.get('ok', 0):>6}   crc {s.get('crc', 0)}  abort {s.get('abort', 0)}  dup {s.get('dup', 0)}\n"
               f"B/s    {s.get('Bps', 0):>6}   FER {s.get('fer_ppm', 0)} ppm  BER~{s.get('ber_ppm', 0)} ppm\n"
               f"thr    {s.get('thr', 0):>6}   amp {s.get('amp', 0)}  lock {s.get('lock', 0)}  link {s.get('link', 0)}\n"
               f"cpu    {s.get('cpu', 0):>5}%   swload {s.get('swload_permil', 0)}‰  proc {s.get('proc_us', 0)} us\n"
               f"images {s.get('img', 0):>6}   last {s.get('img_ms', 0)} ms")
        self.stat_label.config(text=txt)
        self.draw_graph()

    def draw_graph(self):
        g = self.graph
        g.delete("all")
        w = max(g.winfo_width(), 400)
        h = int(g["height"])
        for i, (key, color, label) in enumerate(self.GRAPH_KEYS):
            vals = [s.get(key, 0) for s in self.history]
            top = max(vals + [1])
            g.create_text(8 + (i % 3) * 190, 10 + (i // 3) * 14, anchor="w", fill=color, text=f"{label} (max {top})")
            if len(vals) < 2:
                continue
            pts = []
            for j, v in enumerate(vals):
                pts += [w * j / 119.0, h - 6 - (h - 26) * v / top]
            g.create_line(*pts, fill=color, width=2)

    def save_capture(self):
        path = os.path.join(self.logdir, time.strftime("capture_%Y%m%d_%H%M%S.txt"))
        with open(path, "w", encoding="utf-8") as fp:
            fp.write("\n".join(self.cap_lines) + "\nCE\n")
        self.append(f"capture saved: {path} ({len(self.cap_lines)} lines) -> python pc/train_perceptron.py {path}")
        words = []
        for line in self.cap_lines:
            for h in line.split()[2:]:
                try:
                    words.append(int(h, 16))
                except ValueError:
                    pass
        self.cap_lines = None
        if words:
            self.show_capture(words, os.path.basename(path))

    def show_capture(self, words, title):
        """캡처 파형 창: 위 = XADC 샘플(0~4095 = JA1 0~1 V), 아래 = 슬라이서/비트/잠금/프레임 비트."""
        x = [w & 0xFFF for w in words]
        lo, hi = min(x), max(x)
        win = tk.Toplevel(self.root)
        win.title(f"capture {title}")
        W, H, top = 1024, 300, 20
        c = tk.Canvas(win, width=W, height=H + 90, bg="white")
        c.pack()
        span = max(hi - lo, 1)
        pts = []
        for i, v in enumerate(x):
            pts += [i * W / len(x), top + H - (v - lo) * (H - 10) / span]
        c.create_line(*pts, fill="#1f77b4")
        mean = sum(x) / len(x)
        c.create_text(6, 8, anchor="w",
                      text=f"XADC min {lo}  max {hi}  평균 {mean:.0f}  (≈ {mean / 4095:.3f} V at JA1)  "
                           f"변화폭 {hi - lo}  →  {'깜빡임 보임' if hi - lo > 80 else '변화 거의 없음 (빛이 일정하거나 없음)'}")
        for k, (bit, name, color) in enumerate([(15, "slicer", "#d62728"), (14, "bit", "#2ca02c"),
                                                 (13, "locked", "#9467bd"), (12, "in_frame", "#ff7f0e")]):
            y0 = top + H + 12 + k * 17
            c.create_text(4, y0 + 5, anchor="w", text=name, fill=color, font=("Courier", 8))
            seg = []
            for i, w in enumerate(words):
                seg += [60 + i * (W - 60) / len(words), y0 + (0 if (w >> bit) & 1 else 10)]
            c.create_line(*seg, fill=color)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--zybo", help="Zybo USB-UART 포트 (J14 micro-USB)")
    ap.add_argument("--zybo-baud", type=int, default=921600)
    ap.add_argument("--nucleo", help="Nucleo ST-LINK VCP 포트 (선택)")
    ap.add_argument("--replay", help="session_*.log 또는 Zybo 출력 기록 파일")
    ap.add_argument("--logdir", default=os.path.join(HERE, "logs"))
    a = ap.parse_args()
    if not (a.zybo or a.replay):
        ap.error("--zybo PORT 또는 --replay FILE 이 필요하다")
    q = queue.Queue()
    zybo = Reader(q, "Z", a.zybo, a.zybo_baud, replay=a.replay)
    nucleo = Reader(q, "N", a.nucleo, 115200) if a.nucleo else None
    root = tk.Tk()
    Viewer(root, zybo, nucleo, a.logdir)
    zybo.start()
    if nucleo:
        nucleo.start()
    root.mainloop()


if __name__ == "__main__":
    main()
