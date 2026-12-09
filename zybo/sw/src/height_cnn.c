/*
 * height_cnn.c - per-cell height CNN (see height_cnn.h). About 18k multiply-adds per cell.
 */
#include "height_cnn.h"

#include "height_cnn_weights.h"

int height_cnn_trained(void) { return HEIGHT_CNN_TRAINED; }

void height_cnn_range(float *lo, float *hi)
{
    *lo = HEIGHT_CNN_HMIN;
    *hi = HEIGHT_CNN_HMAX;
}

int height_cnn_cell(const uint16_t adc[HCNN_GRID][HCNN_GRID], int x, int y, float *h_cm)
{
    if (!HEIGHT_CNN_TRAINED) return -1;
    if (x < 0 || y < 0 || x >= HCNN_GRID || y >= HCNN_GRID || adc[y][x] > 1023u) return -1;
    float in[2][5][5], a1[8][5][5], a2[8][5][5];
    for (int dy = 0; dy < 5; dy++)
        for (int dx = 0; dx < 5; dx++) {
            int yy = y + dy - HCNN_R, xx = x + dx - HCNN_R;
            int ok = yy >= 0 && yy < HCNN_GRID && xx >= 0 && xx < HCNN_GRID && adc[yy][xx] <= 1023u;
            in[0][dy][dx] = ok ? (float)adc[yy][xx] / 1023.0f : 0.0f;
            in[1][dy][dx] = ok ? 1.0f : 0.0f;
        }
    for (int o = 0; o < 8; o++)
        for (int py = 0; py < 5; py++)
            for (int px = 0; px < 5; px++) {
                float s = hcnn_c1_b[o];
                for (int i = 0; i < 2; i++)
                    for (int ky = 0; ky < 3; ky++)
                        for (int kx = 0; kx < 3; kx++) {
                            int yy = py + ky - 1, xx = px + kx - 1;
                            if (yy >= 0 && yy < 5 && xx >= 0 && xx < 5) s += hcnn_c1_w[o][i][ky][kx] * in[i][yy][xx];
                        }
                a1[o][py][px] = s > 0.0f ? s : 0.0f;
            }
    for (int o = 0; o < 8; o++)
        for (int py = 0; py < 5; py++)
            for (int px = 0; px < 5; px++) {
                float s = hcnn_c2_b[o];
                for (int i = 0; i < 8; i++)
                    for (int ky = 0; ky < 3; ky++)
                        for (int kx = 0; kx < 3; kx++) {
                            int yy = py + ky - 1, xx = px + kx - 1;
                            if (yy >= 0 && yy < 5 && xx >= 0 && xx < 5) s += hcnn_c2_w[o][i][ky][kx] * a1[i][yy][xx];
                        }
                a2[o][py][px] = s > 0.0f ? s : 0.0f;
            }
    const float *flat = &a2[0][0][0]; /* c*25 + y*5 + x, PyTorch Flatten order */
    float h = hcnn_fc_b;
    for (int j = 0; j < 200; j++) h += hcnn_fc_w[j] * flat[j];
    *h_cm = h;
    return 0;
}

uint16_t height_color444(float t)
{
    static const float st[4][4] = {{0.0f, 0, 0, 0}, {0.33f, 30, 80, 200}, {0.66f, 40, 180, 90}, {1.0f, 250, 230, 60}};
    if (t < 0.0f) t = 0.0f;
    if (t > 1.0f) t = 1.0f;
    int k = 0;
    while (k < 2 && t > st[k + 1][0]) k++;
    float f = (t - st[k][0]) / (st[k + 1][0] - st[k][0]);
    unsigned c[3];
    for (int i = 0; i < 3; i++) c[i] = (unsigned)(st[k][i + 1] + (st[k + 1][i + 1] - st[k][i + 1]) * f);
    return (uint16_t)(((c[0] >> 4) << 8) | ((c[1] >> 4) << 4) | (c[2] >> 4));
}
