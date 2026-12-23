# CausalWiHAR

**CausalWiHAR: Hệ thống nhận dạng hành động và phát hiện té ngã nhân quả theo thời gian thực từ Wi-Fi CSI trên vi điều khiển ESP32-S3**  
*(CausalWiHAR: A Real-Time Causal Posture-Aware System for Wi-Fi CSI Human Activity and Fall Recognition on ESP32-S3)*

> Đồ án **PBL3 Mạng máy tính — Nhóm 8**, lớp `23KTMT2`, Khoa Điện tử và Trí tuệ nhân tạo, Trường Đại học Bách khoa – Đại học Đà Nẵng.

---

## 1. Tổng quan hệ thống

**`CausalWiHAR`** là hệ thống giám sát hành động và phát hiện té ngã **không camera, không thiết bị đeo**, khai thác trực tiếp thông tin trạng thái kênh Wi-Fi (**CSI**) giữa một nút phát **ESP32-C3** và một nút thu **ESP32-S3 N16R8** (`2,4 GHz`, `20 MHz`, `52` sóng mang LLTF, `100 Hz`, khoảng cách TX–RX **`4,0 m`**).

Hệ thống chạy hoàn toàn **nhân quả có giới hạn** (*bounded lookahead*) trên **dòng tín hiệu liên tục** với 6 lớp đầu ra (`K6`): `FALL`, `LIE_DOWN`, `DOWN`, `WALK`, `EMPTY`, `KHAC`:

```text
Wi-Fi CSI (52 LLTF @ 100 Hz, cửa sổ 9 s, bước trượt 0,5 s)
   │
   ▼
SI-CSI (34×36, bất biến thang đo biên độ)
   │
   ▼
[Khối 1] CD-CNN + Causal AdaBN (104,4 KB/seed)  ──▶ xác suất 10 lớp chi tiết (CL10)
   │
   ▼
[Khối 2] PTCM (0,8 KB)                           ──▶ phân tách LIE_DOWN vs SIT_DOWN
   │
   ▼
[Khối 3] BD-TCN (51,3 KB/seed, RF = 63 s, d = 10 s) ──▶ làm mượt chuỗi thời gian (46 kênh nhân quả)
   │
   ▼
Gộp xác suất CL10 → K6 (argmax trực tiếp)
```

---

## 2. Kết quả chính (`CausalWiHAR-Ens5`, `K = 5`, `d = 10 s`)

| Giao thức đánh giá | `Macro-F1` | `FALL` F1 | `LIE_DOWN` F1 | `D→E` | Báo nhầm ngã (`/h`) |
|---|---:|---:|---:|---:|---:|
| **`LOSO Room-A`** *(18 buổi, cùng phòng)* | **`0,935`** | `0,943` | `0,879` | `0,0%` | `1,0/h` |
| **`Cross-Location`** *(`Loc-A1 On-LOS ↔ Loc-A2 Off-LOS 1 m`)* | **`0,864`** | `0,875` | `0,657` | `0,2%` | `3,5/h` |
| **`Test-A Holdout`** *(5 buổi độc lập, chấm 1 lần)* | **`0,914`** | **`0,937`** *(38/40, P=0,993)* | **`0,888`** | **`0,0%`** *(0/3.502)* | **`0,4/h`** *(toàn dòng `1,8/h`)* |
| **`Room-B Cross-Room`** *(13 buổi, zero-shot chéo phòng)* | `0,431` *(Frozen BN: **`0,510`**)* | `0,547` *(Frozen BN: `0,590`)* | `0,140` | `0,4%` | `13,2/h` |

**Hiệu năng thực tế trên ESP32-S3 N16R8 (`240 MHz`):**
- **Dung lượng Flash:** `156,5 KB` (`-Single FP32`) · `779,2 KB` (`-Ens5 FP32`) · **`252,4 KB` (`-Ens5 INT8`, giảm `3,17×`)**.
- **Độ trễ suy luận:** **`146,9–198,7 ms/hop`** (`< 40%` ngân sách thời gian thực `500 ms`); thử nghiệm live `TX↔RX` 114 s đạt TB **`191,3 ms/hop`**, **`qdrop = 0`**.
- **Nhân quả:** `BD-TCN` đạt **`max|diff| = 0.0`** tại `d = 0 / 6 / 10 s`; mô phỏng online đủ chuỗi trên `Test-A` đạt `Macro-F1 0,909` (offline `0,914`), `FALL 0,937` không đổi.

Chi tiết số liệu, bảng so sánh baseline `B1–B4` và phân tích thành phần: [`causalwihar/docs/KET_QUA.md`](causalwihar/docs/KET_QUA.md).

---

## 3. Cấu trúc kho mã nguồn

| Thư mục / tài liệu | Nội dung chính |
|---|---|
| [`causalwihar/`](causalwihar/) | Tài liệu kỹ thuật (`docs/`), thư viện Python lõi (`core/`), trọng số PyTorch đã huấn luyện (`models/`), bộ **5 hình chuẩn IEEE** (`figures/`), bộ **3 bảng chuẩn IEEE** (`tables/`), mã nguồn & log baseline `B1–B4` (`baselines/`) và thực nghiệm chính (`experiments/`) |
| [`firmware/`](firmware/) | Firmware ESP32-C3 phát (`tx/`), ESP32-S3 thu CSI (`rx/`) và engine suy luận `CausalWiHAR v2.0` (kèm sẵn 3 file `.bin` nạp trực tiếp) + dashboard local (`causalwihar_s3/`) |
| [`laptop/`](laptop/) | Bộ công cụ thu thập dữ liệu CSI (`logger.py`, `thu_tu_dong.py`, `kiem_tra_buoi_thu.py`) và mô-đun đọc đặc trưng dùng chung (`features.py`, `nhan.py`) |
| [`Dac_ta_dinh_dang_du_lieu.md`](Dac_ta_dinh_dang_du_lieu.md) | Đặc tả định dạng dữ liệu chuẩn giữa phần cứng và pipeline xử lý |

*(Dữ liệu CSI thô `data/`, file `.pkl`, thư mục `build/` và bài báo PDF có bản quyền được loại trừ qua `.gitignore`; trọng số mô hình PyTorch `causalwihar/models/*.pt` và 3 file nhị phân firmware `firmware/causalwihar_s3/main/*.bin` đều đã đi kèm sẵn trong kho mã nguồn.)*

---

## 4. Bắt đầu nhanh

- **Xem kết quả & thuật toán:** mở [`causalwihar/README.md`](causalwihar/README.md), [`causalwihar/docs/KET_QUA.md`](causalwihar/docs/KET_QUA.md) và [`causalwihar/docs/THUAT_TOAN_CAUSALWIHAR.md`](causalwihar/docs/THUAT_TOAN_CAUSALWIHAR.md).
- **Xem / chỉnh sửa bộ 5 hình & 3 bảng IEEE:** mở [`causalwihar/figures/CausalWiHAR_Figures.pptx`](causalwihar/figures/CausalWiHAR_Figures.pptx) (PowerPoint vector gốc cho `Fig. 1–2`), [`causalwihar/figures/CausalWiHAR_Figures.pdf`](causalwihar/figures/CausalWiHAR_Figures.pdf) và [`causalwihar/tables/IEEE_Tables.md`](causalwihar/tables/IEEE_Tables.md) (`IEEE_Tables.tex`).
- **Kiểm tra nhanh C engine trên máy tính (không cần board):**
  ```bash
  gcc -O2 -Wall -Wextra -Werror \
    -Ifirmware/causalwihar_s3/main \
    firmware/causalwihar_s3/main/cw_dsp.c \
    firmware/causalwihar_s3/main/cw_model.c \
    firmware/causalwihar_s3/main/cw_bench.c \
    firmware/causalwihar_s3/host/test_host.c \
    -lm -o /tmp/cw_test && /tmp/cw_test \
    firmware/causalwihar_s3/main/causalwihar_f32.bin \
    firmware/causalwihar_s3/main/causalwihar_i8.bin \
    firmware/causalwihar_s3/main/test_stream.bin
  ```
- **Build & nạp trực tiếp lên ESP32-S3 (`v2.0`) + mở dashboard:** xem hướng dẫn trong [`firmware/causalwihar_s3/README.md`](firmware/causalwihar_s3/README.md).

---

## 5. Phân công thành viên

| Họ và tên | Phụ trách |
|---|---|
| **Lê Minh Chiến**<br>*(Leader)* | Thiết kế thuật toán **`CausalWiHAR`** và pipeline huấn luyện, đánh giá; triển khai mô hình lên **ESP32-S3**; thu dữ liệu chéo phòng `Room-B`; viết phần Phương pháp và Kết quả của bài báo |
| **Nguyễn Quang Phúc** | Thiết kế kịch bản và xây dựng công cụ thu tự động có hướng dẫn giọng nói; thu và gán nhãn bộ dữ liệu `Room-A`, `Test-A`; kiểm tra chất lượng dữ liệu, bố trí phòng đo; viết phần Hệ thống, Dữ liệu và Hạn chế của bài báo |
| **Nguyễn Thị Hà Tiên** | Xây dựng firmware thu/phát CSI ban đầu (**ESP32-C3 / ESP32-S3**) và bước xử lý CSI đầu tiên; kiểm thử liên kết TX–RX, chuẩn bị demo trên board; tổng hợp tài liệu tham khảo, viết phần Giới thiệu và Nghiên cứu liên quan; phụ trách slide bảo vệ |
