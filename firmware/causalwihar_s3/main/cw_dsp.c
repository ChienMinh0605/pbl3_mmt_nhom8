#include "cw_dsp.h"

#include <math.h>
#include <string.h>

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

/* Exact indices kept from 64 LLTF subcarriers (drop DC=0 and guard 27..37 -> 52). */
static const uint8_t KEPT_IDX[CW_SUB_KEPT] = {
    1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26,
    38, 39, 40, 41, 42, 43, 44, 45, 46, 47, 48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 58, 59, 60, 61, 62, 63
};

/* Precomputed Hann-windowed DFT tables for W=50, bins k=0..25 (initialized once). */
static uint8_t s_dft_ready = 0;
static float s_cos_tbl[26][50];
static float s_sin_tbl[26][50];

static void ensure_dft_tables(void) {
    if (s_dft_ready) return;
    for (int n = 0; n < 50; n++) {
        /* Matches np.hanning(50): 0.5 - 0.5*cos(2*pi*n/(50-1)) */
        float hw = 0.5f - 0.5f * cosf((float)(2.0 * M_PI * n / 49.0));
        for (int k = 0; k <= 25; k++) {
            double ang = 2.0 * M_PI * (double)k * (double)n / 50.0;
            s_cos_tbl[k][n] = hw * (float)cos(ang);
            s_sin_tbl[k][n] = -hw * (float)sin(ang);
        }
    }
    s_dft_ready = 1;
}

static inline float clampf(float x, float lo, float hi) {
    return x < lo ? lo : (x > hi ? hi : x);
}

static inline float safe_log_floor(float x, float floor_v) {
    if (!isfinite(x) || x < floor_v) return logf(floor_v);
    return logf(x);
}

void cw_dsp_init(cw_dsp_t *d) {
    ensure_dft_tables();
    memset(d, 0, sizeof(*d));
    d->cur_bin = -1;
    d->env_rb_head = -1;
    d->spec_head = -1;
    d->dop_head = -1;
}

int cw_csi_to_amp52(const int8_t raw[CW_RAW_LEN], uint8_t fwi, float amp52[CW_SUB_KEPT]) {
    float sum = 0.0f;
    int cnt = 0;
    for (int i = 0; i < CW_SUB_KEPT; i++) {
        int sc = KEPT_IDX[i];
        if (fwi && sc < 2) {
            amp52[i] = NAN;
            continue;
        }
        float im = (float)raw[2 * sc];
        float re = (float)raw[2 * sc + 1];
        float a = sqrtf(re * re + im * im);
        amp52[i] = a;
        if (isfinite(a)) {
            sum += a;
            cnt++;
        }
    }
    if (cnt == 0) return -1;
    float mean = sum / (float)cnt;
    if (!isfinite(mean) || mean <= 1e-6f) return -1;
    for (int i = 0; i < CW_SUB_KEPT; i++) {
        if (!isfinite(amp52[i])) amp52[i] = mean;
    }
    return 0;
}

static float median_buf_val(const float *buf, int cnt) {
    float tmp[CW_DSP_MAX_MED];
    for (int i = 0; i < cnt; i++) tmp[i] = buf[i];
    /* Partial selection sort / insertion sort (cnt <= 101, runs once per packet on 100 Hz) */
    for (int i = 1; i < cnt; i++) {
        float key = tmp[i];
        int j = i - 1;
        while (j >= 0 && tmp[j] > key) {
            tmp[j + 1] = tmp[j];
            j--;
        }
        tmp[j + 1] = key;
    }
    if (cnt & 1) return tmp[cnt / 2];
    return 0.5f * (tmp[cnt / 2 - 1] + tmp[cnt / 2]);
}

/* Compute spec frame (6 bands: [0,1),[1,2),[2,4),[4,8),[8,25), >0 Hz) from 50 samples @ 50 Hz. */
static void compute_spec_frame(const cw_dsp_t *d, float out6[CW_SPEC_CH]) {
    float pwr[26];
    memset(pwr, 0, sizeof(pwr));
    int start = (d->r50_pos - 50 + CW_DSP_MAX_50) % CW_DSP_MAX_50;
    for (int g = 0; g < CW_N_GROUPS; g++) {
        float mu = 0.0f;
        float x[50];
        for (int n = 0; n < 50; n++) {
            float v = d->r50_sh[(start + n) % CW_DSP_MAX_50][g];
            x[n] = v;
            mu += v;
        }
        mu *= 0.02f;
        for (int n = 0; n < 50; n++) x[n] -= mu;
        for (int k = 1; k <= 25; k++) {
            float re = 0.0f, im = 0.0f;
            const float *ct = s_cos_tbl[k];
            const float *st = s_sin_tbl[k];
            for (int n = 0; n < 50; n++) {
                re += x[n] * ct[n];
                im += x[n] * st[n];
            }
            pwr[k] += re * re + im * im;
        }
    }
    const float inv13 = 1.0f / (float)CW_N_GROUPS;
    for (int k = 1; k <= 25; k++) pwr[k] *= inv13;

    /* At FS=50, W=50 -> bin k corresponds to k Hz. */
    static const int LO[5] = {0, 1, 2, 4, 8};
    static const int HI[5] = {1, 2, 4, 8, 25};
    float tot = 0.0f;
    for (int k = 1; k <= 25; k++) tot += pwr[k];
    for (int b = 0; b < 5; b++) {
        float s = 0.0f;
        for (int k = LO[b]; k < HI[b]; k++) s += pwr[k];
        out6[b] = safe_log_floor(s, 1e-12f);
    }
    out6[5] = safe_log_floor(tot, 1e-12f);
}

/* Compute doppler frame (10 bands) from 50 samples @ 100 Hz (2 Hz/bin). */
static void compute_dop_frame(const cw_dsp_t *d, float out10[CW_DOP_CH]) {
    float pwr[26];
    memset(pwr, 0, sizeof(pwr));
    int start = (d->r100_pos - 50 + CW_DSP_MAX_100) % CW_DSP_MAX_100;
    for (int g = 0; g < CW_N_GROUPS; g++) {
        float x[50];
        for (int n = 0; n < 50; n++) {
            /* Causal high-pass: sample minus recent 50-sample mean */
            float v = d->r100_sh[(start + n) % CW_DSP_MAX_100][g];
            float ma = d->r100_sum[g] * 0.02f;
            x[n] = v - ma;
        }
        for (int k = 1; k <= 25; k++) {
            float re = 0.0f, im = 0.0f;
            const float *ct = s_cos_tbl[k];
            const float *st = s_sin_tbl[k];
            for (int n = 0; n < 50; n++) {
                re += x[n] * ct[n];
                im += x[n] * st[n];
            }
            pwr[k] += re * re + im * im;
        }
    }
    /* At FS=100, W=50 -> bin k corresponds to 2*k Hz: DAI = (2,4),(4,8),(8,12),(12,16),(16,20),(20,26),(26,32),(32,40),(40,51),(2,51) */
    static const int LO[10] = {1, 2, 4, 6, 8, 10, 13, 16, 20, 1};
    static const int HI[10] = {2, 4, 6, 8, 10, 13, 16, 20, 26, 26};
    for (int b = 0; b < 10; b++) {
        float s = 0.0f;
        for (int k = LO[b]; k < HI[b]; k++) s += pwr[k];
        out10[b] = safe_log_floor(s, 1e-12f);
    }
}

static void finalize_bin(cw_dsp_t *d, int bin_idx) {
    int slot = bin_idx % CW_DSP_MAX_BINS;
    if (d->bin_n > 0) {
        float inv_n = 1.0f / (float)d->bin_n;
        for (int c = 0; c < CW_SUB_KEPT; c++) d->bin_M[slot][c] = d->bin_sh_acc[c] * inv_n;
        d->bin_L[slot] = d->bin_log_acc * inv_n;
        d->bin_ok[slot] = 1;
        for (int g = 0; g < CW_N_GROUPS; g++) {
            float v = d->bin_h13_acc[g] * inv_n;
            d->h13_rb[slot][g] = v;
            d->last_h13[g] = v;
        }
        d->has_last_h13 = 1;
    } else {
        d->bin_ok[slot] = 0;
        for (int g = 0; g < CW_N_GROUPS; g++) {
            d->h13_rb[slot][g] = d->has_last_h13 ? d->last_h13[g] : 0.0f;
        }
    }

    float d2 = NAN, d1 = NAN, dl = NAN;
    if (d->bin_ok[slot] && bin_idx >= 1) {
        int s1 = (bin_idx - 1) % CW_DSP_MAX_BINS;
        if (d->bin_ok[s1]) {
            float acc = 0.0f;
            for (int c = 0; c < CW_SUB_KEPT; c++) acc += fabsf(d->bin_M[slot][c] - d->bin_M[s1][c]);
            d1 = acc / (float)CW_SUB_KEPT;
        }
    }
    if (d->bin_ok[slot] && bin_idx >= 2) {
        int s2 = (bin_idx - 2) % CW_DSP_MAX_BINS;
        if (d->bin_ok[s2]) {
            float acc = 0.0f;
            for (int c = 0; c < CW_SUB_KEPT; c++) acc += fabsf(d->bin_M[slot][c] - d->bin_M[s2][c]);
            d2 = acc / (float)CW_SUB_KEPT;
            dl = fabsf(d->bin_L[slot] - d->bin_L[s2]);
        }
    }
    d->env_rb[slot][0] = d2;
    d->env_rb[slot][1] = d1;
    d->env_rb[slot][2] = dl;
    d->env_rb_head = bin_idx;
    if (d->env_rb_cnt < CW_DSP_MAX_BINS) d->env_rb_cnt++;

    memset(d->bin_sh_acc, 0, sizeof(d->bin_sh_acc));
    memset(d->bin_h13_acc, 0, sizeof(d->bin_h13_acc));
    d->bin_log_acc = 0.0f;
    d->bin_n = 0;
}

int cw_dsp_push_packet(cw_dsp_t *d, double t_s, const int8_t raw[CW_RAW_LEN], uint8_t fwi,
                       float out_env[CW_ENV_CH * CW_WIN_ENV_T],
                       float out_spec[CW_SPEC_CH * CW_WIN_SPEC_T],
                       float out_dop[CW_DOP_CH * CW_WIN_DOP_T],
                       float out_h13[CW_N_GROUPS],
                       float *out_win_start_s) {
    static float amp52[CW_SUB_KEPT];
    d->n_pkt_total++;
    if (cw_csi_to_amp52(raw, fwi, amp52) != 0) {
        d->n_pkt_bad++;
        return 0;
    }

    float lvl = 0.0f;
    for (int c = 0; c < CW_SUB_KEPT; c++) lvl += amp52[c];
    lvl /= (float)CW_SUB_KEPT;
    if (lvl < 1e-9f) lvl = 1e-9f;

    /* Causal bad-packet rejection (BAD_LOG = 0.5 vs rolling median of up to 101 packets) */
    if (d->med_cnt >= 15) {
        float med = median_buf_val(d->med_buf, d->med_cnt);
        if (med > 1e-9f && fabsf(logf(lvl / med)) >= 0.5f) {
            d->n_pkt_bad++;
            return 0;
        }
    }
    d->med_buf[d->med_pos] = lvl;
    d->med_pos = (d->med_pos + 1) % CW_DSP_MAX_MED;
    if (d->med_cnt < CW_DSP_MAX_MED) d->med_cnt++;

    /* Normalize in-place in static scratch (avoids Xtensa GCC 15.2 -O2 zero-overhead loop stack bug). */
    static float sh52[CW_SUB_KEPT];
    static float g13[CW_N_GROUPS];
    static float h13[CW_N_GROUPS];
    const float inv_lvl = 1.0f / lvl;
    for (int c = 0; c < CW_SUB_KEPT; c++) sh52[c] = amp52[c] * inv_lvl;
    for (int g = 0; g < CW_N_GROUPS; g++) {
        float s = 0.0f;
        for (int j = 0; j < 4; j++) s += sh52[g * 4 + j];
        g13[g] = s * 0.25f;
        h13[g] = safe_log_floor(g13[g], 1e-6f);
    }
    float log_lvl = logf(lvl);

    if (!d->started) {
        d->started = 1;
        d->t0 = t_s;
        d->t_last_pkt = t_s;
        d->cur_bin = 0;
        d->next_t100 = t_s;
        d->next_t50 = t_s;
        d->next_hop_t = t_s + 9.0;  /* first full 9 s window */
        d->prev_pkt_t = t_s;
        memcpy(d->prev_sh, g13, sizeof(g13));
        d->prev_log_lvl = log_lvl;
        d->prev_amp_lvl = lvl;
        d->has_prev_pkt = 1;
    }

    if (t_s < d->t_last_pkt) {
        /* Guard against non-monotonic timestamp */
        t_s = d->t_last_pkt;
    }
    d->t_last_pkt = t_s;

    /* Interpolate onto uniform 100 Hz grid for dop_nhom */
    while (d->next_t100 <= t_s && d->has_prev_pkt) {
        float alpha = 1.0f;
        double dt = t_s - d->prev_pkt_t;
        if (dt > 1e-9) alpha = clampf((float)((d->next_t100 - d->prev_pkt_t) / dt), 0.0f, 1.0f);
        float *dst = d->r100_sh[d->r100_pos];
        for (int g = 0; g < CW_N_GROUPS; g++) {
            float v = d->prev_sh[g] + alpha * (g13[g] - d->prev_sh[g]);
            if (d->r100_cnt >= 50) {
                int old = (d->r100_pos - 50 + CW_DSP_MAX_100) % CW_DSP_MAX_100;
                d->r100_sum[g] -= d->r100_sh[old][g];
            }
            dst[g] = v;
            d->r100_sum[g] += v;
        }
        d->r100_pos = (d->r100_pos + 1) % CW_DSP_MAX_100;
        if (d->r100_cnt < 50) d->r100_cnt++;
        d->dop_hop_acc++;
        if (d->r100_cnt >= 50 && d->dop_hop_acc >= 25) {
            d->dop_hop_acc = 0;
            int next_h = d->dop_head + 1;
            compute_dop_frame(d, d->dop_rb[next_h % CW_DSP_DOP_RB]);
            d->dop_head = next_h;
            if (d->dop_cnt < CW_DSP_DOP_RB) d->dop_cnt++;
        }
        d->next_t100 += 0.01;
    }

    /* Interpolate onto uniform 50 Hz grid for spec */
    while (d->next_t50 <= t_s && d->has_prev_pkt) {
        float alpha = 1.0f;
        double dt = t_s - d->prev_pkt_t;
        if (dt > 1e-9) alpha = clampf((float)((d->next_t50 - d->prev_pkt_t) / dt), 0.0f, 1.0f);
        float *dst = d->r50_sh[d->r50_pos];
        for (int g = 0; g < CW_N_GROUPS; g++) {
            dst[g] = d->prev_sh[g] + alpha * (g13[g] - d->prev_sh[g]);
        }
        d->r50_pos = (d->r50_pos + 1) % CW_DSP_MAX_50;
        if (d->r50_cnt < 50) d->r50_cnt++;
        d->spec_hop_acc++;
        if (d->r50_cnt >= 50 && d->spec_hop_acc >= 25) {
            d->spec_hop_acc = 0;
            int next_h = d->spec_head + 1;
            compute_spec_frame(d, d->spec_rb[next_h % CW_DSP_SPEC_RB]);
            d->spec_head = next_h;
            if (d->spec_cnt < CW_DSP_SPEC_RB) d->spec_cnt++;
        }
        d->next_t50 += 0.02;
    }

    d->prev_pkt_t = t_s;
    memcpy(d->prev_sh, g13, sizeof(g13));
    d->prev_log_lvl = log_lvl;
    d->prev_amp_lvl = lvl;

    /* 0.25 s bins for env and hinh13 */
    int bin_idx = (int)floor((t_s - d->t0) / 0.25);
    if (bin_idx < 0) bin_idx = 0;
    while (d->cur_bin < bin_idx) {
        finalize_bin(d, d->cur_bin);
        d->cur_bin++;
    }
    for (int c = 0; c < CW_SUB_KEPT; c++) d->bin_sh_acc[c] += sh52[c];
    for (int g = 0; g < CW_N_GROUPS; g++) d->bin_h13_acc[g] += h13[g];
    d->bin_log_acc += log_lvl;
    d->bin_n++;

    /* Emit a 9 s window every 0.5 s once all buffers cover 9 s */
    if (t_s >= d->next_hop_t &&
        d->env_rb_cnt >= CW_WIN_ENV_T &&
        d->spec_cnt >= CW_WIN_SPEC_T &&
        d->dop_cnt >= CW_WIN_DOP_T) {
        float ws = (float)(d->next_hop_t - 6.0 - d->t0); /* [ws-3, ws+6] ends at next_hop_t */
        d->next_hop_t += 0.5;
        d->last_win_start = ws;

        for (int t = 0; t < CW_WIN_ENV_T; t++) {
            int bi = (d->env_rb_head - (CW_WIN_ENV_T - 1 - t)) % CW_DSP_MAX_BINS;
            if (bi < 0) bi += CW_DSP_MAX_BINS;
            for (int c = 0; c < CW_ENV_CH; c++) {
                out_env[c * CW_WIN_ENV_T + t] = d->env_rb[bi][c];
            }
        }
        for (int t = 0; t < CW_WIN_SPEC_T; t++) {
            int si = (d->spec_head - (CW_WIN_SPEC_T - 1 - t)) % CW_DSP_SPEC_RB;
            if (si < 0) si += CW_DSP_SPEC_RB;
            for (int c = 0; c < CW_SPEC_CH; c++) {
                out_spec[c * CW_WIN_SPEC_T + t] = d->spec_rb[si][c];
            }
        }
        for (int t = 0; t < CW_WIN_DOP_T; t++) {
            int di = (d->dop_head - (CW_WIN_DOP_T - 1 - t)) % CW_DSP_DOP_RB;
            if (di < 0) di += CW_DSP_DOP_RB;
            for (int c = 0; c < CW_DOP_CH; c++) {
                out_dop[c * CW_WIN_DOP_T + t] = d->dop_rb[di][c];
            }
        }
        /* hinh13 at ws + 1.5 s (18 bins = 4.5 s before end of 9 s window) */
        int hi = (d->env_rb_head - 18) % CW_DSP_MAX_BINS;
        if (hi < 0) hi += CW_DSP_MAX_BINS;
        memcpy(out_h13, d->h13_rb[hi], sizeof(float) * CW_N_GROUPS);
        if (out_win_start_s) *out_win_start_s = ws;
        return 1;
    }
    return 0;
}

void cw_build_sicsi(const float env[CW_ENV_CH * CW_WIN_ENV_T],
                    const float spec[CW_SPEC_CH * CW_WIN_SPEC_T],
                    const float dop[CW_DOP_CH * CW_WIN_DOP_T],
                    float out[CW_SICSI_CH * CW_SICSI_T]) {
    /* 1. nap_arr matching cham_kiem_cuoi_causalwihar.py::nap_arr():
     *    - env(3,36): log(max(E, 1e-5)), NaN -> nanmin
     *    - spec(6,18): repeat 2x along time -> (6,36), NaN -> nanmin
     *    - dop(10,36): already log, NaN -> nanmin */
    float env_mn = INFINITY, spec_mn = INFINITY, dop_mn = INFINITY;
    for (int i = 0; i < CW_ENV_CH * CW_WIN_ENV_T; i++) {
        if (isfinite(env[i])) {
            float v = logf(env[i] > 1e-5f ? env[i] : 1e-5f);
            if (v < env_mn) env_mn = v;
        }
    }
    if (!isfinite(env_mn)) env_mn = 0.0f;
    for (int i = 0; i < CW_SPEC_CH * CW_WIN_SPEC_T; i++) {
        if (isfinite(spec[i]) && spec[i] < spec_mn) spec_mn = spec[i];
    }
    if (!isfinite(spec_mn)) spec_mn = 0.0f;
    for (int i = 0; i < CW_DOP_CH * CW_WIN_DOP_T; i++) {
        if (isfinite(dop[i]) && dop[i] < dop_mn) dop_mn = dop[i];
    }
    if (!isfinite(dop_mn)) dop_mn = 0.0f;

    /* Ch 0..2: env */
    for (int c = 0; c < 3; c++) {
        for (int t = 0; t < 36; t++) {
            float v = env[c * 36 + t];
            out[c * 36 + t] = isfinite(v) ? logf(v > 1e-5f ? v : 1e-5f) : env_mn;
        }
    }
    /* Ch 3..8: spec (repeated 2x along time) */
    for (int c = 0; c < 6; c++) {
        for (int t = 0; t < 18; t++) {
            float v = spec[c * 18 + t];
            float vf = isfinite(v) ? v : spec_mn;
            out[(3 + c) * 36 + 2 * t] = vf;
            out[(3 + c) * 36 + 2 * t + 1] = vf;
        }
    }
    /* Ch 9..18: dop_nhom */
    for (int c = 0; c < 10; c++) {
        for (int t = 0; t < 36; t++) {
            float v = dop[c * 36 + t];
            out[(9 + c) * 36 + t] = isfinite(v) ? v : dop_mn;
        }
    }

    /* Ch 19..21: env_rel = E - min_t(E) */
    for (int c = 0; c < 3; c++) {
        const float *ec = &out[c * 36];
        float mn = ec[0];
        for (int t = 1; t < 36; t++) if (ec[t] < mn) mn = ec[t];
        for (int t = 0; t < 36; t++) out[(19 + c) * 36 + t] = ec[t] - mn;
    }
    /* Ch 22: dop_rat = mean(D[4:8]) - mean(D[0:2]) */
    for (int t = 0; t < 36; t++) {
        float hi = 0.25f * (out[13 * 36 + t] + out[14 * 36 + t] + out[15 * 36 + t] + out[16 * 36 + t]);
        float lo = 0.5f * (out[9 * 36 + t] + out[10 * 36 + t]);
        out[22 * 36 + t] = hi - lo;
    }
    /* Ch 23: spec_rat = mean(S[3:5]) - mean(S[0:2]) */
    for (int t = 0; t < 36; t++) {
        float hi = 0.5f * (out[6 * 36 + t] + out[7 * 36 + t]);
        float lo = 0.5f * (out[3 * 36 + t] + out[4 * 36 + t]);
        out[23 * 36 + t] = hi - lo;
    }

    /* Ch 24..26: env_z = clip((E - mean)/ (std + 1e-4), -5, 5) */
    for (int c = 0; c < 3; c++) {
        const float *ec = &out[c * 36];
        float mu = 0.0f;
        for (int t = 0; t < 36; t++) mu += ec[t];
        mu /= 36.0f;
        float va = 0.0f;
        for (int t = 0; t < 36; t++) {
            float diff = ec[t] - mu;
            va += diff * diff;
        }
        float inv_sd = 1.0f / (sqrtf(va / 36.0f) + 1e-4f);
        for (int t = 0; t < 36; t++) out[(24 + c) * 36 + t] = clampf((ec[t] - mu) * inv_sd, -5.0f, 5.0f);
    }

    /* Ch 27..29: env_dt = diff(E, prepend=E[0]) */
    for (int c = 0; c < 3; c++) {
        const float *ec = &out[c * 36];
        out[(27 + c) * 36 + 0] = 0.0f;
        for (int t = 1; t < 36; t++) out[(27 + c) * 36 + t] = ec[t] - ec[t - 1];
    }

    /* Ch 30: dop_z_hi = z(mean(D[5:9])); Ch 31: dop_z_mid = z(mean(D[2:5])); Ch 32: dop_asym = d_hi - d_lo (D[1:4]) */
    float d_hi[36], d_mid[36], d_lo[36], s_hi[36];
    for (int t = 0; t < 36; t++) {
        d_hi[t] = 0.25f * (out[14 * 36 + t] + out[15 * 36 + t] + out[16 * 36 + t] + out[17 * 36 + t]);
        d_mid[t] = (out[11 * 36 + t] + out[12 * 36 + t] + out[13 * 36 + t]) / 3.0f;
        d_lo[t] = (out[10 * 36 + t] + out[11 * 36 + t] + out[12 * 36 + t]) / 3.0f;
        s_hi[t] = 0.5f * (out[6 * 36 + t] + out[7 * 36 + t]);
        out[32 * 36 + t] = d_hi[t] - d_lo[t];
    }

    const float *srcs[3] = {d_hi, d_mid, s_hi};
    const int dst_ch[3] = {30, 31, 33};
    for (int i = 0; i < 3; i++) {
        const float *v = srcs[i];
        float mu = 0.0f;
        for (int t = 0; t < 36; t++) mu += v[t];
        mu /= 36.0f;
        float va = 0.0f;
        for (int t = 0; t < 36; t++) {
            float diff = v[t] - mu;
            va += diff * diff;
        }
        float inv_sd = 1.0f / (sqrtf(va / 36.0f) + 1e-4f);
        for (int t = 0; t < 36; t++) out[dst_ch[i] * 36 + t] = clampf((v[t] - mu) * inv_sd, -5.0f, 5.0f);
    }

    for (int i = 0; i < CW_SICSI_CH * CW_SICSI_T; i++) {
        if (!isfinite(out[i])) out[i] = 0.0f;
    }
}
