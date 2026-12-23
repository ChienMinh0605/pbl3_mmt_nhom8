# Bàn giao dự án (23/12/2026)

> **Tên bài báo chính thức:** *CausalWiHAR: Hệ thống nhận dạng hành động và phát hiện té ngã nhân quả theo thời gian thực từ Wi-Fi CSI trên vi điều khiển ESP32-S3*  
> *(EN: CausalWiHAR: A Real-Time Causal Posture-Aware System for Wi-Fi CSI Human Activity and Fall Recognition on ESP32-S3)*

## Bài toán & cấu hình chuẩn
- Nhận diện hành động từ WiFi CSI (`2,4 GHz`, `20 MHz`, `52` sóng mang LLTF, `100 Hz`, 1 RX ESP32-S3, khoảng cách TX–RX `4,0 m`).
- **Bộ dữ liệu chính `Room-A` (18 buổi, cùng thực hiện trên nệm, khai báo trong `bo_ct18.py`):**
  - **`Loc-A1` *(On-LOS, 9 buổi)*:** vùng hoạt động trên trục TX–RX *(mã biến cũ: `GHE9`; chữ "ghế" là ghi nhầm, Phúc xác nhận không có ghế, đã đính chính trong `meta.json` 22/12)*.
  - **`Loc-A2` *(Off-LOS 1 m, 9 buổi)*:** vùng hoạt động lệch trục TX–RX `1 m` *(mã biến cũ: `NEM9`)*.
- **Bộ kiểm cuối độc lập `Test-A` *(Holdout, 5 buổi, đường dẫn `../kiem_cuoi/`)*:** thu mới tại `Room-A` (`4,0 m`, `meta.json` của `b10–b13` ghi nhầm `3,0 m`) — **ĐÃ CHẤM XONG 1 LẦN DUY NHẤT (21/12/2026, 0 chỉnh siêu tham số, chi tiết mục 7 `KET_QUA.md`):**
  - `CausalWiHAR-Ens5 (d=10s)`: **`Macro 0,914`**, **`FALL 0,937` (`P=0,993`, `38/40`, `0,4/h` trên phần có nhãn, `1,8/h` trên toàn dòng)**, **`LIE 0,888`**, `DOWN 0,943`, `WALK 0,994`, `EMPTY 0,784` (`EMP(c) 0,880`), `KHAC 0,940`, **`D→E 0,0%` (`0/3.502`)**.
  - Mô phỏng online đủ chuỗi (`-Ens5`, chỉ dùng dữ liệu đến `t + 10 s`): **`Macro 0,909`**, `FALL 0,937`, `LIE 0,860`, `38/40` (mục 7.4 `KET_QUA.md`).
  - `CausalWiHAR-Ens3 (d=10s)`: **`Macro 0,922`**, `FALL 0,923 (36/40, 0,4/h)`, `LIE 0,881`, `EMP(c) 0,937`, `D→E 0,0%`.
  - `CausalWiHAR-Single (K=1, 156,5 KB, d=10s)`: **`Macro 0,904±0,012`**, `FALL 0,894±0,009`, `LIE 0,865±0,008`, `D→E 0,0%`.
- **Bộ chéo phòng `Room-B` *(Cross-Room, 13 buổi, đường dẫn `data/raw/`)*:** khác đồng thời phòng, người thực hiện và bố trí nội thất.
- **6 lớp đầu ra bắt buộc (`K6`):** `FALL`, `LIE_DOWN`, `DOWN`, `WALK`, `EMPTY`, `KHAC`.
- **Giao thức đánh giá:** dòng liên tục `TN_LUOI=6L` (gồm cả `PAUSE`), báo đồng thời `LOSO Room-A`, `Cross-Location (Loc-A1 ↔ Loc-A2)`, `Cross-Room (Room-B)`, và `Test-A`.

## Thuật toán chính thức đã chốt: **`CausalWiHAR`** (`-Ens5`, `d=10s`, `779,2 KB` f32 / `252,4 KB` INT8 exported)
- **Khối 1 — `CD-CNN` (Contrastive Dilated CNN) + `Causal AdaBN` (`104,4 KB/seed`, `K=5`, `SI-CSI` 34 kênh):**
  - Dự đoán 10 lớp chi tiết `CL10` trên từng cửa sổ `9s` (trượt `0,5s`).
  - Checkpoint lưu trong `thu_nhanh/full_ct18/D12_dil_wide{,_adabn}/`.
- **Khối 2 — `PTCM` (Posture-Transition Context Module, `0,8 KB`):**
  - Mô-đun ngữ cảnh chuyển tư thế sự kiện tính trực tiếp từ xác suất của `CD-CNN`.
- **Khối 3 — `BD-TCN` (Bounded-Delay Causal TCN, `51,3 KB/seed`, `K=5`, 46 kênh nhân quả, `RF = 63s`):**
  - Loss `CE10(w^0.35) + 0,5 × Soft-Macro-F1(K6)`, gộp `CL10 → K6` rồi `argmax` trực tiếp.
  - Unit test nhân quả (riêng `BD-TCN`): **PASS** (`max|diff| = 0.0` tại `delay = 0 / 12 / 20`).
- **Kết quả chính thức (`d=10s`, chi tiết trong `KET_QUA.md` & `THUAT_TOAN_CAUSALWIHAR.md`):**
  - **`CausalWiHAR-Ens5` (`779,2 KB` ★):** `LOSO Room-A` Macro **`0,935`** (`FALL 0,943`, `LIE 0,879`, `D→E 0,0%`, `EMP(c) 0,968`, `136/144 / 1,0/h`) | `Cross-Location` Macro **`0,864`** (`FALL 0,875`, `LIE 0,657`, `D→E 0,2%`, `EMP(c) 0,938`, `130/144 / 3,5/h`).
  - **Bản nhẹ báo cáo kèm:** `CausalWiHAR-Ens3` (`467,9 KB`): `LOSO 0,928 / Cross-Location 0,847` | `CausalWiHAR-Single` (`156,5 KB`): `LOSO 0,915±0,007 / Cross-Location 0,836±0,009`.
  - **Bản độ trễ nhanh `d=6s` (`-Ens5`):** `LOSO 0,912 / Cross-Location 0,845`.

## Việc cần làm tiếp (trước hạn 28/12/2026)
1. ~~**Kiểm cuối 5 buổi `Test-A`**~~ — **ĐÃ HOÀN TẤT** (`experiments/cham_kiem_cuoi_causalwihar.py`, log `experiments/cham_kiem_cuoi_causalwihar.log`, bundle `models/causalwihar_ct18_bundle.pt`).
2. ~~**Xuất C, sửa DSP & đo thực tế trên ESP32-S3 N16R8 (`v2.0`)**~~ — **ĐÃ HOÀN TẤT** (`firmware/causalwihar_s3/`, kèm sẵn 3 file `.bin`; replay CSI thô `Test-A` đạt `Macro 0,921` FP32 / `0,916` INT8; thử thật 23/12 bắt `4/4 FALL`, `4/4 LIE_DOWN`, `qdrop=0`, `~203 ms/hop`).
3. ~~**Chặng 1 Baseline (`A1`, `A2`, `Room-B` 13 buổi)**~~ — **ĐÃ HOÀN TẤT** (`experiments/chay_chang1_ablation_roomb.py`, mục 5 & 8 `KET_QUA.md`).
4. ~~**Chặng 2 Baseline (`B1: RT-Fall`, `B2: SenseFi ResNet1D`, `B3: Causal CNN-GRU`, `B4: MK-MMD / KNN-MMD`)**~~ — **ĐÃ HOÀN TẤT** (`baselines/run_b1..b4.log`, mục 10 `KET_QUA.md`).
5. ~~**Bộ 5 hình & 3 bảng chuẩn IEEE**~~ — **ĐÃ HOÀN TẤT** (`figures/CausalWiHAR_Figures.{pptx,pdf}`, `tables/IEEE_Tables.{tex,md}`).
6. Hoàn thiện **bài báo khoa học cuối kỳ chuẩn IEEE** (tiếng Anh trước, sau đó tiếng Việt).

## Sao lưu & mã nguồn
- Toàn bộ mã nguồn thuật toán (`causalwihar/core/`, `experiments/`, `baselines/`), trọng số PyTorch (`causalwihar/models/*.pt`), bộ 5 hình + 3 bảng IEEE, và firmware `v2.0` (kèm sẵn 3 file `.bin`) đều đã được đưa lên GitHub. Riêng dữ liệu CSI thô và file `.pkl` trung gian nằm trong `data/` (bị `.gitignore`), có bản sao đầy đủ tại `~/SaoLuu/PBL3_CausalWiHAR_20261222/`.

## Quy tắc làm việc
- Trả lời tiếng Việt ngắn gọn, rõ ràng. Không commit khi chưa được yêu cầu. Không ghi công AI.
- Không sửa `laptop/`, `models/`, `firmware/` (khi chưa tới bước xuất C); chỉ đọc `kiem_cuoi/`, không sửa file gốc và không tinh chỉnh siêu tham số của `CausalWiHAR` theo kết quả kiểm cuối.
- Chạy Python bằng venv `~/.venvs/pbl3/bin/python` từ `Project_Cuoi_Ki/laptop` với `TN_LUOI=6L TN8_EMPTY=1 TN8_FULL=1 TN8_HINH=1 TN8_WALK=1 PYTHONPATH=.:../data/phuc_data/thi_nghiem:../data/phuc_data/thi_nghiem/thu_nhanh`.
