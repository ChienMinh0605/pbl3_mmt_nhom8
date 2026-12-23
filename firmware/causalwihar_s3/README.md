# Firmware **`CausalWiHAR v2.0`** cho ESP32-S3 N16R8

Triển khai trực tiếp mô hình đã chốt **`CausalWiHAR`** (`SI-CSI → CD-CNN [Causal AdaBN] → PTCM → BD-TCN → K6`) bằng C thuần trên **ESP32-S3 N16R8** (16 MB Flash, 8 MB Octal PSRAM, 240 MHz, ESP-IDF v6.1).

**3 file nhị phân bắt buộc đã có sẵn trong `main/`** (`causalwihar_f32.bin`, `causalwihar_i8.bin`, `test_stream.bin`) — clone repo về là có thể chạy thẳng `idf.py build` và nạp lên ESP32-S3 ngay.

### Cải tiến chính ở `v2.0`
- **Khớp tuyệt đối DSP C ↔ Python (`cw_dsp.c`):** tính đủ bin `k = 0..25` cho `spec` (`0–1 Hz`, `r = 0,9998`), lọc thông cao Doppler đúng trung bình trượt tâm 50 mẫu, căn khớp chỉ số khung `env`/`spec`/`dop`/`h13`, chống khóa chết bộ lọc gói hỏng (`consec_bad`) và chống đọc vòng khi mất gói dài. Replay từ CSI thô trên 5 buổi `Test-A` đạt `Macro-F1 = 0,921` (`FP32`) / `0,916` (`INT8`), `FALL = 0,924`, `D→E = 0,0%`.
- **Tối ưu ổn định dài giờ (`cw_model.c`):** cache kết quả EM cho các sự kiện PTCM cũ hơn `20 s` (`CW_PTCM_FREEZE = 40`, tránh tăng trễ / rơi gói) và cổng hoạt động (*activity-gated*) cho `Causal AdaBN` trên dòng live.
- **Cảnh báo & tự kiểm (`main.c`, `cw_bench.c`):** giữ `PRED` là đầu ra thuần của mô hình, xác nhận `ALERT,FALL` sau `3` cửa sổ `FALL` liên tiếp (`1,5 s`), và bổ sung tự kiểm `[RAW DSP]` trong `BOARD_BENCH`.

Hỗ trợ **cả 2 chế độ** trong 1 firmware duy nhất:
1. **`LIVE_WIFI_CSI` (mặc định khi boot):** Nhân 0 thu gói ESP-NOW LLTF CSI ~100 gói/s; Nhân 1 tính `SI-CSI → CD-CNN → PTCM → BD-TCN (d=10s)` và in kết quả `PRED`, `ALERT,FALL`, `STAT` mỗi `0,5 s / 1 s` qua USB Serial JTAG.
2. **`BENCHMARK_LOOP` (hoặc gõ `bench` qua Serial):** Tự kiểm khớp số học với Python (`test_stream.bin`, 220 cửa sổ thật từ `Test-A` + 2.996 gói CSI thô) và đo `ms/hop`, `SRAM`, `PSRAM` cho cả **`FP32` (`801,2 KB`)** và **`INT8` (`252,4 KB`)** ở các mức **`K=1 / K=3 / K=5`**.

## Build & nạp lên ESP32-S3

```bash
cd Project_Cuoi_Ki/firmware/causalwihar_s3
. ~/.espressif/tools/activate_idf_v6.1.sh
idf.py menuconfig     # PBL3 CausalWiHAR: kênh Wi-Fi (mặc định 6), MAC TX, K=1/3/5, FP32/INT8
idf.py build
idf.py -p /dev/ttyACM0 flash monitor    # Cắm cổng USB gốc (USB Serial/JTAG); Ctrl+] để thoát
```

## Chạy dashboard local theo dõi trực tiếp

```bash
python3 dashboard/server.py --host 0.0.0.0 --http-port 8765 --port /dev/ttyACM0
# Mở http://127.0.0.1:8765 trên máy này hoặc http://<IP-LAN>:8765 trên máy khác cùng Wi-Fi
```

> **Lưu ý khi chạy thử nghiệm / demo:** nên bấm **Reset** trên dashboard (hoặc gửi lệnh `reset`) trước mỗi phiên đo mới và chờ ~25 s để cửa sổ trễ `d=10 s` đầy, tránh trôi thống kê `Causal AdaBN` nếu board đã chạy chờ quá lâu.

## Lệnh điều khiển trực tiếp qua USB Serial

| Lệnh | Chức năng |
|---|---|
| `bench` | Tạm dừng live, chạy kiểm khớp Python + bảng đo tốc độ/RAM cho FP32 & INT8 (`K=1/3/5`) |
| `live` | Quay lại thu Wi-Fi CSI 100 gói/s & suy luận thời gian thực |
| `reset` | Reset trạng thái `Causal AdaBN`, `PTCM`, và ring buffer `DSP` (dùng khi đổi phòng/buổi mới) |
| `k1` / `k3` / `k5` | Đổi trực tiếp số bản sao ensemble (`-Single` / `-Ens3` / `-Ens5`) |
| `f32` / `i8` | Đổi trực tiếp trọng số `FP32` (`801,2 KB`) ↔ `INT8` (`252,4 KB`) |

## Xuất lại trọng số từ bundle Python & kiểm tra trên máy tính

```bash
~/.venvs/pbl3/bin/python tools/export_causalwihar.py
gcc -O2 -Wall -Wextra -Werror -Imain host/test_host.c main/cw_bench.c main/cw_model.c main/cw_dsp.c -lm -o host/test_host
./host/test_host main/causalwihar_f32.bin main/causalwihar_i8.bin main/test_stream.bin
```
