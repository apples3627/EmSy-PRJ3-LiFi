# 측정 흐름 → Zybo 높이 CNN → 높이 지도 (PC · HDMI)

Uno가 서보로 레이저를 움직이며 칸마다 반사(ADC)를 잰다. Uno는 지도를 만들지 않고, 잰 값을 **칸마다 그대로** Nucleo로 넘긴다. Nucleo는 그 기록을 레이저 광통신(LiFi)으로 Zybo에 보낸다. Zybo PS(FreeRTOS)는 기록이 오는 즉시 CNN으로 그 칸의 **높이**를 추정해 16×16 높이 지도를 채우고, PC 뷰어와 HDMI 모니터에 보여 준다.

```
Uno (서보 2 + 레이저 D8 + DM2007 A0)  칸 1개 잼 → 기록 (x, y, ADC)
   --SPI--> Nucleo --레이저 LiFi (기록 0~7개 / 프레임)--> Zybo PL 복호 --> PS Height 태스크
                                                          칸 ADC 저장 → 높이 CNN (그 칸 + 반지름 2 안 칸 다시 추정)
                                                          ├─ PC 뷰어 (Q / P / U 줄)
                                                          └─ HDMI 640×480 (PL hdmi_scan_out, 높이 색 지도)
```

## 1. 구성

| 보드 | 파일 | 하는 일 |
|---|---|---|
| Uno | `uno/lifi_scan_uno/` (`.ino`, `lifi_link_slave.h`) | 칸을 잴 때마다 기록 4 B(x\|y<<4, ADC lo, ADC hi, 스캔 번호)를 링 버퍼(64개)에 넣음. SPI로 Nucleo가 요청한 순번부터 최대 7개를 줌. 읽어도 지워지지 않아 다시 읽으면 같은 기록이 온다 |
| Nucleo | `nucleo/src/main.c`, `common/lifi_proto.h` | Uno가 측정 Uno(첫 바이트 0x5C)면 그림 종류 `LIFI_KIND_MEAS`(2)로 보냄. 새 기록이 없으면 40 ms 간격으로 최대 0.5초 기다린 뒤 빈 프레임(링크 유지). SPI가 계속 실패하면 기록 없는 프레임 (값을 만들지 않음) |
| Zybo PS | `zybo/sw/src/main.c`, `height_cnn.c/.h`, `height_cnn_weights.h` | 기록마다 Height 태스크가 높이 추정 → `P`/`U`/`Q` 줄 + HDMI 칸 색 |
| Zybo PL | `zybo/rtl/hdmi_scan_out.v` 등 | 바뀌지 않음 (HDMI 칸 색·상자·막대 레지스터를 그대로 씀) |
| PC | `pc/lifi_viewer.py`, `pc/scan_ml/train_height_cnn.py` | 높이/ADC 지도, 측정 기록 CSV, 높이 CNN 학습과 가중치 헤더 만들기 |

## 2. 기록과 프레임 형식

| 항목 | 형식 |
|---|---|
| 기록 순번 n | Uno가 켜진 뒤 잰 칸의 순서 (16비트) |
| SPI 조각 35 B (Uno → Nucleo) | `0x5C` \| count \| 페이로드 32 B \| 합(1~33) |
| SPI MOSI (Nucleo → Uno) | 0번 = `0x80 \| (n & 0x7F)`: 이 순번부터 (링 안의 가장 최근 n). 1번 이후 = 스캔·서보·범위 명령 (이전과 같음) |
| 페이로드 32 B (그대로 LiFi 프레임) | first_n(LE 16) \| count 0~7 \| boot \| 기록 7개 × 4 B (안 쓴 칸 0xFF) |
| boot | Uno EEPROM 부팅 횟수 (주소 40). 바뀌면 Zybo가 n 중복 판정을 처음부터 다시 한다 (재부팅 뒤 n이 0부터) |
| 스캔 번호 | 기록마다 들어 있음. 바뀌면 Zybo가 높이 지도를 비운다 |

Nucleo는 받은 조각의 first_n + count를 다음 요청 순번으로 쓴다. 읽기에 실패하면 같은 순번으로 다시 읽는다(Uno는 읽어도 지우지 않음). Zybo는 순번이 지난 기록보다 크지 않으면 중복으로 버린다. 이 규칙은 SPI 실패 20 %, Uno 재부팅을 넣은 Python 모의 시험에서 기록을 빠뜨리거나 두 번 쓰지 않았다.

## 3. 높이 CNN (Zybo PS)

| 항목 | 내용 |
|---|---|
| 입력 | 칸 (x, y) 중심 5×5, 채널 0 = ADC/1023 (잰 칸만), 채널 1 = 잰 칸이면 1 (지도 밖·안 잰 칸 0) |
| 구조 | Conv 2→8 3×3 → ReLU → Conv 8→8 3×3 → ReLU → Flatten 200 → Linear 1 (높이 cm) |
| 추론 시점 | 기록이 올 때마다: 새 칸과 반지름 2 안의 잰 칸(그 칸들의 5×5 입력에 새 칸이 들어가므로)을 다시 추정 |
| 계산량 | 칸당 곱셈 약 1만 8천 회, 기록 1개에 최대 25칸 (예상 수 ms 이하, 실제는 `P` 줄 µs로 확인) |
| 가중치 없음 | `height_cnn_weights.h`가 자리 표시이면 높이를 만들지 않는다: `P ... -`, HDMI는 받은 ADC를 그림, 상자 회색 |

### 3.1 학습 → 가중치 넣기

| 순서 | 명령 | 결과 |
|---|---|---|
| 1 | 데이터 준비: 스캔 한 장 = `.npz` 하나 (`adc[16,16]` 0~1023, `height_cm[16,16]` 실제 높이, 모르는 칸 NaN) | 폴더 하나에 모음 |
| 2 | `python3 pc/scan_ml/train_height_cnn.py --data <폴더> --out model_h --check` | `model_h/height_cnn.pt`, `metrics.json`, `zybo/sw/src/height_cnn_weights.h` 덮어씀 |
| 3 | Windows XSCT: `source C:/work/PRJ3/zybo/vitis/build_sw.tcl` → BOOT.BIN → SD | PL은 다시 빌드할 필요 없음 |

학습 샘플은 칸마다 두 가지다: 모든 칸을 잰 입력, 그리고 스캔 순서(뱀 모양)에서 그 칸까지만 잰 입력(실시간 추론 때 실제로 들어오는 모양). 검증은 파일(스캔) 단위로 떼어 낸 스캔의 평균 절대 오차(cm)로 낸다. `--check`는 C 코드와 PyTorch가 같은 값을 내는지 확인할 뿐 정확도 확인이 아니다.

## 4. 배선 (Uno 스캐너)

| Uno 핀 | 연결 | 비고 |
|---|---|---|
| D5 (PD5) | 서보 A 신호 (가로) | 서보 전원은 별도 5 V 권장, GND 공통 |
| D6 (PD6) | 서보 B 신호 (세로) | |
| D8 (PB0) | 스캔용 레이저 S | LiFi 레이저(Nucleo PA8)와 다른 레이저 |
| A0 (PC0) | DM2007 AO | AVcc 5 V 기준 ADC |
| D2 | 버튼 → GND | 내부 풀업, 누르면 스캔 1회 / 연속 스캔 중이면 멈춤 |
| D10 / D11 / D12 / D13 | Nucleo PB12 / PB15 / PB14 / PB13 | SPI (필수) |
| A4 / A5 | Nucleo PB9 / PB8 | 선택. 없으면 Uno 내부 풀업이 선을 붙잡아 둔다 |

HDMI는 Zybo **HDMI TX** 단자(J11)에 모니터를 꽂는다.

## 5. 실행 순서

| 순서 | 할 일 | 확인 |
|---|---|---|
| 1 | Uno: `uno/lifi_scan_uno/lifi_scan_uno.ino` 업로드 | USB 115200: `boot: ...`, `n` 명령의 `records=` |
| 2 | Nucleo: `make && ./flash.sh` | `src: Uno source = measurement stream (lifi_scan_uno) via SPI only` |
| 3 | Zybo: XSCT `build_sw.tcl` → BOOT.BIN (PL이 이미 HDMI 포함이면 PS만) | `L height CNN: ...`, `L HDMI out ready` |
| 4 | PC: `python3 pc/lifi_viewer.py` (Zybo만 연결, 포트 자동) → **스캔 1회 / 연속** | 칸을 잴 때마다 `P` 줄, 지도가 한 칸씩 채워짐 |

스캔 한 장은 256칸 × 100 ms ≈ 26초다. 기록은 측정 직후 Nucleo가 가져가므로, 광통신 링크가 유지되면 지도는 측정과 거의 같이 채워진다 (예상: 프레임 1개 시간 + 0.04초 이내 지연).

### 5.1 PC에서 스캔 제어 (PC에는 Zybo만)

```
PC 뷰어 --USB-UART--> Zybo 콘솔 "scan once|loop|stop", "range A0 A1 B0 B1", "servo A B", "linktest"
        --PL AXI UART-lite--> Nucleo --SPI MOSI--> Uno
```

명령은 UART 선으로 가므로 레이저 링크가 끊겨도 전달된다. `scan once`/`loop`를 보내면 Zybo는 다음 기록에서 높이 지도를 비운다.

## 6. 출력 줄과 명령

| 줄 / 명령 | 형식 | 의미 |
|---|---|---|
| `Q` | `Q seq` | 새 스캔 (스캔 번호 바뀜 또는 PC 스캔 명령) → 지도 비움 |
| `P` | `P n x y adc h_mm us` | 측정 1건. `h_mm` = Zybo CNN 높이(mm), 가중치가 없으면 `-`. `us` = 이 기록의 추론 시간(주변 칸 포함) |
| `U` | `U x y h_mm` | 새 측정 때문에 다시 추정한 주변 칸 높이 |
| `S ... meas_drop=` | 1초 통계 | `meas_drop` = Zybo 기록 큐가 차서 버린 수 (0이어야 정상) |
| `hdmi on` / `off` / `bar` | 뷰어 입력창 | HDMI 켬 / 검정 / 색 막대 시험 화면 |
| `linktest` | 뷰어 "연결 점검" | UART Zybo↔Nucleo PING/PONG + Nucleo가 Uno SPI 16조각 읽기 (`measurement Uno 0x5C`) |
| `range A0 A1 B0 B1` | 뷰어 "스캔 범위" | 스캔 범위(도), 다음 스캔부터 |
| `servo A B` | Zybo 콘솔 | Uno D5·D6 각도 (천천히 이동) |
| `scan once` / `loop` / `stop` | 뷰어 스캔 버튼 | Uno 스캔 1회 / 연속 / 정지 |

Uno USB 시리얼은 이전과 같다(`X,Y,ADC,Measure_us` 줄, `s`/`l`/`L`/`x`/`w`/`n` 등). 스캔이 끝나면 최솟값·최댓값 통계를 찍는다(지도 표는 Uno에 지도가 없어 찍지 않는다).

## 7. PC 뷰어

| 위치 | 내용 |
|---|---|
| 왼쪽 위 | 16×16 지도: **높이 (CNN)** 또는 **ADC**, "부드럽게"(칸 색 이중 선형 보간만) 또는 "격자·숫자"(높이 cm / ADC). 색 = 지금 있는 값의 최솟값~최댓값, 회색 = 값 없음. 높이가 하나도 없으면(가중치 없음) ADC를 대신 그리고 그렇게 적는다 |
| 왼쪽 가운데 | 스캔 1회 / 연속 / 정지, 스캔 범위 |
| 왼쪽 아래 | 높이 CNN 상태 (마지막 칸 높이·추론 µs, 가중치 없으면 "높이 모델 없음"), HDMI 상태, 최근 측정 목록, 연결 점검, 링크 통계 |
| 오른쪽 | 수광 값, 레이저 시험, 그래프, 로그, 명령 입력 |

기록: `logs/height_*.csv` (P/U 줄마다 한 행), 256칸이 다 차면 `logs/zmap_*.csv` (ADC 표 + 높이 표).

## 8. HDMI 화면 (640×480, 60 Hz, PL 변경 없음)

| 위치 | 내용 |
|---|---|
| 왼쪽 448×448 | 16×16 지도: 가중치가 있으면 높이(학습 데이터의 최소~최대 높이를 색 범위로), 없으면 받은 ADC(최솟값~최댓값). 회색 = 안 잰 칸 |
| 오른쪽 위 128×128 | 그림 모드(그림 Uno)일 때 64×64 그림 |
| 오른쪽 가운데 상자 | 초록 = 높이 CNN 동작, 회색 = 가중치 없음 |
| 오른쪽 아래 막대 | 받은 칸 수 / 256 |

화면이 안 나오면: `hdmi bar` → 색 막대 확인, 로그 `monitor connected`, 모니터 입력 소스. 픽셀 클럭이 25.0 MHz(표준 25.175 MHz)라 일부 모니터는 받지 못할 수 있다.

## 9. 검증 범위

| 항목 | 방법 | 결과 |
|---|---|---|
| Uno 빌드 | arduino-cli `arduino:avr:uno` | 플래시 71 %, 전역 RAM 639 B (31 %) |
| Nucleo 빌드 | `make` | 경고·오류 없음 |
| Zybo PS 문법 | 호스트 clang + Xilinx 헤더 대체, HDMI 있음·없음 | 경고·오류 없음 |
| 기록 순번 규칙 | Python 모의 (Uno 링·Nucleo 요청·Zybo 중복 판정, SPI 실패 20 %, 재부팅) | 빠짐·중복 없음 |
| 높이 CNN C = PyTorch | `train_height_cnn.py --check` (시험용 무작위 데이터·가중치) | 최대 차이 5×10⁻⁶ cm (계산 일치 확인, 정확도 아님) |
| 뷰어 | 가짜 `Q`/`P`/`U` 로그 `--replay` | 지도 채움, 256칸 저장, 가중치 없을 때 ADC 표시와 안내 |
| **미검증** | 보드 3개 연동, 실제 높이 데이터 학습·정확도, Zybo 실기 추론 시간 | 보드와 데이터로 확인 필요 |
