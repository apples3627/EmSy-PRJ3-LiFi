/* scan_cnn_weights.h - placeholder: no trained weights (Zybo reports "K tag -1 0 untrained").
 *
 * The earlier weights (~/Desktop/weight/model_int8.onnx) were trained on qqq.py "ROI Highlight"
 * display maps: a fixed tank outline plus a random synthetic background, not on measured ADC values.
 * Feeding them real scans needs the same synthetic preprocessing, so they were removed (2026-12-09).
 *
 * Make real weights from measured scans (raw ADC):
 *   python pc/scan_ml/capture_scans.py --port <Uno port> --label car   --group setup_01 --count 5
 *   python pc/scan_ml/capture_scans.py --port <Uno port> --label empty --group setup_01 --count 5
 *   python pc/scan_ml/train_cnn.py --data scan_dataset --out model_out
 *   python pc/scan_ml/export_weights.py model_out --check     (overwrites this file)
 * then XSCT build_sw.tcl -> BOOT.BIN (PL rebuild not needed)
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
