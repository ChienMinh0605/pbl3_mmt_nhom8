#ifndef CW_BENCH_H
#define CW_BENCH_H

#include <stdint.h>
#include <stddef.h>
#include "cw_model.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Verify C implementation against Python references embedded in test_stream.bin,
 * and benchmark latency per 0.5 s hop for K=1, 3, 5. Returns 0 if FP32 parity PASS. */
int cw_run_verify_and_bench(const char *label,
                            const uint8_t *model_blob, size_t model_len,
                            const uint8_t *test_blob, size_t test_len,
                            int check_refs);

#ifdef __cplusplus
}
#endif

#endif /* CW_BENCH_H */
