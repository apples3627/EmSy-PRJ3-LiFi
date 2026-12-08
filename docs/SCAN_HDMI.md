# 스캔 지도 전송 · Zybo AI 분류 · HDMI 출력

Uno가 서보로 레이저를 움직여 16×16 반사 지도를 잰다. 이 지도를 Nucleo가 레이저 광통신(LiFi)으로 Zybo에 보낸다. Zybo PS(FreeRTOS)는 CNN으로 지도를 분류하고, 결과를 PC 뷰어와 HDMI 모니터에 보여 준다. 스캐너 코드는 `EMB/arduino/register_freertos`(레지스터 드라이버, FreeRTOS 단일 앱 태스크)를 그대로 가져와 Nucleo 연결만 덧붙였다.

```
Uno (서보 2 + 레이저 D8 + DM2007 A0) --SPI/I2C--> Nucleo --레이저 LiFi--> Zybo PL 복호 --> PS: 지도 조립 → CNN
                                                                                      ├─ PC 뷰어 (G·K 줄)
                                                                                      └─ HDMI 640×480 (PL hdmi_scan_out)
```

## 1. 무엇이 바뀌었나

| 보드 | 파일 | 내용 |
|---|---|---|
| Uno | `uno/lifi_scan_uno/` (`.ino`, `register_freertos.h`, `lifi_link_slave.h`) | 참고 스케치 + SPI 슬레이브(35 B 조각 = 지도 1행) + I2C 0x42 상태. `l` 연속 스캔, D2 버튼 1회 스캔 |
| Nucleo | `nucleo/src/main.c`, `common/lifi_proto.h` | I2C 상태 `st[1]` bit7로 스캐너 인식 → 그림마다 `LINK_IMG_KIND`(0x31)로 종류 알림. 전송 경로는 그대로 (512 B = 16 프레임) |
| Zybo PS | `zybo/sw/src/main.c`, `scan_cnn.c/.h`, `scan_cnn_weights.h` | 지도 조립, `G` 줄 출력, ScanAI 태스크(CNN 추론 → `K` 줄), HDMI 메모리 갱신, `hdmi` 명령 |
| Zybo PL | `zybo/rtl/hdmi_scan_out.v`, `vivado/build_hw.tcl`, `constraints/zybo_z7_lifi.xdc` | HDMI TX(자체 MMCM 25/125 MHz, TMDS 인코더, OSERDES 10:1), AXI 주소 0x43C1_0000 |
| PC | `pc/lifi_viewer.py`, `pc/scan_ml/` | 뷰어가 `G`(지도)·`K`(분류) 표시, 지도 완성 시 `logs/zscan_*.csv`. 학습·가중치 변환 스크립트 |

## 2. 배선 (Uno 스캐너)

| Uno 핀 | 연결 | 비고 |
|---|---|---|
| D5 (PD5) | 서보 A 신호 (가로) | 서보 전원은 별도 5 V 권장, GND 공통 |
| D6 (PD6) | 서보 B 신호 (세로) | |
| D8 (PB0) | 스캔용 레이저 S | LiFi 레이저(Nucleo PA8)와 다른 레이저 |
| A0 (PC0) | DM2007 AO | AVcc 5 V 기준 ADC |
| D2 | 버튼 → GND | 내부 풀업, 누르면 스캔 1회 / 연속 스캔 중이면 멈춤 |
| D10 / D11 / D12 / D13 | Nucleo PB12 / PB15 / PB14 / PB13 | 기존 SPI 배선 그대로 |
| A4 / A5 | Nucleo PB9 / PB8 | 기존 I2C 배선 그대로 (4.7 kΩ → 5 V) |

이전 스케치(`lifi_uno`)의 D7 상태 LED는 쓰지 않는다. HDMI는 Zybo **HDMI TX** 단자(J11)에 모니터를 꽂으면 된다.

## 3. 실행 순서

| 순서 | 할 일 | 확인 |
|---|---|---|
| 1 | Uno: Arduino IDE로 `uno/lifi_scan_uno/lifi_scan_uno.ino` 업로드 | 시리얼 모니터 115200, `h` 도움말 |
| 2 | Zybo: RTL이 바뀌었으므로 **Vivado `build_hw.tcl` → XSCT `build_sw.tcl`** → BOOT.BIN | 부팅 로그 `L HDMI out ready`, `L scan CNN: ...` |
| 3 | Nucleo: `make && ./flash.sh` | Nucleo 로그 `src: Uno source = 16x16 scan map` |
| 4 | 뷰어 실행 후, Uno 시리얼 모니터에서 `s`(1회) 또는 `l`(연속), 또는 D2 버튼 | 뷰어 왼쪽 캔버스에 16×16 칸이 채워짐, HDMI 왼쪽 큰 격자 |
| 5 | 지도가 256칸 다 차면 | 뷰어 `AI 분류: …`, HDMI 오른쪽 분류 색 상자 + 확신도 막대 |

전송 시간 (예상): 지도 한 장 = 16 프레임. 500 bps에서 약 10초, 2000 bps에서 약 3초. 스캔 한 장(256칸 × 100 ms)은 약 26초이다. 그래서 스캔하는 동안 몇 번에 나눠 보내며, 아직 안 잰 칸은 회색으로 나온다.

## 4. AI 가중치 (학습 → 업로드)

| 순서 | 명령 (PC, `pc/scan_ml/`) | 결과 |
|---|---|---|
| 1 | `python3 capture_scans.py --port <Uno 포트> --label empty --group setup_01 --count 5` | `scan_dataset/*.npz` (라벨·배치별로 반복, 라벨당 그룹 3개 이상) |
| 2 | `python3 train_cnn.py --data scan_dataset --out model_out --epochs 40` | `model_out/model_fp32.pt`, `metadata.json` |
| 3 | `python3 export_weights.py model_out --check` | `zybo/sw/src/scan_cnn_weights.h` 덮어씀, C 추론과 PyTorch 결과 비교 |
| 4 | Windows XSCT: `source C:/work/PRJ3/zybo/vitis/build_sw.tcl` | BOOT.BIN → SD. **PL은 다시 빌드할 필요 없음** |

수집은 Uno USB 시리얼을 쓰므로 뷰어나 시리얼 모니터에서 Uno 포트를 닫고 한다. 가중치가 없으면 Zybo는 `K tag -1 0 untrained`를 보내고, 뷰어는 "가중치 없음"이라고 표시한다. 지도 전송과 HDMI 표시는 가중치가 없어도 동작한다. 모델은 float 파라미터 2천여 개(약 8 KB)로 작다. PS에서 추론 한 번에 1 ms 미만이 걸릴 것으로 예상한다. 실제 시간은 `K` 줄 마지막 값(µs)으로 확인한다.

## 5. 새 출력 줄과 명령

| 줄 / 명령 | 형식 | 의미 |
|---|---|---|
| `G` | `G tag 완료칸수 hex768` | 16×16 ADC, 행 우선, 칸마다 16진 3자리, `FFF` = 아직 안 잰 칸 |
| `K` | `K tag cls 확률% 이름 추론µs` | CNN 결과. `cls = -1`은 가중치 없음 |
| `hdmi on` / `off` / `bar` | 뷰어 입력창 | HDMI 켬 / 검정 / 색 막대 시험 화면 (모니터 연결 확인용) |

Uno 시리얼 명령은 참고 스케치(README)와 같다. 추가된 명령은 `l`(연속 스캔 켬/끔)과 `n`(Nucleo 읽기 횟수)이다. 연속 스캔 중에는 `x` 외 입력을 버린다.

## 6. HDMI 화면 (640×480, 60 Hz)

| 위치 | 내용 |
|---|---|
| 왼쪽 448×448 | 스캔 지도 16×16 (칸 28 px, 최솟값~최댓값 색 지도, 회색 = 안 잰 칸) |
| 오른쪽 위 128×128 | 일반 그림 모드일 때 받은 64×64 그림 (2배) |
| 오른쪽 가운데 | 분류 색 상자 (클래스 0 파랑, 1 빨강, 2 초록, 3 주황, …) |
| 오른쪽 아래 | 확신도 막대 (초록 길이 = 확률) |

화면이 안 나오면 다음 순서로 확인한다.

1. 뷰어에서 `hdmi bar`를 입력한다. 색 막대가 보이면 HDMI 출력은 정상이다.
2. 로그의 `mmcm locked`와 `monitor connected`를 확인한다.
3. 모니터의 입력 소스가 HDMI인지 확인한다.
4. 이 HDMI 출력은 25.0 MHz 픽셀 클럭을 쓴다. 표준 값 25.175 MHz와 조금 달라 일부 모니터가 받지 못할 수 있다.

## 7. 검증 범위

| 항목 | 방법 | 결과 |
|---|---|---|
| Uno 스케치 빌드 | Arduino IDE 내장 arduino-cli, `arduino:avr:uno` | 플래시 64 %, 전역 RAM 869 B (42 %) |
| Nucleo 빌드 | `make` | 통과 |
| Zybo PS 문법 | 호스트 clang + Xilinx 헤더 대체 파일, HDMI 있음·없음 두 경우 | 경고·오류 없음 (FreeRTOS 포트 asm 제외) |
| TMDS 인코더 | iverilog, 무작위 2만 개 → 복호 | 복호 오류 0, 누적 불균형 ±8 이내 |
| HDMI 블록 레지스터·타이밍 | iverilog (`-DSIM`) | ID·쓰기·읽기 정상, 1프레임 = 800×525 |
| CNN C 추론 | `export_weights.py --check`, 무작위 모델 | PyTorch 대비 로짓 차이 4×10⁻⁷ |
| 뷰어 | 가짜 `G`/`K` 로그를 `--replay` | 지도 표시, `zscan_*.csv` 저장 |
| **미검증** | Vivado 합성·배치, 실제 모니터 출력, 보드 3개 연동 | 보드에서 확인 필요 |
