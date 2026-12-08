/* scan_cnn_weights.h — 자리 표시 (학습 전).
 * 학습 후 다시 만든다:
 *   python pc/scan_ml/train_cnn.py --data scan_dataset --out model_out
 *   python pc/scan_ml/export_weights.py model_out      (이 파일을 덮어씀)
 * 그다음 XSCT에서 build_sw.tcl → BOOT.BIN (PL은 다시 만들 필요 없음)
 */
#ifndef SCAN_CNN_WEIGHTS_H
#define SCAN_CNN_WEIGHTS_H
#define SCAN_CNN_TRAINED 0
#define SCAN_CNN_CLASSES 2
static const char *const scan_cnn_names[SCAN_CNN_CLASSES] = {"empty", "object"};
static const float scan_conv1_w[8][1][3][3] = {{{{0}}}};
static const float scan_conv1_b[8] = {0};
static const float scan_conv2_w[16][8][3][3] = {{{{0}}}};
static const float scan_conv2_b[16] = {0};
static const float scan_fc_w[SCAN_CNN_CLASSES][256] = {{0}};
static const float scan_fc_b[SCAN_CNN_CLASSES] = {0};
#endif
