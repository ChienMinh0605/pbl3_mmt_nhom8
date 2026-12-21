idf_component_register(
    SRCS "main.c" "cw_dsp.c" "cw_model.c" "cw_bench.c"
    INCLUDE_DIRS "."
    PRIV_REQUIRES esp_wifi esp_event nvs_flash esp_timer esp_system heap esp_driver_usb_serial_jtag
    EMBED_FILES "causalwihar_f32.bin" "causalwihar_i8.bin" "test_stream.bin"
)
target_compile_options(${COMPONENT_LIB} PRIVATE -Wall -Wextra)
