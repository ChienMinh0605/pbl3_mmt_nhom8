#ifndef CW_MODEL_H
#define CW_MODEL_H

#include <stdint.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

#define CW_MAX_K          5
#define CW_DTYPE_F32      0
#define CW_DTYPE_I8       1

#define CW_CD_CIN         34
#define CW_CD_T           36
#define CW_CD_OUT         10

#define CW_PTCM_DIM       32
#define CW_PTCM_CLASSES   5   /* FALL, LIE_DOWN, BEND, SIT_DOWN, STAND_UP */
#define CW_HINH_DIM       13

#define CW_TCN_CIN        46
#define CW_TCN_CH         40
#define CW_TCN_OUT        10
#define CW_TCN_NBLOCKS    6
#define CW_TCN_DELAY      20  /* d = 10 s @ 0.5 s hop */

#define CW_K6             6   /* FALL, LIE_DOWN, DOWN, WALK, EMPTY, KHAC */
#define CW_CD_CHUNK       64
#define CW_TCN_CHUNK      128
#define CW_ADABN_MOM      0.05f

#define CW_LIVE_MAX_HIST  256 /* 128 s rolling history for live PTCM/BD-TCN */
#define CW_LIVE_TCN_TAIL  28  /* 14.0 s tail replay window so PTCM (3s + wait=10s) is finalized before ring commit */
#define CW_PTCM_FREEZE    40  /* events ended > 20 s ago (already committed to BD-TCN): reuse cached EM result */
#define CW_TCN_RING_SLOTS 126 /* sum of 2*d for d = {1,2,4,8,16,32} = 2+4+8+16+32+64 */

extern const char *const CW_K6_NAMES[CW_K6];
extern const uint8_t CW_CL10_TO_K6[10];

typedef struct {
    uint32_t dtype;
    uint32_t n_out;
    uint32_t n_in;    /* per group */
    uint32_t k;
    const float *scale;  /* NULL for FP32, length n_out for INT8 */
    const void  *data;   /* float* for FP32, int8_t* for INT8 */
} cw_tensor_t;

typedef struct {
    uint32_t ch;
    const float *w;
    const float *b;
    const float *rm_init;
    const float *rv_init;
} cw_bn_desc_t;

typedef struct {
    uint32_t ch;
    float rm[56];   /* max BN channels across CD-CNN (56) and BD-TCN (40) */
    float rv[56];
} cw_bn_state_t;

typedef struct {
    uint32_t ch;
    uint32_t count;
    double sum[56];
    double sum_sq[56];
} cw_bn_acc_t;

/* Per-window scalar kinematics cached once on arrival (eliminates 256x recompute per hop). */
typedef struct {
    /* PTCM scalars */
    float pt_d_rat;
    float pt_spec_rat;
    float pt_e_drop;
    float pt_e_rise;
    float pt_e_aft_std;
    float pt_e_pk_pos;
    /* BD-TCN kin4 + phys8 scalars (computed from same env/spec/dop window) */
    float env_rel_max;
    float env_drop;
    float d_rat;
    float spec_rat;
    float e_shift;
    float e_rise;
    float e_aft_std;
    float e_width;
    float e_sharp;
    float e_dmin;
} cw_win_kin_t;

/* Committed causal dilated ring buffer for 1 BD-TCN seed (20.16 KB/seed). */
typedef struct {
    float   buf[CW_TCN_RING_SLOTS * CW_TCN_CH];
    uint8_t pos[CW_TCN_NBLOCKS];
} cw_tcn_ring_t;

typedef struct {
    int start_idx;
    int len;
} cw_ev_span_t;

typedef struct {
    const float *med;  /* 34 */
    const float *sd;   /* 34 */
    cw_tensor_t b0_w;  cw_bn_desc_t b1_bn;
    cw_tensor_t b3_dw; cw_tensor_t b3_pw; cw_bn_desc_t b3_bn;
    cw_tensor_t b3_se0_w; const float *b3_se0_b;
    cw_tensor_t b3_se2_w; const float *b3_se2_b;
    cw_tensor_t b4_dw; cw_tensor_t b4_pw; cw_bn_desc_t b4_bn;
    cw_tensor_t b4_se0_w; const float *b4_se0_b;
    cw_tensor_t b4_se2_w; const float *b4_se2_b;
    cw_tensor_t b5_dw; cw_tensor_t b6_pw; cw_bn_desc_t b7_bn;
    cw_tensor_t fc1_w; const float *fc1_b; cw_bn_desc_t fc1_bn;
    cw_tensor_t hd_w;  const float *hd_b;
} cw_cdcnn_w_t;

typedef struct {
    const float *mean;  /* 32 */
    const float *scale; /* 32 */
    const float *coef;  /* 5 x 32 */
    const float *inter; /* 5 */
} cw_ptcm_w_t;

typedef struct {
    const float *mu;   /* 46 */
    const float *sd;   /* 46 */
    cw_tensor_t in_w;  cw_bn_desc_t in_bn;
    cw_tensor_t dw[CW_TCN_NBLOCKS];
    cw_tensor_t pw[CW_TCN_NBLOCKS];
    cw_bn_desc_t bn[CW_TCN_NBLOCKS];
    cw_tensor_t hd_w;  const float *hd_b;
} cw_tcn_w_t;

typedef struct {
    uint32_t dtype;
    uint32_t n_seeds;
    uint32_t delay_steps;
    uint32_t cnn_chunk;
    uint32_t tcn_chunk;
    cw_cdcnn_w_t cd[CW_MAX_K];
    cw_ptcm_w_t  ptcm;
    cw_tcn_w_t   tcn[CW_MAX_K];
} cw_model_t;

/* Runtime Causal AdaBN & scratch state for 1..K seeds (allocated once at init, zero runtime malloc). */
typedef struct {
    /* Per-seed BN states: CD-CNN (5 layers) & BD-TCN (7 layers) */
    cw_bn_state_t cd_bn[CW_MAX_K][5];
    cw_bn_state_t tcn_bn[CW_MAX_K][7];

    /* Chunk buffers for batch CD-CNN Causal AdaBN (allocated on PSRAM/heap during init) */
    float *cd_chunk_buf;   /* [CW_CD_CHUNK * CW_CD_CIN * CW_CD_T] */
    int    cd_chunk_pos;

    /* Scratch buffers for batch chunk AdaBN passes */
    float *cd_act_buf;     /* allocated once for chunk AdaBN pass */
    float *tcn_seq_buf;    /* allocated once for chunk AdaBN pass (max 256 steps) */

    /* Live streaming rolling buffers (step = 0.5 s, max CW_LIVE_MAX_HIST steps, allocated on PSRAM) */
    float        *live_ws;      /* [CW_LIVE_MAX_HIST] */
    float        *live_p10;     /* [CW_LIVE_MAX_HIST * 10] */
    float        *live_logp10;  /* [CW_LIVE_MAX_HIST * 10] */
    cw_win_kin_t *live_kin;     /* [CW_LIVE_MAX_HIST] */
    float        *live_h13;     /* [CW_LIVE_MAX_HIST * CW_HINH_DIM] */
    float        *live_hwn;     /* [CW_LIVE_MAX_HIST * CW_HINH_DIM] */
    int           live_len;
    uint64_t      live_step_total;

    /* Zero-spike streaming Causal AdaBN accumulators & committed BD-TCN ring buffers (PSRAM) */
    cw_bn_acc_t   (*cd_bn_acc)[5];   /* [CW_MAX_K][5] */
    cw_bn_acc_t   (*tcn_bn_acc)[7];  /* [CW_MAX_K][7] */
    cw_tcn_ring_t  *tcn_ring;        /* [CW_MAX_K] */
    uint64_t        tcn_committed_total;

    /* Pre-allocated scratch buffers for zero-malloc live PTCM & 46-ch feature builder (PSRAM) */
    float        *live_lp_h8;   /* [CW_LIVE_MAX_HIST * 6] */
    uint8_t      *live_dg;      /* [CW_LIVE_MAX_HIST] */
    float        *live_x46;     /* [CW_LIVE_MAX_HIST * CW_TCN_CIN] */
    cw_ev_span_t *ptcm_evs;     /* [CW_LIVE_MAX_HIST + 1] */
    int          *ptcm_ev_idx;  /* [CW_LIVE_MAX_HIST] */
    float        *ptcm_Q;       /* [CW_LIVE_MAX_HIST * 5] */
    float        *ptcm_gs;      /* [CW_LIVE_MAX_HIST * 15] */
    float        *ptcm_D_ev;    /* [CW_LIVE_MAX_HIST * CW_HINH_DIM] */
    uint8_t      *ptcm_D_ok;    /* [CW_LIVE_MAX_HIST] */

    /* Cached PTCM posteriors for frozen events, keyed by ws of the event's last window */
    float ptcm_fz_ws[CW_LIVE_MAX_HIST / 2];
    float ptcm_fz_pi[CW_LIVE_MAX_HIST / 2][CW_PTCM_CLASSES];
    int   ptcm_fz_n;

    /* Activity-gating counters for live streaming Causal AdaBN */
    int   cd_chunk_empty;
    int   cd_chunk_static;
    int   tcn_chunk_empty;
    int   tcn_chunk_n;

    float *live_x34;        /* [CW_CD_CIN * CW_CD_T] */
    float *live_xnorm;      /* [CW_CD_CIN * CW_CD_T] */
} cw_state_t;

/* Parse binary model buffer (zero-copy pointers into blob). Returns 0 on success. */
int cw_model_load(cw_model_t *m, const uint8_t *blob, size_t blob_len);

/* Allocate/free runtime state (uses heap_caps_malloc PSRAM on ESP32-S3, calloc on host). */
int  cw_state_alloc(cw_state_t *st, const cw_model_t *m);
void cw_state_free(cw_state_t *st);
void cw_state_reset(cw_state_t *st, const cw_model_t *m);

/* Run CD-CNN (single seed) forward in eval mode on normalized X (34 x 36) -> p10 (10). */
void cw_cdcnn_eval_one(const cw_cdcnn_w_t *w, const cw_bn_state_t bn[5],
                       const float x_norm[CW_CD_CIN * CW_CD_T], float out_p10[CW_CD_OUT]);

/* Run CD-CNN Causal AdaBN update on a batch of N normalized windows (X_norm: N x 34 x 36). */
void cw_cdcnn_adabn_update(const cw_cdcnn_w_t *w, cw_bn_state_t bn[5],
                           const float *x_norm_batch, int N, float mom, float *scratch);

/* Offline/batch full CausalWiHAR stream inference (exact match to Python verification):
 * Given N windows of X34, env, spec, dop, hinh13, ws_rel -> computes p10_cd, lp_h8, x46, p6_out. */
int cw_run_stream_batch(const cw_model_t *m, cw_state_t *st, int K, int N,
                        const float *ws_rel,
                        const float *env_all, const float *spec_all,
                        const float *dop_all, const float *x34_all,
                        int n_hinh, const float *th_hinh, const float *H_hinh,
                        float *out_p10_cd, float *out_lp_h8, float *out_x46, float *out_p6);

/* Live streaming step (called once every 0.5 s hop on ESP32-S3):
 * Feeds 1 window's raw features; outputs:
 *   - out_p6_d10[6]: confirmed BD-TCN K6 probs (bounded lookahead d=10s when live_len > 20)
 *   - out_fast_p10[10]: immediate CD-CNN K10 probs (zero extra latency)
 *   - out_delay_valid: 1 if full d=10s context filled, 0 during initial 10 s warmup. */
void cw_live_step(const cw_model_t *m, cw_state_t *st, int K,
                  float win_start_s,
                  const float env[3 * 36], const float spec[6 * 18],
                  const float dop[10 * 36], const float h13[CW_HINH_DIM],
                  float out_p6_d10[CW_K6], float out_fast_p10[10], int *out_delay_valid,
                  uint32_t *us_sicsi, uint32_t *us_cdcnn, uint32_t *us_ptcm, uint32_t *us_tcn);

/* Helper: run PTCM (H8_v2) on N windows using exact Python algorithm.
 * If live_mode != 0, never uses events beyond index k_max (causal bounded lookahead). */
void cw_ptcm_run(const cw_ptcm_w_t *w, int N, const float *ws, const float *p10,
                 const float *env_all, const float *spec_all, const float *dop_all,
                 int n_hinh, const float *th_hinh, const float *H_hinh,
                 float wait_s, int tre, float *out_lp_h8, uint8_t *out_dg_h8);

/* Helper: build 46-channel BD-TCN features for N windows. */
void cw_build_tcn_feats_46(int N, const float *ws, const float *p10,
                           const float *lp_h8, const uint8_t *dg_h8,
                           const float *env_all, const float *spec_all, const float *dop_all,
                           int n_hinh, const float *th_hinh, const float *H_hinh,
                           float *out_x46);

#ifdef __cplusplus
}
#endif

#endif /* CW_MODEL_H */
