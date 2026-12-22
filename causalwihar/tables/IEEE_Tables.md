# Bộ 3 Bảng chuẩn IEEE — `CausalWiHAR`

*(Đi kèm bộ **5 hình**: `Fig. 1`–`Fig. 5` trong [`../figures/`](../figures/). Bản mã LaTeX `booktabs`: [`IEEE_Tables.tex`](IEEE_Tables.tex).)*

---

## Table I — System, Dataset, and Hyperparameter Settings

| Category / Parameter | Setting |
|---|---|
| **TX / RX Hardware** | `ESP32-C3` (TX) ↔ `ESP32-S3 N16R8` (RX, `240 MHz`) |
| **Carrier / Bandwidth** | `2.4 GHz`, `20 MHz`, `52` LLTF subcarriers |
| **CSI Rate / Distance** | `100 Hz`, TX–RX = `4.0 m` |
| **`Room-A` (18 sess.)** | `Loc-A1` (On-LOS, 9) + `Loc-A2` (Off-LOS 1 m, 9)* |
| **`Test-A` (5 sess.)** | Independent holdout at `Room-A` (`4.0 m`, read-only) |
| **`Room-B` (13 sess.)** | Zero-shot cross-room (different room, subject, layout) |
| **Output Classes (`K6`)** | `FALL`, `LIE_DOWN`, `DOWN`, `WALK`, `EMPTY`, `KHAC` |
| **Input Tensor** | `SI-CSI` (`34 × 36`), `9 s` window / `0.5 s` hop |
| **Block 1 (`CD-CNN`)** | `104.4 KB/seed`, dilated DS-Conv1D + SE, Mixup |
| **Online Adaptation** | `Causal AdaBN` (`32 s` batch, `m = 0.05`, per-session) |
| **Block 2 (`PTCM`)** | `0.8 KB`, 32-feature event regressor + posture state |
| **Block 3 (`BD-TCN`)** | `51.3 KB/seed` (`13,130` params), `46` ch, `RF = 63 s` |
| **Bounded Lookahead** | `d = 10 s` (20 hops), loss: `CE10 + 0.5 · Soft-Macro-F1` |
| **Ensemble / Export** | `CausalWiHAR-Ens5` (`K = 5`): `779.2 KB` FP32 / `252.4 KB` INT8 |

*(\* Cả `Loc-A1` và `Loc-A2` đều thực hiện trên nệm; `Loc-A2` trộn ngẫu nhiên thứ tự kịch bản.)*

---

## Table II — Per-Class Performance of `CausalWiHAR-Ens5` (`K = 5, d = 10 s`)

| Evaluation Protocol | `FALL` (P / R) | `LIE_DOWN` (P / R) | `DOWN` | `WALK` | `EMPTY` | `KHAC` | **Macro-F1** | `D→E` | Fall Det. / FA (`/h`) |
|---|---|---|---|---|---|---|---|---|---|
| `LOSO Room-A` (18 sess.) | `0.943` (`0.947 / 0.939`) | `0.879` (`0.869 / 0.889`) | `0.933` | `0.981` | `0.918` | `0.955` | **`0.935`** | **`0.0%`** | `136/144` · `1.0/h` |
| `Cross-Location` (`A1 ↔ A2`) | `0.875` (`0.870 / 0.880`) | `0.657` (`0.662 / 0.653`) | `0.889` | `0.972` | `0.873` | `0.919` | **`0.864`** | **`0.2%`** | `130/144` · `3.5/h` |
| `Test-A` Holdout (5 sess.) | **`0.937`** (`0.993 / 0.887`) | **`0.888`** (`0.845 / 0.936`) | `0.943` | `0.994` | `0.784` | `0.940` | **`0.914`** | **`0.0%`** | `38/40` · **`0.4/h`** |
| `Room-B` Cross-Room (13 sess.)‡ | `0.547` (`0.483 / 0.631`) | `0.140` | `0.502` | `0.379` | `0.548` | `0.471` | `0.431` | **`0.4%`** | `52/78` · `13.2/h` |

*(`FA/h` tính trên phần dòng có nhãn; trên toàn dòng `Test-A` là `1.8/h`. Mô phỏng online đủ chuỗi trên `Test-A`, mọi khối chỉ dùng dữ liệu đến `t + 10 s`: `Macro-F1 = 0.909`, `FALL = 0.937`, `LIE_DOWN = 0.860`.)*

*(‡ Trên `Room-B` có mật độ `WALK` dày, tắt cập nhật BN online (`Frozen BN`, `A2`) đạt `Macro-F1 = 0.510`, `FALL = 0.590 [67/78]`, `WALK = 0.764`, `D→E = 6.8%`, `FA = 15.3/h`.)*

---

## Table III — Comparison with Re-implemented Baselines (`B1–B4`)

| Method | Paradigm / Venue | Flash (FP32) | Seeds | Delay `d` | `LOSO` | `Cross-Loc.` | `Test-A` | `Room-B` | `D→E` (`CL / TA / RB`) | `FA/h` (`CL / TA / RB`) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|
| **B1: RT-Fall (1-RX)** | Phys. + RBF-SVM (*TMC'17*) | `< 200 KB` | `1` | `0 s` | `0.464` | `0.444` | `0.456` | `0.319` | `49.8% / 55.3% / 54.7%` | `102.2 / 145.9 / 78.0` |
| **B2: SenseFi ResNet1D** | 1-stage DL (*Patterns'23*) | `444.1 KB` | `1` | `0 s` | `0.591` | `0.500` | `0.572` | `0.331` | `23.1% / 22.4% / 26.6%` | `28.4 / 26.9 / 66.0` |
| **B3: Causal CNN-GRU** | GRU variant (replaces `BD-TCN`) | `1,079.0 KB` | `5`* | `10 s` | `0.904`* | `0.814` | `0.912` | **`0.473`** | `0.5% / 0.0% / 0.4%` | `4.2 / 0.8 / 12.6` |
| **B4a: Global MK-MMD** | 0-shot UDA (*TMC'25*) | `265.6 KB` | `1` | `0 s` | `—` | `0.545` | `—` | `0.281` | `25.0% / — / 11.4%` | `13.1 / — / 50.5` |
| **B4b: KNN-MMD** | 1-shot UDA (*TMC'25*) | `265.6 KB`† | `1` | `0 s` | `—` | `0.491` | `—` | `0.336` | `25.0% / — / 18.5%` | `39.0 / — / 52.3` |
| *`CSI-BERT2` (ref.)* | *Transformer (TMC'25)* | *`21.8 MB`* | — | — | *FP32 vượt Flash 16 MB (`515.9 MFLOPs/1 s`); không chạy lại, bài gốc chỉ chia 90/10 in-domain* | | | | | |
| **`CausalWiHAR-Ens5`** | **Proposed** | **`779.2 KB`§** | **`5`** | **`10 s`** | **`0.935`** | **`0.864`** | **`0.914`** | `0.431`‡ | **`0.2% / 0.0% / 0.4%`** | **`3.5 / 0.4` / `13.2`** |

*(`B1`, `B2`, `B4` là bản cài lại có điều chỉnh cho 1 ăng-ten / mạng gọn; `B3` là biến thể thay `BD-TCN` bằng GRU, dùng chung `CD-CNN + PTCM`. `Seeds`: số mô hình gộp. `Delay d`: thời gian chờ thêm ngoài cửa sổ `9 s`. `21.8 MB` tính từ `5.45M` tham số × 4 byte. `FA/h` tính trên phần dòng có nhãn cho mọi phương pháp. \* `B3 LOSO` chạy `K = 3` seed (`CausalWiHAR-Ens3` cùng `K = 3`: `0.928`); các split khác của `B3` và `CausalWiHAR-Ens5` chạy `K = 5`. † Backbone thu gọn về ResNet1D; bản gốc KNN-MMD dùng ResNet18 `44.8 MB`. § Sau PTQ INT8 còn **`252.4 KB`**, giảm `3.17×`, không giảm F1 trên `Test-A`. ‡ Với `Frozen BN` (`A2`), `CausalWiHAR` đạt **`0.510`** `Macro-F1` trên `Room-B`.)*
