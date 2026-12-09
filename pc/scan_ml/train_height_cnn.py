#!/usr/bin/env python3
"""Zybo 높이 CNN 학습 -> zybo/sw/src/height_cnn_weights.h

    python pc/scan_ml/train_height_cnn.py --data <폴더> --out model_h --check

데이터: <폴더> 안(하위 폴더 포함)의 .npz 파일 하나 = 스캔 한 장
    adc        [16,16] 정수 0..1023   Uno 가 칸마다 잰 값 (USB X,Y,ADC 줄 또는 뷰어 zmap_*.csv 의 adc)
    height_cm  [16,16] 실수           그 칸의 실제 높이 cm, 모르는 칸은 NaN  ("height" 이름도 받음)
파일 하나가 한 묶음이다: 검증은 파일 단위로 떼어 낸 스캔으로 한다 (같은 스캔의 칸이 학습·검증에 섞이지 않음).

입력은 Zybo height_cnn.c 와 같다: 칸 (x, y) 중심 5x5, 채널 0 = ADC/1023 (잰 칸만), 채널 1 = 잰 칸 1.
Zybo 는 측정이 오는 즉시 추론하므로, 스캔 순서(뱀 모양)에서 아직 안 잰 칸을 가린 입력으로도 학습한다.
모델: Conv 2->8 -> ReLU -> Conv 8->8 -> ReLU -> Flatten 200 -> Linear 1 (높이 cm)
--check: height_cnn.c 를 호스트에서 컴파일해 PyTorch 와 같은 값을 내는지 확인 (계산 일치 확인, 정확도 아님).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SRC = ROOT / "zybo" / "sw" / "src"
OUT_H = SRC / "height_cnn_weights.h"
G, R = 16, 2


def serpentine_order():
    """Uno 스캔 순서: 짝수 행 왼→오, 홀수 행 오→왼. order[y][x] = 몇 번째로 재는지."""
    o = np.zeros((G, G), int)
    k = 0
    for y in range(G):
        for i in range(G):
            x = i if y % 2 == 0 else G - 1 - i
            o[y, x] = k
            k += 1
    return o


ORDER = serpentine_order()


def patch(adc, measured, x, y):
    """Zybo height_cnn_cell() 과 같은 입력 [2,5,5]."""
    p = np.zeros((2, 5, 5), np.float32)
    for dy in range(5):
        for dx in range(5):
            yy, xx = y + dy - R, x + dx - R
            if 0 <= yy < G and 0 <= xx < G and measured[yy, xx]:
                p[0, dy, dx] = adc[yy, xx] / 1023.0
                p[1, dy, dx] = 1.0
    return p


def load(folder: Path):
    files = sorted(folder.rglob("*.npz"))
    if not files:
        raise SystemExit(f"{folder} 아래에 .npz 가 없다 (adc[16,16] + height_cm[16,16])")
    scans = []
    for f in files:
        with np.load(f, allow_pickle=False) as z:
            if "adc" not in z.files or not ({"height_cm", "height"} & set(z.files)):
                raise SystemExit(f"{f}: adc 와 height_cm 이 있어야 한다 (있는 키: {z.files})")
            adc = np.asarray(z["adc"])
            h = np.asarray(z["height_cm"] if "height_cm" in z.files else z["height"], np.float32)
        if adc.shape != (G, G) or h.shape != (G, G) or adc.min() < 0 or adc.max() > 1023:
            raise SystemExit(f"{f}: adc/height 모양은 16x16, adc 는 0..1023")
        scans.append((f.name, adc.astype(np.int64), h))
    return scans


def samples(scan):
    """칸마다 (전부 잰 입력) + (스캔 중: 이 칸까지 잰 입력) 두 가지."""
    _, adc, h = scan
    X, Y = [], []
    full = np.ones((G, G), bool)
    for y in range(G):
        for x in range(G):
            if np.isnan(h[y, x]):
                continue
            for meas in (full, ORDER <= ORDER[y, x]):
                X.append(patch(adc, meas, x, y))
                Y.append(h[y, x])
    return np.array(X, np.float32), np.array(Y, np.float32)


def build_model():
    import torch.nn as nn
    return nn.Sequential(nn.Conv2d(2, 8, 3, padding=1), nn.ReLU(), nn.Conv2d(8, 8, 3, padding=1), nn.ReLU(),
                         nn.Flatten(), nn.Linear(200, 1))


def train(scans, epochs, seed):
    import torch
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    idx = rng.permutation(len(scans))
    n_val = max(1, len(scans) // 5) if len(scans) >= 3 else 0
    val, tr = [scans[i] for i in idx[:n_val]], [scans[i] for i in idx[n_val:]]
    Xt, Yt = map(np.concatenate, zip(*[samples(s) for s in tr]))
    model = build_model()
    opt = torch.optim.Adam(model.parameters(), lr=3e-3)
    xt, yt = torch.from_numpy(Xt), torch.from_numpy(Yt)[:, None]
    for ep in range(epochs):
        perm = torch.randperm(len(xt))
        for i in range(0, len(xt), 256):
            b = perm[i:i + 256]
            loss = torch.nn.functional.smooth_l1_loss(model(xt[b]), yt[b])
            opt.zero_grad()
            loss.backward()
            opt.step()
    model.eval()
    metrics = {"train_scans": [s[0] for s in tr], "val_scans": [s[0] for s in val], "train_samples": int(len(Xt))}
    with torch.no_grad():
        metrics["train_mae_cm"] = float((model(xt) - yt).abs().mean())
        if val:
            Xv, Yv = map(np.concatenate, zip(*[samples(s) for s in val]))
            metrics["val_mae_cm"] = float((model(torch.from_numpy(Xv))[:, 0] - torch.from_numpy(Yv)).abs().mean())
    hs = np.concatenate([s[2][~np.isnan(s[2])] for s in scans])
    metrics["height_min_cm"], metrics["height_max_cm"] = float(hs.min()), float(hs.max())
    return model, metrics


def c_float(x):
    t = f"{float(x):.9g}"
    return (t + ".0" if not any(c in t for c in ".en") else t) + "f"


def c_array(a):
    if a.ndim == 1:
        return "{" + ", ".join(c_float(v) for v in a) + "}"
    return "{" + ",\n ".join(c_array(v) for v in a) + "}"


def write_header(model, metrics, path: Path, src: str):
    w = {k: v.detach().numpy().astype(np.float32) for k, v in model.state_dict().items()}
    lines = [
        "/* height_cnn_weights.h - generated by pc/scan_ml/train_height_cnn.py, do not edit",
        f" * source: {src}",
        f" * train MAE {metrics['train_mae_cm']:.2f} cm"
        + (f", held-out scans MAE {metrics['val_mae_cm']:.2f} cm" if "val_mae_cm" in metrics else ", no held-out scans"),
        " */",
        "#ifndef HEIGHT_CNN_WEIGHTS_H",
        "#define HEIGHT_CNN_WEIGHTS_H",
        "#define HEIGHT_CNN_TRAINED 1",
        f"#define HEIGHT_CNN_HMIN {c_float(metrics['height_min_cm'])}",
        f"#define HEIGHT_CNN_HMAX {c_float(metrics['height_max_cm'])}",
        f"static const float hcnn_c1_w[8][2][3][3] = {c_array(w['0.weight'])};",
        f"static const float hcnn_c1_b[8] = {c_array(w['0.bias'])};",
        f"static const float hcnn_c2_w[8][8][3][3] = {c_array(w['2.weight'])};",
        f"static const float hcnn_c2_b[8] = {c_array(w['2.bias'])};",
        f"static const float hcnn_fc_w[200] = {c_array(w['5.weight'][0])};",
        f"static const float hcnn_fc_b = {c_float(w['5.bias'][0])};",
        "#endif",
        "",
    ]
    path.write_text("\n".join(lines), encoding="ascii")


def check_c(model, header: Path, n=20) -> float:
    """height_cnn.c 를 호스트에서 컴파일해 무작위 지도의 칸 높이를 PyTorch 와 비교. 반환: 최대 차이 cm."""
    import torch
    rng = np.random.default_rng(0)
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        (t / "height_cnn_weights.h").write_text(header.read_text(encoding="ascii"), encoding="ascii")
        for f in ("height_cnn.c", "height_cnn.h"):
            (t / f).write_bytes((SRC / f).read_bytes())
        cases, body = [], []
        for k in range(n):
            adc = rng.integers(0, 1024, (G, G))
            meas = rng.random((G, G)) < 0.7
            x, y = int(rng.integers(0, G)), int(rng.integers(0, G))
            meas[y, x] = True
            cases.append((adc, meas, x, y))
            vals = ",".join(str(int(v) if m else 65535) for v, m in zip(adc.ravel(), meas.ravel()))
            body.append(f"{{ static const uint16_t v[256]={{{vals}}}; for(int i=0;i<256;i++) a[i/16][i%16]=v[i];"
                        f" float h=0; int r=height_cnn_cell(a,{x},{y},&h); printf(\"%d %.6f\\n\", r, h); }}")
        (t / "t.c").write_text('#include <stdio.h>\n#include "height_cnn.h"\nint main(void){ static uint16_t a[16][16];\n'
                               + "\n".join(body) + "\nreturn 0; }\n", encoding="ascii")
        subprocess.run([os.environ.get("CC", "cc"), "-std=c99", "-O1", f"-I{t}", str(t / "height_cnn.c"), str(t / "t.c"),
                        "-o", str(t / "t")], check=True)
        out = subprocess.run([str(t / "t")], check=True, capture_output=True, text=True).stdout.split("\n")
    worst = 0.0
    with torch.no_grad():
        for (adc, meas, x, y), line in zip(cases, out):
            r, hc = line.split()
            ref = float(model(torch.from_numpy(patch(adc, meas, x, y)[None]))[0, 0])
            worst = max(worst, abs(float(hc) - ref))
            assert r == "0", "C 가 가중치 없음으로 답했다"
    return worst


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", type=Path, required=True, help=".npz 폴더 (adc + height_cm)")
    ap.add_argument("--out", type=Path, default=Path("model_h"), help="model_h/height_cnn.pt, metrics.json")
    ap.add_argument("--header", type=Path, default=OUT_H)
    ap.add_argument("--epochs", type=int, default=60)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    import torch
    scans = load(a.data)
    model, metrics = train(scans, a.epochs, a.seed)
    a.out.mkdir(parents=True, exist_ok=True)
    torch.save(model.state_dict(), a.out / "height_cnn.pt")
    (a.out / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"스캔 {len(scans)}장 (검증용으로 뗀 스캔 {len(metrics['val_scans'])}장), 학습 칸 샘플 {metrics['train_samples']}")
    print(f"학습 MAE {metrics['train_mae_cm']:.2f} cm" + (f", 검증 스캔 MAE {metrics['val_mae_cm']:.2f} cm"
                                                         if "val_mae_cm" in metrics else ", 검증 스캔 없음 (3장 이상 필요)"))
    write_header(model, metrics, a.header, str(a.data))
    print(f"저장: {a.header}")
    if a.check:
        worst = check_c(model, a.header)
        print(f"C vs PyTorch 최대 차이 {worst:.2e} cm -> {'일치' if worst < 1e-3 else '불일치 확인 필요'}")
        if worst >= 1e-3:
            return 1
    print("다음: Windows XSCT 창에서  source C:/work/PRJ3/zybo/vitis/build_sw.tcl  -> BOOT.BIN 을 SD 에 복사")
    return 0


if __name__ == "__main__":
    sys.exit(main())
