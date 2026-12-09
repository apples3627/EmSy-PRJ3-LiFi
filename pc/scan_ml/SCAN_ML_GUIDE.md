# 높이 CNN 학습 데이터와 학습

Zybo는 Uno가 칸마다 보낸 ADC로 그 칸의 높이를 CNN으로 추정한다 ([docs/SCAN_HDMI.md](../../docs/SCAN_HDMI.md) 3절). 이 폴더의 스크립트로 학습하고 Zybo용 가중치 헤더를 만든다.

| 파일 | 하는 일 |
|---|---|
| `capture_scans.py` | Uno USB 시리얼의 `X,Y,ADC,Measure_us` 줄을 받아 스캔 한 장을 `.npz`(`adc[16,16]`)로 저장 |
| `train_height_cnn.py` | `adc` + `height_cm` `.npz` 폴더로 학습 → `zybo/sw/src/height_cnn_weights.h` |

## 1. 데이터 형식

스캔 한 장 = `.npz` 하나.

| 키 | 모양 | 내용 |
|---|---|---|
| `adc` | 16×16 정수 0~1023 | Uno가 잰 값 (USB 줄, 또는 뷰어 `logs/zmap_*.csv`의 ADC 표) |
| `height_cm` | 16×16 실수 | 그 칸의 실제 높이 cm. 모르는 칸은 NaN |

`capture_scans.py`로 모은 파일에는 `adc`만 있다. 실제 높이(자로 잰 값, 높이를 아는 블록 배치 등)를 `height_cm`으로 넣어 같은 파일로 저장한다.

```python
import numpy as np
z = dict(np.load("scan_dataset/xxx.npz"))
z["height_cm"] = my_height_map          # 16x16, 모르는 칸 np.nan
np.savez("height_data/xxx.npz", **z)
```

수집:

```bash
python3 -m pip install numpy pyserial torch
python3 capture_scans.py --port /dev/cu.usbmodemXXXX --label block --group setup_01 --count 5
```

## 2. 학습과 가중치 넣기

```bash
python3 train_height_cnn.py --data height_data --out model_h --check
```

- 검증: 스캔(파일) 단위로 떼어 낸 스캔의 평균 절대 오차(cm)를 출력하고 `model_h/metrics.json`에 남긴다. 스캔이 3장 미만이면 검증 스캔이 없다.
- 학습 샘플: 칸마다 "모든 칸을 잰 입력"과 "스캔 순서상 그 칸까지만 잰 입력" 두 가지 (Zybo는 측정이 오는 즉시 추론하므로).
- `--check`: C 코드(`height_cnn.c`)를 호스트에서 컴파일해 PyTorch와 같은 값을 내는지 확인한다. 정확도 확인이 아니다.
- 그다음 Windows XSCT에서 `source C:/work/PRJ3/zybo/vitis/build_sw.tcl` → BOOT.BIN을 SD에 복사한다 (PL은 다시 만들 필요 없음).
