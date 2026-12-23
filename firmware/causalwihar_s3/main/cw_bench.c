#include "cw_bench.h"
#include "cw_dsp.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef ESP_PLATFORM
#include "esp_timer.h"
#include "esp_heap_caps.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
static inline uint64_t now_us(void) { return (uint64_t)esp_timer_get_time(); }
static inline void *tmp_alloc(size_t n) {
    void *p = heap_caps_calloc(1, n, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    return p ? p : calloc(1, n);
}
#else
#include <time.h>
static inline uint64_t now_us(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000ULL + (uint64_t)ts.tv_nsec / 1000ULL;
}
static inline void *tmp_alloc(size_t n) { return calloc(1, n); }
#endif

static int bench_searchsorted_right(const float *arr, int n, float x) {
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

static int argmax_n(const float *x, int n) {
    int bi = 0;
    for (int i = 1; i < n; i++) if (x[i] > x[bi]) bi = i;
    return bi;
}

static float max_abs_diff(const float *a, const float *b, size_t n) {
    float mx = 0.0f;
    for (size_t i = 0; i < n; i++) {
        float d = fabsf(a[i] - b[i]);
        if (d > mx) mx = d;
    }
    return mx;
}

static int read_u32_le(const uint8_t *base, size_t *pos, size_t len, uint32_t *out) {
    if (*pos + 4 > len) return -1;
    memcpy(out, base + *pos, 4);
    *pos += 4;
    return 0;
}

static const float *read_f32_slice(const uint8_t *base, size_t *pos, size_t len, size_t cnt) {
    size_t nb = cnt * 4;
    if (*pos + nb > len) return NULL;
    const float *p = (const float *)(base + *pos);
    *pos += nb;
    return p;
}

typedef struct {
    float e_o[CW_ENV_CH * CW_WIN_ENV_T];
    float s_o[CW_SPEC_CH * CW_WIN_SPEC_T];
    float d_o[CW_DOP_CH * CW_WIN_DOP_T];
    float h_o[CW_N_GROUPS];
} cw_dsp_out_t;

int cw_run_verify_and_bench(const char *label,
                            const uint8_t *model_blob, size_t model_len,
                            const uint8_t *test_blob, size_t test_len,
                            int check_refs) {
    cw_model_t *model = (cw_model_t *)tmp_alloc(sizeof(cw_model_t));
    if (!model) {
        printf("[ERR] alloc cw_model_t failed!\n");
        fflush(stdout);
        return -1;
    }
    int rc = cw_model_load(model, model_blob, model_len);
    if (rc != 0) {
        printf("[ERR] cw_model_load(%s) failed: %d (len=%u)\n", label, rc, (unsigned)model_len);
        fflush(stdout);
        free(model);
        return rc;
    }

    if (test_len < 32 || memcmp(test_blob, "CWT1", 4) != 0) {
        printf("[ERR] Invalid test_stream magic\n");
        fflush(stdout);
        free(model);
        return -10;
    }
    size_t pos = 4;
    uint32_t ver = 0, n_win = 0, n_hinh = 0, n_pkt = 0, r0 = 0, r1 = 0, r2 = 0;
    if (read_u32_le(test_blob, &pos, test_len, &ver) ||
        read_u32_le(test_blob, &pos, test_len, &n_win) ||
        read_u32_le(test_blob, &pos, test_len, &n_hinh) ||
        read_u32_le(test_blob, &pos, test_len, &n_pkt) ||
        read_u32_le(test_blob, &pos, test_len, &r0) ||
        read_u32_le(test_blob, &pos, test_len, &r1) ||
        read_u32_le(test_blob, &pos, test_len, &r2) || ver != 1) {
        printf("[ERR] Invalid test_stream header\n");
        fflush(stdout);
        free(model);
        return -11;
    }

    const float *ws_rel     = read_f32_slice(test_blob, &pos, test_len, n_win);
    const float *env_all    = read_f32_slice(test_blob, &pos, test_len, (size_t)n_win * 3 * 36);
    const float *spec_all   = read_f32_slice(test_blob, &pos, test_len, (size_t)n_win * 6 * 18);
    const float *dop_all    = read_f32_slice(test_blob, &pos, test_len, (size_t)n_win * 10 * 36);
    const float *x34_ref    = read_f32_slice(test_blob, &pos, test_len, (size_t)n_win * 34 * 36);
    const float *th_hinh    = read_f32_slice(test_blob, &pos, test_len, n_hinh);
    const float *H_hinh     = read_f32_slice(test_blob, &pos, test_len, (size_t)n_hinh * 13);
    const float *p10_cd_ref = read_f32_slice(test_blob, &pos, test_len, (size_t)n_win * 10);
    const float *lp_h8_ref  = read_f32_slice(test_blob, &pos, test_len, (size_t)n_win * 6);
    const float *x46_ref    = read_f32_slice(test_blob, &pos, test_len, (size_t)n_win * 46);
    const float *p6_k1_ref  = read_f32_slice(test_blob, &pos, test_len, (size_t)n_win * 6);
    const float *p6_k3_ref  = read_f32_slice(test_blob, &pos, test_len, (size_t)n_win * 6);
    const float *p6_k5_ref  = read_f32_slice(test_blob, &pos, test_len, (size_t)n_win * 6);
    const float *pkt_t      = read_f32_slice(test_blob, &pos, test_len, n_pkt);
    if (!pkt_t || pos + n_pkt > test_len) {
        printf("[ERR] Truncated test_stream payload\n");
        fflush(stdout);
        free(model);
        return -12;
    }
    const uint8_t *pkt_fwi = test_blob + pos;
    pos += n_pkt;
    pos += (4 - (pos & 3)) & 3;
    if (pos + (size_t)n_pkt * 128 > test_len) {
        printf("[ERR] Truncated raw CSI payload\n");
        fflush(stdout);
        free(model);
        return -13;
    }
    const int8_t *pkt_raw = (const int8_t *)(test_blob + pos);

    printf("\n=== BENCH & VERIFY: %s (%.1f KB, dtype=%s, n_win=%u, n_pkt=%u) ===\n",
           label, (float)model_len / 1024.0f, model->dtype == CW_DTYPE_I8 ? "INT8" : "FP32",
           (unsigned)n_win, (unsigned)n_pkt);
    fflush(stdout);

    /* 1. Verify SI-CSI parity against Python build_sicsi_from_arrays */
    float *x34_got = (float *)tmp_alloc((size_t)CW_SICSI_CH * CW_SICSI_T * sizeof(float));
    if (!x34_got) {
        printf("[ERR] alloc x34_got failed!\n");
        fflush(stdout);
        free(model);
        return -14;
    }
    float sicsi_max = 0.0f;
    uint64_t t0 = now_us();
    for (uint32_t i = 0; i < n_win; i++) {
        cw_build_sicsi(env_all + (size_t)i * 3 * 36,
                       spec_all + (size_t)i * 6 * 18,
                       dop_all + (size_t)i * 10 * 36,
                       x34_got);
        float d = max_abs_diff(x34_got, x34_ref + (size_t)i * CW_SICSI_CH * CW_SICSI_T, CW_SICSI_CH * CW_SICSI_T);
        if (d > sicsi_max) sicsi_max = d;
    }
    double sicsi_ms = (double)(now_us() - t0) / (1000.0 * (double)n_win);
    printf("  [SI-CSI] max|diff| = %.3e | avg = %.3f ms/win\n", sicsi_max, sicsi_ms);
    fflush(stdout);
    free(x34_got);

    int fail = 0;

    /* 2. Raw CSI DSP throughput & sanity check (only on first call when check_refs != 0) */
    if (check_refs && n_pkt > 0) {
        cw_dsp_t *dsp = (cw_dsp_t *)tmp_alloc(sizeof(cw_dsp_t));
        cw_dsp_out_t *d_out = (cw_dsp_out_t *)tmp_alloc(sizeof(cw_dsp_out_t));
        if (dsp && d_out) {
            cw_dsp_init(dsp);
            float ws_o = 0.0f;
            int n_emitted = 0;
            double spec0_sum = 0.0;
            float spec0_min = 1e9f, spec0_max = -1e9f;
            int spec0_cnt = 0;
            uint64_t td0 = now_us();
            for (uint32_t i = 0; i < n_pkt; i++) {
                if (cw_dsp_push_packet(dsp, (double)pkt_t[i], pkt_raw + (size_t)i * 128,
                                       pkt_fwi[i], d_out->e_o, d_out->s_o, d_out->d_o, d_out->h_o, &ws_o)) {
                    n_emitted++;
                    for (int t = 0; t < CW_WIN_SPEC_T; t++) {
                        float v = d_out->s_o[t];
                        spec0_sum += (double)v;
                        if (v < spec0_min) spec0_min = v;
                        if (v > spec0_max) spec0_max = v;
                        spec0_cnt++;
                    }
                }
            }
            double dsp_total_ms = (double)(now_us() - td0) / 1000.0;
            double dsp_per_hop = dsp_total_ms / (double)(n_emitted > 0 ? n_emitted : 1);
            float spec0_avg = spec0_cnt > 0 ? (float)(spec0_sum / (double)spec0_cnt) : -99.0f;
            int dsp_fail = (n_emitted < 35) || !isfinite(spec0_avg) || (spec0_avg <= -15.0f);
            printf("  [RAW DSP] %u pkts (30s) -> %d windows | bad=%u | spec0=%.2f [%.2f..%.2f] | %.2f ms/s | %.2f ms/hop(0.5s) | %s\n",
                   (unsigned)n_pkt, n_emitted, (unsigned)dsp->n_pkt_bad,
                   spec0_avg, spec0_min, spec0_max,
                   dsp_total_ms / 30.0, dsp_per_hop, dsp_fail ? "FAIL" : "PASS");
            if (dsp_fail) fail = 1;
            fflush(stdout);
        }
        free(dsp);
        free(d_out);
    }

    /* 3. Verify & benchmark full CausalWiHAR batch stream for K = 1, 3, 5 */
    cw_state_t *st = (cw_state_t *)tmp_alloc(sizeof(cw_state_t));
    if (!st || cw_state_alloc(st, model) != 0) {
        printf("[ERR] cw_state_alloc failed!\n");
        fflush(stdout);
        free(st);
        free(model);
        return -20;
    }

    float *p10_got = (float *)tmp_alloc((size_t)n_win * 10 * sizeof(float));
    float *lp_got  = (float *)tmp_alloc((size_t)n_win * 6 * sizeof(float));
    float *x46_got = (float *)tmp_alloc((size_t)n_win * 46 * sizeof(float));
    float *p6_got  = (float *)tmp_alloc((size_t)n_win * 6 * sizeof(float));
    if (!p10_got || !lp_got || !x46_got || !p6_got) {
        printf("[ERR] tmp_alloc failed!\n");
        fflush(stdout);
        cw_state_free(st);
        free(st);
        free(model);
        free(p10_got); free(lp_got); free(x46_got); free(p6_got);
        return -21;
    }

    const int ks[3] = {1, 3, 5};
    const float *refs[3] = {p6_k1_ref, p6_k3_ref, p6_k5_ref};

    for (int ki = 0; ki < 3; ki++) {
        int K = ks[ki];
        uint64_t tb0 = now_us();
        rc = cw_run_stream_batch(model, st, K, (int)n_win, ws_rel,
                                 env_all, spec_all, dop_all, x34_ref,
                                 (int)n_hinh, th_hinh, H_hinh,
                                 p10_got, lp_got, x46_got, p6_got);
        double total_ms = (double)(now_us() - tb0) / 1000.0;
        double ms_per_hop = total_ms / (double)n_win;

        if (rc != 0) {
            printf("  [ERR] K=%d failed rc=%d\n", K, rc);
            fflush(stdout);
            fail = 1;
            continue;
        }

        int mismatch = 0;
        for (uint32_t i = 0; i < n_win; i++) {
            if (argmax_n(p6_got + i * 6, 6) != argmax_n(refs[ki] + i * 6, 6)) mismatch++;
        }
        float p6_diff = max_abs_diff(p6_got, refs[ki], (size_t)n_win * 6);
        if (K == 5) {
            float p10_diff = max_abs_diff(p10_got, p10_cd_ref, (size_t)n_win * 10);
            float lp_diff  = max_abs_diff(lp_got, lp_h8_ref, (size_t)n_win * 6);
            float x46_diff = max_abs_diff(x46_got, x46_ref, (size_t)n_win * 46);
            printf("  [K=%d] avg=%.2f ms/hop (%.1f%% of 500ms) | mismatch=%d/%u | p6=%.2e (cd=%.2e h8=%.2e x46=%.2e)\n",
                   K, ms_per_hop, 100.0 * ms_per_hop / 500.0, mismatch, (unsigned)n_win,
                   p6_diff, p10_diff, lp_diff, x46_diff);
        } else {
            printf("  [K=%d] avg=%.2f ms/hop (%.1f%% of 500ms) | mismatch=%d/%u | p6=%.2e\n",
                   K, ms_per_hop, 100.0 * ms_per_hop / 500.0, mismatch, (unsigned)n_win, p6_diff);
        }
        fflush(stdout);
        if (check_refs && model->dtype == CW_DTYPE_F32 && (mismatch > 0 || p6_diff > 1e-3f)) {
            fail = 1;
        }
#ifdef ESP_PLATFORM
        vTaskDelay(1);
#endif
    }

    /* 4. Verify & benchmark streaming cw_live_step (K=5) */
    {
        cw_state_reset(st, model);
        float p6_live[CW_K6], p10_fast[10], h13_zero[CW_HINH_DIM] = {0};
        const int delay = (int)model->delay_steps;
        int live_mm = 0, live_cmp = 0;
        double sum_tot = 0.0, max_tot = 0.0, sum_si = 0.0, sum_cd = 0.0, sum_pt = 0.0, sum_tc = 0.0;
        for (uint32_t i = 0; i < n_win; i++) {
            const float *h13_i = h13_zero;
            if (n_hinh > 0) {
                int hidx = bench_searchsorted_right(th_hinh, (int)n_hinh, ws_rel[i] + 1.5f);
                h13_i = H_hinh + (size_t)hidx * CW_HINH_DIM;
            }
            int d_ok = 0;
            uint32_t u_si = 0, u_cd = 0, u_pt = 0, u_tc = 0;
            cw_live_step(model, st, 5, ws_rel[i],
                         env_all + (size_t)i * 3 * 36,
                         spec_all + (size_t)i * 6 * 18,
                         dop_all + (size_t)i * 10 * 36,
                         h13_i, p6_live, p10_fast, &d_ok,
                         &u_si, &u_cd, &u_pt, &u_tc);
            double ms_tot = (double)(u_si + u_cd + u_pt + u_tc) / 1000.0;
            sum_tot += ms_tot;
            if (ms_tot > max_tot) max_tot = ms_tot;
            sum_si += (double)u_si / 1000.0;
            sum_cd += (double)u_cd / 1000.0;
            sum_pt += (double)u_pt / 1000.0;
            sum_tc += (double)u_tc / 1000.0;
            if ((int)i >= delay) {
                if (argmax_n(p6_live, CW_K6) != argmax_n(p6_k5_ref + (size_t)((int)i - delay) * 6, CW_K6)) {
                    live_mm++;
                }
                live_cmp++;
            }
        }
        double inv_w = 1.0 / (double)(n_win > 0 ? n_win : 1);
        printf("  [LIVE K=5] avg=%.2f max=%.2f ms/hop (si=%.2f cd=%.2f pt=%.2f tc=%.2f) | mismatch=%d/%d\n",
               sum_tot * inv_w, max_tot, sum_si * inv_w, sum_cd * inv_w, sum_pt * inv_w, sum_tc * inv_w,
               live_mm, live_cmp);
        fflush(stdout);
        if (check_refs && model->dtype == CW_DTYPE_F32 && live_mm > 10) {
            fail = 1;
        }
    }

    cw_state_free(st);
    free(st);
    free(p10_got);
    free(lp_got);
    free(x46_got);
    free(p6_got);
    if (check_refs && model->dtype == CW_DTYPE_F32 && sicsi_max > 1e-4f) fail = 1;
    free(model);
    printf("  => %s: %s\n", label, fail ? "FAIL" : "PASS");
    fflush(stdout);
    return fail;
}
