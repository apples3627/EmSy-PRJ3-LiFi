/* height_cnn_weights.h - placeholder: no trained weights.
 * The Zybo then sends "P n x y adc - 0" (no height) and shows the received ADC map.
 * Make real weights from your measured data:
 *   python pc/scan_ml/train_height_cnn.py --data <folder of .npz with adc[16,16] and height_cm[16,16]> --out model_h --check
 *   (overwrites this file) then XSCT build_sw.tcl -> BOOT.BIN (PL rebuild not needed)
 */
#ifndef HEIGHT_CNN_WEIGHTS_H
#define HEIGHT_CNN_WEIGHTS_H
#define HEIGHT_CNN_TRAINED 0
#define HEIGHT_CNN_HMIN 0.0f
#define HEIGHT_CNN_HMAX 1.0f
static const float hcnn_c1_w[8][2][3][3] = {{{{0}}}};
static const float hcnn_c1_b[8] = {0};
static const float hcnn_c2_w[8][8][3][3] = {{{{0}}}};
static const float hcnn_c2_b[8] = {0};
static const float hcnn_fc_w[200] = {0};
static const float hcnn_fc_b = 0.0f;
#endif
