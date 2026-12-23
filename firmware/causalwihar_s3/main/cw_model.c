#include "cw_model.h"
#include "cw_dsp.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

#ifdef ESP_PLATFORM
#include "esp_heap_caps.h"
#include "esp_timer.h"
static inline void *cw_alloc_big(size_t n) {
    void *p = heap_caps_calloc(1, n, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (!p) p = calloc(1, n);
    return p;
}
static inline void cw_free_big(void *p) { free(p); }
static inline uint32_t cw_now_us(void) { return (uint32_t)esp_timer_get_time(); }
#else
#include <time.h>
static inline void *cw_alloc_big(size_t n) { return calloc(1, n); }
static inline void cw_free_big(void *p) { free(p); }
static inline uint32_t cw_now_us(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint32_t)(ts.tv_sec * 1000000ULL + ts.tv_nsec / 1000ULL);
}
#endif

const char *const CW_K6_NAMES[CW_K6] = {"FALL", "LIE_DOWN", "DOWN", "WALK", "EMPTY", "KHAC"};

/* CL10 order: [FALL, LIE_DOWN, WALK, BEND, SIT_DOWN, STAND_UP, STILL, DOWN, EMPTY, STAND] */
const uint8_t CW_CL10_TO_K6[10] = {0, 1, 3, 5, 5, 5, 5, 2, 4, 5};

/* PTCM indices inside CL10 */
#define IDX_FALL      0
#define IDX_LIE       1
#define IDX_WALK      2
#define IDX_BEND      3
#define IDX_SIT       4
#define IDX_STAND_UP  5
#define IDX_STILL     6
#define IDX_DOWN      7
#define IDX_EMPTY     8
#define IDX_STAND     9

/* PTCM event codes: 0=NONE, 1=FALL, 2=LIE_DOWN, 3=BEND, 4=SIT_DOWN, 5=STAND_UP */
#define DG_NONE       0
#define DG_FALL       1
#define DG_LIE        2
#define DG_BEND       3
#define DG_SIT        4
#define DG_STAND_UP   5

static const uint8_t TCN_DILATIONS[CW_TCN_NBLOCKS] = {1, 2, 4, 8, 16, 32};
static const uint8_t TCN_RING_OFF[CW_TCN_NBLOCKS]  = {0, 2, 6, 14, 30, 62};

/* Shared Core-1 Internal SRAM scratch (16,128 B — exact same footprint as before, +0 B extra DRAM).
 * - CD-CNN eval uses bufA = [0..2015], bufB = [2016..4031].
 * - BD-TCN tail eval (tail_len <= 28) uses x_tail = [1120..2407] before block 0, then
 *   A_tail = [0..1119], B_tail = [1120..2239], C_tail = [2240..3359]. */
static float s_core1_scratch[4032];

static inline float clampf(float x, float lo, float hi) {
    return x < lo ? lo : (x > hi ? hi : x);
}

static inline float cleanf(float x) {
    return isfinite(x) ? x : 0.0f;
}

static inline float reluf(float x) {
    return x > 0.0f ? x : 0.0f;
}

static inline float sigmoidf(float x) {
    if (x >= 0.0f) {
        float z = expf(-x);
        return 1.0f / (1.0f + z);
    } else {
        float z = expf(x);
        return z / (1.0f + z);
    }
}

static void softmax_n(float *x, int n) {
    float mx = x[0];
    for (int i = 1; i < n; i++) if (x[i] > mx) mx = x[i];
    float s = 0.0f;
    for (int i = 0; i < n; i++) {
        x[i] = expf(x[i] - mx);
        s += x[i];
    }
    float inv = 1.0f / (s > 1e-12f ? s : 1e-12f);
    for (int i = 0; i < n; i++) x[i] *= inv;
}

/* --------------------------------------------------------------------------- Binary loader */
typedef struct {
    const uint8_t *base;
    size_t pos;
    size_t len;
    uint32_t dtype;
} reader_t;

static int read_u32(reader_t *r, uint32_t *out) {
    if (r->pos + 4 > r->len) return -1;
    memcpy(out, r->base + r->pos, 4);
    r->pos += 4;
    return 0;
}

static const float *read_f32_ptr(reader_t *r, size_t count) {
    size_t nb = count * 4;
    if (r->pos + nb > r->len) return NULL;
    const float *p = (const float *)(r->base + r->pos);
    r->pos += nb;
    return p;
}

static int read_tensor(reader_t *r, cw_tensor_t *t, uint32_t n_out, uint32_t n_in, uint32_t k, int quant) {
    t->n_out = n_out;
    t->n_in = n_in;
    t->k = k;
    size_t total = (size_t)n_out * n_in * k;
    if (quant && r->dtype == CW_DTYPE_I8) {
        t->dtype = CW_DTYPE_I8;
        t->scale = read_f32_ptr(r, n_out);
        if (!t->scale) return -1;
        if (r->pos + total > r->len) return -1;
        t->data = (const void *)(r->base + r->pos);
        r->pos += total;
        size_t pad = (4 - (r->pos & 3)) & 3;
        if (r->pos + pad > r->len) return -1;
        r->pos += pad;
    } else {
        t->dtype = CW_DTYPE_F32;
        t->scale = NULL;
        const float *p = read_f32_ptr(r, total);
        if (!p) return -1;
        t->data = (const void *)p;
    }
    return 0;
}

static int read_bn(reader_t *r, cw_bn_desc_t *bn, uint32_t ch) {
    bn->ch = ch;
    bn->w = read_f32_ptr(r, ch);
    bn->b = read_f32_ptr(r, ch);
    bn->rm_init = read_f32_ptr(r, ch);
    bn->rv_init = read_f32_ptr(r, ch);
    return (bn->w && bn->b && bn->rm_init && bn->rv_init) ? 0 : -1;
}

int cw_model_load(cw_model_t *m, const uint8_t *blob, size_t blob_len) {
    if (!m || !blob || blob_len < 32) return -1;
    if (memcmp(blob, "CWH1", 4) != 0) return -2;
    memset(m, 0, sizeof(*m));

    reader_t r = {.base = blob, .pos = 4, .len = blob_len, .dtype = 0};
    uint32_t ver = 0, payload = 0;
    if (read_u32(&r, &ver) || read_u32(&r, &m->dtype) || read_u32(&r, &m->n_seeds) ||
        read_u32(&r, &m->delay_steps) || read_u32(&r, &m->cnn_chunk) ||
        read_u32(&r, &m->tcn_chunk) || read_u32(&r, &payload)) {
        return -3;
    }
    if (ver != 1 || m->n_seeds == 0 || m->n_seeds > CW_MAX_K) return -4;
    if (m->dtype != CW_DTYPE_F32 && m->dtype != CW_DTYPE_I8) return -5;
    r.dtype = m->dtype;

    for (uint32_t s = 0; s < m->n_seeds; s++) {
        cw_cdcnn_w_t *c = &m->cd[s];
        c->med = read_f32_ptr(&r, 34);
        c->sd  = read_f32_ptr(&r, 34);
        if (!c->med || !c->sd) return -10;
        if (read_tensor(&r, &c->b0_w, 24, 34, 5, 1) || read_bn(&r, &c->b1_bn, 24)) return -11;
        if (read_tensor(&r, &c->b3_dw, 24, 1, 5, 1) || read_tensor(&r, &c->b3_pw, 36, 24, 1, 1) ||
            read_bn(&r, &c->b3_bn, 36) ||
            read_tensor(&r, &c->b3_se0_w, 9, 36, 1, 1) || !(c->b3_se0_b = read_f32_ptr(&r, 9)) ||
            read_tensor(&r, &c->b3_se2_w, 36, 9, 1, 1) || !(c->b3_se2_b = read_f32_ptr(&r, 36))) return -12;
        if (read_tensor(&r, &c->b4_dw, 36, 1, 5, 1) || read_tensor(&r, &c->b4_pw, 48, 36, 1, 1) ||
            read_bn(&r, &c->b4_bn, 48) ||
            read_tensor(&r, &c->b4_se0_w, 12, 48, 1, 1) || !(c->b4_se0_b = read_f32_ptr(&r, 12)) ||
            read_tensor(&r, &c->b4_se2_w, 48, 12, 1, 1) || !(c->b4_se2_b = read_f32_ptr(&r, 48))) return -13;
        if (read_tensor(&r, &c->b5_dw, 48, 1, 5, 1) || read_tensor(&r, &c->b6_pw, 56, 48, 1, 1) ||
            read_bn(&r, &c->b7_bn, 56)) return -14;
        if (read_tensor(&r, &c->fc1_w, 36, 392, 1, 1) || !(c->fc1_b = read_f32_ptr(&r, 36)) ||
            read_bn(&r, &c->fc1_bn, 36)) return -15;
        if (read_tensor(&r, &c->hd_w, 10, 36, 1, 1) || !(c->hd_b = read_f32_ptr(&r, 10))) return -16;
    }

    m->ptcm.mean  = read_f32_ptr(&r, CW_PTCM_DIM);
    m->ptcm.scale = read_f32_ptr(&r, CW_PTCM_DIM);
    m->ptcm.coef  = read_f32_ptr(&r, CW_PTCM_CLASSES * CW_PTCM_DIM);
    m->ptcm.inter = read_f32_ptr(&r, CW_PTCM_CLASSES);
    if (!m->ptcm.mean || !m->ptcm.scale || !m->ptcm.coef || !m->ptcm.inter) return -20;

    for (uint32_t s = 0; s < m->n_seeds; s++) {
        cw_tcn_w_t *t = &m->tcn[s];
        t->mu = read_f32_ptr(&r, CW_TCN_CIN);
        t->sd = read_f32_ptr(&r, CW_TCN_CIN);
        if (!t->mu || !t->sd) return -30;
        if (read_tensor(&r, &t->in_w, CW_TCN_CH, CW_TCN_CIN, 1, 1) ||
            read_bn(&r, &t->in_bn, CW_TCN_CH)) return -31;
        for (int bi = 0; bi < CW_TCN_NBLOCKS; bi++) {
            if (read_tensor(&r, &t->dw[bi], CW_TCN_CH, 1, 3, 1) ||
                read_tensor(&r, &t->pw[bi], CW_TCN_CH, CW_TCN_CH, 1, 1) ||
                read_bn(&r, &t->bn[bi], CW_TCN_CH)) return -32;
        }
        if (read_tensor(&r, &t->hd_w, CW_TCN_OUT, CW_TCN_CH, 1, 1) ||
            !(t->hd_b = read_f32_ptr(&r, CW_TCN_OUT))) return -33;
    }

    if (r.pos != 32 + payload) return -40;
    return 0;
}

/* --------------------------------------------------------------------------- State alloc / reset */
static void bn_state_init(cw_bn_state_t *st, const cw_bn_desc_t *d) {
    st->ch = d->ch;
    memcpy(st->rm, d->rm_init, d->ch * sizeof(float));
    memcpy(st->rv, d->rv_init, d->ch * sizeof(float));
}

void cw_state_reset(cw_state_t *st, const cw_model_t *m) {
    for (uint32_t s = 0; s < m->n_seeds; s++) {
        bn_state_init(&st->cd_bn[s][0], &m->cd[s].b1_bn);
        bn_state_init(&st->cd_bn[s][1], &m->cd[s].b3_bn);
        bn_state_init(&st->cd_bn[s][2], &m->cd[s].b4_bn);
        bn_state_init(&st->cd_bn[s][3], &m->cd[s].b7_bn);
        bn_state_init(&st->cd_bn[s][4], &m->cd[s].fc1_bn);
        bn_state_init(&st->tcn_bn[s][0], &m->tcn[s].in_bn);
        for (int bi = 0; bi < CW_TCN_NBLOCKS; bi++) {
            bn_state_init(&st->tcn_bn[s][1 + bi], &m->tcn[s].bn[bi]);
        }
    }
    st->cd_chunk_pos = 0;
    st->cd_chunk_empty = 0;
    st->cd_chunk_static = 0;
    st->tcn_chunk_empty = 0;
    st->tcn_chunk_n = 0;
    st->ptcm_fz_n = 0;
    st->live_len = 0;
    st->live_step_total = 0;
    st->tcn_committed_total = 0;
    if (st->cd_bn_acc) {
        memset(st->cd_bn_acc, 0, sizeof(cw_bn_acc_t) * CW_MAX_K * 5);
        for (uint32_t s = 0; s < m->n_seeds; s++) {
            for (int l = 0; l < 5; l++) st->cd_bn_acc[s][l].ch = st->cd_bn[s][l].ch;
        }
    }
    if (st->tcn_bn_acc) {
        memset(st->tcn_bn_acc, 0, sizeof(cw_bn_acc_t) * CW_MAX_K * 7);
        for (uint32_t s = 0; s < m->n_seeds; s++) {
            for (int l = 0; l < 7; l++) st->tcn_bn_acc[s][l].ch = st->tcn_bn[s][l].ch;
        }
    }
    if (st->tcn_ring) {
        memset(st->tcn_ring, 0, sizeof(cw_tcn_ring_t) * CW_MAX_K);
    }
}

/* Scratch layout sizes:
 * cd_act_buf: 2 * CW_CD_CHUNK * (56 * 36) floats (~1 MB for chunk=64, fits easily in 8 MB PSRAM)
 * tcn_seq_buf: 3 * 256 * (40) floats (~120 KB) */
#define CD_ACT_STRIDE  (56 * 36)
#define TCN_MAX_BATCH  256

int cw_state_alloc(cw_state_t *st, const cw_model_t *m) {
    memset(st, 0, sizeof(*st));
    st->cd_chunk_buf = (float *)cw_alloc_big((size_t)CW_CD_CHUNK * CW_CD_CIN * CW_CD_T * sizeof(float));
    st->cd_act_buf   = (float *)cw_alloc_big((size_t)2 * CW_CD_CHUNK * CD_ACT_STRIDE * sizeof(float));
    st->tcn_seq_buf  = (float *)cw_alloc_big((size_t)3 * TCN_MAX_BATCH * CW_TCN_CH * sizeof(float));
    st->live_x34     = (float *)cw_alloc_big((size_t)CW_CD_CIN * CW_CD_T * sizeof(float));
    st->live_xnorm   = (float *)cw_alloc_big((size_t)CW_CD_CIN * CW_CD_T * sizeof(float));
    st->live_ws      = (float *)cw_alloc_big((size_t)CW_LIVE_MAX_HIST * sizeof(float));
    st->live_p10     = (float *)cw_alloc_big((size_t)CW_LIVE_MAX_HIST * 10 * sizeof(float));
    st->live_logp10  = (float *)cw_alloc_big((size_t)CW_LIVE_MAX_HIST * 10 * sizeof(float));
    st->live_kin     = (cw_win_kin_t *)cw_alloc_big((size_t)CW_LIVE_MAX_HIST * sizeof(cw_win_kin_t));
    st->live_h13     = (float *)cw_alloc_big((size_t)CW_LIVE_MAX_HIST * CW_HINH_DIM * sizeof(float));
    st->live_hwn     = (float *)cw_alloc_big((size_t)CW_LIVE_MAX_HIST * CW_HINH_DIM * sizeof(float));
    st->cd_bn_acc    = (cw_bn_acc_t (*)[5])cw_alloc_big((size_t)CW_MAX_K * 5 * sizeof(cw_bn_acc_t));
    st->tcn_bn_acc   = (cw_bn_acc_t (*)[7])cw_alloc_big((size_t)CW_MAX_K * 7 * sizeof(cw_bn_acc_t));
    st->tcn_ring     = (cw_tcn_ring_t *)cw_alloc_big((size_t)CW_MAX_K * sizeof(cw_tcn_ring_t));
    st->live_lp_h8   = (float *)cw_alloc_big((size_t)CW_LIVE_MAX_HIST * 6 * sizeof(float));
    st->live_dg      = (uint8_t *)cw_alloc_big((size_t)CW_LIVE_MAX_HIST);
    st->live_x46     = (float *)cw_alloc_big((size_t)CW_LIVE_MAX_HIST * CW_TCN_CIN * sizeof(float));
    st->ptcm_evs     = (cw_ev_span_t *)cw_alloc_big((size_t)(CW_LIVE_MAX_HIST + 1) * sizeof(cw_ev_span_t));
    st->ptcm_ev_idx  = (int *)cw_alloc_big((size_t)CW_LIVE_MAX_HIST * sizeof(int));
    st->ptcm_Q       = (float *)cw_alloc_big((size_t)CW_LIVE_MAX_HIST * 5 * sizeof(float));
    st->ptcm_gs      = (float *)cw_alloc_big((size_t)CW_LIVE_MAX_HIST * 15 * sizeof(float));
    st->ptcm_D_ev    = (float *)cw_alloc_big((size_t)CW_LIVE_MAX_HIST * CW_HINH_DIM * sizeof(float));
    st->ptcm_D_ok    = (uint8_t *)cw_alloc_big((size_t)CW_LIVE_MAX_HIST);
    if (!st->cd_chunk_buf || !st->cd_act_buf || !st->tcn_seq_buf ||
        !st->live_x34 || !st->live_xnorm ||
        !st->live_ws || !st->live_p10 || !st->live_logp10 || !st->live_kin || !st->live_h13 || !st->live_hwn ||
        !st->cd_bn_acc || !st->tcn_bn_acc || !st->tcn_ring ||
        !st->live_lp_h8 || !st->live_dg || !st->live_x46 ||
        !st->ptcm_evs || !st->ptcm_ev_idx || !st->ptcm_Q || !st->ptcm_gs || !st->ptcm_D_ev || !st->ptcm_D_ok) {
        cw_state_free(st);
        return -1;
    }
    cw_state_reset(st, m);
    return 0;
}

void cw_state_free(cw_state_t *st) {
    if (!st) return;
    cw_free_big(st->cd_chunk_buf);
    cw_free_big(st->cd_act_buf);
    cw_free_big(st->tcn_seq_buf);
    cw_free_big(st->live_x34);
    cw_free_big(st->live_xnorm);
    cw_free_big(st->live_ws);
    cw_free_big(st->live_p10);
    cw_free_big(st->live_logp10);
    cw_free_big(st->live_kin);
    cw_free_big(st->live_h13);
    cw_free_big(st->live_hwn);
    cw_free_big(st->cd_bn_acc);
    cw_free_big(st->tcn_bn_acc);
    cw_free_big(st->tcn_ring);
    cw_free_big(st->live_lp_h8);
    cw_free_big(st->live_dg);
    cw_free_big(st->live_x46);
    cw_free_big(st->ptcm_evs);
    cw_free_big(st->ptcm_ev_idx);
    cw_free_big(st->ptcm_Q);
    cw_free_big(st->ptcm_gs);
    cw_free_big(st->ptcm_D_ev);
    cw_free_big(st->ptcm_D_ok);
    memset(st, 0, sizeof(*st));
}

/* --------------------------------------------------------------------------- Compute kernels (FP32 / INT8) */
static inline float w_elem(const cw_tensor_t *w, size_t oc, size_t idx_in_oc) {
    size_t flat = oc * ((size_t)w->n_in * w->k) + idx_in_oc;
    if (w->dtype == CW_DTYPE_I8) {
        return (float)((const int8_t *)w->data)[flat] * w->scale[oc];
    }
    return ((const float *)w->data)[flat];
}

/* 1D conv (groups=1), input [cin, tin], output [cout, tout] — oc->ic->j->t with hoisted dtype & weight */
static void conv1d_f(const float *x, int tin, const cw_tensor_t *w, int stride, int pad_l, int dil,
                     int tout, float *y) {
    const int cin = (int)w->n_in;
    const int cout = (int)w->n_out;
    const int k = (int)w->k;
    const int is_i8 = (w->dtype == CW_DTYPE_I8);
    for (int oc = 0; oc < cout; oc++) {
        float *yo = y + oc * tout;
        for (int t = 0; t < tout; t++) yo[t] = 0.0f;
        if (is_i8) {
            const float sc = w->scale[oc];
            const int8_t *wi8 = (const int8_t *)w->data + (size_t)oc * cin * k;
            if (stride == 1) {
                for (int ic = 0; ic < cin; ic++) {
                    const float *xi = x + ic * tin;
                    int woff = ic * k;
                    for (int j = 0; j < k; j++) {
                        float wv = (float)wi8[woff + j];
                        if (wv == 0.0f) continue;
                        int off = j * dil - pad_l;
                        int t_lo = (off < 0) ? -off : 0;
                        int t_hi = tin - off;
                        if (t_hi > tout) t_hi = tout;
                        for (int t = t_lo; t < t_hi; t++) yo[t] += xi[t + off] * wv;
                    }
                }
            } else {
                for (int ic = 0; ic < cin; ic++) {
                    const float *xi = x + ic * tin;
                    int woff = ic * k;
                    for (int j = 0; j < k; j++) {
                        float wv = (float)wi8[woff + j];
                        if (wv == 0.0f) continue;
                        int off = j * dil - pad_l;
                        for (int t = 0; t < tout; t++) {
                            int ti = t * stride + off;
                            if ((unsigned)ti < (unsigned)tin) yo[t] += xi[ti] * wv;
                        }
                    }
                }
            }
            for (int t = 0; t < tout; t++) yo[t] *= sc;
        } else {
            const float *wf = (const float *)w->data + (size_t)oc * cin * k;
            if (stride == 1) {
                for (int ic = 0; ic < cin; ic++) {
                    const float *xi = x + ic * tin;
                    int woff = ic * k;
                    for (int j = 0; j < k; j++) {
                        float wv = wf[woff + j];
                        int off = j * dil - pad_l;
                        int t_lo = (off < 0) ? -off : 0;
                        int t_hi = tin - off;
                        if (t_hi > tout) t_hi = tout;
                        for (int t = t_lo; t < t_hi; t++) yo[t] += xi[t + off] * wv;
                    }
                }
            } else {
                for (int ic = 0; ic < cin; ic++) {
                    const float *xi = x + ic * tin;
                    int woff = ic * k;
                    for (int j = 0; j < k; j++) {
                        float wv = wf[woff + j];
                        int off = j * dil - pad_l;
                        for (int t = 0; t < tout; t++) {
                            int ti = t * stride + off;
                            if ((unsigned)ti < (unsigned)tin) yo[t] += xi[ti] * wv;
                        }
                    }
                }
            }
        }
    }
}

/* Depthwise 1D conv (groups=ch), input [ch, tin], output [ch, tout] */
static void dwconv1d_f(const float *x, int tin, const cw_tensor_t *w, int stride, int pad_l, int dil,
                       int tout, float *y) {
    const int ch = (int)w->n_out;
    const int k = (int)w->k;
    for (int c = 0; c < ch; c++) {
        const float sc = (w->dtype == CW_DTYPE_I8) ? w->scale[c] : 1.0f;
        const int8_t *wi8 = (w->dtype == CW_DTYPE_I8) ? ((const int8_t *)w->data + (size_t)c * k) : NULL;
        const float  *wf  = (w->dtype == CW_DTYPE_F32) ? ((const float *)w->data + (size_t)c * k) : NULL;
        const float *xi = x + c * tin;
        float *yo = y + c * tout;
        for (int t = 0; t < tout; t++) {
            float acc = 0.0f;
            int base = t * stride - pad_l;
            for (int j = 0; j < k; j++) {
                int ti = base + j * dil;
                if ((unsigned)ti < (unsigned)tin) {
                    float wv = wi8 ? (float)wi8[j] : wf[j];
                    acc += xi[ti] * wv;
                }
            }
            yo[t] = acc * sc;
        }
    }
}

/* Pointwise 1x1 conv (groups=1), input [cin, tlen], output [cout, tlen] */
static void pwconv1d_f(const float *x, int tlen, const cw_tensor_t *w, float *y) {
    const int cin = (int)w->n_in;
    const int cout = (int)w->n_out;
    const int is_i8 = (w->dtype == CW_DTYPE_I8);
    for (int oc = 0; oc < cout; oc++) {
        float *yo = y + oc * tlen;
        for (int t = 0; t < tlen; t++) yo[t] = 0.0f;
        if (is_i8) {
            const float sc = w->scale[oc];
            const int8_t *wi8 = (const int8_t *)w->data + (size_t)oc * cin;
            for (int ic = 0; ic < cin; ic++) {
                float wv = (float)wi8[ic];
                if (wv == 0.0f) continue;
                const float *xi = x + ic * tlen;
                for (int t = 0; t < tlen; t++) yo[t] += xi[t] * wv;
            }
            for (int t = 0; t < tlen; t++) yo[t] *= sc;
        } else {
            const float *wf = (const float *)w->data + (size_t)oc * cin;
            for (int ic = 0; ic < cin; ic++) {
                float wv = wf[ic];
                const float *xi = x + ic * tlen;
                for (int t = 0; t < tlen; t++) yo[t] += xi[t] * wv;
            }
        }
    }
}

static void linear_f(const float *x, const cw_tensor_t *w, const float *bias, float *y) {
    const int nin = (int)w->n_in;
    const int nout = (int)w->n_out;
    for (int oc = 0; oc < nout; oc++) {
        const float sc = (w->dtype == CW_DTYPE_I8) ? w->scale[oc] : 1.0f;
        const int8_t *wi8 = (w->dtype == CW_DTYPE_I8) ? ((const int8_t *)w->data + (size_t)oc * nin) : NULL;
        const float  *wf  = (w->dtype == CW_DTYPE_F32) ? ((const float *)w->data + (size_t)oc * nin) : NULL;
        float acc = 0.0f;
        for (int i = 0; i < nin; i++) {
            acc += x[i] * (wi8 ? (float)wi8[i] : wf[i]);
        }
        y[oc] = acc * sc + (bias ? bias[oc] : 0.0f);
    }
}

static void bn_eval_inplace(float *x, int ch, int tlen, const cw_bn_desc_t *d, const cw_bn_state_t *st, int relu) {
    for (int c = 0; c < ch; c++) {
        float inv_sd = 1.0f / sqrtf(st->rv[c] + 1e-5f);
        float a = d->w[c] * inv_sd;
        float b = d->b[c] - d->w[c] * st->rm[c] * inv_sd;
        float *xc = x + c * tlen;
        if (relu) {
            for (int t = 0; t < tlen; t++) xc[t] = reluf(xc[t] * a + b);
        } else {
            for (int t = 0; t < tlen; t++) xc[t] = xc[t] * a + b;
        }
    }
}

/* Exact PyTorch BatchNorm1d train() step across batch N with sample stride `stride`.
 * Normalizes activations using biased variance, updates running_var using unbiased variance (N/(N-1)). */
static void bn_train_update_inplace(float *batch, int N, int stride, int ch, int tlen,
                                    const cw_bn_desc_t *d, cw_bn_state_t *st, float mom, int relu) {
    int count = N * tlen;
    if (count < 2) {
        for (int n = 0; n < N; n++) bn_eval_inplace(batch + n * stride, ch, tlen, d, st, relu);
        return;
    }
    float inv_cnt = 1.0f / (float)count;
    float unb_mul = (float)count / (float)(count - 1);
    for (int c = 0; c < ch; c++) {
        double sum = 0.0;
        for (int n = 0; n < N; n++) {
            const float *xc = batch + n * stride + c * tlen;
            for (int t = 0; t < tlen; t++) sum += xc[t];
        }
        float mu = (float)(sum * inv_cnt);
        double sq = 0.0;
        for (int n = 0; n < N; n++) {
            const float *xc = batch + n * stride + c * tlen;
            for (int t = 0; t < tlen; t++) {
                double df = (double)xc[t] - mu;
                sq += df * df;
            }
        }
        float var_b = (float)(sq * inv_cnt);
        float var_u = var_b * unb_mul;
        st->rm[c] = (1.0f - mom) * st->rm[c] + mom * mu;
        st->rv[c] = (1.0f - mom) * st->rv[c] + mom * var_u;

        float inv_sd = 1.0f / sqrtf(var_b + 1e-5f);
        float a = d->w[c] * inv_sd;
        float b = d->b[c] - d->w[c] * mu * inv_sd;
        for (int n = 0; n < N; n++) {
            float *xc = batch + n * stride + c * tlen;
            if (relu) {
                for (int t = 0; t < tlen; t++) xc[t] = reluf(xc[t] * a + b);
            } else {
                for (int t = 0; t < tlen; t++) xc[t] = xc[t] * a + b;
            }
        }
    }
}

static void se_inplace(float *x, int ch, int tlen,
                       const cw_tensor_t *se0_w, const float *se0_b,
                       const cw_tensor_t *se2_w, const float *se2_b) {
    float avg[56], mid[16], g[56];
    float inv_t = 1.0f / (float)tlen;
    for (int c = 0; c < ch; c++) {
        float s = 0.0f;
        for (int t = 0; t < tlen; t++) s += x[c * tlen + t];
        avg[c] = s * inv_t;
    }
    linear_f(avg, se0_w, se0_b, mid);
    for (uint32_t i = 0; i < se0_w->n_out; i++) mid[i] = reluf(mid[i]);
    linear_f(mid, se2_w, se2_b, g);
    for (int c = 0; c < ch; c++) {
        float gv = sigmoidf(g[c]);
        float *xc = x + c * tlen;
        for (int t = 0; t < tlen; t++) xc[t] *= gv;
    }
}

/* Contrastive temporal pooling on [56, 9] -> [392] */
static void contrastive_pool9(const float *h, float out[392]) {
    const int C = 56;
    for (int c = 0; c < C; c++) {
        const float *hc = h + c * 9;
        float bef = (hc[0] + hc[1] + hc[2]) / 3.0f;
        float mid = (hc[3] + hc[4] + hc[5]) / 3.0f;
        float mid_max = hc[3];
        if (hc[4] > mid_max) mid_max = hc[4];
        if (hc[5] > mid_max) mid_max = hc[5];
        float aft = (hc[6] + hc[7] + hc[8]) / 3.0f;
        float d6 = hc[6] - aft, d7 = hc[7] - aft, d8 = hc[8] - aft;
        float aft_std = sqrtf((d6 * d6 + d7 * d7 + d8 * d8) / 3.0f);
        out[0 * C + c] = bef;
        out[1 * C + c] = mid;
        out[2 * C + c] = mid_max;
        out[3 * C + c] = aft;
        out[4 * C + c] = aft_std;
        out[5 * C + c] = aft - bef;
        out[6 * C + c] = mid_max - aft;
    }
}

/* Zero-spike streaming Causal AdaBN accumulators */
static void bn_acc_add(cw_bn_acc_t *acc, const float *x, int ch, int tlen) {
    for (int c = 0; c < ch; c++) {
        const float *xc = x + c * tlen;
        double s = 0.0, sq = 0.0;
        for (int t = 0; t < tlen; t++) {
            double v = (double)xc[t];
            s += v;
            sq += v * v;
        }
        acc->sum[c] += s;
        acc->sum_sq[c] += sq;
    }
    acc->count += (uint32_t)tlen;
}

static void bn_acc_reset_only(cw_bn_acc_t *acc) {
    uint32_t ch = acc->ch;
    memset(acc, 0, sizeof(*acc));
    acc->ch = ch;
}

static void bn_acc_apply_and_reset(cw_bn_acc_t *acc, cw_bn_state_t *st, float mom) {
    if (acc->count >= 2) {
        double cnt = (double)acc->count;
        double inv_cnt = 1.0 / cnt;
        double inv_unb = 1.0 / (cnt - 1.0);
        for (uint32_t c = 0; c < st->ch; c++) {
            double mu = acc->sum[c] * inv_cnt;
            double var_u = (acc->sum_sq[c] - cnt * mu * mu) * inv_unb;
            if (var_u < 0.0) var_u = 0.0;
            st->rm[c] = (1.0f - mom) * st->rm[c] + mom * (float)mu;
            st->rv[c] = (1.0f - mom) * st->rv[c] + mom * (float)var_u;
        }
    }
    bn_acc_reset_only(acc);
}

/* --------------------------------------------------------------------------- CD-CNN */
static void cw_cdcnn_eval_one_acc(const cw_cdcnn_w_t *w, const cw_bn_state_t bn[5],
                                  cw_bn_acc_t *bn_acc,
                                  const float x_norm[CW_CD_CIN * CW_CD_T], float out_p10[CW_CD_OUT]) {
    /* Shared Core-1 Internal SRAM scratch (16 KB total, 0 stack). */
    float *bufA = s_core1_scratch;
    float *bufB = s_core1_scratch + 2016;
    static float pool[392];
    static float fc1[36];

    conv1d_f(x_norm, 36, &w->b0_w, 1, 2, 1, 36, bufA);
    if (bn_acc) bn_acc_add(&bn_acc[0], bufA, 24, 36);
    bn_eval_inplace(bufA, 24, 36, &w->b1_bn, &bn[0], 1);

    dwconv1d_f(bufA, 36, &w->b3_dw, 2, 2, 1, 18, bufB);
    pwconv1d_f(bufB, 18, &w->b3_pw, bufA);
    if (bn_acc) bn_acc_add(&bn_acc[1], bufA, 36, 18);
    bn_eval_inplace(bufA, 36, 18, &w->b3_bn, &bn[1], 1);
    se_inplace(bufA, 36, 18, &w->b3_se0_w, w->b3_se0_b, &w->b3_se2_w, w->b3_se2_b);

    dwconv1d_f(bufA, 18, &w->b4_dw, 2, 2, 1, 9, bufB);
    pwconv1d_f(bufB, 9, &w->b4_pw, bufA);
    if (bn_acc) bn_acc_add(&bn_acc[2], bufA, 48, 9);
    bn_eval_inplace(bufA, 48, 9, &w->b4_bn, &bn[2], 1);
    se_inplace(bufA, 48, 9, &w->b4_se0_w, w->b4_se0_b, &w->b4_se2_w, w->b4_se2_b);

    dwconv1d_f(bufA, 9, &w->b5_dw, 1, 4, 2, 9, bufB);
    pwconv1d_f(bufB, 9, &w->b6_pw, bufA);
    if (bn_acc) bn_acc_add(&bn_acc[3], bufA, 56, 9);
    bn_eval_inplace(bufA, 56, 9, &w->b7_bn, &bn[3], 1);

    contrastive_pool9(bufA, pool);
    linear_f(pool, &w->fc1_w, w->fc1_b, fc1);
    if (bn_acc) bn_acc_add(&bn_acc[4], fc1, 36, 1);
    bn_eval_inplace(fc1, 36, 1, &w->fc1_bn, &bn[4], 1);
    linear_f(fc1, &w->hd_w, w->hd_b, out_p10);
    softmax_n(out_p10, 10);
}

void cw_cdcnn_eval_one(const cw_cdcnn_w_t *w, const cw_bn_state_t bn[5],
                       const float x_norm[CW_CD_CIN * CW_CD_T], float out_p10[CW_CD_OUT]) {
    cw_cdcnn_eval_one_acc(w, bn, NULL, x_norm, out_p10);
}

void cw_cdcnn_adabn_update(const cw_cdcnn_w_t *w, cw_bn_state_t bn[5],
                           const float *x_norm_batch, int N, float mom, float *scratch) {
    if (N < 2) return;
    float *A = scratch;
    float *B = scratch + (size_t)N * CD_ACT_STRIDE;

    for (int n = 0; n < N; n++) {
        conv1d_f(x_norm_batch + (size_t)n * CW_CD_CIN * CW_CD_T, 36, &w->b0_w, 1, 2, 1, 36, A + (size_t)n * CD_ACT_STRIDE);
    }
    bn_train_update_inplace(A, N, CD_ACT_STRIDE, 24, 36, &w->b1_bn, &bn[0], mom, 1);

    for (int n = 0; n < N; n++) {
        dwconv1d_f(A + (size_t)n * CD_ACT_STRIDE, 36, &w->b3_dw, 2, 2, 1, 18, B + (size_t)n * CD_ACT_STRIDE);
        pwconv1d_f(B + (size_t)n * CD_ACT_STRIDE, 18, &w->b3_pw, A + (size_t)n * CD_ACT_STRIDE);
    }
    bn_train_update_inplace(A, N, CD_ACT_STRIDE, 36, 18, &w->b3_bn, &bn[1], mom, 1);
    for (int n = 0; n < N; n++) {
        se_inplace(A + (size_t)n * CD_ACT_STRIDE, 36, 18, &w->b3_se0_w, w->b3_se0_b, &w->b3_se2_w, w->b3_se2_b);
    }

    for (int n = 0; n < N; n++) {
        dwconv1d_f(A + (size_t)n * CD_ACT_STRIDE, 18, &w->b4_dw, 2, 2, 1, 9, B + (size_t)n * CD_ACT_STRIDE);
        pwconv1d_f(B + (size_t)n * CD_ACT_STRIDE, 9, &w->b4_pw, A + (size_t)n * CD_ACT_STRIDE);
    }
    bn_train_update_inplace(A, N, CD_ACT_STRIDE, 48, 9, &w->b4_bn, &bn[2], mom, 1);
    for (int n = 0; n < N; n++) {
        se_inplace(A + (size_t)n * CD_ACT_STRIDE, 48, 9, &w->b4_se0_w, w->b4_se0_b, &w->b4_se2_w, w->b4_se2_b);
    }

    for (int n = 0; n < N; n++) {
        dwconv1d_f(A + (size_t)n * CD_ACT_STRIDE, 9, &w->b5_dw, 1, 4, 2, 9, B + (size_t)n * CD_ACT_STRIDE);
        pwconv1d_f(B + (size_t)n * CD_ACT_STRIDE, 9, &w->b6_pw, A + (size_t)n * CD_ACT_STRIDE);
    }
    bn_train_update_inplace(A, N, CD_ACT_STRIDE, 56, 9, &w->b7_bn, &bn[3], mom, 1);

    for (int n = 0; n < N; n++) {
        float pool[392];
        contrastive_pool9(A + (size_t)n * CD_ACT_STRIDE, pool);
        linear_f(pool, &w->fc1_w, w->fc1_b, B + (size_t)n * 36);
    }
    bn_train_update_inplace(B, N, 36, 36, 1, &w->fc1_bn, &bn[4], mom, 1);
}

/* --------------------------------------------------------------------------- PTCM (H8_v2) */
/* AC order: 0=FALL, 1=LIE_DOWN, 2=BEND, 3=SIT_DOWN, 4=STAND_UP */
static const uint8_t DEN_VALID[3][5] = {
    /* DUNG  */ {1, 1, 1, 1, 0},
    /* NGOI  */ {1, 1, 0, 0, 1},
    /* NAM   */ {1, 0, 0, 0, 1},
};
static const uint8_t DEN_NEXT[3][5] = {
    /* DUNG  */ {2, 2, 0, 1, 0},
    /* NGOI  */ {2, 2, 0, 1, 0},
    /* NAM   */ {2, 2, 0, 1, 0},
};

static int tb_hinh_avg(int n_hinh, const float *th, const float *H, float a, float b, float out[CW_HINH_DIM]) {
    if (n_hinh <= 0) return 0;
    int cnt = 0;
    memset(out, 0, sizeof(float) * CW_HINH_DIM);
    for (int i = 0; i < n_hinh; i++) {
        if (th[i] >= a && th[i] < b) {
            const float *Hi = H + i * CW_HINH_DIM;
            for (int j = 0; j < CW_HINH_DIM; j++) out[j] += Hi[j];
            cnt++;
        }
    }
    if (cnt == 0) return 0;
    float inv = 1.0f / (float)cnt;
    for (int j = 0; j < CW_HINH_DIM; j++) out[j] *= inv;
    return 1;
}

/* Compute p6 = tn8.sang6(tn8.ve9(p10)): [FALL, LIE_DOWN, NONE, BEND, SIT_DOWN, STAND_UP] */
static void p10_to_p6_dt(const float p10[10], float p6[6]) {
    p6[0] = p10[IDX_FALL];
    p6[1] = p10[IDX_LIE];
    p6[2] = p10[IDX_WALK] + p10[IDX_STAND] + p10[IDX_STILL] + p10[IDX_DOWN] + p10[IDX_EMPTY];
    p6[3] = p10[IDX_BEND];
    p6[4] = p10[IDX_SIT];
    p6[5] = p10[IDX_STAND_UP];
}

/* Convert p9[:, [2,6,7]] = [WALK+STAND, STILL, DOWN] */
static void p10_to_posture3(const float p10[10], float pr[3]) {
    pr[0] = p10[IDX_WALK] + p10[IDX_STAND];
    pr[1] = p10[IDX_STILL];
    pr[2] = p10[IDX_DOWN];
}

typedef struct {
    int start_idx;  /* index into event window list */
    int len;
} ev_span_t;

void cw_ptcm_run(const cw_ptcm_w_t *w, int N, const float *ws, const float *p10,
                 const float *env_all, const float *spec_all, const float *dop_all,
                 int n_hinh, const float *th_hinh, const float *H_hinh,
                 float wait_s, int tre, float *out_lp_h8, uint8_t *out_dg_h8) {
    /* Copy initial p6_dt into out_lp_h8 */
    for (int i = 0; i < N; i++) {
        p10_to_p6_dt(p10 + i * 10, out_lp_h8 + i * 6);
        out_dg_h8[i] = DG_NONE;
    }
    if (N <= 0) return;

    /* Find events: contiguous steps (ws diff == 0.5) where p6[2] < 0.5 */
    ev_span_t *evs = (ev_span_t *)cw_alloc_big((size_t)(N + 1) * sizeof(ev_span_t));
    int *ev_idx = (int *)cw_alloc_big((size_t)N * sizeof(int));
    if (!evs || !ev_idx) {
        cw_free_big(evs);
        cw_free_big(ev_idx);
        return;
    }

    int K = 0, cur_s = 0, cur_l = 0, idx_pos = 0;
    for (int i = 0; i < N; i++) {
        int on = (out_lp_h8[i * 6 + 2] < 0.5f);
        if (on && cur_l > 0 && fabsf(ws[i] - ws[ev_idx[idx_pos - 1]] - 0.5f) < 0.01f) {
            ev_idx[idx_pos++] = i;
            cur_l++;
        } else {
            if (cur_l > 0) {
                evs[K].start_idx = cur_s;
                evs[K].len = cur_l;
                K++;
            }
            if (on) {
                cur_s = idx_pos;
                cur_l = 1;
                ev_idx[idx_pos++] = i;
            } else {
                cur_l = 0;
            }
        }
    }
    if (cur_l > 0) {
        evs[K].start_idx = cur_s;
        evs[K].len = cur_l;
        K++;
    }

    if (K == 0) {
        cw_free_big(evs);
        cw_free_big(ev_idx);
        return;
    }

    /* Per-window scalar features needed by PTCM */
    float *d_rat = (float *)cw_alloc_big((size_t)N * sizeof(float));
    float *spec_rat = (float *)cw_alloc_big((size_t)N * sizeof(float));
    float *e_drop = (float *)cw_alloc_big((size_t)N * sizeof(float));
    float *e_rise = (float *)cw_alloc_big((size_t)N * sizeof(float));
    float *e_aft_std = (float *)cw_alloc_big((size_t)N * sizeof(float));
    float *e_pk_pos = (float *)cw_alloc_big((size_t)N * sizeof(float));
    for (int i = 0; i < N; i++) {
        const float *D = dop_all + (size_t)i * 10 * 36;
        float mx = -1e30f;
        for (int t = 12; t < 24; t++) {
            float hi = 0.25f * (cleanf(D[4 * 36 + t]) + cleanf(D[5 * 36 + t]) + cleanf(D[6 * 36 + t]) + cleanf(D[7 * 36 + t]));
            float lo = 0.5f * (cleanf(D[0 * 36 + t]) + cleanf(D[1 * 36 + t]));
            if (!isfinite(D[4 * 36 + t])) hi = -20.0f; /* safe match for nan=-20 */
            float v = hi - lo;
            if (v > mx) mx = v;
        }
        d_rat[i] = mx;

        const float *S = spec_all + (size_t)i * 6 * 18;
        mx = -1e30f;
        for (int t = 6; t < 12; t++) {
            float s3 = isfinite(S[3 * 18 + t]) ? S[3 * 18 + t] : -20.0f;
            float s4 = isfinite(S[4 * 18 + t]) ? S[4 * 18 + t] : -20.0f;
            float s0 = isfinite(S[0 * 18 + t]) ? S[0 * 18 + t] : -20.0f;
            float s1 = isfinite(S[1 * 18 + t]) ? S[1 * 18 + t] : -20.0f;
            float v = 0.5f * (s3 + s4) - 0.5f * (s0 + s1);
            if (v > mx) mx = v;
        }
        spec_rat[i] = mx;

        const float *E = env_all + (size_t)i * 3 * 36;
        float pre = 0.0f; int cn_pre = 0;
        for (int t = 0; t < 12; t++) if (isfinite(E[t])) { pre += logf(E[t] > 1e-5f ? E[t] : 1e-5f); cn_pre++; }
        pre = cn_pre ? pre / cn_pre : NAN;

        float mm = -1e30f; int pk = 0; int cn_mid = 0;
        for (int t = 12; t < 24; t++) {
            if (isfinite(E[t])) {
                float v = logf(E[t] > 1e-5f ? E[t] : 1e-5f);
                if (v > mm) { mm = v; pk = t - 12; }
                cn_mid++;
            }
        }
        if (!cn_mid) mm = NAN;

        float aft = 0.0f; int cn_aft = 0;
        for (int t = 24; t < 36; t++) if (isfinite(E[t])) { aft += logf(E[t] > 1e-5f ? E[t] : 1e-5f); cn_aft++; }
        aft = cn_aft ? aft / cn_aft : NAN;
        float va = 0.0f;
        if (cn_aft > 0) {
            for (int t = 24; t < 36; t++) {
                if (isfinite(E[t])) {
                    float df = logf(E[t] > 1e-5f ? E[t] : 1e-5f) - aft;
                    va += df * df;
                }
            }
            va = sqrtf(va / cn_aft);
        }
        e_aft_std[i] = cleanf(va);
        e_drop[i] = cleanf(mm - aft);
        e_rise[i] = cleanf(mm - pre);
        e_pk_pos[i] = (float)pk / 11.0f;
    }

    /* Event features, Qn, sau, and delta hinh13 */
    float (*Q)[5] = (float (*)[5])cw_alloc_big((size_t)K * 5 * sizeof(float));
    float (*gs_all)[3][5] = (float (*)[3][5])cw_alloc_big((size_t)K * 15 * sizeof(float));
    float (*D_ev)[CW_HINH_DIM] = (float (*)[CW_HINH_DIM])cw_alloc_big((size_t)K * CW_HINH_DIM * sizeof(float));
    uint8_t *D_ok = (uint8_t *)cw_alloc_big((size_t)K);

    for (int k = 0; k < K; k++) {
        int s0 = evs[k].start_idx, elen = evs[k].len;
        const int *e = ev_idx + s0;
        float p6_mean[6] = {0}, p6_max[6] = {0};
        for (int m = 0; m < elen; m++) {
            const float *p6m = out_lp_h8 + e[m] * 6;
            for (int c = 0; c < 6; c++) {
                p6_mean[c] += p6m[c];
                if (m == 0 || p6m[c] > p6_max[c]) p6_max[c] = p6m[c];
            }
        }
        for (int c = 0; c < 6; c++) p6_mean[c] /= (float)elen;

        /* Post-event window [a, b] */
        float a_s = ws[e[elen - 1]] + 3.0f;
        float b_s = a_s + wait_s;
        if (k + 1 < K) {
            float nxt = ws[ev_idx[evs[k + 1].start_idx]];
            if (nxt < b_s) b_s = nxt;
        }
        float vs[3] = {0}, p_down_aft = 0.0f; int cn_s = 0;
        for (int i = 0; i < N; i++) {
            if (ws[i] >= a_s && ws[i] + 3.0f <= b_s) {
                float pr[3];
                p10_to_posture3(p10 + i * 10, pr);
                vs[0] += pr[0]; vs[1] += pr[1]; vs[2] += pr[2];
                p_down_aft += p10[i * 10 + IDX_DOWN];
                cn_s++;
            }
        }
        int has_s = 0;
        if (cn_s > 0) {
            vs[0] /= cn_s; vs[1] /= cn_s; vs[2] /= cn_s;
            p_down_aft /= cn_s;
            float sm = vs[0] + vs[1] + vs[2];
            if (sm > 1e-12f) {
                vs[0] /= sm; vs[1] /= sm; vs[2] /= sm;
                has_s = 1;
            }
        }

        /* Pre-event window [a_t, b_t] */
        float b_t = ws[e[0]];
        float a_t = b_t - 10.0f;
        if (k > 0) {
            int pl = evs[k - 1].len;
            float prev_end = ws[ev_idx[evs[k - 1].start_idx + pl - 1]] + 3.0f;
            if (prev_end > a_t) a_t = prev_end;
        }
        float vt[3] = {0}; int cn_t = 0;
        float p_walk_bef = 0.0f; int cn_wb = 0;
        for (int i = 0; i < N; i++) {
            if (ws[i] >= a_t && ws[i] + 3.0f <= b_t) {
                float pr[3];
                p10_to_posture3(p10 + i * 10, pr);
                vt[0] += pr[0]; vt[1] += pr[1]; vt[2] += pr[2];
                cn_t++;
            }
            if (ws[i] >= b_t - 5.0f && ws[i] + 3.0f <= b_t) {
                p_walk_bef += p10[i * 10 + IDX_WALK];
                cn_wb++;
            }
        }
        int has_t = 0;
        if (cn_t > 0) {
            vt[0] /= cn_t; vt[1] /= cn_t; vt[2] /= cn_t;
            float sm = vt[0] + vt[1] + vt[2];
            if (sm > 1e-12f) {
                vt[0] /= sm; vt[1] /= sm; vt[2] /= sm;
                has_t = 1;
            }
        }
        p_walk_bef = cn_wb ? p_walk_bef / cn_wb : 0.0f;

        float d_max = -1e30f, d_sum = 0.0f, ed_max = -1e30f, er_max = -1e30f, eas_sum = 0.0f, sr_max = -1e30f;
        int pk_i = e[0];
        for (int m = 0; m < elen; m++) {
            int i = e[m];
            if (d_rat[i] > d_max) d_max = d_rat[i];
            d_sum += d_rat[i];
            if (e_drop[i] > ed_max) ed_max = e_drop[i];
            if (e_rise[i] > er_max) { er_max = e_rise[i]; pk_i = i; }
            eas_sum += e_aft_std[i];
            if (spec_rat[i] > sr_max) sr_max = spec_rat[i];
        }

        float f32[CW_PTCM_DIM];
        for (int c = 0; c < 6; c++) f32[c] = p6_mean[c];
        for (int c = 0; c < 6; c++) f32[6 + c] = p6_max[c];
        f32[12] = logf((float)elen);
        f32[13] = has_s ? vs[0] : (1.0f / 3.0f);
        f32[14] = has_s ? vs[1] : (1.0f / 3.0f);
        f32[15] = has_s ? vs[2] : (1.0f / 3.0f);
        f32[16] = has_s ? 1.0f : 0.0f;
        f32[17] = has_t ? vt[0] : (1.0f / 3.0f);
        f32[18] = has_t ? vt[1] : (1.0f / 3.0f);
        f32[19] = has_t ? vt[2] : (1.0f / 3.0f);
        f32[20] = has_t ? 1.0f : 0.0f;
        f32[21] = d_max;
        f32[22] = d_sum / (float)elen;
        f32[23] = ed_max;
        f32[24] = er_max;
        f32[25] = eas_sum / (float)elen;
        f32[26] = e_pk_pos[pk_i];
        f32[27] = sr_max;
        f32[28] = logf((p6_mean[0] + 1e-4f) / (p6_mean[1] + 1e-4f));
        f32[29] = p_walk_bef;
        f32[30] = p_down_aft;
        f32[31] = p6_max[2]; /* will overwrite with min below */
        float p6_2_min = p6_max[2];
        for (int m = 0; m < elen; m++) if (out_lp_h8[e[m] * 6 + 2] < p6_2_min) p6_2_min = out_lp_h8[e[m] * 6 + 2];
        f32[31] = p6_2_min;

        /* StandardScaler + 5-class LR */
        float logits[5];
        for (int c = 0; c < 5; c++) {
            float acc = w->inter[c];
            for (int j = 0; j < CW_PTCM_DIM; j++) {
                float fj = cleanf(f32[j]);
                float z = (fj - w->mean[j]) / (w->scale[j] > 1e-12f ? w->scale[j] : 1.0f);
                acc += w->coef[c * CW_PTCM_DIM + j] * z;
            }
            logits[c] = acc;
        }
        softmax_n(logits, 5);
        float qs = 0.0f;
        for (int c = 0; c < 5; c++) {
            Q[k][c] = logits[c] > 1e-6f ? logits[c] : 1e-6f;
            qs += Q[k][c];
        }
        for (int c = 0; c < 5; c++) Q[k][c] /= (qs > 1e-12f ? qs : 1e-12f);

        /* gs_all[k][s][j] = sau[k][N[s,j]] (beta=1.0) */
        for (int s = 0; s < 3; s++) {
            for (int j = 0; j < 5; j++) {
                gs_all[k][s][j] = has_s ? (vs[DEN_NEXT[s][j]] > 1e-6f ? vs[DEN_NEXT[s][j]] : 1e-6f) : 1.0f;
            }
        }

        /* delta hinh13 */
        float w0 = ws[e[0]], w1 = ws[e[elen - 1]];
        float xb[CW_HINH_DIM], xa[CW_HINH_DIM];
        if (tb_hinh_avg(n_hinh, th_hinh, H_hinh, w0 - 1.5f, w0 + 0.5f, xb) &&
            tb_hinh_avg(n_hinh, th_hinh, H_hinh, w1 + 2.5f, w1 + 4.5f, xa)) {
            D_ok[k] = 1;
            for (int j = 0; j < CW_HINH_DIM; j++) D_ev[k][j] = xa[j] - xb[j];
        } else {
            D_ok[k] = 0;
        }
    }

    /* Precompute T[s][j] */
    float T[3][5];
    for (int s = 0; s < 3; s++)
        for (int j = 0; j < 5; j++)
            T[s][j] = DEN_VALID[s][j] ? 1.0f : 0.05f;

    const float gamma = 0.05f, lam = 0.1f;
    const int win_ev = 20;
    const int max_win_ev = 24;
    float A_arr[24][3], Bp_arr[24][3], E_arr[24][3][5], Xi[24][3][5];

    for (int k = 0; k < K; k++) {
        int lo = (k + 1 - win_ev) > 0 ? (k + 1 - win_ev) : 0;
        int hi = (k + 1 + tre) < K ? (k + 1 + tre) : K;
        int L = hi - lo;
        if (L > max_win_ev) { lo = hi - max_win_ev; L = max_win_ev; }

        for (int m = 0; m < L; m++) memcpy(E_arr[m], gs_all[lo + m], sizeof(float) * 15);

        for (int it = 0; it < 4; it++) {
            float a[3] = {1.0f, 0.0f, 0.0f};
            for (int m = 0; m < L; m++) {
                memcpy(A_arr[m], a, sizeof(a));
                float wsum = 0.0f, nb[3] = {0};
                float wmat[3][5];
                for (int s = 0; s < 3; s++) {
                    for (int j = 0; j < 5; j++) {
                        float v = a[s] * Q[lo + m][j] * T[s][j] * E_arr[m][s][j];
                        wmat[s][j] = v;
                        wsum += v;
                    }
                }
                float inv = 1.0f / (wsum > 1e-12f ? wsum : 1e-12f);
                for (int s = 0; s < 3; s++)
                    for (int j = 0; j < 5; j++)
                        nb[DEN_NEXT[s][j]] += wmat[s][j] * inv;
                for (int s = 0; s < 3; s++) a[s] = (1.0f - gamma) * nb[s] + gamma / 3.0f;
            }
            float bp[3] = {1.0f, 1.0f, 1.0f};
            for (int m = L - 1; m >= 0; m--) {
                memcpy(Bp_arr[m], bp, sizeof(bp));
                float pre[3] = {0}, psum = 0.0f;
                for (int s = 0; s < 3; s++) {
                    float acc = 0.0f;
                    for (int j = 0; j < 5; j++) acc += T[s][j] * Q[lo + m][j] * E_arr[m][s][j] * bp[DEN_NEXT[s][j]];
                    pre[s] = acc;
                    psum += acc;
                }
                float inv = 1.0f / (psum > 1e-12f ? psum : 1e-12f);
                for (int s = 0; s < 3; s++) pre[s] *= inv;
                float pmean = (pre[0] + pre[1] + pre[2]) / 3.0f;
                for (int s = 0; s < 3; s++) bp[s] = (1.0f - gamma) * pre[s] + gamma * pmean;
            }
            for (int m = 0; m < L; m++) {
                float wsum = 0.0f;
                for (int s = 0; s < 3; s++) {
                    for (int j = 0; j < 5; j++) {
                        float v = A_arr[m][s] * Q[lo + m][j] * T[s][j] * E_arr[m][s][j] * Bp_arr[m][DEN_NEXT[s][j]];
                        Xi[m][s][j] = v;
                        wsum += v;
                    }
                }
                float inv = 1.0f / (wsum > 1e-12f ? wsum : 1e-12f);
                for (int s = 0; s < 3; s++)
                    for (int j = 0; j < 5; j++)
                        Xi[m][s][j] *= inv;
            }

            /* M-step: solve 2x2 weighted least squares for mu[1], mu[2] (mu[0]=0) */
            double m00 = 0.0, m01 = 0.0, m11 = 0.0, n_tot = 0.0;
            double my[2][CW_HINH_DIM] = {{0}};
            for (int m = 0; m < L; m++) {
                if (!D_ok[lo + m]) continue;
                const float *Dk = D_ev[lo + m];
                for (int s = 0; s < 3; s++) {
                    for (int j = 0; j < 5; j++) {
                        double wt = Xi[m][s][j];
                        if (wt < 1e-3) continue;
                        double a3[3] = {0, 0, 0};
                        a3[DEN_NEXT[s][j]] += 1.0;
                        a3[s] -= 1.0;
                        double a1 = a3[1], a2 = a3[2];
                        m00 += wt * a1 * a1;
                        m01 += wt * a1 * a2;
                        m11 += wt * a2 * a2;
                        for (int d = 0; d < CW_HINH_DIM; d++) {
                            my[0][d] += wt * a1 * Dk[d];
                            my[1][d] += wt * a2 * Dk[d];
                        }
                        n_tot += wt;
                    }
                }
            }
            double det_raw = (m00 + 1e-6) * (m11 + 1e-6) - m01 * m01;
            int has_mu = (n_tot >= 3.0 && fabs(det_raw) > 1e-10);
            float mu[3][CW_HINH_DIM] = {{0}};
            float s2 = 1.0f;
            if (has_mu) {
                double r00 = m00 + 1e-3, r11 = m11 + 1e-3, det = r00 * r11 - m01 * m01;
                double idet = 1.0 / det;
                for (int d = 0; d < CW_HINH_DIM; d++) {
                    mu[1][d] = (float)((r11 * my[0][d] - m01 * my[1][d]) * idet);
                    mu[2][d] = (float)((-m01 * my[0][d] + r00 * my[1][d]) * idet);
                }
                double r2_sum = 0.0;
                for (int m = 0; m < L; m++) {
                    if (!D_ok[lo + m]) continue;
                    const float *Dk = D_ev[lo + m];
                    for (int s = 0; s < 3; s++) {
                        for (int j = 0; j < 5; j++) {
                            double wt = Xi[m][s][j];
                            if (wt <= 0.0) continue;
                            int ns = DEN_NEXT[s][j];
                            for (int d = 0; d < CW_HINH_DIM; d++) {
                                double df = (double)Dk[d] - ((double)mu[ns][d] - (double)mu[s][d]);
                                r2_sum += wt * df * df;
                            }
                        }
                    }
                }
                s2 = (float)(r2_sum / (n_tot * CW_HINH_DIM));
                if (s2 < 1e-6f) s2 = 1e-6f;
            }
            if (it < 3) {
                for (int m = 0; m < L; m++) {
                    if (!has_mu || !D_ok[lo + m]) {
                        memcpy(E_arr[m], gs_all[lo + m], sizeof(float) * 15);
                    } else {
                        const float *Dk = D_ev[lo + m];
                        float lg[3][5], lgm = -1e30f;
                        for (int s = 0; s < 3; s++) {
                            for (int j = 0; j < 5; j++) {
                                int ns = DEN_NEXT[s][j];
                                float sq = 0.0f;
                                for (int d = 0; d < CW_HINH_DIM; d++) {
                                    float df = Dk[d] - (mu[ns][d] - mu[s][d]);
                                    sq += df * df;
                                }
                                float v = -lam * sq / (2.0f * s2);
                                lg[s][j] = v;
                                if (v > lgm) lgm = v;
                            }
                        }
                        for (int s = 0; s < 3; s++)
                            for (int j = 0; j < 5; j++)
                                E_arr[m][s][j] = expf(lg[s][j] - lgm) * gs_all[lo + m][s][j];
                    }
                }
            }
        }

        /* Apply posterior pi for event k */
        int mk = k - lo;
        float pi[5] = {0}, pis = 0.0f;
        for (int j = 0; j < 5; j++) {
            pi[j] = Xi[mk][0][j] + Xi[mk][1][j] + Xi[mk][2][j];
            pis += pi[j];
        }
        float inv_pi = 1.0f / (pis > 1e-12f ? pis : 1e-12f);
        for (int j = 0; j < 5; j++) pi[j] *= inv_pi;
        float rsum = pi[1] + pi[2] + pi[3] + pi[4];
        float inv_r = 1.0f / (rsum > 1e-12f ? rsum : 1e-12f);
        static const uint8_t NF_COLS[4] = {1, 3, 4, 5};
        int s0 = evs[k].start_idx, elen = evs[k].len;
        for (int m = 0; m < elen; m++) {
            int i = ev_idx[s0 + m];
            float *pf = out_lp_h8 + i * 6;
            pf[0] = 0.5f * pf[0] + 0.5f * (1.0f - pf[2]) * pi[0];
            float rem = 1.0f - pf[2] - pf[0];
            for (int q = 0; q < 4; q++) pf[NF_COLS[q]] = rem * pi[1 + q] * inv_r;
            /* argmax -> dg_h8 */
            int am = 0;
            for (int c = 1; c < 6; c++) if (pf[c] > pf[am]) am = c;
            static const uint8_t MAP_DG[6] = {DG_FALL, DG_LIE, DG_NONE, DG_BEND, DG_SIT, DG_STAND_UP};
            out_dg_h8[i] = MAP_DG[am];
        }
    }

    /* Any window outside events still gets its argmax dg */
    for (int i = 0; i < N; i++) {
        const float *pf = out_lp_h8 + i * 6;
        int am = 0;
        for (int c = 1; c < 6; c++) if (pf[c] > pf[am]) am = c;
        static const uint8_t MAP_DG[6] = {DG_FALL, DG_LIE, DG_NONE, DG_BEND, DG_SIT, DG_STAND_UP};
        out_dg_h8[i] = MAP_DG[am];
    }

    cw_free_big(evs);
    cw_free_big(ev_idx);
    cw_free_big(d_rat);
    cw_free_big(spec_rat);
    cw_free_big(e_drop);
    cw_free_big(e_rise);
    cw_free_big(e_aft_std);
    cw_free_big(e_pk_pos);
    cw_free_big(Q);
    cw_free_big(gs_all);
    cw_free_big(D_ev);
    cw_free_big(D_ok);
}

/* --------------------------------------------------------------------------- 46-ch BD-TCN features */
static int searchsorted_right_idx(const float *arr, int n, float x) {
    int lo = 0, hi = n;
    while (lo < hi) {
        int mid = (lo + hi) >> 1;
        if (arr[mid] < x) lo = mid + 1;
        else hi = mid;
    }
    if (lo >= n) lo = n - 1;
    if (lo < 0) lo = 0;
    return lo;
}

void cw_build_tcn_feats_46(int N, const float *ws, const float *p10,
                           const float *lp_h8, const uint8_t *dg_h8,
                           const float *env_all, const float *spec_all, const float *dop_all,
                           int n_hinh, const float *th_hinh, const float *H_hinh,
                           float *out_x46) {
    if (N <= 0) return;

    const float a5  = 1.0f - expf(-0.5f / 5.0f);
    const float a15 = 1.0f - expf(-0.5f / 15.0f);
    const float a30 = 1.0f - expf(-0.5f / 30.0f);
    float e5 = 0.0f, e15 = 0.0f, e30 = 0.0f, d15 = 0.0f;
    float b_state = 0.0f, t_act = 0.0f, t_walk = 0.0f;
    int walk_run = 0;

    float ref_h[CW_HINH_DIM] = {0};
    float *hwn = (float *)cw_alloc_big((size_t)N * CW_HINH_DIM * sizeof(float));

    for (int i = 0; i < N; i++) {
        if (n_hinh > 0 && hwn) {
            int idx = searchsorted_right_idx(th_hinh, n_hinh, ws[i] + 1.5f);
            float nrm = 0.0f;
            for (int j = 0; j < CW_HINH_DIM; j++) {
                float v = cleanf(H_hinh[idx * CW_HINH_DIM + j]);
                hwn[i * CW_HINH_DIM + j] = v;
                nrm += v * v;
            }
            float inv = 1.0f / (sqrtf(nrm) + 1e-8f);
            for (int j = 0; j < CW_HINH_DIM; j++) hwn[i * CW_HINH_DIM + j] *= inv;
        }
    }
    if (hwn && n_hinh > 0) memcpy(ref_h, hwn, sizeof(ref_h));

    for (int i = 0; i < N; i++) {
        float *x = out_x46 + (size_t)i * CW_TCN_CIN;
        const float *p = p10 + i * 10;
        const float *h8 = lp_h8 + i * 6;
        uint8_t dg = dg_h8[i];

        /* 0..5: lp_h8 */
        for (int c = 0; c < 6; c++) x[c] = cleanf(h8[c]);
        /* 6..15: log(max(p10, 1e-6)), 16..25: p10 */
        for (int c = 0; c < 10; c++) {
            float pv = cleanf(p[c]);
            x[6 + c] = logf(pv > 1e-6f ? pv : 1e-6f);
            x[16 + c] = pv;
        }
        /* 26: p_empty, 27..29: EMA 5/15/30s, 30: EMA(p_down, 15s) */
        float pe = cleanf(p[IDX_EMPTY]);
        float pd = cleanf(p[IDX_DOWN]);
        if (i == 0) { e5 = e15 = e30 = pe; d15 = pd; }
        else {
            e5  = (1.0f - a5)  * e5  + a5  * pe;
            e15 = (1.0f - a15) * e15 + a15 * pe;
            e30 = (1.0f - a30) * e30 + a30 * pe;
            d15 = (1.0f - a15) * d15 + a15 * pd;
        }
        x[26] = pe;
        x[27] = e5;
        x[28] = e15;
        x[29] = e30;
        x[30] = d15;

        /* 31..33: causal state feats [b_down_raw, log1p(t_act), log1p(t_walk)] */
        x[31] = b_state;
        x[32] = log1pf(t_act);
        x[33] = log1pf(t_walk);
        int am = 0;
        for (int c = 1; c < 10; c++) if (p[c] > p[am]) am = c;
        if (dg == DG_FALL || dg == DG_LIE) {
            b_state = 1.0f; walk_run = 0;
        } else if (dg == DG_SIT || dg == DG_STAND_UP || dg == DG_BEND) {
            b_state = 0.0f; walk_run = 0;
        } else {
            walk_run = (am == IDX_WALK) ? (walk_run + 1) : 0;
            if (walk_run >= 3) b_state = 0.0f;
        }
        float p_act_max = p[IDX_FALL];
        if (p[IDX_LIE] > p_act_max) p_act_max = p[IDX_LIE];
        if (p[IDX_BEND] > p_act_max) p_act_max = p[IDX_BEND];
        if (p[IDX_SIT] > p_act_max) p_act_max = p[IDX_SIT];
        if (p[IDX_STAND_UP] > p_act_max) p_act_max = p[IDX_STAND_UP];
        int is_act_now = (p_act_max >= 0.5f) || (dg != DG_NONE);
        t_act = is_act_now ? 0.0f : (t_act + 0.5f);
        t_walk = (p[IDX_WALK] >= 0.5f) ? 0.0f : (t_walk + 0.5f);

        /* 34..37: kin4 = [env_rel_max, env_drop, dop_rat, spec_rat] */
        const float *E = env_all + (size_t)i * 3 * 36;
        float e0_mn = 1e30f, e0_mx = -1e30f; int e0_cn = 0;
        float e_pre_s = 0.0f; int e_pre_c = 0;
        float e_mid[12]; int e_mid_c = 0; float e_mid_mx = -1e30f, e_mid_sum = 0.0f;
        float e_aft_s = 0.0f; int e_aft_c = 0;
        float e0_clean[36];
        for (int t = 0; t < 36; t++) {
            float ev = isfinite(E[t]) ? logf(E[t] > 1e-5f ? E[t] : 1e-5f) : NAN;
            e0_clean[t] = isfinite(ev) ? ev : 0.0f;
            if (isfinite(ev)) {
                if (ev < e0_mn) e0_mn = ev;
                if (ev > e0_mx) e0_mx = ev;
                e0_cn++;
                if (t < 12) { e_pre_s += ev; e_pre_c++; }
                else if (t < 24) { if (ev > e_mid_mx) e_mid_mx = ev; e_mid_c++; }
                else { e_aft_s += ev; e_aft_c++; }
            }
        }
        float env_rel_max = e0_cn ? cleanf(e0_mx - e0_mn) : 0.0f;
        float env_drop = (e_mid_c && e_aft_c) ? cleanf(e_mid_mx - e_aft_s / e_aft_c) : 0.0f;

        const float *D = dop_all + (size_t)i * 10 * 36;
        float d_rat_mx = -1e30f;
        for (int t = 12; t < 24; t++) {
            float hi = 0.25f * ((isfinite(D[4*36+t])?D[4*36+t]:-20.0f) + (isfinite(D[5*36+t])?D[5*36+t]:-20.0f) +
                                (isfinite(D[6*36+t])?D[6*36+t]:-20.0f) + (isfinite(D[7*36+t])?D[7*36+t]:-20.0f));
            float lo = 0.5f * ((isfinite(D[0*36+t])?D[0*36+t]:-20.0f) + (isfinite(D[1*36+t])?D[1*36+t]:-20.0f));
            if (hi - lo > d_rat_mx) d_rat_mx = hi - lo;
        }
        const float *S = spec_all + (size_t)i * 6 * 18;
        float s_rat_mx = -1e30f;
        for (int t = 6; t < 12; t++) {
            float hi = 0.5f * ((isfinite(S[3*18+t])?S[3*18+t]:-20.0f) + (isfinite(S[4*18+t])?S[4*18+t]:-20.0f));
            float lo = 0.5f * ((isfinite(S[0*18+t])?S[0*18+t]:-20.0f) + (isfinite(S[1*18+t])?S[1*18+t]:-20.0f));
            if (hi - lo > s_rat_mx) s_rat_mx = hi - lo;
        }
        x[34] = env_rel_max;
        x[35] = env_drop;
        x[36] = cleanf(d_rat_mx);
        x[37] = cleanf(s_rat_mx);

        /* 38..45: phys8 = [e_shift, e_rise, e_aft_std, e_width, e_sharp, e_dmin, d_prev3, d_stand], clip [-6, 6] */
        float ep0 = 0.0f;
        for (int t = 0; t < 12; t++) ep0 += e0_clean[t];
        ep0 /= 12.0f;
        float emx0 = e0_clean[12];
        for (int t = 12; t < 24; t++) {
            e_mid[t - 12] = e0_clean[t];
            e_mid_sum += e0_clean[t];
            if (e0_clean[t] > emx0) emx0 = e0_clean[t];
        }
        float ea0 = 0.0f;
        for (int t = 24; t < 36; t++) ea0 += e0_clean[t];
        ea0 /= 12.0f;
        float eva0 = 0.0f;
        for (int t = 24; t < 36; t++) {
            float df = e0_clean[t] - ea0;
            eva0 += df * df;
        }
        float e_shift = ea0 - ep0;
        float e_rise = emx0 - ep0;
        float e_aft_std = sqrtf(eva0 / 12.0f);
        float thr = ep0 + 0.5f * (e_rise > 1e-4f ? e_rise : 1e-4f);
        int wc = 0;
        for (int t = 0; t < 12; t++) if (e_mid[t] > thr) wc++;
        float e_width = (float)wc / 12.0f;
        float e_sharp = emx0 - e_mid_sum / 12.0f;
        float dmin = e_mid[1] - e_mid[0];
        for (int t = 1; t < 11; t++) {
            float df = e_mid[t + 1] - e_mid[t];
            if (df < dmin) dmin = df;
        }
        float e_dmin = -dmin;

        float d_prev3 = 0.0f, d_stand = 0.0f;
        if (hwn && n_hinh > 0) {
            int p_idx = i >= 6 ? (i - 6) : 0;
            float dot1 = 0.0f, dot2 = 0.0f;
            for (int j = 0; j < CW_HINH_DIM; j++) {
                dot1 += hwn[i * CW_HINH_DIM + j] * hwn[p_idx * CW_HINH_DIM + j];
                dot2 += hwn[i * CW_HINH_DIM + j] * ref_h[j];
            }
            d_prev3 = 1.0f - dot1;
            d_stand = 1.0f - dot2;
            if (p[IDX_WALK] + p[IDX_STAND] > 0.75f) {
                float rn = 0.0f;
                for (int j = 0; j < CW_HINH_DIM; j++) {
                    ref_h[j] = 0.97f * ref_h[j] + 0.03f * hwn[i * CW_HINH_DIM + j];
                    rn += ref_h[j] * ref_h[j];
                }
                float inv = 1.0f / (sqrtf(rn) + 1e-8f);
                for (int j = 0; j < CW_HINH_DIM; j++) ref_h[j] *= inv;
            }
        }
        x[38] = clampf(cleanf(e_shift), -6.0f, 6.0f);
        x[39] = clampf(cleanf(e_rise), -6.0f, 6.0f);
        x[40] = clampf(cleanf(e_aft_std), -6.0f, 6.0f);
        x[41] = clampf(cleanf(e_width), -6.0f, 6.0f);
        x[42] = clampf(cleanf(e_sharp), -6.0f, 6.0f);
        x[43] = clampf(cleanf(e_dmin), -6.0f, 6.0f);
        x[44] = clampf(cleanf(d_prev3), -6.0f, 6.0f);
        x[45] = clampf(cleanf(d_stand), -6.0f, 6.0f);
    }

    cw_free_big(hwn);
}

/* --------------------------------------------------------------------------- BD-TCN (CausalTCN_10) */
/* Forward pass on channel-major [cin, T] -> p6 [T, 6] (if out_p6 != NULL).
 * If update_bn != 0, runs exact PyTorch train() BN update across the sequence [0..T). */
static void tcn_forward_seq(const cw_tcn_w_t *w, cw_bn_state_t bn[7],
                            const float *x_ch_maj, int T, int update_bn, float mom,
                            float *seq_buf, float *out_p6_if_eval) {
    float *A = seq_buf;                         /* [CH, T] */
    float *B = seq_buf + CW_TCN_CH * T;         /* [CH, T] */
    float *C = seq_buf + 2 * CW_TCN_CH * T;     /* [CH, T] scratch for dw_out & logits */

    pwconv1d_f(x_ch_maj, T, &w->in_w, A);
    if (update_bn) bn_train_update_inplace(A, 1, 0, CW_TCN_CH, T, &w->in_bn, &bn[0], mom, 1);
    else           bn_eval_inplace(A, CW_TCN_CH, T, &w->in_bn, &bn[0], 1);

    for (int bi = 0; bi < CW_TCN_NBLOCKS; bi++) {
        int d = TCN_DILATIONS[bi];
        dwconv1d_f(A, T, &w->dw[bi], 1, 2 * d, d, T, C);
        pwconv1d_f(C, T, &w->pw[bi], B);
        if (update_bn) bn_train_update_inplace(B, 1, 0, CW_TCN_CH, T, &w->bn[bi], &bn[1 + bi], mom, 1);
        else           bn_eval_inplace(B, CW_TCN_CH, T, &w->bn[bi], &bn[1 + bi], 1);
        for (int i = 0; i < CW_TCN_CH * T; i++) A[i] += B[i];
    }

    if (out_p6_if_eval) {
        pwconv1d_f(A, T, &w->hd_w, C);
        for (int t = 0; t < T; t++) {
            float p10[10];
            for (int c = 0; c < 10; c++) p10[c] = C[c * T + t] + w->hd_b[c];
            softmax_n(p10, 10);
            float p6[6] = {0};
            for (int c = 0; c < 10; c++) p6[CW_CL10_TO_K6[c]] += p10[c];
            memcpy(out_p6_if_eval + t * 6, p6, sizeof(p6));
        }
    }
}

/* Matches D2S.shift_future(x, d_steps): out[t] = x[min(t + d_steps, T - 1)] */
static void fill_tcn_window(const float *x46, int T, const cw_tcn_w_t *w,
                            int lo, int hi, int d_steps, int do_shift, float *out_ch_maj) {
    int L = hi - lo;
    for (int t = 0; t < L; t++) {
        int src_t = lo + t;
        if (do_shift) {
            src_t += d_steps;
            if (src_t >= T) src_t = T - 1;
        }
        const float *xr = x46 + (size_t)src_t * CW_TCN_CIN;
        for (int c = 0; c < CW_TCN_CIN; c++) {
            out_ch_maj[c * L + t] = (xr[c] - w->mu[c]) / w->sd[c];
        }
    }
}

static void run_tcn_seed_stream(const cw_tcn_w_t *w, cw_bn_state_t bn[7],
                                const float *x46, int T, int delay_steps, int chunk, float mom,
                                float *seq_buf, float *out_p6) {
    const int ctx = 128;
    float *x_sh = (float *)cw_alloc_big((size_t)CW_TCN_CIN * TCN_MAX_BATCH * sizeof(float));
    float *p6_tmp = (float *)cw_alloc_big((size_t)TCN_MAX_BATCH * 6 * sizeof(float));
    if (!x_sh || !p6_tmp) {
        cw_free_big(x_sh);
        cw_free_big(p6_tmp);
        return;
    }

    for (int i = 0; i < T; i += chunk) {
        int j = (i + chunk < T) ? (i + chunk) : T;
        int lo = (i - ctx > 0) ? (i - ctx) : 0;
        int L = j - lo;
        if (L > TCN_MAX_BATCH) { lo = j - TCN_MAX_BATCH; L = TCN_MAX_BATCH; }

        fill_tcn_window(x46, T, w, lo, j, delay_steps, 1, x_sh);
        tcn_forward_seq(w, bn, x_sh, L, 0, mom, seq_buf, p6_tmp);
        for (int t = i; t < j; t++) {
            memcpy(out_p6 + (size_t)t * 6, p6_tmp + (size_t)(t - lo) * 6, 6 * sizeof(float));
        }

        if (L >= 16) {
            fill_tcn_window(x46, T, w, lo, j, delay_steps, 0, x_sh);
            tcn_forward_seq(w, bn, x_sh, L, 1, mom, seq_buf, NULL);
        }
    }
    cw_free_big(x_sh);
    cw_free_big(p6_tmp);
}

/* --------------------------------------------------------------------------- Full batch & live APIs */
int cw_run_stream_batch(const cw_model_t *m, cw_state_t *st, int K, int N,
                        const float *ws_rel,
                        const float *env_all, const float *spec_all,
                        const float *dop_all, const float *x34_all,
                        int n_hinh, const float *th_hinh, const float *H_hinh,
                        float *out_p10_cd, float *out_lp_h8, float *out_x46, float *out_p6) {
    if (K < 1 || K > (int)m->n_seeds || N <= 0) return -1;
    cw_state_reset(st, m);

    float *p10_avg = (float *)cw_alloc_big((size_t)N * 10 * sizeof(float));
    float *p6_acc  = (float *)cw_alloc_big((size_t)N * 6 * sizeof(float));
    float *p6_one  = (float *)cw_alloc_big((size_t)N * 6 * sizeof(float));
    uint8_t *dg    = (uint8_t *)cw_alloc_big((size_t)N);
    if (!p10_avg || !p6_acc || !p6_one || !dg) {
        cw_free_big(p10_avg); cw_free_big(p6_acc); cw_free_big(p6_one); cw_free_big(dg);
        return -2;
    }

    const int chunk = (int)m->cnn_chunk;
    for (int s = 0; s < K; s++) {
        const cw_cdcnn_w_t *cw = &m->cd[s];
        for (int i = 0; i < N; i += chunk) {
            int bn = (i + chunk < N) ? chunk : (N - i);
            for (int b = 0; b < bn; b++) {
                const float *xr = x34_all + (size_t)(i + b) * CW_CD_CIN * CW_CD_T;
                float *xn = st->cd_chunk_buf + (size_t)b * CW_CD_CIN * CW_CD_T;
                for (int c = 0; c < CW_CD_CIN; c++) {
                    float md = cw->med[c], sd = cw->sd[c];
                    for (int t = 0; t < CW_CD_T; t++) {
                        xn[c * CW_CD_T + t] = (xr[c * CW_CD_T + t] - md) / sd;
                    }
                }
                float p10[10];
                cw_cdcnn_eval_one(cw, st->cd_bn[s], xn, p10);
                for (int c = 0; c < 10; c++) p10_avg[(i + b) * 10 + c] += p10[c];
            }
            if (bn >= 2) {
                cw_cdcnn_adabn_update(cw, st->cd_bn[s], st->cd_chunk_buf, bn, CW_ADABN_MOM, st->cd_act_buf);
            }
        }
    }
    float invK = 1.0f / (float)K;
    for (int i = 0; i < N * 10; i++) p10_avg[i] *= invK;
    if (out_p10_cd) memcpy(out_p10_cd, p10_avg, (size_t)N * 10 * sizeof(float));

    /* PTCM (d=10s -> wait_s=10, tre=1) */
    cw_ptcm_run(&m->ptcm, N, ws_rel, p10_avg, env_all, spec_all, dop_all,
                n_hinh, th_hinh, H_hinh, 10.0f, 1, out_lp_h8, dg);

    /* 46-ch features */
    cw_build_tcn_feats_46(N, ws_rel, p10_avg, out_lp_h8, dg, env_all, spec_all, dop_all,
                          n_hinh, th_hinh, H_hinh, out_x46);

    /* BD-TCN K seeds */
    for (int s = 0; s < K; s++) {
        run_tcn_seed_stream(&m->tcn[s], st->tcn_bn[s], out_x46, N,
                            (int)m->delay_steps, (int)m->tcn_chunk, CW_ADABN_MOM,
                            st->tcn_seq_buf, p6_one);
        for (int i = 0; i < N * 6; i++) p6_acc[i] += p6_one[i];
    }
    for (int i = 0; i < N * 6; i++) out_p6[i] = p6_acc[i] * invK;

    cw_free_big(p10_avg);
    cw_free_big(p6_acc);
    cw_free_big(p6_one);
    cw_free_big(dg);
    return 0;
}

/* Compute all 6 PTCM + 10 BD-TCN per-window kinematics in one pass (logf(E[t]) called once per sample). */
static void compute_win_kin(const float env[3 * 36], const float spec[6 * 18],
                            const float dop[10 * 36], cw_win_kin_t *k) {
    /* Doppler ratio (PTCM & TCN formulas preserved identically) */
    float pt_d_mx = -1e30f, d_mx = -1e30f;
    for (int t = 12; t < 24; t++) {
        float d0 = isfinite(dop[0 * 36 + t]) ? dop[0 * 36 + t] : -20.0f;
        float d1 = isfinite(dop[1 * 36 + t]) ? dop[1 * 36 + t] : -20.0f;
        float d4 = isfinite(dop[4 * 36 + t]) ? dop[4 * 36 + t] : -20.0f;
        float d5 = isfinite(dop[5 * 36 + t]) ? dop[5 * 36 + t] : -20.0f;
        float d6 = isfinite(dop[6 * 36 + t]) ? dop[6 * 36 + t] : -20.0f;
        float d7 = isfinite(dop[7 * 36 + t]) ? dop[7 * 36 + t] : -20.0f;
        float v_tcn = 0.25f * (d4 + d5 + d6 + d7) - 0.5f * (d0 + d1);
        if (v_tcn > d_mx) d_mx = v_tcn;

        float hi_p = 0.25f * (cleanf(dop[4 * 36 + t]) + cleanf(dop[5 * 36 + t]) +
                              cleanf(dop[6 * 36 + t]) + cleanf(dop[7 * 36 + t]));
        float lo_p = 0.5f * (cleanf(dop[0 * 36 + t]) + cleanf(dop[1 * 36 + t]));
        if (!isfinite(dop[4 * 36 + t])) hi_p = -20.0f;
        float v_pt = hi_p - lo_p;
        if (v_pt > pt_d_mx) pt_d_mx = v_pt;
    }
    k->pt_d_rat = pt_d_mx;
    k->d_rat = cleanf(d_mx);

    /* Spec ratio */
    float s_mx = -1e30f;
    for (int t = 6; t < 12; t++) {
        float s3 = isfinite(spec[3 * 18 + t]) ? spec[3 * 18 + t] : -20.0f;
        float s4 = isfinite(spec[4 * 18 + t]) ? spec[4 * 18 + t] : -20.0f;
        float s0 = isfinite(spec[0 * 18 + t]) ? spec[0 * 18 + t] : -20.0f;
        float s1 = isfinite(spec[1 * 18 + t]) ? spec[1 * 18 + t] : -20.0f;
        float v = 0.5f * (s3 + s4) - 0.5f * (s0 + s1);
        if (v > s_mx) s_mx = v;
    }
    k->pt_spec_rat = s_mx;
    k->spec_rat = cleanf(s_mx);

    /* Envelope log computed once for all 36 bins */
    float le[36], e0_clean[36];
    uint8_t fin[36];
    float e0_mn = 1e30f, e0_mx = -1e30f; int e0_cn = 0;
    float pre_s = 0.0f; int cn_pre = 0;
    float mm = -1e30f; int pk = 0; int cn_mid = 0;
    float aft_s = 0.0f; int cn_aft = 0;
    for (int t = 0; t < 36; t++) {
        if (isfinite(env[t])) {
            float v = logf(env[t] > 1e-5f ? env[t] : 1e-5f);
            le[t] = v;
            e0_clean[t] = v;
            fin[t] = 1;
            if (v < e0_mn) e0_mn = v;
            if (v > e0_mx) e0_mx = v;
            e0_cn++;
            if (t < 12) { pre_s += v; cn_pre++; }
            else if (t < 24) { if (v > mm) { mm = v; pk = t - 12; } cn_mid++; }
            else { aft_s += v; cn_aft++; }
        } else {
            le[t] = NAN;
            e0_clean[t] = 0.0f;
            fin[t] = 0;
        }
    }
    float pre_pt = cn_pre ? (pre_s / (float)cn_pre) : NAN;
    float mm_pt  = cn_mid ? mm : NAN;
    float aft_pt = cn_aft ? (aft_s / (float)cn_aft) : NAN;
    float va_pt = 0.0f;
    if (cn_aft > 0) {
        for (int t = 24; t < 36; t++) {
            if (fin[t]) {
                float df = le[t] - aft_pt;
                va_pt += df * df;
            }
        }
        va_pt = sqrtf(va_pt / (float)cn_aft);
    }
    k->pt_e_aft_std = cleanf(va_pt);
    k->pt_e_drop = cleanf(mm_pt - aft_pt);
    k->pt_e_rise = cleanf(mm_pt - pre_pt);
    k->pt_e_pk_pos = (float)pk / 11.0f;

    k->env_rel_max = e0_cn ? cleanf(e0_mx - e0_mn) : 0.0f;
    k->env_drop = (cn_mid && cn_aft) ? cleanf(mm_pt - aft_pt) : 0.0f;

    float ep0 = 0.0f;
    for (int t = 0; t < 12; t++) ep0 += e0_clean[t];
    ep0 /= 12.0f;
    float emx0 = e0_clean[12], e_mid_sum = 0.0f;
    for (int t = 12; t < 24; t++) {
        e_mid_sum += e0_clean[t];
        if (e0_clean[t] > emx0) emx0 = e0_clean[t];
    }
    float ea0 = 0.0f;
    for (int t = 24; t < 36; t++) ea0 += e0_clean[t];
    ea0 /= 12.0f;
    float eva0 = 0.0f;
    for (int t = 24; t < 36; t++) {
        float df = e0_clean[t] - ea0;
        eva0 += df * df;
    }
    float e_shift = ea0 - ep0;
    float e_rise = emx0 - ep0;
    float e_aft_std = sqrtf(eva0 / 12.0f);
    float thr = ep0 + 0.5f * (e_rise > 1e-4f ? e_rise : 1e-4f);
    int wc = 0;
    for (int t = 12; t < 24; t++) if (e0_clean[t] > thr) wc++;
    float e_width = (float)wc / 12.0f;
    float e_sharp = emx0 - e_mid_sum / 12.0f;
    float dmin = e0_clean[13] - e0_clean[12];
    for (int t = 13; t < 23; t++) {
        float df = e0_clean[t + 1] - e0_clean[t];
        if (df < dmin) dmin = df;
    }
    k->e_shift = clampf(cleanf(e_shift), -6.0f, 6.0f);
    k->e_rise = clampf(cleanf(e_rise), -6.0f, 6.0f);
    k->e_aft_std = clampf(cleanf(e_aft_std), -6.0f, 6.0f);
    k->e_width = clampf(cleanf(e_width), -6.0f, 6.0f);
    k->e_sharp = clampf(cleanf(e_sharp), -6.0f, 6.0f);
    k->e_dmin = clampf(cleanf(-dmin), -6.0f, 6.0f);
}

/* Zero-malloc live PTCM using pre-allocated scratch buffers and cached per-window kinematics. */
static void cw_ptcm_run_live(const cw_ptcm_w_t *w, cw_state_t *st, int N) {
    const float *ws = st->live_ws;
    const float *p10 = st->live_p10;
    const cw_win_kin_t *kin = st->live_kin;
    const float *H_hinh = st->live_h13;
    float *out_lp_h8 = st->live_lp_h8;
    uint8_t *out_dg_h8 = st->live_dg;

    for (int i = 0; i < N; i++) {
        p10_to_p6_dt(p10 + i * 10, out_lp_h8 + i * 6);
        out_dg_h8[i] = DG_NONE;
    }
    if (N <= 0) return;

    cw_ev_span_t *evs = st->ptcm_evs;
    int *ev_idx = st->ptcm_ev_idx;
    int K = 0, cur_s = 0, cur_l = 0, idx_pos = 0;
    for (int i = 0; i < N; i++) {
        int on = (out_lp_h8[i * 6 + 2] < 0.5f);
        if (on && cur_l > 0 && fabsf(ws[i] - ws[ev_idx[idx_pos - 1]] - 0.5f) < 0.01f) {
            ev_idx[idx_pos++] = i;
            cur_l++;
        } else {
            if (cur_l > 0 && K < CW_LIVE_MAX_HIST) {
                evs[K].start_idx = cur_s;
                evs[K].len = cur_l;
                K++;
            }
            if (on) {
                cur_s = idx_pos;
                cur_l = 1;
                ev_idx[idx_pos++] = i;
            } else {
                cur_l = 0;
            }
        }
    }
    if (cur_l > 0 && K < CW_LIVE_MAX_HIST) {
        evs[K].start_idx = cur_s;
        evs[K].len = cur_l;
        K++;
    }
    if (K == 0) return;

    const float wait_s = 10.0f;
    const int tre = 1;
    float (*Q)[5] = (float (*)[5])st->ptcm_Q;
    float (*gs_all)[3][5] = (float (*)[3][5])st->ptcm_gs;
    float (*D_ev)[CW_HINH_DIM] = (float (*)[CW_HINH_DIM])st->ptcm_D_ev;
    uint8_t *D_ok = st->ptcm_D_ok;

    for (int k = 0; k < K; k++) {
        int s0 = evs[k].start_idx, elen = evs[k].len;
        const int *e = ev_idx + s0;
        float p6_mean[6] = {0}, p6_max[6] = {0};
        for (int m = 0; m < elen; m++) {
            const float *p6m = out_lp_h8 + e[m] * 6;
            for (int c = 0; c < 6; c++) {
                p6_mean[c] += p6m[c];
                if (m == 0 || p6m[c] > p6_max[c]) p6_max[c] = p6m[c];
            }
        }
        for (int c = 0; c < 6; c++) p6_mean[c] /= (float)elen;

        float a_s = ws[e[elen - 1]] + 3.0f;
        float b_s = a_s + wait_s;
        if (k + 1 < K) {
            float nxt = ws[ev_idx[evs[k + 1].start_idx]];
            if (nxt < b_s) b_s = nxt;
        }
        float vs[3] = {0}, p_down_aft = 0.0f; int cn_s = 0;
        for (int i = 0; i < N; i++) {
            if (ws[i] >= a_s && ws[i] + 3.0f <= b_s) {
                float pr[3];
                p10_to_posture3(p10 + i * 10, pr);
                vs[0] += pr[0]; vs[1] += pr[1]; vs[2] += pr[2];
                p_down_aft += p10[i * 10 + IDX_DOWN];
                cn_s++;
            }
        }
        int has_s = 0;
        if (cn_s > 0) {
            vs[0] /= cn_s; vs[1] /= cn_s; vs[2] /= cn_s;
            p_down_aft /= cn_s;
            float sm = vs[0] + vs[1] + vs[2];
            if (sm > 1e-12f) {
                vs[0] /= sm; vs[1] /= sm; vs[2] /= sm;
                has_s = 1;
            }
        }

        float b_t = ws[e[0]];
        float a_t = b_t - 10.0f;
        if (k > 0) {
            int pl = evs[k - 1].len;
            float prev_end = ws[ev_idx[evs[k - 1].start_idx + pl - 1]] + 3.0f;
            if (prev_end > a_t) a_t = prev_end;
        }
        float vt[3] = {0}; int cn_t = 0;
        float p_walk_bef = 0.0f; int cn_wb = 0;
        for (int i = 0; i < N; i++) {
            if (ws[i] >= a_t && ws[i] + 3.0f <= b_t) {
                float pr[3];
                p10_to_posture3(p10 + i * 10, pr);
                vt[0] += pr[0]; vt[1] += pr[1]; vt[2] += pr[2];
                cn_t++;
            }
            if (ws[i] >= b_t - 5.0f && ws[i] + 3.0f <= b_t) {
                p_walk_bef += p10[i * 10 + IDX_WALK];
                cn_wb++;
            }
        }
        int has_t = 0;
        if (cn_t > 0) {
            vt[0] /= cn_t; vt[1] /= cn_t; vt[2] /= cn_t;
            float sm = vt[0] + vt[1] + vt[2];
            if (sm > 1e-12f) {
                vt[0] /= sm; vt[1] /= sm; vt[2] /= sm;
                has_t = 1;
            }
        }
        p_walk_bef = cn_wb ? p_walk_bef / cn_wb : 0.0f;

        float d_max = -1e30f, d_sum = 0.0f, ed_max = -1e30f, er_max = -1e30f, eas_sum = 0.0f, sr_max = -1e30f;
        int pk_i = e[0];
        for (int m = 0; m < elen; m++) {
            int i = e[m];
            const cw_win_kin_t *ki = &kin[i];
            if (ki->pt_d_rat > d_max) d_max = ki->pt_d_rat;
            d_sum += ki->pt_d_rat;
            if (ki->pt_e_drop > ed_max) ed_max = ki->pt_e_drop;
            if (ki->pt_e_rise > er_max) { er_max = ki->pt_e_rise; pk_i = i; }
            eas_sum += ki->pt_e_aft_std;
            if (ki->pt_spec_rat > sr_max) sr_max = ki->pt_spec_rat;
        }

        float f32[CW_PTCM_DIM];
        for (int c = 0; c < 6; c++) f32[c] = p6_mean[c];
        for (int c = 0; c < 6; c++) f32[6 + c] = p6_max[c];
        f32[12] = logf((float)elen);
        f32[13] = has_s ? vs[0] : (1.0f / 3.0f);
        f32[14] = has_s ? vs[1] : (1.0f / 3.0f);
        f32[15] = has_s ? vs[2] : (1.0f / 3.0f);
        f32[16] = has_s ? 1.0f : 0.0f;
        f32[17] = has_t ? vt[0] : (1.0f / 3.0f);
        f32[18] = has_t ? vt[1] : (1.0f / 3.0f);
        f32[19] = has_t ? vt[2] : (1.0f / 3.0f);
        f32[20] = has_t ? 1.0f : 0.0f;
        f32[21] = d_max;
        f32[22] = d_sum / (float)elen;
        f32[23] = ed_max;
        f32[24] = er_max;
        f32[25] = eas_sum / (float)elen;
        f32[26] = kin[pk_i].pt_e_pk_pos;
        f32[27] = sr_max;
        f32[28] = logf((p6_mean[0] + 1e-4f) / (p6_mean[1] + 1e-4f));
        f32[29] = p_walk_bef;
        f32[30] = p_down_aft;
        float p6_2_min = p6_max[2];
        for (int m = 0; m < elen; m++) if (out_lp_h8[e[m] * 6 + 2] < p6_2_min) p6_2_min = out_lp_h8[e[m] * 6 + 2];
        f32[31] = p6_2_min;

        float logits[5];
        for (int c = 0; c < 5; c++) {
            float acc = w->inter[c];
            for (int j = 0; j < CW_PTCM_DIM; j++) {
                float fj = cleanf(f32[j]);
                float z = (fj - w->mean[j]) / (w->scale[j] > 1e-12f ? w->scale[j] : 1.0f);
                acc += w->coef[c * CW_PTCM_DIM + j] * z;
            }
            logits[c] = acc;
        }
        softmax_n(logits, 5);
        float qs = 0.0f;
        for (int c = 0; c < 5; c++) {
            Q[k][c] = logits[c] > 1e-6f ? logits[c] : 1e-6f;
            qs += Q[k][c];
        }
        for (int c = 0; c < 5; c++) Q[k][c] /= (qs > 1e-12f ? qs : 1e-12f);

        for (int s = 0; s < 3; s++)
            for (int j = 0; j < 5; j++)
                gs_all[k][s][j] = has_s ? (vs[DEN_NEXT[s][j]] > 1e-6f ? vs[DEN_NEXT[s][j]] : 1e-6f) : 1.0f;

        float w0 = ws[e[0]], w1 = ws[e[elen - 1]];
        float xb[CW_HINH_DIM], xa[CW_HINH_DIM];
        if (tb_hinh_avg(N, ws, H_hinh, w0 - 1.5f, w0 + 0.5f, xb) &&
            tb_hinh_avg(N, ws, H_hinh, w1 + 2.5f, w1 + 4.5f, xa)) {
            D_ok[k] = 1;
            for (int j = 0; j < CW_HINH_DIM; j++) D_ev[k][j] = xa[j] - xb[j];
        } else {
            D_ok[k] = 0;
        }
    }

    float T[3][5];
    for (int s = 0; s < 3; s++)
        for (int j = 0; j < 5; j++)
            T[s][j] = DEN_VALID[s][j] ? 1.0f : 0.05f;

    const float gamma = 0.05f, lam = 0.1f;
    const int win_ev = 20, max_win_ev = 24;
    float A_arr[24][3], Bp_arr[24][3], E_arr[24][3][5], Xi[24][3][5];

    /* Drop cached entries that have scrolled out of the rolling history */
    int fz_n = 0;
    for (int q = 0; q < st->ptcm_fz_n; q++) {
        if (st->ptcm_fz_ws[q] < ws[0]) continue;
        if (fz_n != q) {
            st->ptcm_fz_ws[fz_n] = st->ptcm_fz_ws[q];
            memcpy(st->ptcm_fz_pi[fz_n], st->ptcm_fz_pi[q], sizeof(st->ptcm_fz_pi[0]));
        }
        fz_n++;
    }
    st->ptcm_fz_n = fz_n;

    for (int k = 0; k < K; k++) {
        const int i_end = ev_idx[evs[k].start_idx + evs[k].len - 1];
        int fz = 0;
        while (fz < st->ptcm_fz_n && st->ptcm_fz_ws[fz] != ws[i_end]) fz++;
        float pi[5] = {0};

        if (i_end < N - CW_PTCM_FREEZE && fz < st->ptcm_fz_n) {
            memcpy(pi, st->ptcm_fz_pi[fz], sizeof(pi));
        } else {
        int lo = (k + 1 - win_ev) > 0 ? (k + 1 - win_ev) : 0;
        int hi = (k + 1 + tre) < K ? (k + 1 + tre) : K;
        int L = hi - lo;
        if (L > max_win_ev) { lo = hi - max_win_ev; L = max_win_ev; }

        for (int m = 0; m < L; m++) memcpy(E_arr[m], gs_all[lo + m], sizeof(float) * 15);

        for (int it = 0; it < 4; it++) {
            float a[3] = {1.0f, 0.0f, 0.0f};
            for (int m = 0; m < L; m++) {
                memcpy(A_arr[m], a, sizeof(a));
                float wsum = 0.0f, nb[3] = {0}, wmat[3][5];
                for (int s = 0; s < 3; s++) {
                    for (int j = 0; j < 5; j++) {
                        float v = a[s] * Q[lo + m][j] * T[s][j] * E_arr[m][s][j];
                        wmat[s][j] = v;
                        wsum += v;
                    }
                }
                float inv = 1.0f / (wsum > 1e-12f ? wsum : 1e-12f);
                for (int s = 0; s < 3; s++)
                    for (int j = 0; j < 5; j++)
                        nb[DEN_NEXT[s][j]] += wmat[s][j] * inv;
                for (int s = 0; s < 3; s++) a[s] = (1.0f - gamma) * nb[s] + gamma / 3.0f;
            }
            float bp[3] = {1.0f, 1.0f, 1.0f};
            for (int m = L - 1; m >= 0; m--) {
                memcpy(Bp_arr[m], bp, sizeof(bp));
                float pre[3] = {0}, psum = 0.0f;
                for (int s = 0; s < 3; s++) {
                    float acc = 0.0f;
                    for (int j = 0; j < 5; j++) acc += T[s][j] * Q[lo + m][j] * E_arr[m][s][j] * bp[DEN_NEXT[s][j]];
                    pre[s] = acc;
                    psum += acc;
                }
                float inv = 1.0f / (psum > 1e-12f ? psum : 1e-12f);
                for (int s = 0; s < 3; s++) pre[s] *= inv;
                float pmean = (pre[0] + pre[1] + pre[2]) / 3.0f;
                for (int s = 0; s < 3; s++) bp[s] = (1.0f - gamma) * pre[s] + gamma * pmean;
            }
            for (int m = 0; m < L; m++) {
                float wsum = 0.0f;
                for (int s = 0; s < 3; s++) {
                    for (int j = 0; j < 5; j++) {
                        float v = A_arr[m][s] * Q[lo + m][j] * T[s][j] * E_arr[m][s][j] * Bp_arr[m][DEN_NEXT[s][j]];
                        Xi[m][s][j] = v;
                        wsum += v;
                    }
                }
                float inv = 1.0f / (wsum > 1e-12f ? wsum : 1e-12f);
                for (int s = 0; s < 3; s++)
                    for (int j = 0; j < 5; j++)
                        Xi[m][s][j] *= inv;
            }

            double m00 = 0.0, m01 = 0.0, m11 = 0.0, n_tot = 0.0;
            double my[2][CW_HINH_DIM] = {{0}};
            for (int m = 0; m < L; m++) {
                if (!D_ok[lo + m]) continue;
                const float *Dk = D_ev[lo + m];
                for (int s = 0; s < 3; s++) {
                    for (int j = 0; j < 5; j++) {
                        double wt = Xi[m][s][j];
                        if (wt < 1e-3) continue;
                        double a3[3] = {0, 0, 0};
                        a3[DEN_NEXT[s][j]] += 1.0;
                        a3[s] -= 1.0;
                        double a1 = a3[1], a2 = a3[2];
                        m00 += wt * a1 * a1;
                        m01 += wt * a1 * a2;
                        m11 += wt * a2 * a2;
                        for (int d = 0; d < CW_HINH_DIM; d++) {
                            my[0][d] += wt * a1 * Dk[d];
                            my[1][d] += wt * a2 * Dk[d];
                        }
                        n_tot += wt;
                    }
                }
            }
            double det_raw = (m00 + 1e-6) * (m11 + 1e-6) - m01 * m01;
            int has_mu = (n_tot >= 3.0 && fabs(det_raw) > 1e-10);
            float mu[3][CW_HINH_DIM] = {{0}};
            float s2 = 1.0f;
            if (has_mu) {
                double r00 = m00 + 1e-3, r11 = m11 + 1e-3, det = r00 * r11 - m01 * m01;
                double idet = 1.0 / det;
                for (int d = 0; d < CW_HINH_DIM; d++) {
                    mu[1][d] = (float)((r11 * my[0][d] - m01 * my[1][d]) * idet);
                    mu[2][d] = (float)((-m01 * my[0][d] + r00 * my[1][d]) * idet);
                }
                double r2_sum = 0.0;
                for (int m = 0; m < L; m++) {
                    if (!D_ok[lo + m]) continue;
                    const float *Dk = D_ev[lo + m];
                    for (int s = 0; s < 3; s++) {
                        for (int j = 0; j < 5; j++) {
                            double wt = Xi[m][s][j];
                            if (wt <= 0.0) continue;
                            int ns = DEN_NEXT[s][j];
                            for (int d = 0; d < CW_HINH_DIM; d++) {
                                double df = (double)Dk[d] - ((double)mu[ns][d] - (double)mu[s][d]);
                                r2_sum += wt * df * df;
                            }
                        }
                    }
                }
                s2 = (float)(r2_sum / (n_tot * CW_HINH_DIM));
                if (s2 < 1e-6f) s2 = 1e-6f;
            }
            if (it < 3) {
                for (int m = 0; m < L; m++) {
                    if (!has_mu || !D_ok[lo + m]) {
                        memcpy(E_arr[m], gs_all[lo + m], sizeof(float) * 15);
                    } else {
                        const float *Dk = D_ev[lo + m];
                        float lg[3][5], lgm = -1e30f;
                        for (int s = 0; s < 3; s++) {
                            for (int j = 0; j < 5; j++) {
                                int ns = DEN_NEXT[s][j];
                                float sq = 0.0f;
                                for (int d = 0; d < CW_HINH_DIM; d++) {
                                    float df = Dk[d] - (mu[ns][d] - mu[s][d]);
                                    sq += df * df;
                                }
                                float v = -lam * sq / (2.0f * s2);
                                lg[s][j] = v;
                                if (v > lgm) lgm = v;
                            }
                        }
                        for (int s = 0; s < 3; s++)
                            for (int j = 0; j < 5; j++)
                                E_arr[m][s][j] = expf(lg[s][j] - lgm) * gs_all[lo + m][s][j];
                    }
                }
            }
        }

        int mk = k - lo;
        float pis = 0.0f;
        for (int j = 0; j < 5; j++) {
            pi[j] = Xi[mk][0][j] + Xi[mk][1][j] + Xi[mk][2][j];
            pis += pi[j];
        }
        float inv_pi = 1.0f / (pis > 1e-12f ? pis : 1e-12f);
        for (int j = 0; j < 5; j++) pi[j] *= inv_pi;
        if (fz < CW_LIVE_MAX_HIST / 2) {
            st->ptcm_fz_ws[fz] = ws[i_end];
            memcpy(st->ptcm_fz_pi[fz], pi, sizeof(pi));
            if (fz == st->ptcm_fz_n) st->ptcm_fz_n++;
        }
        }
        float rsum = pi[1] + pi[2] + pi[3] + pi[4];
        float inv_r = 1.0f / (rsum > 1e-12f ? rsum : 1e-12f);
        static const uint8_t NF_COLS[4] = {1, 3, 4, 5};
        int s0 = evs[k].start_idx, elen = evs[k].len;
        for (int m = 0; m < elen; m++) {
            int i = ev_idx[s0 + m];
            float *pf = out_lp_h8 + i * 6;
            pf[0] = 0.5f * pf[0] + 0.5f * (1.0f - pf[2]) * pi[0];
            float rem = 1.0f - pf[2] - pf[0];
            for (int q = 0; q < 4; q++) pf[NF_COLS[q]] = rem * pi[1 + q] * inv_r;
        }
    }

    static const uint8_t MAP_DG[6] = {DG_FALL, DG_LIE, DG_NONE, DG_BEND, DG_SIT, DG_STAND_UP};
    for (int i = 0; i < N; i++) {
        const float *pf = out_lp_h8 + i * 6;
        int am = 0;
        for (int c = 1; c < 6; c++) if (pf[c] > pf[am]) am = c;
        out_dg_h8[i] = MAP_DG[am];
    }
}

/* Zero-malloc live 46-ch BD-TCN feature builder using cached logp10, kinematics, and normalized h13. */
static void cw_build_tcn_feats_46_live(cw_state_t *st, int N) {
    if (N <= 0) return;
    const float a5  = 1.0f - expf(-0.5f / 5.0f);
    const float a15 = 1.0f - expf(-0.5f / 15.0f);
    const float a30 = 1.0f - expf(-0.5f / 30.0f);
    float e5 = 0.0f, e15 = 0.0f, e30 = 0.0f, d15 = 0.0f;
    float b_state = 0.0f, t_act = 0.0f, t_walk = 0.0f;
    int walk_run = 0;

    float ref_h[CW_HINH_DIM];
    memcpy(ref_h, st->live_hwn, sizeof(ref_h));

    for (int i = 0; i < N; i++) {
        float *x = st->live_x46 + (size_t)i * CW_TCN_CIN;
        const float *p = st->live_p10 + i * 10;
        const float *lp = st->live_logp10 + i * 10;
        const float *h8 = st->live_lp_h8 + i * 6;
        uint8_t dg = st->live_dg[i];
        const cw_win_kin_t *ki = &st->live_kin[i];

        for (int c = 0; c < 6; c++) x[c] = cleanf(h8[c]);
        for (int c = 0; c < 10; c++) {
            x[6 + c] = lp[c];
            x[16 + c] = cleanf(p[c]);
        }

        float pe = x[16 + IDX_EMPTY];
        float pd = x[16 + IDX_DOWN];
        if (i == 0) { e5 = e15 = e30 = pe; d15 = pd; }
        else {
            e5  = (1.0f - a5)  * e5  + a5  * pe;
            e15 = (1.0f - a15) * e15 + a15 * pe;
            e30 = (1.0f - a30) * e30 + a30 * pe;
            d15 = (1.0f - a15) * d15 + a15 * pd;
        }
        x[26] = pe; x[27] = e5; x[28] = e15; x[29] = e30; x[30] = d15;

        x[31] = b_state;
        x[32] = log1pf(t_act);
        x[33] = log1pf(t_walk);
        int am = 0;
        for (int c = 1; c < 10; c++) if (p[c] > p[am]) am = c;
        if (dg == DG_FALL || dg == DG_LIE) { b_state = 1.0f; walk_run = 0; }
        else if (dg == DG_SIT || dg == DG_STAND_UP || dg == DG_BEND) { b_state = 0.0f; walk_run = 0; }
        else {
            walk_run = (am == IDX_WALK) ? (walk_run + 1) : 0;
            if (walk_run >= 3) b_state = 0.0f;
        }
        float p_act_max = p[IDX_FALL];
        if (p[IDX_LIE] > p_act_max) p_act_max = p[IDX_LIE];
        if (p[IDX_BEND] > p_act_max) p_act_max = p[IDX_BEND];
        if (p[IDX_SIT] > p_act_max) p_act_max = p[IDX_SIT];
        if (p[IDX_STAND_UP] > p_act_max) p_act_max = p[IDX_STAND_UP];
        int is_act_now = (p_act_max >= 0.5f) || (dg != DG_NONE);
        t_act = is_act_now ? 0.0f : (t_act + 0.5f);
        t_walk = (p[IDX_WALK] >= 0.5f) ? 0.0f : (t_walk + 0.5f);

        x[34] = ki->env_rel_max;
        x[35] = ki->env_drop;
        x[36] = ki->d_rat;
        x[37] = ki->spec_rat;
        x[38] = ki->e_shift;
        x[39] = ki->e_rise;
        x[40] = ki->e_aft_std;
        x[41] = ki->e_width;
        x[42] = ki->e_sharp;
        x[43] = ki->e_dmin;

        int p_idx = i >= 6 ? (i - 6) : 0;
        const float *hi = st->live_hwn + i * CW_HINH_DIM;
        const float *hp = st->live_hwn + p_idx * CW_HINH_DIM;
        float dot1 = 0.0f, dot2 = 0.0f;
        for (int j = 0; j < CW_HINH_DIM; j++) {
            dot1 += hi[j] * hp[j];
            dot2 += hi[j] * ref_h[j];
        }
        x[44] = clampf(cleanf(1.0f - dot1), -6.0f, 6.0f);
        x[45] = clampf(cleanf(1.0f - dot2), -6.0f, 6.0f);
        if (p[IDX_WALK] + p[IDX_STAND] > 0.75f) {
            float rn = 0.0f;
            for (int j = 0; j < CW_HINH_DIM; j++) {
                ref_h[j] = 0.97f * ref_h[j] + 0.03f * hi[j];
                rn += ref_h[j] * ref_h[j];
            }
            float inv = 1.0f / (sqrtf(rn) + 1e-8f);
            for (int j = 0; j < CW_HINH_DIM; j++) ref_h[j] *= inv;
        }
    }
}

/* Strictly causal O(1) commit of 1 finalized BD-TCN step into the per-seed dilated ring buffer.
 * Also accumulates pre-BN statistics into bn_acc[0..6] for zero-spike streaming Causal AdaBN. */
static void tcn_commit_one_step(const cw_tcn_w_t *tw, const cw_bn_state_t bn[7],
                                cw_bn_acc_t bn_acc[7], cw_tcn_ring_t *ring,
                                const float x46_raw[CW_TCN_CIN]) {
    float xn[CW_TCN_CIN];
    float A[CW_TCN_CH], B[CW_TCN_CH], C[CW_TCN_CH];
    for (int c = 0; c < CW_TCN_CIN; c++) xn[c] = (x46_raw[c] - tw->mu[c]) / tw->sd[c];

    pwconv1d_f(xn, 1, &tw->in_w, A);
    bn_acc_add(&bn_acc[0], A, CW_TCN_CH, 1);
    bn_eval_inplace(A, CW_TCN_CH, 1, &tw->in_bn, &bn[0], 1);

    for (int bi = 0; bi < CW_TCN_NBLOCKS; bi++) {
        const uint32_t d = TCN_DILATIONS[bi];
        const uint32_t sz = 2u * d;
        const uint32_t mask = sz - 1u;
        const uint32_t pos = ring->pos[bi];
        float *rb = ring->buf + (size_t)TCN_RING_OFF[bi] * CW_TCN_CH;
        const float *tap0 = rb + (size_t)pos * CW_TCN_CH;
        const float *tap1 = rb + (size_t)((pos - d) & mask) * CW_TCN_CH;
        const cw_tensor_t *dw = &tw->dw[bi];
        if (dw->dtype == CW_DTYPE_I8) {
            const int8_t *wi8 = (const int8_t *)dw->data;
            for (int c = 0; c < CW_TCN_CH; c++) {
                float acc = tap0[c] * (float)wi8[c * 3 + 0] +
                            tap1[c] * (float)wi8[c * 3 + 1] +
                            A[c]    * (float)wi8[c * 3 + 2];
                C[c] = acc * dw->scale[c];
            }
        } else {
            const float *wf = (const float *)dw->data;
            for (int c = 0; c < CW_TCN_CH; c++) {
                C[c] = tap0[c] * wf[c * 3 + 0] +
                       tap1[c] * wf[c * 3 + 1] +
                       A[c]    * wf[c * 3 + 2];
            }
        }
        pwconv1d_f(C, 1, &tw->pw[bi], B);
        bn_acc_add(&bn_acc[1 + bi], B, CW_TCN_CH, 1);
        bn_eval_inplace(B, CW_TCN_CH, 1, &tw->bn[bi], &bn[1 + bi], 1);

        /* Store block INPUT A into ring buffer before adding residual B */
        float *dst = rb + (size_t)pos * CW_TCN_CH;
        memcpy(dst, A, sizeof(float) * CW_TCN_CH);
        ring->pos[bi] = (uint8_t)((pos + 1u) & mask);

        for (int c = 0; c < CW_TCN_CH; c++) A[c] += B[c];
    }
}

/* Layer-by-layer Internal-SRAM tail replay (tail_len <= CW_LIVE_TCN_TAIL = 28)
 * reading committed history seamlessly from `ring`. Head evaluated ONLY at last step. */
static void tcn_tail_eval(const cw_tcn_w_t *tw, const cw_bn_state_t bn[7],
                          const cw_tcn_ring_t *ring,
                          const float *x46_tail, int tail_len,
                          float out_p6_last[CW_K6]) {
    float *A = s_core1_scratch;          /* [40, tail_len] max 1120 */
    float *x_tail = s_core1_scratch + 1120; /* [46, tail_len] max 1288 (dead after in_w) */

    for (int t = 0; t < tail_len; t++) {
        const float *xr = x46_tail + (size_t)t * CW_TCN_CIN;
        for (int c = 0; c < CW_TCN_CIN; c++) {
            x_tail[c * tail_len + t] = (xr[c] - tw->mu[c]) / tw->sd[c];
        }
    }
    pwconv1d_f(x_tail, tail_len, &tw->in_w, A);
    bn_eval_inplace(A, CW_TCN_CH, tail_len, &tw->in_bn, &bn[0], 1);

    float *B = s_core1_scratch + 1120;   /* [40, tail_len] max 1120 */
    float *C = s_core1_scratch + 2240;   /* [40, tail_len] max 1120 (total 3360 <= 4032) */

    for (int bi = 0; bi < CW_TCN_NBLOCKS; bi++) {
        const int d = TCN_DILATIONS[bi];
        const uint32_t mask = (uint32_t)(2 * d - 1);
        const uint32_t pos = ring->pos[bi];
        const float *rb = ring->buf + (size_t)TCN_RING_OFF[bi] * CW_TCN_CH;
        const cw_tensor_t *dw = &tw->dw[bi];
        const int is_i8 = (dw->dtype == CW_DTYPE_I8);

        for (int c = 0; c < CW_TCN_CH; c++) {
            const float *Ac = A + c * tail_len;
            float *Cc = C + c * tail_len;
            const float w0 = is_i8 ? (float)((const int8_t *)dw->data)[c * 3 + 0] : ((const float *)dw->data)[c * 3 + 0];
            const float w1 = is_i8 ? (float)((const int8_t *)dw->data)[c * 3 + 1] : ((const float *)dw->data)[c * 3 + 1];
            const float w2 = is_i8 ? (float)((const int8_t *)dw->data)[c * 3 + 2] : ((const float *)dw->data)[c * 3 + 2];
            const float sc = is_i8 ? dw->scale[c] : 1.0f;

            for (int t = 0; t < tail_len; t++) {
                int ti0 = t - 2 * d;
                int ti1 = t - d;
                float v0 = (ti0 >= 0) ? Ac[ti0] : rb[((pos + (uint32_t)ti0) & mask) * CW_TCN_CH + c];
                float v1 = (ti1 >= 0) ? Ac[ti1] : rb[((pos + (uint32_t)ti1) & mask) * CW_TCN_CH + c];
                Cc[t] = (v0 * w0 + v1 * w1 + Ac[t] * w2) * sc;
            }
        }
        pwconv1d_f(C, tail_len, &tw->pw[bi], B);
        bn_eval_inplace(B, CW_TCN_CH, tail_len, &tw->bn[bi], &bn[1 + bi], 1);
        const int nt = CW_TCN_CH * tail_len;
        for (int i = 0; i < nt; i++) A[i] += B[i];
    }

    /* Evaluate classification head ONLY at the final step t = tail_len - 1 */
    float a_last[CW_TCN_CH];
    const int t_last = tail_len - 1;
    for (int c = 0; c < CW_TCN_CH; c++) a_last[c] = A[c * tail_len + t_last];

    float p10[10];
    linear_f(a_last, &tw->hd_w, tw->hd_b, p10);
    softmax_n(p10, 10);
    for (int c = 0; c < CW_K6; c++) out_p6_last[c] = 0.0f;
    for (int c = 0; c < 10; c++) out_p6_last[CW_CL10_TO_K6[c]] += p10[c];
}

void cw_live_step(const cw_model_t *m, cw_state_t *st, int K,
                  float win_start_s,
                  const float env[3 * 36], const float spec[6 * 18],
                  const float dop[10 * 36], const float h13[CW_HINH_DIM],
                  float out_p6_d10[CW_K6], float out_fast_p10[10], int *out_delay_valid,
                  uint32_t *us_sicsi, uint32_t *us_cdcnn, uint32_t *us_ptcm, uint32_t *us_tcn) {
    if (K < 1) K = 1;
    if (K > (int)m->n_seeds) K = (int)m->n_seeds;

    uint32_t t0 = cw_now_us();
    float *x34 = st->live_x34;
    cw_build_sicsi(env, spec, dop, x34);
    uint32_t t1 = cw_now_us();

    /* CD-CNN ensemble with zero-spike streaming Causal AdaBN accumulation */
    float p10[10] = {0};
    float *x_norm = st->live_xnorm;
    for (int s = 0; s < K; s++) {
        const cw_cdcnn_w_t *cw = &m->cd[s];
        for (int c = 0; c < CW_CD_CIN; c++) {
            float md = cw->med[c], sd = cw->sd[c];
            for (int t = 0; t < CW_CD_T; t++) {
                x_norm[c * CW_CD_T + t] = (x34[c * CW_CD_T + t] - md) / sd;
            }
        }
        float p_s[10];
        cw_cdcnn_eval_one_acc(cw, st->cd_bn[s], st->cd_bn_acc[s], x_norm, p_s);
        for (int c = 0; c < 10; c++) p10[c] += p_s[c];
    }
    float invK = 1.0f / (float)K;
    for (int c = 0; c < 10; c++) p10[c] *= invK;
    memcpy(out_fast_p10, p10, sizeof(p10));

    int c10_fast = 0;
    for (int c = 1; c < 10; c++) if (p10[c] > p10[c10_fast]) c10_fast = c;
    if (c10_fast == IDX_EMPTY) st->cd_chunk_empty++;
    if (c10_fast == IDX_STILL || c10_fast == IDX_DOWN || c10_fast == IDX_EMPTY || c10_fast == IDX_STAND) {
        st->cd_chunk_static++;
    }

    st->cd_chunk_pos++;
    if (st->cd_chunk_pos >= CW_CD_CHUNK) {
        int skip_bn = (st->cd_chunk_empty * 4 >= CW_CD_CHUNK * 3) || (st->cd_chunk_static >= CW_CD_CHUNK);
        for (int s = 0; s < K; s++) {
            for (int l = 0; l < 5; l++) {
                if (skip_bn) bn_acc_reset_only(&st->cd_bn_acc[s][l]);
                else bn_acc_apply_and_reset(&st->cd_bn_acc[s][l], &st->cd_bn[s][l], CW_ADABN_MOM);
            }
        }
        st->cd_chunk_pos = 0;
        st->cd_chunk_empty = 0;
        st->cd_chunk_static = 0;
    }
    uint32_t t2 = cw_now_us();

    /* Compute & cache per-window kinematics, log(p10), and L2-normalized h13 once on arrival */
    cw_win_kin_t kin_cur;
    compute_win_kin(env, spec, dop, &kin_cur);
    float logp_cur[10];
    for (int c = 0; c < 10; c++) {
        float pv = cleanf(p10[c]);
        logp_cur[c] = logf(pv > 1e-6f ? pv : 1e-6f);
    }
    float hwn_cur[CW_HINH_DIM];
    float nrm = 0.0f;
    for (int j = 0; j < CW_HINH_DIM; j++) {
        float v = cleanf(h13[j]);
        hwn_cur[j] = v;
        nrm += v * v;
    }
    float inv_nrm = 1.0f / (sqrtf(nrm) + 1e-8f);
    for (int j = 0; j < CW_HINH_DIM; j++) hwn_cur[j] *= inv_nrm;

    /* Push into bounded rolling history (shift left when full, tiny ~50 KB total memmove) */
    int L = st->live_len;
    if (L >= CW_LIVE_MAX_HIST) {
        int keep = CW_LIVE_MAX_HIST - 1;
        memmove(st->live_ws,     st->live_ws + 1,           (size_t)keep * sizeof(float));
        memmove(st->live_p10,    st->live_p10 + 10,         (size_t)keep * 10 * sizeof(float));
        memmove(st->live_logp10, st->live_logp10 + 10,      (size_t)keep * 10 * sizeof(float));
        memmove(st->live_kin,    st->live_kin + 1,          (size_t)keep * sizeof(cw_win_kin_t));
        memmove(st->live_h13,    st->live_h13 + CW_HINH_DIM,(size_t)keep * CW_HINH_DIM * sizeof(float));
        memmove(st->live_hwn,    st->live_hwn + CW_HINH_DIM,(size_t)keep * CW_HINH_DIM * sizeof(float));
        L = keep;
    }
    st->live_ws[L] = win_start_s;
    memcpy(st->live_p10    + (size_t)L * 10,          p10,      10 * sizeof(float));
    memcpy(st->live_logp10 + (size_t)L * 10,          logp_cur, 10 * sizeof(float));
    st->live_kin[L] = kin_cur;
    memcpy(st->live_h13    + (size_t)L * CW_HINH_DIM, h13,      CW_HINH_DIM * sizeof(float));
    memcpy(st->live_hwn    + (size_t)L * CW_HINH_DIM, hwn_cur,  CW_HINH_DIM * sizeof(float));
    st->live_len = L + 1;
    st->live_step_total++;
    L = st->live_len;

    /* Zero-malloc live PTCM & 46-ch feature builder */
    cw_ptcm_run_live(&m->ptcm, st, L);
    uint32_t t3 = cw_now_us();
    cw_build_tcn_feats_46_live(st, L);

    /* Commit 1 finalized step (14 s old) into per-seed dilated ring buffer, then replay <=28-step SRAM tail */
    int tail_len = (L < CW_LIVE_TCN_TAIL) ? L : CW_LIVE_TCN_TAIL;
    if (L > CW_LIVE_TCN_TAIL) {
        int idx_commit = L - 1 - CW_LIVE_TCN_TAIL;
        const float *x_commit = st->live_x46 + (size_t)idx_commit * CW_TCN_CIN;
        const float *p_commit = st->live_p10 + (size_t)idx_commit * 10;
        int c10_cm = 0;
        for (int c = 1; c < 10; c++) if (p_commit[c] > p_commit[c10_cm]) c10_cm = c;
        st->tcn_chunk_n++;
        if (c10_cm == IDX_EMPTY) st->tcn_chunk_empty++;
        for (int s = 0; s < K; s++) {
            tcn_commit_one_step(&m->tcn[s], st->tcn_bn[s], st->tcn_bn_acc[s], &st->tcn_ring[s], x_commit);
        }
        st->tcn_committed_total++;
        if ((st->tcn_committed_total % CW_TCN_CHUNK) == 0) {
            int skip_tcn = (st->tcn_chunk_n > 0) && (st->tcn_chunk_empty * 4 >= st->tcn_chunk_n * 3);
            for (int s = 0; s < K; s++) {
                for (int l = 0; l < 7; l++) {
                    if (skip_tcn) bn_acc_reset_only(&st->tcn_bn_acc[s][l]);
                    else bn_acc_apply_and_reset(&st->tcn_bn_acc[s][l], &st->tcn_bn[s][l], CW_ADABN_MOM);
                }
            }
            st->tcn_chunk_empty = 0;
            st->tcn_chunk_n = 0;
        }
    }

    const float *x_tail_src = st->live_x46 + (size_t)(L - tail_len) * CW_TCN_CIN;
    float p6_acc[CW_K6] = {0};
    for (int s = 0; s < K; s++) {
        float p6_s[CW_K6];
        tcn_tail_eval(&m->tcn[s], st->tcn_bn[s], &st->tcn_ring[s], x_tail_src, tail_len, p6_s);
        for (int c = 0; c < CW_K6; c++) p6_acc[c] += p6_s[c];
    }
    for (int c = 0; c < CW_K6; c++) out_p6_d10[c] = p6_acc[c] * invK;
    if (out_delay_valid) *out_delay_valid = (L > (int)m->delay_steps) ? 1 : 0;
    uint32_t t4 = cw_now_us();

    if (us_sicsi) *us_sicsi = t1 - t0;
    if (us_cdcnn) *us_cdcnn = t2 - t1;
    if (us_ptcm)  *us_ptcm  = t3 - t2;
    if (us_tcn)   *us_tcn   = t4 - t3;
}
