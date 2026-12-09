/*
 * height_cnn.h - per-cell height estimate from the measurements around it (PS, float, no libm)
 *
 * Input for cell (x, y): 5x5 patch centred on it, 2 channels
 *   ch0 = ADC / 1023 of measured cells (0 where not measured or outside the 16x16 grid)
 *   ch1 = 1 where measured, else 0
 * Conv 2->8 3x3 pad1 -> ReLU -> Conv 8->8 3x3 pad1 -> ReLU -> Flatten (c*25 + y*5 + x) -> Linear 200 -> 1
 * Output = height in cm. Weights: height_cnn_weights.h (pc/scan_ml/train_height_cnn.py writes it).
 * Without trained weights height_cnn_cell() returns -1 and no height is produced.
 */
#ifndef HEIGHT_CNN_H
#define HEIGHT_CNN_H

#include <stdint.h>

#define HCNN_GRID 16
#define HCNN_NONE 0xFFFFu /* ADC map value of a cell that is not measured yet */
#define HCNN_R 2          /* patch radius: a new cell changes the estimate of cells within 2 */

int height_cnn_trained(void);
/* adc[y][x] = 0..1023 or HCNN_NONE. Returns 0 and *h_cm, or -1 (no trained weights / cell not measured). */
int height_cnn_cell(const uint16_t adc[HCNN_GRID][HCNN_GRID], int x, int y, float *h_cm);
/* display range of the training heights (cm), for colours */
void height_cnn_range(float *lo, float *hi);
/* 0..1 -> RGB444 (black-blue-green-yellow, same as the PC viewer) */
uint16_t height_color444(float t);

#endif
