#!/usr/bin/env python3
"""LiFi 수신 뷰어 — Zybo 콘솔(PS UART1, 921600 bps)을 읽어 그림·통계를 보여 준다.

    pip install pyserial
    python pc/lifi_viewer.py --zybo COM5                 # Windows
    python pc/lifi_viewer.py --zybo /dev/tty.usbserial-XXXX --nucleo /dev/tty.usbmodemYYYY
    python pc/lifi_viewer.py --replay logs/sample.log    # 보드 없이 기록 다시 보기
    python pc/lifi_viewer.py --zybo COM5 --nucleo COM7   # 스캔 시작 버튼: Nucleo 경유 (I2C → Uno)
    python pc/lifi_viewer.py --zybo COM5 --uno COM8      # 스캔 시작 버튼: Uno USB 직접

Zybo 콘솔 줄 형식 (docs/PROTOCOL.md):
    I tag            새 그림 시작
    R row 16hex      64x64 그림의 한 줄 (8 B)
    D tag ms         그림 완성, 걸린 시간
    S k=v ...        1초 통계
    L text           로그
    C n 16x4hex, CE  캡처 덤프 (cap 명령) → captures/ 에 저장, train_perceptron.py 입력
Nucleo VCP(115200)의 "N ..." 줄과 Uno USB(115200) 줄은 로그 창에 같이 보여 준다.
스캔 버튼(1회/연속/정지)은 --uno 가 있으면 Uno 로 s/L/x, 없으면 --nucleo 로 "scan once|loop|stop" 을 보낸다.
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
SCALE = 5      # 받은 그림
SCALE_S = 3    # 기준 그림 / 비교 그림
HERE = os.path.dirname(os.path.abspath(__file__))
import sys  # noqa: E402
sys.path.insert(0, HERE)
import lifi_ref  # noqa: E402
import depth_calib  # noqa: E402
import lifi_scan  # noqa: E402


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
                    if line[:2] in ("Z ", "N ", "U "):  # 뷰어가 남긴 session_*.log 형식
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

    def __init__(self, root, zybo, nucleo, logdir, uno=None):
        self.root, self.zybo, self.nucleo, self.uno = root, zybo, nucleo, uno
        self.q = queue.Queue()
        zybo.q = self.q
        for r in (nucleo, uno):
            if r:
                r.q = self.q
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

        ttk.Label(left, text="받은 그림").pack(anchor="w")
        self.canvas = tk.Canvas(left, width=IMG * SCALE, height=IMG * SCALE, bg="black", highlightthickness=0)
        self.canvas.pack()
        self.photo = tk.PhotoImage(width=IMG, height=IMG)
        self.big = self.photo.zoom(SCALE)
        self.canvas_img = self.canvas.create_image(0, 0, anchor="nw", image=self.big)
        self.img_label = ttk.Label(left, text="그림 대기 중", font=("TkDefaultFont", 11, "bold"))
        self.img_label.pack(pady=4)
        # 스캔 지도 (Uno 스캐너 → LiFi → Zybo): G 줄이 오면 위 캔버스에 16x16 칸으로 그린다
        self.scan_label = ttk.Label(left, text="", font=("TkDefaultFont", 12, "bold"), foreground="#c00000")
        self.scan_label.pack()
        self.scan_saved_tag = None
        scanrow = ttk.Frame(left)
        scanrow.pack(pady=(2, 4))
        via = "Uno USB" if uno else "Nucleo" if nucleo else "포트 없음"
        ttk.Label(scanrow, text=f"스캔 ({via})").pack(side="left")
        for label, kind in [("1회", "once"), ("연속", "loop"), ("정지", "stop")]:
            ttk.Button(scanrow, text=label, command=lambda k=kind: self.scan_ctl(k)).pack(side="left", padx=1)

        # ---- 기준 그림(송신한 그림)과 비교 ----
        self.refs = lifi_ref.references()
        names = ["자동 (가장 비슷한 것)"] + [n for n, _ in self.refs]
        selrow = ttk.Frame(left)
        selrow.pack(fill="x")
        ttk.Label(selrow, text="기준 그림").pack(side="left")
        self.ref_var = tk.StringVar(value=names[0])
        cb = ttk.Combobox(selrow, textvariable=self.ref_var, values=names, state="readonly", width=24)
        cb.pack(side="left", padx=4)
        cb.bind("<<ComboboxSelected>>", lambda _e: self.update_compare())
        cmp_row = ttk.Frame(left)
        cmp_row.pack(pady=3)
        self.ref_canvas, self.ref_photo, self.ref_item = self._small_canvas(cmp_row, "보낸 그림 (기준)")
        self.diff_canvas, self.diff_photo, self.diff_item = self._small_canvas(cmp_row, "비교: 빨강 틀림 / 회색 못 받음")
        ttk.Label(left, text="프레임 0~15 (4줄씩): 회색 못 받음 / 초록 일치 / 빨강 틀림").pack(anchor="w")
        self.frame_strip = tk.Canvas(left, width=IMG * SCALE, height=22, bg="white", highlightthickness=0)
        self.frame_strip.pack()
        self.cmp_label = ttk.Label(left, text="", justify="left", font=("Courier", 10), foreground="#1f4e78")
        self.cmp_label.pack(anchor="w", pady=2)
        self.stat_label = ttk.Label(left, text="", justify="left", font=("Courier", 10))
        self.stat_label.pack(anchor="w")

        # ---- 수광 값 실시간 (Zybo M 줄, 0.1초마다) ----
        monrow = ttk.Frame(right)
        monrow.pack(fill="x")
        self.mon_label = ttk.Label(monrow, text="수광 값: M 줄 대기 중 (Zybo 새 BOOT.BIN 필요)",
                                   font=("Courier", 13, "bold"), foreground="#1f4e78")
        self.mon_label.pack(side="left")
        ttk.Button(monrow, text="0점 잡기 (가리고 누름)", command=self.mon_zero).pack(side="right", padx=2)
        self.mon_scale = tk.StringVar(value="자동")
        ttk.Combobox(monrow, textvariable=self.mon_scale, values=["자동", "0~4095"], state="readonly",
                     width=7).pack(side="right", padx=2)
        ttk.Label(monrow, text="세로축").pack(side="right")
        laserrow = ttk.Frame(right)
        laserrow.pack(fill="x", pady=(2, 0))
        ttk.Label(laserrow, text="레이저 시험 (Nucleo)").pack(side="left")
        for label, c in [("켜기", "laser on"), ("끄기", "laser off"), ("1 Hz", "laser 1"), ("5 Hz", "laser 5"),
                         ("50 Hz", "laser 50"), ("200 Hz", "laser 200"), ("데이터 송신", "laser data")]:
            ttk.Button(laserrow, text=label, command=lambda c=c: self.send(c)).pack(side="left", padx=1)
        self.laser_hz = ttk.Spinbox(laserrow, from_=1, to=253, width=5)
        self.laser_hz.set(10)
        self.laser_hz.pack(side="left", padx=(8, 1))
        ttk.Button(laserrow, text="Hz 깜빡임", command=lambda: self.send(f"laser {self.laser_hz.get()}")).pack(side="left")
        # 수광 극성: BPW34 TIA = 빛 많을수록 전압 위 (반전 끔), DM2007 등 모듈 AO/DO = 빛 많을수록 아래 (반전 켬)
        ttk.Button(laserrow, text="극성 반전 켬 (DM2007)", command=lambda: self.send("invert 1")).pack(side="left", padx=(8, 1))
        ttk.Button(laserrow, text="반전 끔 (BPW34)", command=lambda: self.send("invert 0")).pack(side="left")
        self.mon_canvas = tk.Canvas(right, height=150, bg="white")
        self.mon_canvas.pack(fill="x", pady=(2, 6))
        self.mon_hist = []
        self.mon_base = None
        # ---- 수중 거리 (깜빡임 폭 -> 거리, pc/depth_calib.py 로 보정) ----
        deprow = ttk.Frame(right)
        deprow.pack(fill="x", pady=(0, 4))
        ttk.Label(deprow, text="기준 거리(cm, 보정 기록용)").pack(side="left")
        self.depth_label = ttk.Entry(deprow, width=6)
        self.depth_label.pack(side="left", padx=2)
        ttk.Button(deprow, text="지움", command=lambda: self.depth_label.delete(0, "end")).pack(side="left")
        ttk.Button(deprow, text="보정 다시 읽기", command=self.load_depth_cal).pack(side="right", padx=2)
        ttk.Button(deprow, text="스캔 모드", command=self.open_scan).pack(side="right", padx=2)
        self.scan_win = None
        self.depth_out = ttk.Label(deprow, text="", font=("Courier", 13, "bold"), foreground="#d62728")
        self.depth_out.pack(side="left", padx=10)
        self.mon_csv_fp = open(os.path.join(logdir, f"mon_{stamp}.csv"), "w", newline="", encoding="utf-8")
        self.mon_csv = csv.writer(self.mon_csv_fp)
        self.mon_csv.writerow(["t", "lvl", "min", "max", "swing", "thr", "amp", "label_cm", "swing_1s", "est_cm"])
        self.mon_rows = 0
        self.depth_cal = None
        self.load_depth_cal(quiet=True)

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
        self.update_compare()
        root.after(30, self.poll)

    def _small_canvas(self, parent, title):
        f = ttk.Frame(parent)
        f.pack(side="left", padx=4)
        ttk.Label(f, text=title, font=("TkDefaultFont", 9)).pack()
        c = tk.Canvas(f, width=IMG * SCALE_S, height=IMG * SCALE_S, bg="black", highlightthickness=0)
        c.pack()
        ph = tk.PhotoImage(width=IMG, height=IMG)
        item = c.create_image(0, 0, anchor="nw", image=ph.zoom(SCALE_S))
        c.zoomed = None
        return c, ph, item

    @staticmethod
    def _bit(buf, x, y):
        return (buf[y * 8 + x // 8] >> (7 - x % 8)) & 1

    def current_ref(self):
        """선택된 기준 그림 (이름, 512 B). 자동이면 받은 줄에서 틀린 비트가 가장 적은 것."""
        name = self.ref_var.get()
        for n, d in self.refs:
            if n == name:
                return n, d
        rows = sorted(self.rows_seen)
        if not rows:
            return self.refs[0]

        def err(d):
            return sum(lifi_ref.bit_errors(self.img[r * 8:r * 8 + 8], d[r * 8:r * 8 + 8]) for r in rows)
        return min(self.refs, key=lambda nd: err(nd[1]))

    def update_compare(self):
        name, ref = self.current_ref()
        diff_rows, ref_rows = [], []
        frame_state = []
        bad_bits = 0
        good_rows = 0
        for y in range(IMG):
            seen = y in self.rows_seen
            rr, dr = [], []
            row_bad = 0
            for x in range(IMG):
                rb = self._bit(ref, x, y)
                rr.append("#ffffff" if rb else "#000000")
                if not seen:
                    dr.append("#555555")
                    continue
                gb = self._bit(self.img, x, y)
                if gb != rb:
                    row_bad += 1
                    dr.append("#ff2020")
                else:
                    dr.append("#a8e6a8" if rb else "#0f2f0f")
            ref_rows.append("{" + " ".join(rr) + "}")
            diff_rows.append("{" + " ".join(dr) + "}")
            if seen:
                bad_bits += row_bad
                good_rows += row_bad == 0
        for f in range(16):
            rows = range(f * 4, f * 4 + 4)
            if not all(r in self.rows_seen for r in rows):
                frame_state.append("#bbbbbb")
            elif any(lifi_ref.bit_errors(self.img[r * 8:r * 8 + 8], ref[r * 8:r * 8 + 8]) for r in rows):
                frame_state.append("#ff2020")
            else:
                frame_state.append("#2ca02c")
        self.ref_photo.put(" ".join(ref_rows), to=(0, 0))
        self.diff_photo.put(" ".join(diff_rows), to=(0, 0))
        for c, ph, item in ((self.ref_canvas, self.ref_photo, self.ref_item),
                            (self.diff_canvas, self.diff_photo, self.diff_item)):
            c.zoomed = ph.zoom(SCALE_S)
            c.itemconfig(item, image=c.zoomed)
        fs = self.frame_strip
        fs.delete("all")
        cw = IMG * SCALE / 16
        for f, col in enumerate(frame_state):
            fs.create_rectangle(f * cw + 1, 2, (f + 1) * cw - 1, 20, fill=col, outline="")
            fs.create_text(f * cw + cw / 2, 11, text=str(f), font=("Courier", 8))
        n_seen = len(self.rows_seen)
        bits = n_seen * IMG
        lost = [f for f, col in enumerate(frame_state) if col == "#bbbbbb"]
        wrong = [f for f, col in enumerate(frame_state) if col == "#ff2020"]
        self.cmp_label.config(text=(
            f"기준 {name}\n"
            f"받은 줄 {n_seen}/64   일치 줄 {good_rows}   틀린 비트 {bad_bits}"
            f" ({(bad_bits / bits * 100) if bits else 0:.2f} %)\n"
            f"못 받은 프레임 {lost if lost else '없음'}\n"
            f"틀린 프레임 {wrong if wrong else '없음'}"))

    # ------------------------------------------------------------ 입출력
    def send(self, text):
        self.append(f"> {text}")
        self.zybo.write(text)

    def scan_ctl(self, kind):
        """스캔 시작/연속/정지: Uno USB 가 열려 있으면 직접, 아니면 Nucleo → I2C → Uno."""
        if self.uno:
            c = {"once": "s", "loop": "L", "stop": "x"}[kind]
            self.append(f"> [uno] {c}")
            self.uno.write(c)
        elif self.nucleo:
            self.append(f"> [nucleo] scan {kind}")
            self.nucleo.write(f"scan {kind}")
        else:
            self.append("스캔 제어: --nucleo PORT 또는 --uno PORT 로 뷰어를 실행해야 한다")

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
        if getattr(self, "cmp_dirty", False):  # 줄이 여러 개 와도 비교는 한 번만 다시 그림
            self.cmp_dirty = False
            self.update_compare()
        self.root.after(30, self.poll)

    # ------------------------------------------------------------ 줄 처리
    def handle(self, src, line):
        if src == "U":
            self.append("[uno] " + line)
            return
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
        if kind == "G" and line[1:2] == " ":
            self.on_scan(line)
            return
        if kind == "K" and line[1:2] == " ":
            p = line.split()
            if len(p) >= 6:
                cls = int(p[2])
                txt = (f"AI 분류: {p[4]}  {p[3]} %  (Zybo CNN {p[5]} us)" if cls >= 0
                       else "AI 분류: 가중치 없음 (pc/scan_ml/export_weights.py → BOOT.BIN)")
                self.scan_label.config(text=txt)
                self.append(f"scan tag {p[1]}: {txt}")
            return
        if kind == "I" and line[1:2] == " ":
            self.canvas.delete("scan")
            self.scan_label.config(text="")
            self.img = bytearray(IMG * 8)
            self.rows_seen.clear()
            self.img_label.config(text=f"그림 tag={line[2:]} 받는 중")
            self.redraw_image()
            self.update_compare()
        elif kind == "R":
            r = parse_row(line)
            if r and 0 <= r[0] < IMG:
                row, data = r
                self.img[row * 8:(row + 1) * 8] = data
                self.rows_seen.add(row)
                self.draw_row(row)
                self.cmp_dirty = True
        elif kind == "D":
            p = line.split()
            if len(p) >= 3:
                self.img_label.config(text=f"그림 tag={p[1]} 완성: {p[2]} ms ({len(self.rows_seen)}/64 줄)")
        elif kind == "S":
            self.on_stats(parse_stats(line))
        elif kind == "M" and line[1:2] == " ":
            self.on_monitor(parse_stats(line))
        elif kind == "C" and line[1:2] == " ":
            self.cap_lines = [line]
        else:
            self.append(line[2:] if line.startswith("L ") else line)

    def on_scan(self, line):
        """G tag n_done hex768: 16x16 ADC (FFF = 아직 안 잰 칸) -> 캔버스에 색 칸, 완성되면 CSV 저장."""
        p = line.split()
        if len(p) < 4 or len(p[3]) < 768:
            return
        tag, done, hx = p[1], int(p[2]), p[3]
        vals = [int(hx[3 * i:3 * i + 3], 16) for i in range(256)]
        ok = [v for v in vals if v <= 1023]
        lo, hi = (min(ok), max(ok)) if ok else (0, 1)
        span = (hi - lo) or 1
        cs = IMG * SCALE / 16
        c = self.canvas
        c.delete("scan")
        for i, v in enumerate(vals):
            y, x = divmod(i, 16)
            fill = "#555555" if v > 1023 else lifi_scan._color((v - lo) / span)
            c.create_rectangle(x * cs, y * cs, (x + 1) * cs, (y + 1) * cs, fill=fill, outline="#222222", tags="scan")
            if cs >= 24 and v <= 1023:
                c.create_text(x * cs + cs / 2, y * cs + cs / 2, text=str(v), font=("TkDefaultFont", 7),
                              fill="white" if (v - lo) / span < 0.5 else "black", tags="scan")
        self.img_label.config(text=f"스캔 지도 tag={tag}  {done}/256 칸  ADC {lo}~{hi}")
        if done == 256 and self.scan_saved_tag != tag:
            self.scan_saved_tag = tag
            path = os.path.join(self.logdir, time.strftime("zscan_%Y%m%d_%H%M%S.csv"))
            with open(path, "w", encoding="utf-8") as fp:
                fp.write("Y/X," + ",".join(str(i) for i in range(16)) + "\n")
                for y in range(16):
                    fp.write(f"{y}," + ",".join(str(v) for v in vals[16 * y:16 * y + 16]) + "\n")
            self.append(f"scan map saved (LiFi 수신): {path}")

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

    # ------------------------------------------------------------ 수광 값 실시간
    def mon_zero(self):
        if self.mon_hist:
            last = self.mon_hist[-10:]
            self.mon_base = sum(m["lvl"] for m in last) / len(last)
            self.append(f"수광 0점 = {self.mon_base:.0f} (이 값을 빼서 변화량을 표시)")

    def on_monitor(self, m):
        if not m or "lvl" not in m:
            return
        self.mon_hist = (self.mon_hist + [m])[-300:]  # 30초
        lvl, lo, hi = m["lvl"], m.get("min", m["lvl"]), m.get("max", m["lvl"])
        swing = hi - lo
        txt = f"평균 {lvl:4d} ({lvl / 4095:.3f} V)  깜빡임 폭 {swing:4d}"
        if self.mon_base is not None:
            txt += f"  0점 대비 {lvl - self.mon_base:+.0f}"
        txt += "  → " + ("깜빡임 보임" if swing > 40 else "빛 있음, 깜빡임 없음" if lvl > (self.mon_base or 0) + 20 else "변화 없음")
        self.mon_label.config(text=txt)
        lab = self.depth_label.get().strip()
        if self.scan_win:
            self.scan_win.feed(swing)
        rec = f"기록 중 {lab} cm" if lab else ""
        sw = sorted(h.get("max", h["lvl"]) - h.get("min", h["lvl"]) for h in self.mon_hist[-10:])
        med = sw[len(sw) // 2]  # 1초 중앙값
        est = ""  # CSV est_cm: 추정 높이 (신호 없음/보정 없음이면 빈 칸)
        if self.depth_cal:
            det = self.depth_cal.get("detect")
            if det is not None and med < det:
                self.depth_out.config(text=f"신호 없음 (깜빡임 폭 {med} < {det:.0f})  {rec}")
            else:
                d, out = depth_calib.estimate(med, self.depth_cal)
                est = round(d, 2)
                rng = f"{self.depth_cal['d_min']:g}~{self.depth_cal['d_max']:g}"
                self.depth_out.config(text=f"추정 거리 {d:5.1f} cm  (폭 {med})" + (f" 보정 범위 {rng} 밖" if out else "")
                                      + f"  {rec}")
        else:
            self.depth_out.config(text=rec or "보정 없음 (depth_calib.py)")
        self.mon_csv.writerow([round(time.time(), 2), lvl, lo, hi, swing, m.get("thr", ""), m.get("amp", ""), lab,
                               med, est])
        self.mon_rows += 1
        if self.mon_rows % 10 == 0:  # 1초마다 flush
            self.mon_csv_fp_flush()
        self.draw_monitor()

    def mon_csv_fp_flush(self):
        try:
            self.mon_csv_fp.flush()
        except AttributeError:
            pass

    def open_scan(self):
        if self.scan_win:
            self.scan_win.win.lift()
        else:
            self.scan_win = lifi_scan.ScanWindow(self)

    def load_depth_cal(self, quiet=False):
        self.depth_cal = depth_calib.load()
        if not quiet:
            self.append("거리 보정 " + (f"읽음: swing = {self.depth_cal['k']:.0f}/(d+{self.depth_cal['d0']:.2f})^2"
                                     f" + {self.depth_cal['c']:.1f}" if self.depth_cal else "파일 없음 (pc/depth_calib.json)"))

    def draw_monitor(self):
        c = self.mon_canvas
        c.delete("all")
        w = max(c.winfo_width(), 400)
        h = int(c["height"])
        hist = self.mon_hist
        if self.mon_scale.get() == "자동":
            lo_v = min(m.get("min", m["lvl"]) for m in hist)
            hi_v = max(m.get("max", m["lvl"]) for m in hist)
            pad = max(5, (hi_v - lo_v) // 10)
            lo_v, hi_v = max(0, lo_v - pad), min(4095, hi_v + pad)
        else:
            lo_v, hi_v = 0, 4095
        span = max(hi_v - lo_v, 1)

        def y(v):
            return h - 4 - (h - 24) * (v - lo_v) / span

        def x(i):
            return w * i / 299.0
        if len(hist) >= 2:
            band = [(x(i), y(m.get("max", m["lvl"]))) for i, m in enumerate(hist)]
            band += [(x(i), y(m.get("min", m["lvl"]))) for i, m in reversed(list(enumerate(hist)))]
            c.create_polygon(*[v for p in band for v in p], fill="#e3d7f2", outline="")
            c.create_line(*[v for i, m in enumerate(hist) for v in (x(i), y(m.get("thr", 0)))], fill="#ff7f0e", dash=(4, 3))
            c.create_line(*[v for i, m in enumerate(hist) for v in (x(i), y(m["lvl"]))], fill="#1f77b4", width=2)
        if self.mon_base is not None and lo_v <= self.mon_base <= hi_v:
            c.create_line(0, y(self.mon_base), w, y(self.mon_base), fill="#888", dash=(2, 2))
        c.create_text(6, 9, anchor="w", font=("TkDefaultFont", 9),
                      text=f"파랑 평균  보라 띠 최소~최대(깜빡임)  주황 점선 thr  회색 0점   축 {lo_v}~{hi_v}  (최근 30초)")

    def draw_graph(self):
        g = self.graph
        g.delete("all")
        w = max(g.winfo_width(), 400)
        h = int(g["height"])
        for i, (key, color, label) in enumerate(self.GRAPH_KEYS):
            vals = [s.get(key, 0) for s in self.history]
            top = max(vals + [1])
            g.create_text(8 + (i % 3) * 210, 9 + (i // 3) * 15, anchor="w", fill=color,
                          font=("TkDefaultFont", 9), text=f"{label} (max {top})")
            if len(vals) < 2:
                continue
            pts = []
            for j, v in enumerate(vals):
                pts += [w * j / 119.0, h - 6 - (h - 44) * v / top]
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
    ap.add_argument("--uno", help="Uno USB 포트 (선택, 스캔 버튼을 Uno 에 직접 보냄)")
    ap.add_argument("--replay", help="session_*.log 또는 Zybo 출력 기록 파일")
    ap.add_argument("--logdir", default=os.path.join(HERE, "logs"))
    a = ap.parse_args()
    if not (a.zybo or a.replay):
        ap.error("--zybo PORT 또는 --replay FILE 이 필요하다")
    q = queue.Queue()
    zybo = Reader(q, "Z", a.zybo, a.zybo_baud, replay=a.replay)
    nucleo = Reader(q, "N", a.nucleo, 115200) if a.nucleo else None
    uno = Reader(q, "U", a.uno, 115200) if a.uno else None
    root = tk.Tk()
    Viewer(root, zybo, nucleo, a.logdir, uno)
    zybo.start()
    for r in (nucleo, uno):
        if r:
            r.start()
    root.mainloop()


if __name__ == "__main__":
    main()
