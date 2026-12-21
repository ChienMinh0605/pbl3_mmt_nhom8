#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>

#include "cw_bench.h"

static uint8_t *load_file(const char *path, size_t *out_len) {
    FILE *fp = fopen(path, "rb");
    if (!fp) return NULL;
    fseek(fp, 0, SEEK_END);
    long sz = ftell(fp);
    fseek(fp, 0, SEEK_SET);
    if (sz <= 0) { fclose(fp); return NULL; }
    uint8_t *buf = (uint8_t *)malloc((size_t)sz);
    if (!buf) { fclose(fp); return NULL; }
    if (fread(buf, 1, (size_t)sz, fp) != (size_t)sz) { free(buf); fclose(fp); return NULL; }
    fclose(fp);
    *out_len = (size_t)sz;
    return buf;
}

int main(int argc, char **argv) {
    if (argc < 4) {
        fprintf(stderr, "Usage: %s <causalwihar_f32.bin> <causalwihar_i8.bin> <test_stream.bin>\n", argv[0]);
        return 1;
    }
    size_t f32_len = 0, i8_len = 0, tst_len = 0;
    uint8_t *f32 = load_file(argv[1], &f32_len);
    uint8_t *i8  = load_file(argv[2], &i8_len);
    uint8_t *tst = load_file(argv[3], &tst_len);
    if (!f32 || !i8 || !tst) {
        fprintf(stderr, "Failed to read input binary files\n");
        free(f32); free(i8); free(tst);
        return 2;
    }

    int rc = 0;
    rc |= cw_run_verify_and_bench("CausalWiHAR-FP32", f32, f32_len, tst, tst_len, 1);
    rc |= cw_run_verify_and_bench("CausalWiHAR-INT8", i8,  i8_len,  tst, tst_len, 0);

    free(f32);
    free(i8);
    free(tst);
    printf("\nHOST TEST OVERALL: %s\n", rc == 0 ? "PASS" : "FAIL");
    return rc;
}
