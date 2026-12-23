# Kết quả thực nghiệm — Hệ thống **`CausalWiHAR`**

> **Tên bài báo chính thức:** *CausalWiHAR: Hệ thống nhận dạng hành động và phát hiện té ngã nhân quả theo thời gian thực từ Wi-Fi CSI trên vi điều khiển ESP32-S3*  
> *(EN: CausalWiHAR: A Real-Time Causal Posture-Aware System for Wi-Fi CSI Human Activity and Fall Recognition on ESP32-S3)*

## 1. Bài toán và bộ dữ liệu
- **Thiết lập phần cứng:** 1 bộ phát ESP32-C3 + 1 bộ thu ESP32-S3 (`2,4 GHz`, `20 MHz`, `52` sóng mang LLTF, `100 Hz`), khoảng cách TX–RX **`4,0 m`**.
- **Bộ dữ liệu chính `Room-A` (18 buổi, cùng thực hiện trên nệm):**
  - **`Loc-A1` *(On-LOS, 9 buổi)*:** vùng hoạt động nằm ngay trên trục nối TX–RX (người trực tiếp cắt vùng Fresnel tia nhìn thẳng).
  - **`Loc-A2` *(Off-LOS 1 m, 9 buổi)*:** vùng hoạt động dịch lệch `1 m` khỏi trục TX–RX (tia nhìn thẳng thông thoáng, thu chủ yếu từ phản xạ đa đường), thứ tự kịch bản trộn ngẫu nhiên.
- **Bộ kiểm cuối độc lập `Test-A` *(Holdout, 5 buổi)*:** thu mới độc lập tại `Room-A` (`4,0 m`, đường dẫn chỉ đọc `../kiem_cuoi/`) — đã chấm độc lập **một lần duy nhất** cho `CausalWiHAR` (xem Mục 7, không tinh chỉnh siêu tham số).
- **Bộ mở rộng chéo phòng `Room-B` *(Cross-Room, 13 buổi)*:** khác đồng thời phòng, người thực hiện và bố trí nội thất (`2,4 GHz`, `20 MHz`, `100 Hz`, `4,0 m`, đường dẫn chỉ đọc `data/raw/`).
- **6 lớp đầu ra bắt buộc (`K6`):** `FALL` (ngã), `LIE_DOWN` (nằm xuống), `DOWN` (đang nằm), `WALK` (chỉ đi lại), `EMPTY` (phòng trống), `KHAC` (ngồi xuống, đang ngồi, đứng dậy, cúi, đứng yên).
- **Giao thức đánh giá dòng liên tục (`TN_LUOI=6L`, bao gồm cả đoạn `PAUSE`):**
  - **`LOSO Room-A`:** kiểm từng buổi trong 18 buổi với tập huấn luyện 17 buổi còn lại.
  - **`Cross-Location` (`Loc-A1 ↔ Loc-A2`):** huấn luyện trên 1 vị trí và kiểm zero-shot trên vị trí còn lại (đo khả năng tổng quát hóa sang vị trí và thứ tự kịch bản chưa từng thấy).
  - **`Cross-Room` (`Room-A → Room-B`):** huấn luyện trên `Room-A` và kiểm zero-shot trên 13 buổi `Room-B`.
  - **Nhân quả có giới hạn (bounded lookahead, `d=10s` chuẩn hoặc `d=6s` nhanh):** `CD-CNN + Causal AdaBN` và `BD-TCN` không dùng thông tin vượt quá `d`. Riêng `PTCM` khi chấm offline có thể tinh chỉnh kết luận bằng sự kiện kế tiếp, nên có thêm phép **mô phỏng online đủ chuỗi** chỉ dùng dữ liệu đến `t + d` (mục 7.4).
  - **Báo nhầm `/h`** trong các bảng tính trên phần dòng **có nhãn**; số tính trên toàn dòng của `Test-A` ở mục 7.4.

---

## 2. Kiến trúc đề xuất đã chốt: **`CausalWiHAR`**

*(Causal Posture-Aware WiFi Human Activity Recognition)* — đường ống thẳng **3 khối, đơn kiến trúc xương sống** (chỉ **1 kiến trúc CNN** ở Khối 1 và **1 kiến trúc TCN** ở Khối 3), tổng dung lượng **`779,2 KB` (`float32`) / `~195 KB` (`INT8`)** cho bản chính **`CausalWiHAR-Ens5`** (`K=5`), và chỉ **`156,5 KB` (`float32`) / `~39 KB` (`INT8`)** cho bản đơn **`CausalWiHAR-Single`** (`K=1`).

```text
Tín hiệu WiFi CSI (cửa sổ 9s, trượt mỗi 0,5s)
   │
   ▼
[Khối 1] Contrastive Dilated CNN (CD-CNN) + Causal AdaBN (104,4 KB/seed, SI-CSI)
   │  → Xác suất 10 lớp chi tiết (CL10) theo từng cửa sổ 9s
   ▼
[Khối 2] Posture-Transition Context Module (PTCM, 0,8 KB)
   │  → Phân biệt nằm xuống (LIE_DOWN) vs ngồi xuống (SIT_DOWN) qua ngữ cảnh trước–trong–sau
   ▼
[Khối 3] Bounded-Delay Causal TCN (BD-TCN, 51,3 KB/seed, 46 kênh nhân quả, RF = 63s)
   │  → Làm mượt chuỗi thời gian với loss CE10(w^0.35) + 0,5 × Soft-Macro-F1(K6)
   ▼
Cộng gộp CL10 → 6 lớp K6 (argmax trực tiếp)
```

### 2.1. Khối 1 — Nhận diện cửa sổ 9 giây (`CD-CNN`, `104,4 KB/seed`)
- **Đặc trưng đầu vào `SI-CSI` (Scale-Invariant CSI Tensor, 34 kênh):** gồm đường bao biên độ (`env`), phổ tần số (`spec`), phổ Doppler (`dop_nhom`), biên độ tương đối (`env_rel`), tỷ số phổ/Doppler, cùng 10 kênh chuẩn hóa theo chính cửa sổ `9s` (`env_z`, `dop_z_hi`, `dop_z_mid`, `spec_z_hi`, `env_dt`, `dop_asym`) giúp bảo toàn hình dạng sóng khi suy giảm cường độ do lệch vị trí.
- **Kiến trúc:** Depthwise-Separable Conv1D giãn nở tích hợp SE-Attention và Contrastive Temporal Pooling `[bef, mid, mid_max, aft, aft_std, aft−bef, mid_max−aft]`, huấn luyện với Mixup trên **10 lớp chi tiết `CL10`** (`FALL, LIE_DOWN, WALK, BEND, SIT_DOWN, STAND_UP, STILL, DOWN, EMPTY, STAND`).
- **Thích nghi miền không nhãn (`Causal AdaBN`):** với từng lô `32s` (64 cửa sổ), mạng dự đoán trước bằng thống kê BatchNorm quá khứ, sau đó mới cập nhật nhẹ (`momentum = 0,05`), tự reset theo từng buổi.

### 2.2. Khối 2 — Ngữ cảnh chuyển tư thế (`PTCM`, `0,8 KB`)
- Tính trực tiếp từ xác suất của `CD-CNN` (không cần nhánh CNN phụ, không cần bộ phân loại phòng trống phụ).
- Gồm hồi quy sự kiện 32 đặc trưng vật lý và cập nhật trạng thái tư thế nhân quả theo hậu trạng thái sau khi sự kiện kết thúc (`d=10s` chuẩn / `d=6s` nhanh), giúp tách dứt khoát `LIE_DOWN → DOWN` khỏi `SIT_DOWN → STILL`.

### 2.3. Khối 3 — Suy luận chuỗi thời gian (`BD-TCN`, `51,3 KB/seed`)
- **46 kênh nhân quả:** ngữ cảnh `PTCM` (6), `log(p10)` (10), `p10` (10), `p_EMPTY` trực tiếp từ `CD-CNN` cùng 3 thang EMA `5/15/30s` (4), `EMA(p_DOWN, 15s)` (1), trạng thái chuyển tư thế nhân quả (3), và 12 kênh động học/vật lý bất biến thang đo `kin4 + phys8` (`e_shift`, `e_rise`, `e_aft_std`, `e_width`, `e_sharp`, `e_dmin`, `d_prev3`, `d_stand`, …).
- **Kiến trúc:** 6 tầng Depthwise-Separable Conv1D đệm trái tuyệt đối (`d = 1, 2, 4, 8, 16, 32` → tầm nhìn quá khứ `63s`), dịch trễ hữu hạn `d`.
- **Unit test nhân quả của `BD-TCN`:** **PASS** — `13.130` tham số (`51,3 KB f32`), `max|diff| = 0.0` tại `delay = 0 / 12 / 20` bước.
- **Hàm mất mát:** `CE10(w^0.35) + 0,5 × Soft-Macro-F1(K6)` trên đủ 10 lớp `CL10` với 50% crop đặt tâm vào vùng động tác, sau đó cộng gộp xác suất về 6 lớp `K6` và lấy `argmax` trực tiếp (không dò ngưỡng hậu kiểm).

---

## 3. Kết quả chính thức trên `Room-A` (`TN_LUOI=6L`)

### 3.1. Mô hình chính đã chốt: **`CausalWiHAR-Ens5` (`K=5, d=10s`)** (`779,2 KB f32` / `252,4 KB INT8 exported`)

| Chế độ | Độ trễ sau động tác | Split | `FALL` (`P / R`) | `LIE_DOWN` (`P / R`) | `DOWN` | `WALK` | `EMPTY` | `KHAC` | **Macro F1** | `D→E` | `EMP(c)` | Bắt ngã / Nhầm (`/h`) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| **Chuẩn (`d=10s`) ★** | **~13s** | **`LOSO Room-A`** | **0,943** (`0,947/0,939`) | **0,879** (`0,869/0,889`) | **0,933** | **0,981** | **0,918** | **0,955** | **0,935** | **0,0%** | **0,968** | **136/144 / 8 (1,0/h)** |
| **Chuẩn (`d=10s`) ★** | **~13s** | **`Cross-Location`** | **0,875** (`0,870/0,880`) | **0,657** (`0,662/0,653`) | **0,889** | **0,972** | **0,873** | **0,919** | **0,864** | **0,2%** | **0,938** | **130/144 / 27 (3,5/h)** |
| Nhanh (`d=6s`) | ~9s | `LOSO Room-A` | 0,907 (`0,923/0,892`) | 0,809 (`0,774/0,846`) | 0,917 | 0,979 | 0,911 | 0,950 | **0,912** | 0,1% | 0,962 | 131/144 / 15 (1,9/h) |
| Nhanh (`d=6s`) | ~9s | `Cross-Location` | 0,785 (`0,826/0,748`) | **0,693** (`0,631/0,767`) | 0,867 | 0,966 | 0,854 | 0,909 | **0,845** | 0,3% | 0,926 | 118/144 / 34 (4,4/h) |

*(Cột `EMP(c)` là F1 phòng trống với cửa sổ xác nhận 20s; `D→E` là tỷ lệ cửa sổ đang nằm bất động `DOWN` bị nhận nhầm thành phòng trống `EMPTY`.)*

### 3.2. Phân bố theo từng buổi (`CausalWiHAR-Ens5, d=10s`)
- **`LOSO Room-A` (`Macro = 0,935`):** `min = 0,811 | median = 0,943 | max = 0,980`
  - Tốt nhất: `A2:1216_1020 = 0,980`, `A2:1216_1359 = 0,968`, `A2:1216_1549 = 0,965`.
  - Yếu nhất: `A1:1214_1621 = 0,811 (F0,58/L0,78/E0,76)`, `A1:1214_1228 = 0,876`, `A2:1215_0854 = 0,907`.
- **`Cross-Location` (`Macro = 0,864`):** `min = 0,728 | median = 0,857 | max = 0,926`
  - Tốt nhất: `A1:1213_0846 = 0,926`, `A2:1216_1020 = 0,922`, `A2:1216_1359 = 0,912`.
  - Yếu nhất: `A1:1214_1621 = 0,728 (F0,67/L0,31/E0,80)`, `A2:1215_0854 = 0,803`, `A1:1211_1837 = 0,821`.

---

## 4. Đánh đổi dung lượng trên ESP32-S3 (`CausalWiHAR`, `d=10s`)

Cả 3 mức đều là **cùng một kiến trúc `CausalWiHAR`**, chỉ khác số bản sao lấy trung bình (*ensemble*):

| Biến thể | Flash `f32` / ~`INT8` | Split | `FALL` | `LIE_DOWN` | `DOWN` | `WALK` | `EMPTY` | `KHAC` | **Macro F1** | `D→E` | `EMP(c)` | Bắt ngã / Nhầm (`/h`) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `CausalWiHAR-Single` (`K=1`)* | **156,5 KB** / ~39 KB | `LOSO` | `0,924±0,009` | `0,851±0,018` | `0,913` | `0,977` | `0,884` | `0,943` | **`0,915±0,007`** | `0,1%`* | `0,947`* | `134/144 / 19 (2,5/h)`* |
| `CausalWiHAR-Single` (`K=1`)* | **156,5 KB** / ~39 KB | `Cross-Location` | `0,837±0,009` | `0,610±0,023` | `0,858` | `0,964` | `0,846` | `0,902` | **`0,836±0,009`** | `0,2%`* | `0,880`* | `124/144 / 29 (3,8/h)`* |
| `CausalWiHAR-Ens3` (`K=3`) | 467,9 KB / ~117 KB | `LOSO` | 0,938 | 0,871 | 0,931 | 0,979 | 0,900 | 0,949 | **0,928** | **0,0%** | 0,962 | 134/144 / 9 (1,2/h) |
| `CausalWiHAR-Ens3` (`K=3`) | 467,9 KB / ~117 KB | `Cross-Location` | 0,856 | 0,628 | 0,877 | 0,968 | 0,848 | 0,906 | **0,847** | 0,2% | 0,923 | 132/144 / 33 (4,3/h) |
| **`CausalWiHAR-Ens5` (`K=5`) ★** | **779,2 KB** / ~195 KB | **`LOSO`** | **0,943** | **0,879** | **0,933** | **0,981** | **0,918** | **0,955** | **0,935** | **0,0%** | **0,968** | **136/144 / 8 (1,0/h)** |
| **`CausalWiHAR-Ens5` (`K=5`) ★** | **779,2 KB** / ~195 KB | **`Cross-Location`** | **0,875** | **0,657** | **0,889** | **0,972** | **0,873** | **0,919** | **0,864** | **0,2%** | **0,938** | **130/144 / 27 (3,5/h)** |

*(\* Các chỉ số F1 của `CausalWiHAR-Single` báo `mean ± std` qua 5 seed `0..4`; số `D→E`, `EMP(c)` và bắt ngã/nhầm lấy từ `seed 0`.)*

---

## 5. Phân tích thành phần (Ablation trên `K=5, d=10s`)

| Cấu hình | Flash `f32` | `Cross-Location Macro` (`FALL` / `LIE`) | `LOSO Room-A Macro` (`FALL` / `LIE`) | `Test-A Macro` (`FALL` / `LIE`) | `D→E` (`CL / LOSO / TA`) | Nhầm `/h` (`CL / LOSO / TA`) |
|---|---|---|---|---|---|---|
| **`A1`: `CD-CNN only`** *(bỏ `PTCM` + `BD-TCN`)* | `522,0 KB` | `0,655` (`0,716 / 0,490`) | `0,707` (`0,803 / 0,649`) | `0,728` (`0,751 / 0,707`) | `31,7% / 32,1% / 27,1%` | `16,5 / 10,9 / 15,1` |
| **`A2`: `Frozen BN`** *(bỏ `Causal AdaBN`)* | `779,2 KB` | `0,826` (`0,823 / 0,579`) | `0,915` (`0,956 / 0,875`) | `0,908` (`0,911 / 0,872`) | `0,2% / 0,1% / 0,2%` | `5,2 / 0,6 / 1,3` |
| **`A3`: `w/o PTCM`** *(bỏ Khối 2, 37 kênh)* | `771,0 KB` | `0,848` (`0,884 / 0,569`) | `0,929` (`0,952 / 0,864`) | — | `0,3% / 0,1% / —` | `3,6 / 0,9 / —` |
| **`A4`: `w/ Aux. Empty-LR`** *(thêm LR phụ)* | `779,4 KB` | `0,861` (`0,870 / 0,653`) | — | — | `0,6% / — / —` | `3,5 / — / —` |
| **`CausalWiHAR-Ens5` (chốt chính thức) ★** | **`779,2 KB`** | **`0,864`** (`0,875 /` **`0,657`**) | **`0,935`** (`0,943 /` **`0,879`**) | **`0,914`** (`0,937 /` **`0,888`**) | **`0,2% / 0,0% / 0,0%`** | `3,5 / 1,0 / 0,4` |

- **Đóng góp Khối 2+3 (`PTCM + BD-TCN`):** so với `A1`, kéo `Macro-F1` tăng **`+0,228` (`LOSO`)**, **`+0,209` (`Cross-Location`)**, **`+0,186` (`Test-A`)**, đồng thời ép **`D→E` từ `~32%` xuống `0,0–0,2%`** và giảm báo nhầm `3×–37×`.
- **Đóng góp `Causal AdaBN` trong `Room-A`:** so với `A2`, kéo `Cross-Location Macro` tăng **`+0,038` (`FALL +0,052`, `LIE +0,078`)**, `LOSO Macro` tăng **`+0,020`**, `Test-A Macro` tăng **`+0,006` (`FALL +0,026`, `FA/h 1,3→0,4`)**.
- **Đóng góp `PTCM` (`0,8 KB`):** so với `A3`, kéo `Cross-Location LIE_DOWN` tăng **`+0,088` (`0,569 → 0,657`)** và `Macro` tăng **`+0,016`**.
- **Bỏ hồi quy phòng trống phụ (`A4`):** vừa gọn hơn vừa đạt điểm cao hơn (`+0,003 Macro`, giảm `D→E` từ `0,6% → 0,2%`).

---

## 6. Đăng ký trước (Pre-registration) & kế hoạch kế tiếp (trước hạn 28/12/2026)

- **Mô hình đăng ký đánh giá kiểm cuối (`Test-A`, 5 buổi tại `../kiem_cuoi/`):**
  - Chính: **`CausalWiHAR-Ens5` (`d=10s`)** (`CD-CNN` 5 seed `0..4` → `PTCM` → `BD-TCN` 5 seed `0..4`, `779,2 KB f32`).
  - Phụ (báo cáo đánh đổi dung lượng): **`CausalWiHAR-Single`** (`156,5 KB`) và **`CausalWiHAR-Ens3`** (`467,9 KB`), cùng bản độ trễ nhanh `d=6s`.
  - Tiền xử lý & ngưỡng quyết định khóa cứng theo `thu_nhanh/thu_pa2_d12_h8_tcn.py` (`RAW argmax` sau khi gộp `CL10 → K6`, không chỉnh siêu tham số trên `Test-A`).

---

## 7. Kết quả kiểm cuối độc lập `Test-A` *(Holdout, 5 buổi, chấm **1 lần duy nhất**)*

> **Kỷ luật khoa học:** Huấn luyện khóa cứng trên toàn bộ 18 buổi `Room-A` (`55.439` cửa sổ, `thu_nhanh/final_ct18/causalwihar_ct18_bundle.pt`), tự kiểm nhân quả `BD-TCN` `max|diff| = 0.0` và khớp đặc trưng `SI-CSI` tuyệt đối `max|diff| = 0.000e+00`, sau đó **chấm đúng 1 lần duy nhất** trên 5 buổi `Test-A` (ánh xạ `PICK_UP → BEND` trên RAM, không sửa bất kỳ file gốc nào trong `../kiem_cuoi/`, không chỉnh siêu tham số). Tổng: **40 cú `FALL`, 90 `LIE_DOWN`, 3.502 `DOWN`, 1.987 `WALK`, 1.740 `EMPTY`, 9.374 `KHAC`**.

### 7.1. Kết quả tổng hợp 5 buổi `Test-A` (`thu_nhanh/cham_kiem_cuoi_causalwihar.log`)

*(Tất cả 5 buổi đều đo thực tế ở **TX–RX `4,0 m`**, cùng thiết lập phần cứng `Room-A`; trường `tx_rx_distance_m = 3,0` trong `meta.json` của 4 buổi `b10–b13` là ghi nhầm.)*

| Biến thể | Độ trễ | `FALL` (`P / R`) | `LIE_DOWN` (`P / R`) | `DOWN` | `WALK` | `EMPTY` | `KHAC` | **Macro F1** | `D→E` | `EMP(c)` | Bắt ngã / Nhầm (`/h`) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| **`CausalWiHAR-Ens5` ★** | **`d=10s`** | **0,937** (`0,993/0,887`) | **0,888** (`0,845/0,936`) | **0,943** | **0,994** | **0,784** | **0,940** | **0,914** | **0,0%** | **0,880** | **38/40 · 1 (`0,4/h`)** |
| `CausalWiHAR-Ens3` | `d=10s` | 0,923 (`0,993/0,863`) | 0,881 (`0,841/0,925`) | 0,944 | 0,992 | 0,840 | 0,952 | **0,922** | 0,0% | 0,937 | 36/40 · 1 (`0,4/h`) |
| `CausalWiHAR-Single` *(TB±độ lệch 5 seed)* | `d=10s` | `0,894±0,009` | `0,865±0,008` | 0,928 | 0,991 | 0,808 | 0,940 | **`0,904±0,012`** | `0,0%`* | `0,886`* | `36/40 · 1 (0,4/h)`* |
| `CausalWiHAR-Ens5` | `d=6s` | 0,852 (`0,897/0,812`) | 0,827 (`0,749/0,922`) | 0,935 | 0,992 | 0,764 | 0,935 | **0,884** | 0,0% | 0,850 | 33/40 · 6 (`2,5/h`) |
| `CausalWiHAR-Ens3` | `d=6s` | 0,844 (`0,925/0,775`) | 0,816 (`0,759/0,883`) | 0,924 | 0,993 | 0,827 | 0,941 | **0,891** | 0,0% | 0,928 | 33/40 · 4 (`1,7/h`) |

*(\* `D→E`, `EMP(c)` và bắt ngã/nhầm của `CausalWiHAR-Single` lấy từ `seed 0`.)*

### 7.2. Chi tiết từng buổi (`CausalWiHAR-Ens5, d=10s`)

| Buổi | `FALL` (`P / R`) | `LIE_DOWN` (`P / R`) | `DOWN` | `WALK` | `EMPTY` (`EMP(c)`) | `KHAC` | **Macro F1** | `D→E` | Ngã bắt / Nhầm |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `20261218_0903_d4-b10-s1` | 0,933 (`1,00/0,88`) | 0,904 (`0,84/0,99`) | 0,928 | 0,997 | **0,444** (`0,567`) | 0,889 | **0,849** | 0,0% | 7/8 · 0 |
| `20261218_1001_d4-b11-s212` | 0,842 (`0,96/0,75`) | 0,824 (`0,78/0,88`) | 0,934 | 0,990 | 0,834 (`0,876`) | 0,943 | **0,894** | 0,0% | 7/8 · 1 |
| `20261218_1236_d4-b12-s1812` | 0,897 (`1,00/0,81`) | 0,882 (`0,84/0,93`) | 0,917 | 0,994 | 0,924 (`1,000`) | 0,961 | **0,929** | 0,0% | 8/8 · 0 |
| `20261220_0003_d4-b13-s555` | **1,000** (`1,00/1,00`) | **0,980** (`0,96/1,00`) | **0,982** | **0,997** | 0,794 (`0,869`) | 0,961 | **0,952** | 0,0% | **8/8 · 0** |
| `20261220_0851_d4-b14-s1912` | **1,000** (`1,00/1,00`) | 0,853 (`0,82/0,89`) | 0,952 | 0,990 | 0,850 (`0,991`) | 0,948 | **0,932** | 0,0% | **8/8 · 0** |

### 7.3. Ma trận nhầm lẫn tổng 5 buổi (`CausalWiHAR-Ens5, d=10s`)

| Thật \ Dự đoán | `FALL` | `LIE_DOWN` | `DOWN` | `WALK` | `EMPTY` | `KHAC` |
|---|---:|---:|---:|---:|---:|---:|
| **`FALL`** | **142** | 18 | 0 | 0 | 0 | 0 |
| **`LIE_DOWN`** | 0 | **337** | 0 | 0 | 0 | 23 |
| **`DOWN`** | 1 | 0 | **3.384** | 0 | **0** | 117 |
| **`WALK`** | 0 | 0 | 0 | **1.983** | 0 | 4 |
| **`EMPTY`** | 0 | 0 | 36 | 0 | **1.254** | 450 |
| **`KHAC`** | 0 | 44 | 258 | 21 | 205 | **8.846** |

- **Nhận định trung thực:** `CausalWiHAR-Ens5` tổng quát hóa cực tốt sang dữ liệu thu mới độc lập ở cùng khoảng cách `4,0 m` (**`FALL 0,937`, chỉ `1` báo nhầm trên phần có nhãn của 5 buổi = `0,4/h`, xem thêm mục 7.4**, **`LIE_DOWN 0,888`**, **`DOWN 0,943`**, **`WALK 0,994`**, **`D→E = 0/3.502 = 0,0%`**; không hề có bất kỳ cửa sổ `LIE_DOWN` hay `KHAC` nào bị nhận nhầm thành `FALL`!). Điểm yếu duy nhất là `EMPTY = 0,784` (tập trung ở đúng 1 buổi `1218_0903` có `EMPTY = 0,444`, chủ yếu do nhầm giữa `EMPTY` và `KHAC` trên 2 đoạn trống ngắn — **không** phải do khác khoảng cách TX–RX).

### 7.4. Mô phỏng online đủ chuỗi & báo nhầm trên toàn dòng (`CausalWiHAR-Ens5, d=10s`)

> Để ra nhãn tại `t`, cả ba khối **chỉ được dùng dữ liệu đến `t + 10 s`**, giống lúc chạy thật. Mô hình khóa cứng, không chỉnh gì. Script và log: `causalwihar/experiments/mo_phong_online_testA.py`, `cham_online_testA.py`, `online_testA.log`.

| Cách chạy | `FALL` | `LIE_DOWN` | `DOWN` | `WALK` | `EMPTY` | `KHAC` | **Macro F1** | `D→E` | Bắt ngã | Báo nhầm, phần có nhãn | Báo nhầm, **toàn dòng** |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Offline *(số trong các bảng)* | 0,937 | 0,888 | 0,943 | 0,994 | 0,784 | 0,940 | **0,914** | 0,0% | 38/40 | 1 (`0,4/h`) | 6 (`1,8/h`) |
| **Online đủ chuỗi** | 0,937 | 0,860 | 0,941 | 0,994 | 0,782 | 0,938 | **0,909** | 0,0% | 38/40 | — | 6 (`1,8/h`) |

- **Offline và online gần như trùng nhau:** khác nhãn `153/23.992` cửa sổ (`0,6%`), `Macro −0,005`, `FALL` không đổi; phần giảm nằm ở `LIE_DOWN` (`−0,028`) vì `PTCM` chưa kịp thấy sự kiện kế tiếp.
- **Báo nhầm toàn dòng:** `28,9%` cửa sổ `Test-A` (`6.969/24.092`) không có nhãn nên không vào F1. Đếm cả phần này, có **6 đợt `FALL` nhầm trong ~3,3 giờ = `1,8/h`** (đợt cách cú ngã thật không quá `4 s` được coi là đúng).

---

## 8. Kết quả Cấp 3 — Chéo phòng zero-shot (`Room-A → Room-B`, 13 buổi)

> Đánh giá zero-shot mô hình khóa cứng từ `Room-A` (`thu_nhanh/final_ct18/causalwihar_ct18_bundle.pt`) trên 13 buổi `Room-B` (`data/raw/`, chỉ đọc, khác đồng thời phòng, người thực hiện và bố trí nội thất). Log: `thu_nhanh/chay_chang1_ablation_roomb.log`.

| Biến thể | `FALL` (`P / R`) | `LIE_DOWN` | `DOWN` | `WALK` | `EMPTY` | `KHAC` | **Macro F1** | `D→E` | `EMP(c)` | Bắt ngã / Nhầm (`/h`) |
|---|---|---|---|---|---|---|---|---|---|---|
| **`CausalWiHAR-Ens5 (d=10s)`** | `0,547` (`0,483/0,631`) | `0,140` | `0,502` | `0,379` | `0,548` | `0,471` | **`0,431`** | **`0,4%`** | `0,616` | `52/78 · 69 (13,2/h)` |
| `CausalWiHAR-Ens5 (d=6s)` | `0,553` (`0,508/0,606`) | **`0,160`** | `0,464` | `0,432` | `0,502` | `0,471` | **`0,431`** | `0,3%` | `0,554` | `49/78 · 58 (11,1/h)` |
| `CausalWiHAR-Ens3 (d=10s)` | `0,554` (`0,490/0,638`) | `0,083` | `0,458` | `0,386` | `0,571` | `0,473` | `0,421` | **`0,0%`** | `0,636` | `52/78 · 64 (12,2/h)` |
| `CausalWiHAR-Single (sd0, d=10s)` | `0,466` (`0,414/0,532`) | `0,039` | `0,335` | `0,282` | `0,405` | `0,454` | `0,330` | `0,1%` | `0,459` | `44/78 · 78 (14,9/h)` |
| `A1: CD-CNN only` *(AdaBN)* | `0,336` (`0,236/0,587`) | `0,038` | `0,286` | `0,634` | `0,427` | `0,453` | `0,362` | `19,3%` | `0,373` | `52/78 · 220 (41,9/h)` |
| **`A2: Frozen BN (d=10s)`** | **`0,590`** (`0,475/0,779`) | `0,000` | **`0,633`** | **`0,764`** | **`0,628`** | `0,444` | **`0,510`** | `6,8%` | **`0,719`** | **`67/78`** · `80 (15,3/h)` |

- **Phát hiện quan trọng cho mục Discussion / Limitations:** Khi chuyển sang phòng hoàn toàn mới với phân phối `WALK` rất dày, `Causal AdaBN` giữ an toàn tuyệt đối **`D→E = 0,4%`** và cứu được `LIE_DOWN` (`0,140` vs `0,000`), **nhưng** tự động kéo thống kê BN theo lô `WALK` làm nhầm `10.419/16.346` cửa sổ `WALK` thành `KHAC` (`WALK = 0,379` vs **`0,764`** khi dùng `Frozen BN`, `Macro 0,431` vs **`0,510`**, `FALL 52/78` vs **`67/78`**). Điều này cho thấy bài toán chéo phòng zero-shot cần cơ chế thích nghi BN có điều tiết/cổng khóa hoặc 1 ít dữ liệu hiệu chuẩn phòng mới.

### 8.1. Hạn chế (dùng cho mục Limitations của paper)
- **Một người thực hiện:** toàn bộ dữ liệu huấn luyện `Room-A` và `Test-A` do cùng một người thực hiện; chưa có phép thử riêng cho người khác trong cùng phòng. `Room-B` đổi nhiều yếu tố cùng lúc nên không tách được riêng ảnh hưởng của người thực hiện.
- **Chéo phòng zero-shot còn yếu** (`Macro 0,431`, `Frozen BN 0,510`): cần ít dữ liệu hiệu chuẩn phòng mới hoặc cơ chế khóa/mở `AdaBN`.
- **Trôi thống kê `Causal AdaBN` khi chạy luồng dài không i.i.d.:** tương tự hạn chế đã biết của thích nghi BatchNorm trực tuyến trên luồng có tương quan thời gian và mất cân bằng lớp (Gong et al., *NOTE*, NeurIPS 2022), khi board chạy liên tục qua nhiều đoạn tĩnh kéo dài (>10–15 phút không reset), phân phối thống kê BN dịch dần làm giảm `EMPTY` và `DOWN` sau nằm chậm; cần reset theo phiên hoặc áp dụng cơ chế điều tiết thích nghi BN.

---

## 9. Kết quả triển khai thực tế trên phần cứng ESP32-S3 N16R8 (`v2.0`, `240 MHz`)

> Firmware C thuần: `firmware/causalwihar_s3/` (`v2.0`, kèm sẵn 3 file `.bin`; log benchmark gốc `v1.1`: `esp32s3_bench_v11.log`, `esp32s3_live_test_v11.log`).

### 9.1. `BOARD_BENCH DAT` trên ESP32-S3 (Flash)
- **`SI-CSI (34×36)`:** `max|diff| = 5,662e-06` | **`0,760–0,762 ms/win`**.
- **`RAW DSP` (`2.996` gói / 30 s):** `42` cửa sổ | `bad=0` | `spec0 = -4,70 [-7,42..0,08]` (`v2.0` đã sửa triệt để lệch `spec`/`doppler`/`alignment`, khớp Python `r > 0,999`) | **`24,10 ms/s`** (`17,21 ms/hop`).
- **Replay end-to-end từ CSI thô qua code C `v2.0` (`Test-A`, 5 buổi):**
  - `FP32 K=5`: **`Macro-F1 = 0,921`** (`FALL 0,924`, `LIE 0,860`, `DOWN 0,942`, `WALK 0,963`, `EMPTY 0,885`, `KHAC 0,951`, `D→E = 0,0%`, `37/40`, `FA = 1 [0,4/h]`).
  - `INT8 K=5`: **`Macro-F1 = 0,916`** (`FALL 0,924`, `LIE 0,861`, `DOWN 0,939`, `WALK 0,964`, `EMPTY 0,864`, `KHAC 0,947`, `D→E = 0,0%`, `37/40`, `FA = 1 [0,4/h]`).
- **`CausalWiHAR-FP32` (`801,2 KB`):**
  - Batch `K=1`: **`37,36 ms/hop`** (`7,5%`, `0/220`, `p6=1,19e-06`)
  - Batch `K=3`: **`99,53 ms/hop`** (`19,9%`, `0/220`, `p6=4,77e-07`)
  - Batch `K=5`: **`161,63 ms/hop`** (`32,3%`, `0/220`, `p6=7,15e-07`)
  - Streaming `LIVE K=5` (`Test-A/b13`): **`avg=198,67 / max=232,98 ms/hop`** (`si=0,62 cd=85,32 pt=16,00 tc=96,73`), `mismatch=4/200`.
- **`CausalWiHAR-INT8` (`252,4 KB`, PTQ giảm `3,17×`, không giảm F1 trên `Test-A`):**
  - Batch `K=1`: **`34,38 ms/hop`** (`6,9%`, `2/220`)
  - Batch `K=3`: **`90,70 ms/hop`** (`18,1%`, `1/220`)
  - Batch `K=5`: **`146,93 ms/hop`** (`29,4%`, `0/220`)
  - Streaming `LIVE K=5`: **`avg=177,97 / max=211,44 ms/hop`** (`si=0,62 cd=70,90 pt=16,02 tc=90,43`), `mismatch=4/200`.
- **Bộ nhớ sau `BOARD_BENCH`:** `SRAM_free = 107 KB` (`min = 72 KB`), `PSRAM_free = 6.335 KB`, `stack_free = 5.412 B`, `0` crash/reboot.

### 9.2. Kiểm thử live trực tiếp với ESP32-C3 TX (`CausalWiHAR v2.0`, `K=5, FP32`)
- **Kiểm tra ổn định dòng 114 s:** `n_rx = 95–102 gói/s` (TB **`98,8 gói/s`**), **`qdrop = 0`**, `avg_ms = 191,3 ms/hop` (`38,3%` ngân sách `500 ms`).
- **2 buổi thử kịch bản thực tế trên board ngày 23/12 (`23,2` phút liên tục, `qdrop = 0`, `avg = 202,9–203,9 ms/hop`, `SRAM min = 69 KB`, `PSRAM = 6.334 KB`):**
  - **Buổi 1 (vừa reset, `11,6` phút):** đạt **`24/27` mốc (`88,9%`)**, bắt **`2/2` `FALL`** (`p = 0,96–1,00`), **`2/2` `LIE_DOWN`** (`p = 0,92–0,93`), **`4/4` `SIT_DOWN`/`NGOI_YEN`**, **`EMPTY 100%` đầu / `99%` cuối**, `WALK 84%`, `DOWN` TB **`82,3%`**, `0` báo nhầm trong lúc tập.
  - **Buổi 2 (chạy tiếp không reset từ phút thứ 6 → phút 17,8):** bắt **`2/2` `FALL`**, **`2/2` `LIE_DOWN`**, `7/7` `DUNG_YEN`, `2/2` `NGOI_YEN`, `0` báo nhầm trong lúc tập; nhưng `EMPTY` giảm còn `78% / 61%` và `DOWN` sau nằm chậm giảm — minh họa trực tiếp hiện tượng trôi `Causal AdaBN` nêu ở mục 8.1.

---

## 10. Bảng so sánh với các baseline cài lại (`B1–B4`, `TN_LUOI=6L`)

> Tất cả các baseline chạy trong `baselines/` trên **cùng dữ liệu, cùng chia split, cùng dòng liên tục `TN_LUOI=6L` (gồm `PAUSE`), cùng 6 lớp `K6`**. Các log gốc: `baselines/run_b1.log` .. `baselines/run_b4.log`.
> `B1`, `B2`, `B4` là **bản cài lại có điều chỉnh** (1 ăng-ten, mạng gọn), không phải bản gốc của tác giả. Cột `Seed` là số mô hình gộp; cột `Trễ d` là thời gian chờ thêm ngoài cửa sổ `9 s`. `CSI-BERT2`: `21,8 MB` tính từ `5,45M` tham số × 4 byte.

| Mô hình | Trường phái / Nguồn | Kích thước (`FP32`) | Seed | Trễ `d` | `LOSO Room-A` (`FALL / LIE`) | `Cross-Location` (`FALL / LIE`) | `Test-A` 5s (`FALL / LIE`) | `Room-B` 13s (`FALL / LIE`) | `D→E` (`CL / TA / RB`) | Nhầm `/h` (`CL / TA / RB`) |
|---|---|---:|---:|---:|---|---|---|---|---|---|
| **`B1: RT-Fall`** *(1-RX adapted)* | Vật lý + `RBF-SVM` (*TMC'17*) | `< 200 KB` (17 feat) | `1` | `0 s` | `0,464` (`0,304 / 0,252`) | `0,444` (`0,247 / 0,249`) | `0,456` (`0,210 / 0,264`) | `0,319` (`0,189 / 0,060`) | `49,8% / 55,3% / 54,7%` | `102,2 / 145,9 / 78,0` |
| **`B2: SenseFi ResNet1D`** | DL 1 tầng cửa sổ `9s` (*Patterns'23*) | `444,1 KB` | `1` | `0 s` | `0,591` (`0,575 / 0,444`) | `0,500` (`0,337 / 0,223`) | `0,572` (`0,378 / 0,509`) | `0,331` (`0,251 / 0,018`) | `23,1% / 22,4% / 26,6%` | `28,4 / 26,9 / 66,0` |
| **`B3: Causal CNN-GRU`** *(d=10s)* | Biến thể của nhóm: GRU thay `BD-TCN` | `1.079,0 KB` (`K=5`)* | `5`* | `10 s` | `0,904` (`0,900 / 0,829`)* | `0,814` (`0,812 / 0,481`) | `0,912` (`0,921 / 0,874`) | `0,473` (`0,496 / 0,087`) | `0,5% / 0,0% / 0,4%` | `4,2 / 0,8 / 12,6` |
| **`B4a: Global MK-MMD`** *(0-shot trans.)* | UDA toàn cục (*TMC'25*) | `265,6 KB` (`Res18*: 44,8 MB`) | `1` | `0 s` | — | `0,545` (`0,385 / 0,334`) | — | `0,281` (`0,142 / 0,033`) | `25,0% / — / 11,4%` | `13,1 / — / 50,5` |
| **`B4b: KNN-MMD`** *(1-shot trans.)* | UDA cục bộ + toàn cục (*TMC'25*) | `265,6 KB` (`Res18*: 44,8 MB`) | `1` | `0 s` | — | `0,491` (`0,288 / 0,258`) | — | `0,336` (`0,218 / 0,053`) | `25,0% / — / 18,5%` | `39,0 / — / 52,3` |
| *`CSI-BERT2` (đối chiếu)* | Foundation Transformer (*TMC'25*) | **`21,8 MB`** (`515,9 MFLOPs`) | — | — | *FP32 vượt Flash 16 MB; không chạy lại* | *Chỉ chia 90/10 in-domain* | — | — | — | — |
| `CausalWiHAR-Single` (`K=1`) | **Đề xuất** (`d=10s`) | **`156,5 KB`** | `1` | `10 s` | `0,915±0,007` (`0,924/0,851`) | `0,836±0,009` (`0,837/0,610`) | `0,904±0,012` (`0,894/0,865`) | `0,330` (`0,466/0,039`) | `0,2% / 0,0% / 0,1%` | `3,8 / 0,4 / 14,9` |
| `CausalWiHAR-Ens3` (`K=3`) | **Đề xuất** (`d=10s`) | **`467,9 KB`** | `3` | `10 s` | `0,928` (`0,938 / 0,871`) | `0,847` (`0,856 / 0,628`) | **`0,922`** (`0,923 / 0,881`) | `0,421` (`0,554 / 0,083`) | `0,2% / 0,0% / 0,0%` | `4,3 / 0,4 / 12,2` |
| **`CausalWiHAR-Ens5` ★** | **Đề xuất** (`d=10s`) | **`779,2 KB`** (`252,4 KB INT8`) | **`5`** | **`10 s`** | **`0,935`** (`0,943 / 0,879`) | **`0,864`** (`0,875 / 0,657`) | **`0,914`** (`0,937 / 0,888`) | **`0,431`** (`0,547 / 0,140`) | **`0,2% / 0,0% / 0,4%`** | **`3,5 / 0,4 / 13,2`** |
| *`CausalWiHAR (Frozen BN)`* | *Ablation `A2` (`K=5, d=10s`)* | `779,2 KB` | `5` | `10 s` | `0,915` (`0,956 / 0,875`) | `0,826` (`0,823 / 0,579`) | `0,908` (`0,911 / 0,872`) | **`0,510`** (`0,590 / 0,000`) | `0,2% / 0,2% / 6,8%` | `5,2 / 1,3 / 15,3` |

*(\* `B3`: dùng `CD-CNN + PTCM` `522,0 KB` + `5 × GRU(46→48×2→10)` `557,0 KB` = `1.079,0 KB` ở `K=5`; riêng cột `LOSO Room-A` chạy `K=3` để tiết kiệm thời gian. Cả `GRU` lẫn `BD-TCN` đều vượt unit test nhân quả của Khối 3 `max|diff| = 0.0`; `FA/h` tính trên phần có nhãn cho mọi mô hình. `B4` dùng backbone thu gọn `ResNet1D (265,6 KB)` cho công bằng trên CPU; bản gốc `KNN-MMD` dùng `ResNet18 44,8 MB`.)*

### Nhận định khoa học cốt lõi cho Paper
1. **Vượt rõ các phương pháp cổ điển & DL chuẩn (`B1`, `B2`, `B4`):** trên `Cross-Location (Loc-A1 ↔ Loc-A2)`, **`CausalWiHAR-Ens5` (`0,864`)** vượt `B1` (`+0,420`), `B2` (`+0,364`), `B4a` (`+0,319`), và `B4b` (`+0,373`), đồng thời giảm `D→E` từ **`23–55%` xuống `0,2%`** và báo nhầm `FA/h` từ **`13–146/h` xuống `0,4–3,5/h`**.
2. **So với `Causal CNN-GRU` (`B3`, đối thủ mạnh nhất):** `CausalWiHAR` gọn hơn (`779,2` so với `1.079,0 KB`; riêng Khối 3 `51,3` so với `111,4 KB/seed`, nhỏ hơn `2,17×`) và **tốt hơn khi đổi vị trí** (`Cross-Location +0,050 Macro`, `+0,063 FALL`, `+0,176 LIE`) và trên `LOSO` (`+0,024` khi cùng `K=3`: `0,928` so với `0,904`). Trên `Test-A` hai bên **tương đương** (`0,914` so với `0,912`); trên `Room-B` bản `AdaBN` **thấp hơn** `GRU` (`0,431` so với `0,473`), còn `Frozen BN` đạt `0,510`.
3. **Độ khó thực sự của `Cross-Room` zero-shot (`Room-B`, 13 buổi):** tất cả các baseline độc lập (`B1`, `B2`, `B4a`, `B4b`) đều sập về **`0,281–0,336` Macro** (`FALL 0,142–0,251`, `FA = 50–78/h`, `D→E = 11–55%`). Ngược lại, **`CausalWiHAR-Ens5` đạt `0,431` (`FALL 0,547`, `D→E = 0,4%`)** và bản `Frozen BN (A2)` đạt **`0,510` (`FALL 0,590 [67/78]`, `WALK 0,764`)** — cao hơn 4 baseline độc lập này; riêng `B3` (dùng chung `CD-CNN + PTCM`) đạt `0,473`. Mức tuyệt đối vẫn thấp, xem mục 8.1.

---

## 11. Các bước tiếp theo (trước hạn 28/12/2026)
1. ~~**Hoàn tất 4 baseline thực nghiệm `B1–B4`**~~ — **ĐÃ HOÀN TẤT** (`baselines/run_b1..b4.log`).
2. ~~**Chốt bộ 5 hình + 3 bảng chuẩn IEEE**~~ — **ĐÃ HOÀN TẤT** (`figures/CausalWiHAR_Figures.{pptx,pdf}`, `tables/IEEE_Tables.{tex,md}`).
3. ~~**Kiểm thử thực tế & hoàn thiện firmware `v2.0` trên ESP32-S3**~~ — **ĐÃ HOÀN TẤT** (`firmware/causalwihar_s3/`).
4. Hoàn thiện **bài báo khoa học cuối kỳ chuẩn IEEE** (bản tiếng Anh trước, sau đó bản tiếng Việt bám sát).
