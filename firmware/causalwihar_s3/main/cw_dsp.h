#ifndef CW_DSP_H
#define CW_DSP_H

#include <stdint.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

#define CW_RAW_LEN      128
#define CW_SUB_RAW      64
#define CW_SUB_KEPT     52
#define CW_N_GROUPS     13
#define CW_ENV_CH       3
#define CW_SPEC_CH      6
#define CW_DOP_CH       10
#define CW_WIN_ENV_T    36
#define CW_WIN_SPEC_T   18
#define CW_WIN_DOP_T    36
#define CW_SICSI_CH     34
#define CW_SICSI_T      36

#define CW_DSP_MAX_BINS 64   /* ring buffer of 0.25 s bins (16 s >= 9 s + margin) */
#define CW_DSP_MAX_100  200  /* 2.0 s ring buffer at 100 Hz for Doppler STFT */
#define CW_DSP_MAX_50   100  /* 2.0 s ring buffer at 50 Hz for Spec STFT */
#define CW_DSP_MAX_MED  101  /* rolling median window (~1 s) for bad-packet filter */
#define CW_DSP_SPEC_RB  24   /* ring buffer of 0.5 s spec frames (12 s) */
#define CW_DSP_DOP_RB   48   /* ring buffer of 0.25 s dop frames (12 s) */

typedef struct {
    int8_t started;
    double t0;
    double t_last_pkt;
    double last_win_start;

    /* Bad-packet causal rolling median of packet mean amplitude */
    float med_buf[CW_DSP_MAX_MED];
    int   med_pos;
    int   med_cnt;
    int   consec_bad;

    /* Resampled 100 Hz stream (13-group relative shapes + raw mean) */
    int8_t has_prev_pkt;
    double prev_pkt_t;
    float  prev_sh[CW_N_GROUPS];
    float  prev_log_lvl;
    float  prev_amp_lvl;

    /* 100 Hz stream for Doppler STFT (centered 50-sample moving-average high-pass) */
    double  next_t100;
    float   r100_sh[CW_DSP_MAX_100][CW_N_GROUPS];
    int64_t r100_total;
    int64_t next_dop_m;

    /* 50 Hz stream for spec (13-group shapes) */
    double  next_t50;
    float   r50_sh[CW_DSP_MAX_50][CW_N_GROUPS];
    int64_t r50_total;
    int64_t next_spec_m;

    /* Next emitted window index (ws_rel = 3.0 + 0.5 * next_ws_k) */
    int64_t next_ws_k;

    /* 0.25 s bins for env(3) and hinh13(13) */
    int64_t cur_bin;
    float   bin_sh_acc[CW_SUB_KEPT];
    float   bin_h13_acc[CW_N_GROUPS];
    float   bin_log_acc;
    int     bin_n;

    float   bin_M[CW_DSP_MAX_BINS][CW_SUB_KEPT];
    float   bin_L[CW_DSP_MAX_BINS];
    uint8_t bin_ok[CW_DSP_MAX_BINS];
    float   env_rb[CW_DSP_MAX_BINS][CW_ENV_CH];
    float   h13_rb[CW_DSP_MAX_BINS][CW_N_GROUPS];
    int64_t env_rb_head;   /* last finalized bin index (monotonically increasing) */
    int     env_rb_cnt;
    float   last_h13[CW_N_GROUPS];
    uint8_t has_last_h13;

    /* Spec (0.5 s frames, 6 ch) & Dop (0.25 s frames, 10 ch) ring buffers */
    float   spec_rb[CW_DSP_SPEC_RB][CW_SPEC_CH];
    int64_t spec_head;
    int     spec_cnt;

    float   dop_rb[CW_DSP_DOP_RB][CW_DOP_CH];
    int64_t dop_head;
    int     dop_cnt;

    uint32_t n_pkt_total;
    uint32_t n_pkt_bad;
} cw_dsp_t;

void cw_dsp_init(cw_dsp_t *d);

/* Build SI-CSI (34 x 36, channel-major) from raw env(3x36), spec(6x18), dop(10x36).
 * Matches export_causalwihar.py / cham_kiem_cuoi_causalwihar.py::build_sicsi_from_arrays(). */
void cw_build_sicsi(const float env[CW_ENV_CH * CW_WIN_ENV_T],
                    const float spec[CW_SPEC_CH * CW_WIN_SPEC_T],
                    const float dop[CW_DOP_CH * CW_WIN_DOP_T],
                    float out_x34[CW_SICSI_CH * CW_SICSI_T]);

/* Extract amplitude from 128-byte ESP32-S3 LLTF CSI buffer (52 kept subcarriers).
 * Returns 0 on success, -1 if packet rejected (bad packet / NaN). */
int cw_csi_to_amp52(const int8_t raw[CW_RAW_LEN], uint8_t fwi, float amp52[CW_SUB_KEPT]);

/* Push one raw CSI packet (timestamp in seconds, relative or monotonic).
 * Returns 1 when a new 0.5 s window is ready in out_env/out_spec/out_dop/out_h13. */
int cw_dsp_push_packet(cw_dsp_t *d, double t_s, const int8_t raw[CW_RAW_LEN], uint8_t fwi,
                       float out_env[CW_ENV_CH * CW_WIN_ENV_T],
                       float out_spec[CW_SPEC_CH * CW_WIN_SPEC_T],
                       float out_dop[CW_DOP_CH * CW_WIN_DOP_T],
                       float out_h13[CW_N_GROUPS],
                       float *out_win_start_s);

#ifdef __cplusplus
}
#endif

#endif /* CW_DSP_H */
