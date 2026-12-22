# Cẩm nang Thuật toán Chính thức: **`CausalWiHAR`**

> **Tên bài báo chính thức:** *CausalWiHAR: Hệ thống nhận dạng hành động và phát hiện té ngã nhân quả theo thời gian thực từ Wi-Fi CSI trên vi điều khiển ESP32-S3*  
> *(EN: CausalWiHAR: A Real-Time Causal Posture-Aware System for Wi-Fi CSI Human Activity and Fall Recognition on ESP32-S3)*

*(Causal Posture-Aware WiFi Human Activity Recognition: `SI-CSI` → `CD-CNN (Causal AdaBN)` → `PTCM` → `BD-TCN`)*

> Tài liệu này được viết theo thứ tự **dễ học nhất**: **(1) Kết quả đạt được** → **(2) Kiến thức nền tảng cần biết** → **(3) Sơ đồ tổng thể pipeline** → **(4) Giải thích chi tiết từng khối từ cơ bản đến nâng cao** → **(5) Mã giả & câu hỏi bảo vệ trước thầy**.  
> Mọi thông số, công thức và số liệu đều khớp trực tiếp với mã nguồn thực nghiệm trong `thu_nhanh/thu_pa2_d12_h8_tcn.py` và log `thu_nhanh/thu_pa2_d12_h8_tcn.log` (bảng ánh xạ tên học thuật ↔ tên biến trong code xem tại [README.md](README.md)).

---

## Phần 1 — Kết quả đạt được của `CausalWiHAR`

### 1.1. Tóm tắt bài toán & giao thức kiểm định
- **Phần cứng:** 1 bộ phát **ESP32-C3** + 1 bộ thu **ESP32-S3** (1 anten thu, `2,4 GHz`, `20 MHz`, `52` sóng mang LLTF, `100 Hz`), khoảng cách phát–thu TX–RX **`4,0 m`**.
- **Bộ dữ liệu chính `Room-A` (18 buổi thực tế, cùng thực hiện trên nệm):** **`Loc-A1`** *(On-LOS, 9 buổi — vùng hoạt động nằm trên trục TX–RX)* và **`Loc-A2`** *(Off-LOS 1 m, 9 buổi — vùng hoạt động lệch `1 m` khỏi trục TX–RX, thứ tự động tác trộn ngẫu nhiên)*.
- **6 lớp đầu ra bắt buộc (`K6`):** `FALL` (ngã), `LIE_DOWN` (nằm xuống), `DOWN` (đang nằm yên), `WALK` (đi lại), `EMPTY` (phòng trống), `KHAC` (ngồi xuống, đang ngồi, đứng dậy, cúi, đứng yên).
- **Giao thức dòng liên tục (`TN_LUOI=6L`, gồm cả đoạn nghỉ `PAUSE`):**
  - **`LOSO Room-A` (khác buổi):** huấn luyện trên 17 buổi, kiểm trên 1 buổi còn lại (lặp đủ 18 buổi).
  - **`Cross-Location` (`Loc-A1 ↔ Loc-A2`, khác vị trí & kịch bản):** huấn luyện 100% ở `Loc-A1` *(On-LOS)* rồi chấm zero-shot trên `Loc-A2` *(Off-LOS, 1 m)*, và ngược lại. Đây là phép thử chứng minh mô hình không học vẹt vị trí.
  - **Nhân quả có giới hạn độ trễ (`d=10s` chuẩn / `d=6s` nhanh):** hệ thống chỉ được nhìn tới tối đa `d` giây sau thời điểm hiện tại trước khi chốt nhãn.

### 1.2. Kết quả chính thức của bản đã chốt: **`CausalWiHAR-Ens5` (`K=5, d=10s`)**

> Tổng dung lượng: **`779,2 KB` (`float32`) / `252,4 KB` (nén `INT8` exported)** — chỉ bằng ~51% trần `1,5 MB` của hệ thống.

| Chế độ | Độ trễ sau động tác | Split | `FALL` (`P / R`) | `LIE_DOWN` (`P / R`) | `DOWN` | `WALK` | `EMPTY` | `KHAC` | **Macro F1** | `D→E` | `EMP(c)` | Ngã bắt / Báo nhầm (`/h`) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| **Chuẩn (`d=10s`) ★** | **~13s** | **`LOSO`** | **0,943** (`0,947/0,939`) | **0,879** (`0,869/0,889`) | **0,933** | **0,981** | **0,918** | **0,955** | **0,935** | **0,0%** | **0,968** | **136/144 · 8 (`1,0/h`)** |
| **Chuẩn (`d=10s`) ★** | **~13s** | **`Cross-Location`** | **0,875** (`0,870/0,880`) | **0,657** (`0,662/0,653`) | **0,889** | **0,972** | **0,873** | **0,919** | **0,864** | **0,2%** | **0,938** | **130/144 · 27 (`3,5/h`)** |
| Nhanh (`d=6s`) | ~9s | `LOSO` | 0,907 (`0,923/0,892`) | 0,809 (`0,774/0,846`) | 0,917 | 0,979 | 0,911 | 0,950 | **0,912** | 0,1% | 0,962 | 131/144 · 15 (`1,9/h`) |
| Nhanh (`d=6s`) | ~9s | `Cross-Location` | 0,785 (`0,826/0,748`) | **0,693** (`0,631/0,767`) | 0,867 | 0,966 | 0,854 | 0,909 | **0,845** | 0,3% | 0,926 | 118/144 · 34 (`4,4/h`) |

- **Cách đọc 3 chỉ số an toàn quan trọng:**
  - **`D→E`**: tỉ lệ người đang **nằm bất động (`DOWN`)** bị nhận nhầm thành **phòng trống (`EMPTY`)**. Ở bản chốt là **`0,0%` trên `LOSO`**, **`0,2%` trên `Cross-Location`** — cực kỳ an toàn!
  - **`EMP(c)`**: điểm F1 của `EMPTY` khi xác nhận ổn định qua cửa sổ `20s`.
  - **`Ngã bắt / Báo nhầm (`/h`)`**: trong tổng số **144 cú ngã thật**, bắt được **136/144** (`LOSO`) và **130/144** (`Cross-Location`), trung bình 1 giờ báo nhầm `1,0` lần (`LOSO`) / `3,5` lần (`Cross-Location`), tính trên phần dòng có nhãn.
- **Độ ổn định theo từng buổi (`CausalWiHAR-Ens5, d=10s`):**
  - `LOSO Room-A`: `min = 0,811 | median = 0,943 | max = 0,980` (tốt nhất `A2:1216_1020`, yếu nhất `A1:1214_1621`).
  - `Cross-Location`: `min = 0,728 | median = 0,857 | max = 0,926` (tốt nhất `A1:1213_0846`, yếu nhất `A1:1214_1621`).

### 1.3. Ba mức dung lượng của **cùng 1 thuật toán `CausalWiHAR`** (`d=10s`)

> `-Single` (`K=1`), `-Ens3` (`K=3`), và `-Ens5` (`K=5`) **không phải** 3 thuật toán khác nhau mà là **số lượng bản sao (seed)** chạy song song lấy trung bình xác suất (*ensemble*) để giảm nhiễu ngẫu nhiên.

| Mức cấu hình | Flash `f32` / ~`INT8` | Split | `FALL` | `LIE_DOWN` | `DOWN` | `WALK` | `EMPTY` | `KHAC` | **Macro F1** | `D→E` | Ngã bắt / Nhầm (`/h`) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `CausalWiHAR-Single` (`K=1`)* | **156,5 KB** / ~39 KB | `LOSO` | `0,924±0,009` | `0,851±0,018` | `0,913` | `0,977` | `0,884` | `0,943` | **`0,915±0,007`** | `0,1%`* | `134/144 · 2,5/h`* |
| `CausalWiHAR-Single` (`K=1`)* | **156,5 KB** / ~39 KB | `Cross-Location` | `0,837±0,009` | `0,610±0,023` | `0,858` | `0,964` | `0,846` | `0,902` | **`0,836±0,009`** | `0,2%`* | `124/144 · 3,8/h`* |
| `CausalWiHAR-Ens3` (`K=3`) | 467,9 KB / ~117 KB | `LOSO` | 0,938 | 0,871 | 0,931 | 0,979 | 0,900 | 0,949 | **0,928** | **0,0%** | `134/144 · 1,2/h` |
| `CausalWiHAR-Ens3` (`K=3`) | 467,9 KB / ~117 KB | `Cross-Location` | 0,856 | 0,628 | 0,877 | 0,968 | 0,848 | 0,906 | **0,847** | 0,2% | `132/144 · 4,3/h` |
| **`CausalWiHAR-Ens5` (`K=5`) ★** | **779,2 KB** / ~195 KB | **`LOSO`** | **0,943** | **0,879** | **0,933** | **0,981** | **0,918** | **0,955** | **0,935** | **0,0%** | **`136/144 · 1,0/h`** |
| **`CausalWiHAR-Ens5` (`K=5`) ★** | **779,2 KB** / ~195 KB | **`Cross-Location`** | **0,875** | **0,657** | **0,889** | **0,972** | **0,873** | **0,919** | **0,864** | **0,2%** | **`130/144 · 3,5/h`** |

*(\* Các chỉ số F1 của `CausalWiHAR-Single` là `mean ± std` qua 5 seed `0..4`; riêng `D→E` và bắt ngã/nhầm lấy từ `seed 0`.)*

### 1.4. Chứng minh vai trò từng khối (Ablation `K=5, d=10s`)

| Cấu hình | Flash `f32` | `Cross-Location Macro` (`FALL` / `LIE`) | `LOSO Macro` (`FALL` / `LIE`) | `D→E` (`Cross-Location / LOSO`) |
|---|---|---|---|---|
| `w/o PTCM` *(bỏ Khối 2, 37 kênh nhân quả thuần)* | `771,0 KB` | `0,848` (`0,884 / 0,569`) | `0,929` (`0,952 / 0,864`) | `0,3% / 0,1%` |
| `w/ Aux. Empty-LR` *(thêm hồi quy phòng trống phụ, sàng lọc `Cross-Location`)* | `779,4 KB` | `0,861` (`0,870 / 0,653`) | — | `0,6% / —` |
| **`CausalWiHAR-Ens5` (chốt chính thức) ★** | **`779,2 KB`** | **`0,864`** (`0,875 /` **`0,657`**) | **`0,935`** (`0,943 /` **`0,879`**) | **`0,2% / 0,0%`** |

→ Chỉ tốn đúng **`0,8 KB`**, mô-đun **`PTCM`** kéo **`Cross-Location LIE_DOWN` tăng `+0,088` (`0,569 → 0,657`)** và bỏ hồi quy phòng trống phụ lại vừa gọn hơn vừa giảm `D→E` (`0,6% → 0,2%`).

---

## Phần 2 — Kiến thức nền tảng & lý thuyết cơ bản cần biết

Nếu bạn đọc thẳng kiến trúc mạng ở Phần 4 sẽ thấy nhiều thuật ngữ — đọc gọn 5 khái niệm dưới đây trước là hiểu thông suốt 100%!

### 2.1. WiFi CSI phản ánh hành động người như thế nào?
- **CSI (Channel State Information)** mô tả đáp ứng tần số của sóng WiFi truyền từ máy phát (`TX`) tới máy thu (`RX`) trên từng **sóng mang con (subcarrier)** $f_k$ tại thời điểm $t$:

$$
H(f_k, t) = H_s(f_k) + \sum_{l \in \mathcal{D}(t)} a_l(f_k, t)\,e^{-j 2\pi f_k L_l(t)/c} \qquad \text{(Eq. 1)}
$$

  trong đó $H_s(f_k)$ là thành phần **tĩnh** (đường thẳng LOS + phản xạ tường/bàn ghế), $\mathcal{D}(t)$ là tập các đường phản xạ **động** do cơ thể người gây ra với biên độ $a_l$ và chiều dài đường truyền $L_l(t)$, $c$ là tốc độ ánh sáng.

- Khi cơ thể chuyển động với vận tốc chiếu lên đường phản xạ $v_l(t)$, độ dài $L_l(t)$ biến thiên tạo ra **dịch chuyển tần số Doppler**:

$$
f_{D,l}(t) = -\frac{f_c}{c}\,\frac{dL_l(t)}{dt} = -\frac{v_l(t)}{\lambda} \qquad \text{(Eq. 2)}
$$

  với $f_c \approx 2{,}4\text{ GHz}$ và bước sóng $\lambda = c/f_c \approx 12{,}5\text{ cm}$. Từ $H(f_k, t)$, ta trích 3 tín hiệu vật lý:
  1. **Đường bao biên độ (`env`):** mức dao động năng lượng theo thời gian (ngã tạo xung nhọn rồi rớt nhanh xuống tĩnh).
  2. **Phổ tần số (`spec`):** tần suất dao động của biên độ (đi bộ lặp đều ở dải trung, ngã có thành phần tần số cao đột ngột).
  3. **Phổ Doppler (`dop_nhom`):** phản ánh **vận tốc chuyển động** của cơ thể (cú ngã nhanh tạo năng lượng Doppler cao vượt trội so với nằm chậm hay ngồi xuống).
- **3 bài toán vật lý khó nhất của đề tài:**
  - `FALL` vs `LIE_DOWN`: cùng kết thúc ở tư thế nằm, nhưng **ngã nhanh và gắt hơn** (đỉnh năng lượng sắc, độ sụt mạnh, Doppler cao).
  - `LIE_DOWN` vs `SIT_DOWN`: lúc đang hạ người xuống khá giống nhau trên sóng WiFi 1 anten → **phải nhìn hậu trạng thái sau đó** (`DOWN` = nằm yên vs `STILL` = ngồi yên)!
  - `DOWN` vs `EMPTY`: cả hai đều **rất ít chuyển động**! Khi người nằm yên, biên độ dao động nhỏ lại giống phòng trống → cần tích lũy ngữ cảnh thời gian dài (EMA + cờ trạng thái nằm + lịch sử chuyển tư thế) để không bao giờ nhận nhầm người ngã bất tỉnh thành phòng trống (`D→E ≈ 0%`).

### 2.2. Dịch miền (*Domain Shift*) & đặc trưng bất biến thang đo
- **Vấn đề:** Khi chuyển từ `Loc-A1` *(On-LOS, nằm ngay đường thẳng `TX–RX`)* sang `Loc-A2` *(Off-LOS, lệch `1 m` khỏi trục `TX–RX`)*, cường độ sóng phản xạ yếu đi và nền đa đường thay đổi hoàn toàn. Mô hình học dựa vào *mức biên độ tuyệt đối* sẽ đoán tốt ở cùng vị trí nhưng **sập điểm khi đổi vị trí**!
- **Giải pháp gốc rễ:** thay vì chỉ đưa giá trị thô, ta bổ sung các đặc trưng **bất biến thang đo** (`SI-CSI`: tự co giãn/chuẩn hóa theo chính cửa sổ `9s` đó, ví dụ `z-score`, `tỷ số dải cao/thấp`, `hiệu sau−trước`). Nhờ vậy, dù tín hiệu yếu đi vì đứng xa đường `TX–RX`, **hình dạng động tác** vẫn giữ nguyên!

### 2.3. Dòng liên tục, tính nhân quả có giới hạn & bài kiểm `max|diff| = 0.0`
- Hệ thống thật không nhận từng đoạn đã cắt sẵn mà nhận một **dòng sóng liên tục vô tận** (có cả lúc đứng nghỉ `PAUSE`).
- **Tính nhân quả có giới hạn độ trễ $d$:** với mọi hai chuỗi đầu vào $X^{(1)}, X^{(2)}$ giống hệt nhau đến mốc $t_0 + d$ nhưng bị thay đổi tùy ý sau $t_0 + d$, đầu ra của mô hình $\mathcal{F}$ bắt buộc thỏa mãn:

$$
X^{(1)}_{\tau} = X^{(2)}_{\tau}\ \forall \tau \le t_0 + d \implies \max_{t \le t_0}\left\|\mathcal{F}(X^{(1)})_t - \mathcal{F}(X^{(2)})_t\right\|_\infty = 0 \qquad \text{(Eq. 3)}
$$

  - Tại sao lại có **`d = 10s`** (hoặc `6s`)? Vì cửa sổ `9s` bản thân đã cần `+6s` sau mốc đầu cửa sổ, và các khối sau cần thêm thời gian để xem **người đó nằm yên hay đứng dậy** sau cú va chạm.
- **Unit test nhân quả của `BD-TCN` (`max|diff| = 0.0`):** ta lấy một chuỗi ngẫu nhiên `x1`, rồi **cộng `+10.0`** (phá nhiễu cực mạnh) vào toàn bộ dữ liệu sau mốc `t0 + d`. Đưa cả `x1` và `x2` qua mô hình và kiểm tra `(Eq. 3)`. Sai khác tuyệt đối lớn nhất **`max|diff| == 0.0`** chứng minh **`BD-TCN` không rò rỉ tương lai**.
- **Còn `PTCM`?** Khi chấm offline, `PTCM` có thể sửa kết luận sau khi thấy sự kiện kế tiếp, tức là nhìn xa hơn `d`. Vì vậy ta chạy thêm **mô phỏng online đủ chuỗi** trên `Test-A`: tại mỗi `t`, cả 3 khối chỉ được dùng dữ liệu đến `t + 10 s`. Kết quả `Macro 0,909` (offline `0,914`), `FALL` giữ nguyên `0,937`, `LIE_DOWN 0,860` (offline `0,888`) → chênh lệch rất nhỏ (mục 7.4 `KET_QUA.md`).

### 2.4. Bốn kỹ thuật học sâu cốt lõi trong `CausalWiHAR` (trực giác + công thức)

| Kỹ thuật | Ý tưởng trực giác (1 câu dễ nhớ) | Lợi ích cho ESP32-S3 |
|---|---|---|
| **1. Depthwise-Separable Conv1D** | Tách 1 phép tích chập thành 2 bước: (a) lọc theo **thời gian** riêng từng kênh (`DWConv`), (b) trộn **kênh** bằng `Conv 1×1` (`PWConv`). | Giảm số tham số & phép tính xuống **~4–6×** mà giữ gần nguyên độ chính xác. |
| **2. Dilated Causal Conv1D & Receptive Field (`RF`)** | **Causal** = chỉ đệm `0` bên **trái** (`2δ` bước). **Dilated** = bước nhảy $\delta = 1, 2, 4, 8, 16, 32$ giúp tầm nhìn quá khứ phình theo hàm mũ. | Chỉ **6 tầng nhỏ** (`51,3 KB`) đã nhớ được tới **`63 giây` quá khứ**, thay thế hiệu quả LSTM/GRU. |
| **3. Squeeze-and-Excitation (`SE`)** | Nén chiều thời gian mỗi kênh thành 1 số trung bình → qua 2 tầng Linear nhỏ → sinh trọng số $(0, 1)$ để **nhấn kênh hữu ích, hạ kênh nhiễu**. | Rất nhẹ (`<2 KB`), tự chú ý dải Doppler/biên độ quan trọng hơn tùy từng vị trí phòng. |
| **4. `Causal AdaBN`** | **Dự đoán trước** bằng thống kê BatchNorm quá khứ, sau đó mới cập nhật nhẹ thống kê theo chính dữ liệu **không nhãn** vừa đi qua. | **0 tham số học thêm**, 100% nhân quả, giảm mạnh lệch miền giữa `Loc-A1` và `Loc-A2`. |

- **Tích chập tách chiều (*Depthwise-Separable Conv1D*, kernel $k$, dilation $\delta$):**

$$
\text{DW}(x)_{c,t} = \sum_{u=0}^{k-1} W^{\text{dw}}_{c,u}\,x_{c,\,t - \delta u}, \qquad \text{PW}(h)_{o,t} = \sum_{c=1}^{C_{\text{in}}} W^{\text{pw}}_{o,c}\,h_{c,t} \qquad \text{(Eq. 4)}
$$

- **Tầm nhìn quá khứ (*Receptive Field*) của `BD-TCN` ($L=6$ khối, $k=3$, đệm trái $2\delta_i$):**

$$
\text{RF}_{\text{past}} = (k - 1)\sum_{i=1}^{L} \delta_i = 2 \cdot (1 + 2 + 4 + 8 + 16 + 32) = 126\text{ bước} = 63{,}0\text{ s} \qquad \text{(Eq. 5)}
$$

- **Chú ý kênh (*Squeeze-and-Excitation*, tỷ lệ nén $r=4$):**

$$
\bar{x}_c = \frac{1}{T}\sum_{t=1}^{T} x_{c,t}, \qquad s = \sigma\!\left(W_2\,\text{ReLU}(W_1 \bar{x})\right), \qquad \tilde{x}_{c,t} = s_c \cdot x_{c,t} \qquad \text{(Eq. 6)}
$$

- **Chuẩn hóa thích nghi nhân quả (*Causal AdaBN*, $m = 0{,}05$):** với mỗi lô không nhãn thứ $j$, **bước 1** dự đoán bằng thống kê quá khứ $(\mu_{j-1}, \sigma^2_{j-1})$, **bước 2** mới cập nhật thống kê bằng trung bình/phương sai $(\hat{\mu}_j, \hat{\sigma}^2_j)$ của lô $j$:

$$
\hat{x}_j = \gamma\,\frac{x_j - \mu_{j-1}}{\sqrt{\sigma^2_{j-1} + \epsilon}} + \beta, \qquad
\begin{cases}
\mu_j = (1 - m)\mu_{j-1} + m\,\hat{\mu}_j,\\
\sigma^2_j = (1 - m)\sigma^2_{j-1} + m\,\hat{\sigma}^2_j.
\end{cases} \qquad \text{(Eq. 7)}
$$

### 2.5. Vì sao train trên **10 lớp chi tiết (`CL10`)** rồi mới gộp thành **6 lớp (`K6`)**?
- Trong 6 lớp bắt buộc (`K6`), lớp `KHAC` là một "chiếc hộp" nhồi chung 5 thứ rất khác nhau: `SIT_DOWN` (ngồi xuống), `STAND_UP` (đứng dậy), `BEND` (cúi), `STILL` (đang ngồi yên), `STAND` (đứng yên).
- Nếu bắt mạng học thẳng 6 lớp, mô hình bị **mất ranh giới** giữa `SIT_DOWN` và `LIE_DOWN` (dẫn tới nhầm ngồi xuống thành nằm xuống rất nhiều!).
- Khi bắt cả Khối 1 (`CD-CNN`) và Khối 3 (`BD-TCN`) học đủ **10 lớp chi tiết (`CL10`)**, mỗi lớp đều thuần nhất về mặt vật lý. Chỉ ở bước **xuất kết quả cuối cùng**, ta mới cộng gộp xác suất 5 lớp phụ lại thành `KHAC`:
  - `P(KHAC) = P(BEND) + P(SIT_DOWN) + P(STAND_UP) + P(STILL) + P(STAND)`
- **Hàm mất mát thông minh của Khối 3 (`BD-TCN`):** `CE10(w^0.35) + 0,5 × Soft-Macro-F1(K6)`
  - `CE10(w^0.35)`: Cross-Entropy trên 10 lớp với trọng số làm mượt (`w^0.35` vừa nâng các lớp hiếm như `FALL`, `LIE_DOWN` mà không làm nổ báo nhầm như trọng số quá gắt).
  - `0,5 × Soft-Macro-F1(K6)`: tối ưu **trực tiếp** đúng chỉ số **Macro-F1 của 6 lớp đầu ra** mà đề tài chấm điểm → tự nhiên cân bằng Precision/Recall mà **không cần dò ngưỡng hậu kiểm thủ công**!

---

## Phần 3 — Sơ đồ tổng thể Pipeline `CausalWiHAR`

```mermaid
flowchart TD
    CSI["Dòng WiFi CSI 100 Hz (1 RX ESP32-S3, 2,4 GHz, 20 MHz)"]
    PRE["Tiền xử lý cửa sổ 9s trượt 0,5s (SI-CSI: 34 x 36)"]
    B1["Khối 1: CD-CNN + Causal AdaBN (104,4 KB/seed)"]
    P10["Xác suất 10 lớp chi tiết p10(t) (CL10)"]
    B2["Khối 2: PTCM - Ngữ cảnh chuyển tư thế (0,8 KB)"]
    F46["Ghép 46 kênh nhân quả (lp_ev, p10, EMA, state3, kin4, phys8)"]
    B3["Khối 3: BD-TCN RF=63s (51,3 KB/seed, trễ d=10s/6s)"]
    SUM["Cộng gộp CL10 thành K6 (P6 = P10 x M_10to6) + argmax"]
    OUT["Đầu ra: FALL | LIE_DOWN | DOWN | WALK | EMPTY | KHAC"]

    CSI --> PRE
    PRE --> B1
    B1 --> P10
    P10 --> B2
    P10 --> F46
    B2 -->|"lp_ev (6) + dg_ev"| F46
    CSI -.->|"env, spec, dop, hinh13"| B2
    CSI -.->|"kin4 + phys8"| F46
    F46 --> B3
    B3 --> SUM
    SUM --> OUT
```

| Khối | Tên chuẩn học thuật | Đầu vào | Đầu ra | Kích thước (`K=1`) | Vai trò cốt lõi |
|---|---|---|---|---:|---|
| Tiền xử lý | **`SI-CSI`** (Scale-Invariant CSI Tensor) | CSI `9s` (`[t−3s, t+6s]`) | Tensor `34 × 36` | `0 KB` | Chuẩn hóa hình dạng sóng bất biến thang đo |
| **Khối 1** | **`CD-CNN`** (Contrastive Dilated CNN) + **Causal AdaBN** | `34 × 36` | `p10(t)` (10 lớp `CL10`) | `104,4 KB` | Nhận diện động tác cục bộ trong cửa sổ `9s` |
| **Khối 2** | **`PTCM`** (Posture-Transition Context Module) | `p10(t)` + đặc trưng sự kiện | `lp_ev (6)`, `dg_ev` | `0,8 KB` | Theo dõi **trước–trong–sau** sự kiện để tách `LIE_DOWN` vs `SIT_DOWN` |
| **Khối 3** | **`BD-TCN`** (Bounded-Delay Causal TCN, `RF=63s`) | 46 kênh nhân quả | `P10(t)` → gộp `K6` | `51,3 KB` | Làm mượt chuỗi dài, học quan hệ nhân quả & tối ưu trực tiếp Macro-F1 |
| **Tổng** | **`CausalWiHAR-Single` / `-Ens3` / `-Ens5`** | — | **6 lớp `K6`** | **`156,5` / `467,9` / `779,2 KB`** | `f32` (`~39` / `~117` / `~195 KB` khi nén `INT8`) |

---

## Phần 4 — Giải thích chi tiết từng khối (từ cơ bản đến nâng cao)

### 4.1. Tiền xử lý — Tensor `SI-CSI` (`34 × 36` trên cửa sổ `9s`)
Mỗi **`0,5 giây`**, hệ thống cắt một cửa sổ **`9 giây`** (lấy mẫu đều còn **`36` bước thời gian**, tức `0,25 s/bước`, đặt `[t−3s, t+6s]` quanh thời điểm đang xét):

1. **19 kênh gốc (`env + spec + dop_nhom`):**
   - `env` (**3 kênh**): đường bao biên độ (mức năng lượng theo thời gian).
   - `spec` (**6 kênh**): phổ tần số (năng lượng các dải tần).
   - `dop_nhom` (**10 kênh**): phổ Doppler gom thành 10 dải vận tốc từ thấp đến cao.
2. **5 kênh tương đối liên dải:**
   - `env_rel` (**3 kênh**): `E − min(E)` trong chính cửa sổ `9s` (triệt tiêu mức nền tĩnh).
   - `dop_rat` (**1 kênh**): hiệu trung bình Doppler dải cao (`4:8`) trừ dải thấp (`0:2`) → **đặc trưng rất nhạy để tách ngã nhanh**.
   - `spec_rat` (**1 kênh**): hiệu phổ tần số dải cao (`3:5`) trừ dải thấp (`0:2`).
3. **10 kênh chuẩn hóa cục bộ trong cửa sổ:**
   - `env_z` (**3 kênh**), `dop_z_hi` (**1**), `dop_z_mid` (**1**), `spec_z_hi` (**1**): `z-score` ngay trong cửa sổ `9s`, cắt biên `[-5, 5]` → dù đứng xa đường `TX–RX` sóng yếu đi, biên độ sau chuẩn hóa vẫn có cùng thang đo!
   - `env_dt` (**3 kênh**): đạo hàm bậc 1 theo thời gian bắt cạnh lên/xuống đột ngột của cú va chạm.
   - `dop_asym` (**1 kênh**): độ bất đối xứng `d_hi − d_lo` (`5:9` trừ `1:4`).

$$
z(u_t) = \text{clip}\!\left(\frac{u_t - \bar{u}}{\sigma_u + 10^{-4}},\,-5,\,5\right), \quad
\Delta E_t = E_t - E_{t-1}, \quad
r_{\text{dop}} = \bar{D}_{4:8} - \bar{D}_{0:2} \qquad \text{(Eq. 8)}
$$

### 4.2. Khối 1 — `CD-CNN` (Contrastive Dilated CNN, `104,4 KB/seed`)

#### (a) Kiến trúc từng tầng (`(B, 34, 36) → (B, 10)`)
```text
Đầu vào: (B, 34, 36)
  1. Conv1d(34 → 24, k=5, pad=2) + BN + ReLU            → (B, 24, 36)
  2. DSSEBlock(24 → 36, k=5, stride=2, d=1) + SE        → (B, 36, 18)   [giảm 2× thời gian]
  3. DSSEBlock(36 → 48, k=5, stride=2, d=1) + SE        → (B, 48,  9)   [giảm còn 9 bước]
  4. DWConv(48, k=5, pad=4, d=2) + PWConv(48 → 56) + BN + ReLU → (B, 56, 9)
  5. Contrastive Temporal Pooling (chia 3 đoạn: bef / mid / aft) → (B, 392)
  6. Linear(392 → 36) + BN + ReLU + Dropout(0.35)       → (B, 36)
  7. Linear(36 → 10)                                    → 10 lớp CL10
```

#### (b) Điểm sáng riêng: **Contrastive Temporal Pooling**
Thay vì lấy trung bình toàn bộ `9` bước cuối (làm mất sạch thứ tự *trước → trong → sau*), ta chia `9` bước thời gian thành đúng 3 phần bằng nhau: **`bef` (`0:3`, trước động tác)**, **`mid` (`3:6`, lúc xảy ra động tác)**, **`aft` (`6:9`, sau động tác)**, rồi ghép **7 vector** ($7 \times 56 = 392$):

$$
\text{CTP}(h) = \Big[\,
\underbrace{\mu_{0:3}}_{h_{\text{bef}}},\;
\underbrace{\mu_{3:6}}_{h_{\text{mid}}},\;
\underbrace{\max_{3:6}}_{h_{\text{mid}}^{\max}},\;
\underbrace{\mu_{6:9}}_{h_{\text{aft}}},\;
\underbrace{\sigma_{6:9}}_{h_{\text{aft}}^{\text{std}}},\;
h_{\text{aft}} - h_{\text{bef}},\;
h_{\text{mid}}^{\max} - h_{\text{aft}}
\,\Big] \in \mathbb{R}^{7C} \qquad \text{(Eq. 9)}
$$

trong đó $h_{\text{aft}} - h_{\text{bef}}$ đo độ lệch tư thế trước–sau, còn $h_{\text{mid}}^{\max} - h_{\text{aft}}$ đo độ sụt đột ngột từ đỉnh va chạm xuống lúc bất động (ngã rất rõ!).

#### (c) Huấn luyện chống học vẹt vị trí
- **Chuẩn hóa theo tập train:** trừ `median`, chia `std`.
- **Tăng cường miền (Domain Augmentation):** mô phỏng độ suy giảm lệch 1 m bằng cách dịch thời gian ngẫu nhiên `[-2, +2]` bước, co giãn biên độ `[0.70, 1.30]`, cộng độ lệch nền `[-0.60, +0.60]`, và thêm nhiễu Gauss `0.05`.
- **Mixup (`50%` batch) & trọng số lớp nghịch tần số:**

$$
\tilde{x} = \lambda x_i + (1 - \lambda) x_j, \quad
\mathcal{L}_{\text{mix}} = \lambda\,\mathcal{L}_{\text{CE}}(f(\tilde{x}), y_i) + (1 - \lambda)\,\mathcal{L}_{\text{CE}}(f(\tilde{x}), y_j), \quad
\lambda \sim \text{Beta}(0.25, 0.25) \qquad \text{(Eq. 10)}
$$

  với trọng số cân bằng lớp $w_c \propto \big(N / (10 N_c)\big)^{0.80}$ (chuẩn hóa trung bình bằng 1), `AdamW(lr=3e-3, wd=2e-3)`, lịch `OneCycleLR`, `50` epoch, `batch_size = 256`.

#### (d) Thích nghi không nhãn lúc chạy thật: **`Causal AdaBN`**
Khi sang phòng/vị trí mới, ta chạy theo từng lô liên tiếp **`32 giây` (64 cửa sổ)** theo đúng quy tắc `(Eq. 7)`: dự đoán trước bằng `eval()`, sau đó mới cập nhật nhẹ thống kê `BatchNorm1d` (`momentum = 0,05`), **tự reset khi bắt đầu buổi mới, 0% rò rỉ tương lai, 0 tham số thêm**.

---

### 4.3. Khối 2 — `PTCM` (Posture-Transition Context Module, `0,8 KB`)

Đây chính là **"chìa khóa `0,8 KB`"** nâng điểm **`Cross-Location LIE_DOWN` từ `0,569` lên `0,657` (`+0,088`)**!

1. **Phát hiện cụm sự kiện:** gom các bước liên tiếp có xác suất động tác cao từ `CD-CNN` thành từng **sự kiện** $e_k$ (một lần ngã, nằm xuống, hoặc ngồi xuống).
2. **Trích vector 32 đặc trưng vật lý $F_k \in \mathbb{R}^{32}$** cho mỗi sự kiện $e_k$ (thống kê `p6.mean/max`, độ dài `log|e_k|`, ngữ cảnh tư thế **trước `10s`** & **sau `d` giây**, `d_rat`, `spec_rat`, `e_drop`, `e_rise`, `e_aft_std`, `e_pk_pos`, `log(p_fall/p_lie)`, `p_walk_bef`, `p_down_aft`).
3. **Bộ phân loại sự kiện 5 lớp siêu nhẹ:**

$$
q_k(c) = P_{\text{LR}}(y_k = c \mid F_k) = \frac{\exp(w_c^\top \tilde{F}_k + b_c)}{\sum_{c' \in \mathcal{A}} \exp(w_{c'}^\top \tilde{F}_k + b_{c'})}, \qquad \mathcal{A} = \{\text{FALL, LIE, SIT, UP, BEND}\} \qquad \text{(Eq. 11)}
$$

  trong đó $\tilde{F}_k$ là vector $F_k$ đã chuẩn hóa `StandardScaler` (`class_weight = "balanced"`, không cần mạng CNN phụ hay bộ phân loại phòng trống phụ).
4. **Cập nhật trạng thái chuyển tư thế theo độ lệch hình dáng CSI ($\Delta h_k = h_{\text{aft}} - h_{\text{bef}}$):** trong cửa sổ trượt $W_{\text{ev}} = 20$ sự kiện gần nhất (`4` vòng lặp EM), độ hợp lý của chuyển tư thế từ trạng thái $s \in \{\text{STILL, DOWN, STAND}\}$ qua hành động $j$ sang trạng thái mới $N(s, j)$ được tính theo:

$$
\phi_k(s, j) = \exp\!\left(-\lambda \sum_{q} \frac{\big(\Delta h_{k,q} - (\mu_{N(s,j),q} - \mu_{s,q})\big)^2}{2\sigma_q^2}\right), \qquad \lambda = 0{,}1 \qquad \text{(Eq. 12)}
$$

  với $\mu_s$ là tâm hình dáng CSI trung bình của tư thế $s$ và $\sigma_q^2$ là phương sai thành phần thứ $q$. Kết quả xuất ra **6 kênh xác suất chuyển tư thế `lp_ev`** và nhãn sự kiện `dg_ev`.

---

### 4.4. Khối 3 — `BD-TCN` (Bounded-Delay Causal TCN, `51,3 KB/seed`, `RF = 63s`)

#### (a) Giải phẫu đủ **46 kênh nhân quả** đầu vào

| Nhóm | Số kênh | Chi tiết từng kênh | Ý nghĩa thực tế |
|---|---:|---|---|
| Ngữ cảnh `PTCM` | **6** | `lp_ev` (6 lớp động tác/NONE) | Cho TCN biết kết luận sự kiện của Khối 2 |
| Xác suất Khối 1 | **20** | `log(p10)` (10) + `p10` (10) | Cả dạng log (mạnh về độ tin cậy) lẫn xác suất chuẩn |
| Tích lũy `EMPTY` | **4** | `p_EMPTY` (1) + `EMA(5s, 15s, 30s)` (3) | **Trực tiếp từ `CD-CNN`** — chống báo phòng trống chập chờn |
| Tích lũy `DOWN` | **1** | `EMA(p_DOWN, 15s)` | Nhớ rằng người đang nằm ổn định |
| Trạng thái nhân quả | **3** | `b_down_raw`, `log1p(t_since_act)`, `log1p(t_since_walk)` | Cờ trạng thái đang nằm & thời gian kể từ lần cử động/đi bộ gần nhất |
| Động học `kin4` | **4** | `env_rel_max`, `env_drop`, `dop_rat`, `spec_rat` | 4 chỉ số tổng quát bất biến thang đo |
| Vật lý `phys8` | **8** | `e_shift`, `e_rise`, `e_aft_std`, `e_width`, `e_sharp`, `e_dmin`, `d_prev3`, `d_stand` | Hình thái cú ngã và độ lệch tư thế so với `3s` trước / lúc đứng |
| **Tổng cộng** | **46** | — | **100% nhân quả, cắt biên an toàn `[-6, 6]` cho `phys8`** |

- **Trung bình trượt mũ nhân quả (`EMA`, bước $\Delta t = 0{,}5\text{ s}$, hằng số thời gian $\tau \in \{5, 15, 30\}\text{ s}$):**

$$
\bar{u}_t^{(\tau)} = (1 - \alpha_\tau)\,\bar{u}_{t-1}^{(\tau)} + \alpha_\tau\,u_t, \qquad \alpha_\tau = 1 - e^{-\Delta t / \tau} \qquad \text{(Eq. 13)}
$$

- **Các đặc trưng vật lý cốt lõi trong `phys8`** (trên đường bao log-biên độ $e_0$ chia 3 đoạn `pre=0:12`, `mid=12:24`, `aft=24:36`, và vector hình dáng CSI chuẩn hóa đơn vị $\hat{h}_t$):

$$
\begin{aligned}
e_{\text{shift}} &= \bar{e}_{\text{aft}} - \bar{e}_{\text{pre}}, &
e_{\text{rise}} &= e_{\text{mid}}^{\max} - \bar{e}_{\text{pre}}, &
e_{\text{sharp}} &= e_{\text{mid}}^{\max} - \bar{e}_{\text{mid}}, \\
d_{\text{prev3}}(t) &= 1 - \langle \hat{h}_t,\,\hat{h}_{t-6}\rangle, &
d_{\text{stand}}(t) &= 1 - \langle \hat{h}_t,\,r_t\rangle
\end{aligned} \qquad \text{(Eq. 14)}
$$

  trong đó vector tham chiếu tư thế đứng $r_t$ chỉ được cập nhật nhân quả khi $p_{\text{WALK}}(t) + p_{\text{STAND}}(t) > 0{,}75$ theo $r_t \leftarrow \text{norm}(0{,}97\,r_{t-1} + 0{,}03\,\hat{h}_t)$.

#### (b) Kiến trúc mạng (`13.130` tham số ≈ `51,3 KB f32`)
```text
Đầu vào: (B, 46, T) đã dịch trễ hữu hạn d_steps  [d=10s -> 20 bước; d=6s -> 12 bước]
  1. in_proj: Conv1d(46 → 40, k=1) + BN + ReLU
  2. 6 khối Residual CausalDSBlock(ch=40, k=3, dilation d = 1, 2, 4, 8, 16, 32, dropout=0.25):
       h = left_pad(x, 2*d) → DWConv(40, k=3, d) → PWConv(40 → 40, k=1) → BN → ReLU → Dropout
       out = x + h
     → Tầm nhìn quá khứ (Eq. 5): 126 bước = 63,0 giây!
  3. head: Conv1d(40 → 10, k=1)  → logits 10 lớp CL10
```

#### (c) Công thức gộp 10→6 lớp, hàm mất mát & thích nghi
- **Cộng gộp xác suất từ 10 lớp chi tiết `CL10` về 6 lớp bắt buộc `K6`:**

$$
p^{(6)}_t = p^{(10)}_t\,M_{10 \to 6}, \qquad p^{(10)}_t = \text{softmax}(z_t) \qquad \text{(Eq. 15)}
$$

  trong đó $M_{10\to 6} \in \{0, 1\}^{10\times 6}$ cộng 5 lớp phụ (`BEND, SIT_DOWN, STAND_UP, STILL, STAND`) vào `KHAC` và giữ nguyên 5 lớp còn lại (`FALL, LIE_DOWN, DOWN, WALK, EMPTY`).

- **Hàm mất mát khả vi *Soft-Macro-F1* trên 6 lớp `K6`** (chỉ tính các lớp $c \in \mathcal{C}_+$ có nhãn thật trong batch, $\varepsilon = 10^{-4}$):

$$
\mathcal{L}_{\text{Soft-F1}}(K_6) = 1 - \frac{1}{|\mathcal{C}_+|}\sum_{c \in \mathcal{C}_+} \frac{2\sum_{t} p^{(6)}_{c,t}\,y^{(6)}_{c,t} + \varepsilon}{\sum_{t} p^{(6)}_{c,t} + \sum_{t} y^{(6)}_{c,t} + \varepsilon} \qquad \text{(Eq. 16)}
$$

- **Hàm mất mát tổng hợp của `BD-TCN`:**

$$
\mathcal{L}_{\text{BD-TCN}} = \mathcal{L}_{\text{CE10}}\!\left(w^{0.35}\right) + 0{,}5\,\mathcal{L}_{\text{Soft-F1}}(K_6) \qquad \text{(Eq. 17)}
$$

- **Tối ưu & tăng cường dữ liệu:** cắt đoạn `L = 512` bước (`256s`, **50%** crop đặt tâm quanh `FALL / LIE_DOWN / SIT_DOWN`), nhiễu nhẹ trực tiếp trên `log(p10)` (nhân `[0.85, 1.20]` + nhiễu Gauss `0.12` rồi `softmax` lại), `AdamW(lr=3e-3, wd=1.5e-2)`, `OneCycleLR`, `75` epoch, `bs=12`, kẹp gradient `1.0`.
- **Lúc suy luận:** dùng `Causal AdaBN` theo lô `64s` (`128` bước, `mom=0,05`) — **riêng khối `BD-TCN` đã vượt unit test nhân quả `(Eq. 3)` với `max|diff| = 0.0` tại `delay = 0 / 12 / 20` bước!**

### 4.5. Ensemble (`-Single` / `-Ens3` / `-Ens5`) & Độ trễ tổng
- Với $K \in \{1, 3, 5\}$ bản sao (seed $m = 1 \ldots K$), lấy trung bình xác suất ở **cả Khối 1 lẫn Khối 3** rồi chọn nhãn trực tiếp không cần dò ngưỡng:

$$
\bar{p}^{(10)}_t = \frac{1}{K}\sum_{m=1}^{K} f_m(X_{34}(t)), \qquad
\hat{y}_t = \arg\max_{c \in K_6}\!\left(\frac{1}{K}\sum_{m=1}^{K} h_m\!\left(Z_{\le t+d}\right) M_{10\to 6}\right)_c \qquad \text{(Eq. 18)}
$$

- **Tổng độ trễ thực tế:** `~13s` sau khi kết thúc động tác ở bản chuẩn **`d=10s`** (gồm `~3s` nửa sau cửa sổ `9s` + `10s` quan sát hậu trạng thái), và `~9s` ở bản nhanh `d=6s`. Với bài toán theo dõi người cao tuổi ngã bất động (thời gian vàng cứu hộ là vài phút), độ trễ `13s` để đổi lấy `D→E = 0,0%`, `FALL 0,943 (LOSO) / 0,875 (Cross-Location)`, báo nhầm chỉ `1,0/h` là đánh đổi **rất hợp lý**.

---

## Phần 5 — Mã giả `Algorithm 1` & 5 câu hỏi thường gặp khi bảo vệ trước thầy

### 5.1. Mã giả suy luận trực tuyến (`Algorithm 1`) — dùng thẳng vào Paper

```text
Algorithm 1: Online Bounded-Delay Inference of CausalWiHAR (K = 5, d = 10s)
Input:  Continuous WiFi CSI stream; step Δt = 0.5s; delay d = 10s (d_steps = 20);
        trained CD-CNN models {f_m}_{m=1..K}; PTCM event classifier g; BD-TCN models {h_m}_{m=1..K}.
Output: 6-class label y_hat(t) ∈ {FALL, LIE_DOWN, DOWN, WALK, EMPTY, KHAC}.

1: Reset Causal AdaBN running statistics and causal states (EMA, b_down, ref_H) at session start.
2: for each step t (every Δt = 0.5s) do
3:     Extract 9s window W(t) = [t−3s, t+6s] and compute SI-CSI tensor X34(t) ∈ R^(34×36).
4:     Predict p10(t) = (1/K) ∑_{m=1..K} f_m(X34(t)) using past BN stats; update BN stats causally per 32s chunk.
5:     Detect posture-transition events from p10 and compute 32-D event features F_ev (looking ahead ≤ d).
6:     Apply PTCM classifier g and state update to produce transition context (lp_ev(t), dg_ev(t)).
7:     Update causal EMAs (p_EMPTY at 5/15/30s, p_DOWN at 15s), state3, kin4, and phys8 -> Z(t) ∈ R^46.
8:     Feed shifted sequence Z(≤ t + d) through {h_m}_{m=1..K} (Causal AdaBN per 64s chunk):
9:         P10(t) = (1/K) ∑_{m=1..K} h_m(Z(≤ t + d)).
10:    Aggregate to 6 classes: P6(t) = P10(t) · M_{10→6}, and output y_hat(t) = argmax(P6(t)).
11: end for
```

### 5.2. 5 câu hỏi thầy hay hỏi nhất & cách trả lời ngắn gọn, trúng số liệu

1. ***"Vì sao chỉ cần 1 kiến trúc CNN (`CD-CNN`) và 1 kiến trúc TCN (`BD-TCN`)?"***
   - Thiết kế đơn xương sống giúp hệ thống cực gọn (`156,5 KB` cho `CausalWiHAR-Single`, `779,2 KB` cho `CausalWiHAR-Ens5`), dễ tái lập, dễ lượng tử hóa `INT8` (`~39–195 KB`) đưa lên ESP32-S3 và dễ phân tích ablation rõ ràng từng khối.
2. ***"Vì sao phải thêm mô-đun `PTCM` ở giữa thay vì nối thẳng CNN sang TCN?"***
   - Trong ablation thực tế (`K=5, d=10s`), khi bỏ `PTCM` (`w/o PTCM`), điểm `LIE_DOWN` khi đổi vị trí `Cross-Location` tụt từ **`0,657` xuống `0,569` (`−0,088`)**. Chỉ tốn đúng **`0,8 KB`**, `PTCM` tách rõ `LIE_DOWN → DOWN` khỏi `SIT_DOWN → STILL`.
3. ***"Dùng `Causal AdaBN` có bị rò rỉ dữ liệu hay gian lận không?"***
   - Không. Thứ nhất, nó hoàn toàn **không dùng nhãn**. Thứ hai, ở mỗi lô nó **dự đoán trước** rồi mới cập nhật thống kê `BN` với `momentum = 0,05` cho các lô *sau*, và tự reset ở đầu mỗi buổi.
4. ***"Có chắc mô hình không nhìn trộm tương lai quá `d = 10s` không?"***
   - Có 2 lớp kiểm chứng. **(1) Unit test cho `BD-TCN`:** phá nhiễu `+10.0` toàn bộ dữ liệu sau `t0 + d`, đầu ra tại mọi `t ≤ t0` sai khác tuyệt đối **`max|diff| = 0.0`** tại cả `d = 0, 6s, 10s`.
   - **(2) Mô phỏng online đủ chuỗi trên `Test-A`**, cả 3 khối chỉ được dùng dữ liệu đến `t + 10 s`: `Macro 0,909` so với `0,914` khi chấm offline, `FALL` giữ nguyên `0,937`, vẫn bắt `38/40` cú ngã. Phần chênh là do `PTCM` khi chấm offline được thấy thêm sự kiện kế tiếp; nói thẳng điều này nếu được hỏi.
5. ***"Độ trễ `13s` có chấp nhận được trong thực tế phát hiện ngã không?"***
   - Trong thực tế chăm sóc người cao tuổi, mục tiêu là phát hiện **ngã xong không tự đứng dậy được** trong vòng vài chục giây. Trễ `13s` đổi lấy bắt `136/144` cú ngã, báo nhầm chỉ `1,0/h` và không nhận nhầm người nằm yên thành phòng trống (`D→E = 0,0%`). Ngoài ra nếu cần nhanh hơn, cùng kiến trúc hỗ trợ chế độ **`d = 6s`** (`~9s` trễ, `LOSO 0,912 / Cross-Location 0,845`).
