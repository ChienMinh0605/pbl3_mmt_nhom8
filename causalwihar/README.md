# `CausalWiHAR` — Hệ thống nhận diện hành động & té ngã nhân quả từ WiFi CSI

**Tên bài báo chính thức:** *CausalWiHAR: Hệ thống nhận dạng hành động và phát hiện té ngã nhân quả theo thời gian thực từ Wi-Fi CSI trên vi điều khiển ESP32-S3*  
*(EN: CausalWiHAR: A Real-Time Causal Posture-Aware System for Wi-Fi CSI Human Activity and Fall Recognition on ESP32-S3)*

Thư mục này tổng hợp đầy đủ tài liệu, bộ hình chuẩn IEEE, mã nguồn & log đánh giá các baseline, cùng script thực nghiệm chính của hệ thống **`CausalWiHAR`** (đã triển khai thời gian thực trên **ESP32-S3 N16R8**).

## 1. Cấu trúc thư mục

| Đường dẫn | Nội dung |
|---|---|
| [`docs/KET_QUA.md`](docs/KET_QUA.md) | Báo cáo kết quả tổng hợp (`Room-A`, `Test-A`, `Room-B`, ablation, baseline `B1–B4`, benchmark & thử thật ESP32-S3 `v2.0`) |
| [`docs/THUAT_TOAN_CAUSALWIHAR.md`](docs/THUAT_TOAN_CAUSALWIHAR.md) | Giải thích lý thuyết, công thức nền tảng và kiến trúc 3 khối (`CD-CNN` + `Causal AdaBN`, `PTCM`, `BD-TCN`) |
| [`docs/BAN_GIAO.md`](docs/BAN_GIAO.md) | Tài liệu bàn giao trạng thái dự án và các kết quả đã xác minh |
| [`core/`](core/) | Thư viện Python lõi của thuật toán (DSP `duongbao`/`duongbao2`/`doppler`/`hinh13`, kiến trúc `CD-CNN`, `PTCM`, `BD-TCN` và tiện ích đánh giá) |
| [`models/`](models/) | Trọng số PyTorch gốc đã huấn luyện trên 18 buổi `Room-A`: `causalwihar_ct18_bundle.pt` (PTCM + 5× BD-TCN) và `cd_cnn_ct18_sd0..4.pt` (5× CD-CNN) |
| [`figures/`](figures/) | Bộ **5 hình chuẩn IEEE Transactions** (`CausalWiHAR_Figures.pptx` chỉnh sửa trực tiếp, `CausalWiHAR_Figures.pdf`, ảnh rời `fig1–5.{png,pdf}`, script `generate_ieee_charts.py` & `generate_figures_pptx.js`) |
| [`tables/`](tables/) | Bộ **3 bảng chuẩn IEEE** (`IEEE_Tables.tex` chuẩn `booktabs` & `IEEE_Tables.md`): `Table I` (cấu hình & siêu tham số), `Table II` (F1 từng lớp `CausalWiHAR-Ens5`), `Table III` (so sánh baseline `B1–B4`) |
| [`baselines/`](baselines/) | Mã nguồn và log chạy thực nghiệm 4 nhóm baseline: `B1` (*RT-Fall*), `B2` (*SenseFi ResNet1D*), `B3` (*Causal CNN-GRU*), `B4a/B4b` (*Global MK-MMD / KNN-MMD*) |
| [`experiments/`](experiments/) | Script & log thực nghiệm chính (`CausalWiHAR`, đánh giá holdout `Test-A`, ablation & zero-shot `Room-B`) |
| [`../firmware/causalwihar_s3/`](../firmware/causalwihar_s3/) | Firmware C thuần cho ESP32-S3 N16R8 (`v2.0`, kèm sẵn 3 file `.bin` FP32/INT8/test_stream), tool export, log đo phần cứng & dashboard local |

*(Dữ liệu CSI thô `data/`, file `.pkl` trung gian và thư mục `build/`/`node_modules/` không đưa lên Git; toàn bộ mã nguồn thuật toán, trọng số PyTorch `.pt` và 3 file nhị phân firmware `.bin` đã có đủ trong repo.)*

## 2. Kết quả chính (`CausalWiHAR-Ens5`, `K = 5`, `d = 10 s`, 6 lớp `K6`)

- **Thiết lập phần cứng:** `ESP32-C3 TX ↔ ESP32-S3 RX` (`2,4 GHz`, `20 MHz`, `52` sóng mang LLTF, `100 Hz`, TX–RX **`4,0 m`**).
- **`Room-A` — `LOSO` (18 buổi):** `Macro-F1 = 0,935` (`FALL = 0,943`, `LIE_DOWN = 0,879`, `D→E = 0,0%`, báo nhầm `1,0/h`).
- **`Room-A` — `Cross-Location` (`Loc-A1 ↔ Loc-A2`):** `Macro-F1 = 0,864` (`FALL = 0,875`, `LIE_DOWN = 0,657`, `D→E = 0,2%`, `3,5/h`).
- **`Test-A` — Holdout độc lập (5 buổi):** `Macro-F1 = 0,914` (`FALL = 0,937 [38/40, P = 0,993, FA = 0,4/h trên phần có nhãn, 1,8/h trên toàn dòng]`, `LIE_DOWN = 0,888`, `WALK = 0,994`, `D→E = 0,0% [0/3.502]`); mô phỏng online đủ chuỗi: `Macro-F1 = 0,909`, `FALL = 0,937`.
- **`Room-B` — Chéo phòng zero-shot (13 buổi):** `Macro-F1 = 0,431` (`FALL = 0,547`, `D→E = 0,4%`); bản `Frozen BN (A2)` đạt `0,510` (`FALL = 0,590 [67/78]`, `WALK = 0,764`), vượt toàn bộ baseline độc lập `B1/B2/B4` (`0,281–0,336`).
- **Triển khai ESP32-S3 N16R8 (`240 MHz`):**
  - Dung lượng: `156,5 KB` (`-Single`), `779,2 KB` (`-Ens5 FP32`), **`252,4 KB` (`-Ens5 INT8`, giảm `3,17×`)**.
  - Độ trễ thực tế: **`146,9–198,7 ms/hop`** (`< 40%` ngân sách `500 ms`); thử nghiệm live `TX↔RX` 114 s đạt TB **`191,3 ms/hop`**, **`qdrop = 0`**.

## 3. Bộ 5 hình & 3 bảng chuẩn IEEE ([`figures/`](figures/), [`tables/`](tables/))

1. **`Fig. 1`** (`fig1_system_setup.png`): Sơ đồ hệ thống & bố trí thực nghiệm (`Room-A: Loc-A1 On-LOS / Loc-A2 Off-LOS 1 m / Test-A` & `Room-B`).
2. **`Fig. 2`** (`fig2_architecture.png`): Kiến trúc 3 khối nhân quả `CausalWiHAR`.
3. **`Fig. 3`** (`fig3_ablation_study.{png,pdf}`): Phân tích thành phần (ablation).
4. **`Fig. 4`** (`fig4_confusion_matrix_testA.{png,pdf}`): Ma trận nhầm lẫn trên tập holdout `Test-A`.
5. **`Fig. 5`** (`fig5_esp32s3_tradeoff_latency.{png,pdf}`): Biên Pareto dung lượng Flash vs độ chính xác & độ trễ thực tế trên ESP32-S3.
6. **`Table I–III`** (`tables/IEEE_Tables.{tex,md}`): Thiết lập & siêu tham số, F1 chi tiết 6 lớp của `CausalWiHAR-Ens5`, và so sánh với baseline `B1–B4` (kèm tham chiếu `CSI-BERT2`).

Mở [`figures/CausalWiHAR_Figures.pptx`](figures/CausalWiHAR_Figures.pptx) để chỉnh sửa trực tiếp vector gốc của `Fig. 1` và `Fig. 2`.
