/* CausalWiHAR ESP32-S3 N16R8 Firmware
 * Dual-mode:
 *   1. LIVE_WIFI_CSI: Core 0 receives 100 Hz ESP-NOW LLTF CSI (filtered by TX MAC)
 *                     Core 1 runs DSP -> SI-CSI -> CD-CNN (Causal AdaBN) -> PTCM -> BD-TCN (d=10s)
 *   2. BENCHMARK_LOOP: Runs C-vs-Python parity checks & ms/RAM benchmark for FP32 & INT8 (K=1/3/5)
 *
 * Interactive USB Serial commands: bench | live | reset | k1 | k3 | k5 | f32 | i8 | help
 */
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>

#include "driver/usb_serial_jtag.h"
#include "driver/usb_serial_jtag_vfs.h"
#include "esp_event.h"
#include "esp_heap_caps.h"
#include "esp_mac.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "nvs_flash.h"

#include "cw_bench.h"
#include "cw_dsp.h"
#include "cw_model.h"

#define FW_VER          "2.0"
#define CW_FALL_ALERT_N 3     /* 1.5 s consecutive FALL windows before firing ALERT */
#define CSI_MAX_LEN     128
#define CSI_Q_LEN       128   /* ~1.3 s buffer at 100 Hz */

extern const uint8_t cw_f32_start[] asm("_binary_causalwihar_f32_bin_start");
extern const uint8_t cw_f32_end[]   asm("_binary_causalwihar_f32_bin_end");
extern const uint8_t cw_i8_start[]  asm("_binary_causalwihar_i8_bin_start");
extern const uint8_t cw_i8_end[]    asm("_binary_causalwihar_i8_bin_end");
extern const uint8_t cw_tst_start[] asm("_binary_test_stream_bin_start");
extern const uint8_t cw_tst_end[]   asm("_binary_test_stream_bin_end");

typedef struct {
    int64_t  t_us;
    uint16_t rx_seq;
    uint16_t len;
    uint8_t  mac[6];
    int8_t   rssi;
    int8_t   noise_floor;
    uint8_t  channel;
    uint8_t  sig_mode;
    uint8_t  cwb;
    uint8_t  fwi;
    int8_t   buf[CSI_MAX_LEN];
} csi_pkt_t;

static uint8_t s_mac_tx[6], s_mac_rx[6];
static QueueHandle_t s_queue = NULL;
static atomic_uint s_n_filtered, s_n_qdrop;
static atomic_int s_run_live;
static atomic_int s_req_bench;
static atomic_int s_req_reset;
static atomic_int s_active_k;
static atomic_int s_active_i8;
static atomic_bool s_wifi_started = false;

static cw_model_t s_mod_f32, s_mod_i8;
static cw_state_t s_state_live;
static cw_dsp_t  *s_dsp = NULL;

static int parse_mac(const char *s, uint8_t mac[6]) {
    unsigned int m[6];
    if (sscanf(s, "%x:%x:%x:%x:%x:%x", &m[0], &m[1], &m[2], &m[3], &m[4], &m[5]) != 6) {
        return -1;
    }
    for (int i = 0; i < 6; i++) mac[i] = (uint8_t)m[i];
    return 0;
}

static int argmax_f(const float *x, int n) {
    int bi = 0;
    for (int i = 1; i < n; i++) if (x[i] > x[bi]) bi = i;
    return bi;
}

static void csi_cb(void *ctx, wifi_csi_info_t *info) {
    (void)ctx;
    if (!info || !info->buf) return;
    if (!atomic_load(&s_run_live)) return;
    if (memcmp(info->mac, s_mac_tx, 6) != 0 || info->len != CSI_MAX_LEN) {
        atomic_fetch_add(&s_n_filtered, 1);
        return;
    }
    const wifi_pkt_rx_ctrl_t *rc = &info->rx_ctrl;
    csi_pkt_t pkt;
    pkt.t_us = esp_timer_get_time();
    pkt.rx_seq = info->rx_seq;
    pkt.len = info->len;
    pkt.rssi = rc->rssi;
    pkt.noise_floor = rc->noise_floor;
    pkt.channel = rc->channel;
    pkt.sig_mode = rc->sig_mode;
    pkt.cwb = rc->cwb;
    pkt.fwi = info->first_word_invalid;
    memcpy(pkt.mac, info->mac, 6);
    memcpy(pkt.buf, info->buf, CSI_MAX_LEN);
    if (xQueueSend(s_queue, &pkt, 0) != pdTRUE) {
        atomic_fetch_add(&s_n_qdrop, 1);
    }
}

static void init_wifi_csi(void) {
    if (atomic_load(&s_wifi_started)) return;
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
    ESP_ERROR_CHECK(esp_wifi_set_bandwidth(WIFI_IF_STA, WIFI_BW20));
    ESP_ERROR_CHECK(esp_wifi_start());
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));
    esp_wifi_set_max_tx_power(40);  /* RX is passive; lower peak TX RF draw to protect USB link */
    const wifi_country_t vn = {.cc = "VN", .schan = 1, .nchan = 13, .policy = WIFI_COUNTRY_POLICY_MANUAL};
    ESP_ERROR_CHECK(esp_wifi_set_country(&vn));
    ESP_ERROR_CHECK(esp_wifi_set_channel(CONFIG_CSI_KENH, WIFI_SECOND_CHAN_NONE));
    ESP_ERROR_CHECK(esp_wifi_get_mac(WIFI_IF_STA, s_mac_rx));

    wifi_promiscuous_filter_t filt = {.filter_mask = WIFI_PROMIS_FILTER_MASK_ALL};
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous_filter(&filt));
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous(true));

    wifi_csi_config_t csi = {
        .lltf_en = true,
        .htltf_en = false,
        .stbc_htltf2_en = false,
        .ltf_merge_en = false,
        .channel_filter_en = false,
        .manu_scale = false,
        .shift = 0,
    };
    esp_err_t e1 = esp_wifi_set_csi_config(&csi);
    esp_err_t e2 = (e1 == ESP_OK) ? esp_wifi_set_csi_rx_cb(csi_cb, NULL) : e1;
    esp_err_t e3 = (e2 == ESP_OK) ? esp_wifi_set_csi(true) : e2;
    if (e3 != ESP_OK) {
        printf("# ERROR: Wi-Fi CSI init failed (cfg=%d cb=%d en=%d); staying alive for USB/bench\n",
               (int)e1, (int)e2, (int)e3);
        fflush(stdout);
        atomic_store(&s_run_live, 0);
        return;
    }
    atomic_store(&s_wifi_started, true);
    printf("BOOT,%s,CausalWiHAR-" FW_VER "," MACSTR "," MACSTR ",%d,K=%d,%s\n",
           CONFIG_CSI_TEN_BOARD, MAC2STR(s_mac_rx), MAC2STR(s_mac_tx), CONFIG_CSI_KENH,
           atomic_load(&s_active_k), atomic_load(&s_active_i8) ? "INT8" : "FP32");
    fflush(stdout);
}

static void handle_cmd_line(const char *cmd) {
    if (strcmp(cmd, "bench") == 0) {
        atomic_store(&s_req_bench, 1);
    } else if (strcmp(cmd, "live") == 0) {
        init_wifi_csi();
        atomic_store(&s_req_reset, 1);
        atomic_store(&s_run_live, 1);
        printf("# MODE -> LIVE_WIFI_CSI (K=%d, %s)\n", atomic_load(&s_active_k), atomic_load(&s_active_i8) ? "INT8" : "FP32");
    } else if (strcmp(cmd, "reset") == 0) {
        atomic_store(&s_req_reset, 1);
    } else if (strcmp(cmd, "k1") == 0) {
        atomic_store(&s_active_k, 1);
        atomic_store(&s_req_reset, 1);
        printf("# K -> 1 (CausalWiHAR-Single, resetting state)\n");
    } else if (strcmp(cmd, "k3") == 0) {
        atomic_store(&s_active_k, 3);
        atomic_store(&s_req_reset, 1);
        printf("# K -> 3 (CausalWiHAR-Ens3, resetting state)\n");
    } else if (strcmp(cmd, "k5") == 0) {
        atomic_store(&s_active_k, 5);
        atomic_store(&s_req_reset, 1);
        printf("# K -> 5 (CausalWiHAR-Ens5, resetting state)\n");
    } else if (strcmp(cmd, "f32") == 0) {
        atomic_store(&s_active_i8, 0);
        atomic_store(&s_req_reset, 1);
        printf("# DTYPE -> FP32 (resetting state)\n");
    } else if (strcmp(cmd, "i8") == 0) {
        atomic_store(&s_active_i8, 1);
        atomic_store(&s_req_reset, 1);
        printf("# DTYPE -> INT8 (resetting state)\n");
    } else if (strcmp(cmd, "help") == 0) {
        printf("# Commands: bench | live | reset | k1 | k3 | k5 | f32 | i8\n");
    }
    fflush(stdout);
}

static void poll_serial_cmds(char *line_buf, int *line_len) {
    uint8_t ch = 0;
    while (usb_serial_jtag_read_bytes(&ch, 1, 0) == 1) {
        if (ch == '\r' || ch == '\n') {
            if (*line_len > 0) {
                printf("\n");
                fflush(stdout);
                line_buf[*line_len] = '\0';
                handle_cmd_line(line_buf);
                *line_len = 0;
            }
        } else if (ch == 0x08 || ch == 0x7f) {
            if (*line_len > 0) {
                (*line_len)--;
                printf("\b \b");
                fflush(stdout);
            }
        } else if (*line_len < 30 && ch >= 32 && ch < 127) {
            line_buf[(*line_len)++] = (char)ch;
            putchar((int)ch);
            fflush(stdout);
        }
    }
}

static void run_full_board_bench(void) {
    size_t f32_len = (size_t)(cw_f32_end - cw_f32_start);
    size_t i8_len  = (size_t)(cw_i8_end - cw_i8_start);
    size_t tst_len = (size_t)(cw_tst_end - cw_tst_start);
    int was_live = atomic_load(&s_run_live);
    atomic_store(&s_run_live, 0);
    if (atomic_load(&s_wifi_started)) {
        esp_wifi_set_csi(false);
        esp_wifi_set_promiscuous(false);
    }
    xQueueReset(s_queue);

    int rc = 0;
    rc |= cw_run_verify_and_bench("CausalWiHAR-FP32 (Flash)", cw_f32_start, f32_len, cw_tst_start, tst_len, 1);
    rc |= cw_run_verify_and_bench("CausalWiHAR-INT8 (Flash)", cw_i8_start,  i8_len,  cw_tst_start, tst_len, 0);

    printf("BOARD_BENCH %s | SRAM_free=%uKB SRAM_min=%uKB PSRAM_free=%uKB stack_free=%uB\n\n",
           rc == 0 ? "DAT" : "LECH",
           (unsigned)(heap_caps_get_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT) / 1024),
           (unsigned)(heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT) / 1024),
           (unsigned)(heap_caps_get_free_size(MALLOC_CAP_SPIRAM) / 1024),
           (unsigned)(uxTaskGetStackHighWaterMark(NULL)));
    fflush(stdout);

    if (was_live) {
        if (atomic_load(&s_wifi_started)) {
            esp_wifi_set_promiscuous(true);
            esp_wifi_set_csi(true);
        }
        atomic_store(&s_req_reset, 1);
        atomic_store(&s_run_live, 1);
    }
}

static void print_raw_csi(uint32_t seq, const csi_pkt_t *p) {
#if CONFIG_CW_LOG_RAW_CSI
    static const char HEX[] = "0123456789abcdef";
    static char line[96 + 2 * CSI_MAX_LEN];
    int n = snprintf(line, sizeof(line), "CSI,%lu,%lld,%u," MACSTR ",%d,%d,%u,%u,%u,%u,%u,",
                     (unsigned long)seq, (long long)p->t_us, p->rx_seq, MAC2STR(p->mac),
                     p->rssi, p->noise_floor, p->channel, p->sig_mode, p->cwb, p->fwi, p->len);
    for (int i = 0; i < p->len; i++) {
        uint8_t v = (uint8_t)p->buf[i];
        line[n++] = HEX[v >> 4];
        line[n++] = HEX[v & 15];
    }
    line[n++] = '\n';
    fwrite(line, 1, n, stdout);
#else
    (void)seq;
    (void)p;
#endif
}

static void task_infer(void *arg) {
    (void)arg;
    static float env_w[CW_ENV_CH * CW_WIN_ENV_T];
    static float spec_w[CW_SPEC_CH * CW_WIN_SPEC_T];
    static float dop_w[CW_DOP_CH * CW_WIN_DOP_T];
    static float h13_w[CW_N_GROUPS];

    char cmd_buf[32];
    int cmd_len = 0;
    int fall_run = 0;
    uint32_t csi_seq = 0, n_rx = 0, n_pred_stat = 0;
    double ms_acc = 0.0, ms_max = 0.0, cd_acc = 0.0, pt_acc = 0.0, tc_acc = 0.0;
    int64_t t_stat = esp_timer_get_time();
    int64_t t_bench_rep = t_stat;
    csi_pkt_t pkt;

    for (;;) {
        poll_serial_cmds(cmd_buf, &cmd_len);

        if (atomic_exchange(&s_req_bench, 0)) {
            run_full_board_bench();
            t_stat = esp_timer_get_time();
            continue;
        }
        if (atomic_exchange(&s_req_reset, 0)) {
            cw_dsp_init(s_dsp);
            const cw_model_t *cur = atomic_load(&s_active_i8) ? &s_mod_i8 : &s_mod_f32;
            cw_state_reset(&s_state_live, cur);
            xQueueReset(s_queue);
            fall_run = 0;
            printf("# STATE RESET (AdaBN + PTCM + DSP ring buffers cleared)\n");
            fflush(stdout);
        }

        if (!atomic_load(&s_run_live)) {
            int64_t now = esp_timer_get_time();
            if (now - t_bench_rep >= 15000000) {
                run_full_board_bench();
                t_bench_rep = esp_timer_get_time();
            }
            vTaskDelay(pdMS_TO_TICKS(50));
            continue;
        }

        if (xQueueReceive(s_queue, &pkt, pdMS_TO_TICKS(50)) == pdTRUE) {
            n_rx++;
            print_raw_csi(csi_seq++, &pkt);
            float ws_s = 0.0f;
            if (cw_dsp_push_packet(s_dsp, (double)pkt.t_us * 1e-6, pkt.buf, pkt.fwi,
                                   env_w, spec_w, dop_w, h13_w, &ws_s)) {
                const cw_model_t *cur = atomic_load(&s_active_i8) ? &s_mod_i8 : &s_mod_f32;
                int K = atomic_load(&s_active_k);
                float p6[CW_K6], p10_fast[10];
                int delay_ok = 0;
                uint32_t u_si = 0, u_cd = 0, u_pt = 0, u_tc = 0;
                cw_live_step(cur, &s_state_live, K, ws_s, env_w, spec_w, dop_w, h13_w,
                             p6, p10_fast, &delay_ok, &u_si, &u_cd, &u_pt, &u_tc);

                double ms_tot = (double)(u_si + u_cd + u_pt + u_tc) / 1000.0;
                ms_acc += ms_tot;
                cd_acc += (double)u_cd / 1000.0;
                pt_acc += (double)u_pt / 1000.0;
                tc_acc += (double)u_tc / 1000.0;
                if (ms_tot > ms_max) ms_max = ms_tot;
                n_pred_stat++;

                int c_d10 = argmax_f(p6, CW_K6);
                int c_fast = CW_CL10_TO_K6[argmax_f(p10_fast, 10)];
                printf("PRED,%.1f,%s,%.3f,%.3f,%.3f,%.3f,%.3f,%.3f,%s,%.1f,d=%d\n",
                       ws_s, CW_K6_NAMES[c_d10],
                       p6[0], p6[1], p6[2], p6[3], p6[4], p6[5],
                       CW_K6_NAMES[c_fast], ms_tot, delay_ok ? 10 : 0);
                if (delay_ok && c_d10 == 0) {
                    if (++fall_run == CW_FALL_ALERT_N) {
                        printf("ALERT,FALL,%.1f,p_fall=%.3f\n", ws_s, p6[0]);
                    }
                } else {
                    fall_run = 0;
                }
                fflush(stdout);
            }
        }

        int64_t now = esp_timer_get_time();
        if (now - t_stat >= 1000000) {
            uint8_t ch = 0;
            wifi_second_chan_t sec;
            esp_wifi_get_channel(&ch, &sec);
            double inv_n = n_pred_stat ? (1.0 / (double)n_pred_stat) : 0.0;
            double avg_ms = ms_acc * inv_n;
            printf("STAT,%lld,%s,%lu,%u,%u,%u,sram=%uKB,min=%uKB,psram=%uKB,stk=%uB,avg_ms=%.1f,max_ms=%.1f,cd=%.1f,pt=%.1f,tc=%.1f,K=%d,%s\n",
                   (long long)now, CONFIG_CSI_TEN_BOARD, (unsigned long)n_rx,
                   atomic_exchange(&s_n_filtered, 0), atomic_exchange(&s_n_qdrop, 0), ch,
                   (unsigned)(heap_caps_get_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT) / 1024),
                   (unsigned)(heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT) / 1024),
                   (unsigned)(heap_caps_get_free_size(MALLOC_CAP_SPIRAM) / 1024),
                   (unsigned)(uxTaskGetStackHighWaterMark(NULL)),
                   avg_ms, ms_max, cd_acc * inv_n, pt_acc * inv_n, tc_acc * inv_n,
                   atomic_load(&s_active_k), atomic_load(&s_active_i8) ? "INT8" : "FP32");
            n_rx = 0;
            n_pred_stat = 0;
            ms_acc = 0.0;
            ms_max = 0.0;
            cd_acc = 0.0;
            pt_acc = 0.0;
            tc_acc = 0.0;
            t_stat += 1000000;
            if (now - t_stat >= 1000000) t_stat = now;
            fflush(stdout);
        }
    }
}

void app_main(void) {
    usb_serial_jtag_driver_config_t ucfg = {.tx_buffer_size = 16384, .rx_buffer_size = 512};
    ESP_ERROR_CHECK(usb_serial_jtag_driver_install(&ucfg));
    usb_serial_jtag_vfs_use_driver();
    setvbuf(stdout, NULL, _IOFBF, 1024);
    vTaskDelay(pdMS_TO_TICKS(1000));  /* allow host USB enumeration to settle before Wi-Fi starts */

    esp_err_t r = nvs_flash_init();
    if (r == ESP_ERR_NVS_NO_FREE_PAGES || r == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        r = nvs_flash_init();
    }
    ESP_ERROR_CHECK(r);

    if (parse_mac(CONFIG_CSI_MAC_TX, s_mac_tx) != 0) {
        printf("# ERROR: invalid CSI_MAC_TX=%s\n", CONFIG_CSI_MAC_TX);
        abort();
    }

    int rc_f = cw_model_load(&s_mod_f32, cw_f32_start, (size_t)(cw_f32_end - cw_f32_start));
    int rc_i = cw_model_load(&s_mod_i8,  cw_i8_start,  (size_t)(cw_i8_end - cw_i8_start));
    if (rc_f != 0 || rc_i != 0) {
        printf("# ERROR: model load failed f32=%d i8=%d\n", rc_f, rc_i);
        abort();
    }

    s_dsp = (cw_dsp_t *)heap_caps_calloc(1, sizeof(cw_dsp_t), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (!s_dsp) s_dsp = (cw_dsp_t *)calloc(1, sizeof(cw_dsp_t));
    if (!s_dsp || cw_state_alloc(&s_state_live, &s_mod_f32) != 0) {
        printf("# ERROR: out of memory allocating live state!\n");
        abort();
    }
    cw_dsp_init(s_dsp);

    s_queue = xQueueCreate(CSI_Q_LEN, sizeof(csi_pkt_t));
    assert(s_queue);

    atomic_store(&s_active_k, CONFIG_CW_DEFAULT_K);
#ifdef CONFIG_CW_DEFAULT_INT8
    atomic_store(&s_active_i8, 1);
#else
    atomic_store(&s_active_i8, 0);
#endif

    printf("\n# === CausalWiHAR ESP32-S3 Firmware v" FW_VER " ===\n");
    printf("# FP32=%.1f KB | INT8=%.1f KB | Test=%.1f KB\n",
           (float)(cw_f32_end - cw_f32_start) / 1024.0f,
           (float)(cw_i8_end - cw_i8_start) / 1024.0f,
           (float)(cw_tst_end - cw_tst_start) / 1024.0f);
    printf("# SRAM_free=%u KB | PSRAM_free=%u KB\n",
           (unsigned)(heap_caps_get_free_size(MALLOC_CAP_INTERNAL) / 1024),
           (unsigned)(heap_caps_get_free_size(MALLOC_CAP_SPIRAM) / 1024));
    printf("# Commands: bench | live | reset | k1 | k3 | k5 | f32 | i8\n");
    fflush(stdout);

#if CONFIG_CW_BOOT_LIVE
    atomic_store(&s_run_live, 1);
    init_wifi_csi();
#else
    atomic_store(&s_run_live, 0);
    run_full_board_bench();
#endif

    xTaskCreatePinnedToCore(task_infer, "cw_infer", 12288, NULL, 5, NULL, 1);
}
