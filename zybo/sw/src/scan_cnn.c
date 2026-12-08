/*
 * scan_cnn.c — 16x16 스캔 지도 CNN 추론 (PS, float, 약 9만 곱셈 = A9 에서 1 ms 미만 예상)
 * 수학 라이브러리 없이 동작 (softmax 의 exp 는 아래 근사)
 */
#include "scan_cnn.h"

#include "scan_cnn_weights.h"

#if SCAN_CNN_CLASSES > SCAN_CNN_MAX_CLASSES
#error "too many classes"
#endif

static float relu(float v) { return v > 0.0f ? v : 0.0f; }

/* exp(x), x <= 0 (softmax 에서 최댓값을 뺀 뒤): 2^(x*log2e) 를 정수부 + 다항식으로 */
static float exp_neg(float x)
{
    if (x < -80.0f) return 0.0f;
    float y = x * 1.44269504f;
    int i = (int)y;
    if ((float)i > y) i--;
    float f = y - (float)i; /* 0..1 */
    float p = 1.0f + f * (0.6931472f + f * (0.2402265f + f * (0.0555041f + f * 0.0096181f)));
    while (i < 0) {
        p *= 0.5f;
        i++;
    }
    return p;
}

int scan_cnn_trained(void) { return SCAN_CNN_TRAINED; }

const char *scan_cnn_class_name(int cls)
{
    if (cls < 0 || cls >= SCAN_CNN_CLASSES) return "untrained";
    return scan_cnn_names[cls];
}

int scan_cnn_run(const uint16_t map[16][16], scan_result_t *r)
{
    static float in[16][16], c1[8][16][16], p1[8][8][8], c2[16][8][8], p2[16][4][4];
    r->n_classes = SCAN_CNN_CLASSES;
    r->cls = -1;
    r->conf_pct = 0;
    if (!SCAN_CNN_TRAINED) return -1;

    for (int y = 0; y < 16; y++) /* 입력 = 측정한 ADC 그대로 / 1023 (전처리·합성 값 없음) */
        for (int x = 0; x < 16; x++) in[y][x] = (float)map[y][x] / 1023.0f;

    for (int o = 0; o < 8; o++)
        for (int y = 0; y < 16; y++)
            for (int x = 0; x < 16; x++) {
                float s = scan_conv1_b[o];
                for (int ky = 0; ky < 3; ky++)
                    for (int kx = 0; kx < 3; kx++) {
                        int yy = y + ky - 1, xx = x + kx - 1;
                        if (yy >= 0 && yy < 16 && xx >= 0 && xx < 16) s += scan_conv1_w[o][0][ky][kx] * in[yy][xx];
                    }
                c1[o][y][x] = relu(s);
            }
    for (int o = 0; o < 8; o++)
        for (int y = 0; y < 8; y++)
            for (int x = 0; x < 8; x++) {
                float m = c1[o][2 * y][2 * x];
                if (c1[o][2 * y][2 * x + 1] > m) m = c1[o][2 * y][2 * x + 1];
                if (c1[o][2 * y + 1][2 * x] > m) m = c1[o][2 * y + 1][2 * x];
                if (c1[o][2 * y + 1][2 * x + 1] > m) m = c1[o][2 * y + 1][2 * x + 1];
                p1[o][y][x] = m;
            }
    for (int o = 0; o < 16; o++)
        for (int y = 0; y < 8; y++)
            for (int x = 0; x < 8; x++) {
                float s = scan_conv2_b[o];
                for (int i = 0; i < 8; i++)
                    for (int ky = 0; ky < 3; ky++)
                        for (int kx = 0; kx < 3; kx++) {
                            int yy = y + ky - 1, xx = x + kx - 1;
                            if (yy >= 0 && yy < 8 && xx >= 0 && xx < 8) s += scan_conv2_w[o][i][ky][kx] * p1[i][yy][xx];
                        }
                c2[o][y][x] = relu(s);
            }
    for (int o = 0; o < 16; o++)
        for (int y = 0; y < 4; y++)
            for (int x = 0; x < 4; x++) {
                float m = c2[o][2 * y][2 * x];
                if (c2[o][2 * y][2 * x + 1] > m) m = c2[o][2 * y][2 * x + 1];
                if (c2[o][2 * y + 1][2 * x] > m) m = c2[o][2 * y + 1][2 * x];
                if (c2[o][2 * y + 1][2 * x + 1] > m) m = c2[o][2 * y + 1][2 * x + 1];
                p2[o][y][x] = m;
            }
    const float *flat = &p2[0][0][0]; /* c*16 + y*4 + x, PyTorch Flatten 과 같은 순서 */
    int best = 0;
    for (int k = 0; k < SCAN_CNN_CLASSES; k++) {
        float s = scan_fc_b[k];
        for (int j = 0; j < 256; j++) s += scan_fc_w[k][j] * flat[j];
        r->logits[k] = s;
        if (s > r->logits[best]) best = k;
    }
    float sum = 0.0f;
    float e[SCAN_CNN_CLASSES];
    for (int k = 0; k < SCAN_CNN_CLASSES; k++) sum += (e[k] = exp_neg(r->logits[k] - r->logits[best]));
    for (int k = 0; k < SCAN_CNN_CLASSES; k++) r->prob_pct[k] = (unsigned)(100.0f * e[k] / sum + 0.5f);
    r->cls = best;
    r->conf_pct = (unsigned)(100.0f / sum + 0.5f);
    return 0;
}

uint16_t scan_color444(float t)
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

void scan_display_444(const uint16_t map[16][16], uint16_t out[256])
{
    uint16_t lo = 0xFFFF, hi = 0;
    for (int i = 0; i < 256; i++) {
        uint16_t v = map[i / 16][i % 16];
        if (v <= 1023u) {
            if (v < lo) lo = v;
            if (v > hi) hi = v;
        }
    }
    float span = (hi > lo) ? (float)(hi - lo) : 1.0f;
    for (int i = 0; i < 256; i++) {
        uint16_t v = map[i / 16][i % 16];
        out[i] = (v > 1023u) ? 0x333u : scan_color444((float)(v - lo) / span);
    }
}

uint32_t scan_class_rgb(int cls)
{
    static const uint32_t pal[8] = {0x3070C0, 0xD04040, 0x40B040, 0xE0A020, 0x9040C0, 0x20B0B0, 0xC0C0C0, 0x806040};
    return (cls < 0) ? 0x202020u : pal[cls & 7];
}
