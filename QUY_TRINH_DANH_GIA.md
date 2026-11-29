# Quy trình đánh giá – nhánh người

**Cập nhật:** 29/11/2026 · **Hạn báo cáo và bài báo:** 26/12/2026

File này là **chuẩn chung** cho mọi thí nghiệm từ nay tới cuối kỳ. Báo cáo, bài báo (`bao_cao/bai_bao/`) và slide cuối
chỉ trích số liệu đã chạy theo đúng quy trình này. Mỗi con số phải trả lời được: **đo trên dữ liệu nào, chia
train/test thế nào, chạy lệnh gì, so với cái gì, căn cứ từ đâu.**

---

## 1. Câu hỏi cần trả lời

| # | Câu hỏi | Trả lời bằng |
|---|---|---|
| Q1 | Bộ đặc trưng gọn (19 / 25 cột) kém phương pháp gốc của Natarajan (212 cột, bỏ phiếu) bao nhiêu, và gọn hơn bao nhiêu? | B1 so với cách của nhóm: độ chính xác **và** số cột, số nút cây, thời gian chạy |
| Q2 | CSI có hơn RSSI không (kết luận của bài gốc có lặp lại trên dữ liệu của nhóm không)? | B2 |
| Q3 | Hai RX có hơn một RX không? Gộp muộn có hơn gộp sớm không? | B3, B4 |
| Q4 | Luật cảnh báo có hơn cách đặt ngưỡng đơn giản không? | B5 |
| Q5 | Đo nhịp thở sai bao nhiêu nhịp/phút, so với cách đơn giản? | B6, dữ liệu thật có metronome |
| Q6 | Thuật toán mạnh, yếu ở tình huống nào (đứng yên giữa phòng, xa đường sóng…)? | Bảng kết quả theo kịch bản (mục 5) |
| Q7 | Mô hình chạy trên ESP32‑S3 có kịp thời gian thực không? | Đo trên board (mục 4, dòng cuối) |

## 2. Dữ liệu

| Mã | Dữ liệu | Tạo / lấy thế nào | Dùng cho |
|---|---|---|---|
| **D1** | Mô phỏng `data/sim2`: 40 buổi, 4,3 giờ, có giãy sau ngã, nhiễu kênh, ngồi yên lâu | `python mo_phong.py --tag v2 --so-buoi 40 --yen-lau 0.3 --data-dir ../data/sim2` | Q1–Q4 trước khi có dữ liệu thật |
| **D2** | Mô phỏng **theo kịch bản kiểm soát** (vị trí cố định, mục 5) | `mo_phong.py --plan …`, mỗi kịch bản nhiều seed. **Cần thêm**: tham số đặt vị trí người (giữa phòng / gần / xa đường sóng) | Q6 trên mô phỏng |
| **D3** | WiFall (công khai, ESP32‑S3, 10 người) | `data/public/WiFall` (không đưa lên Git) | Đối chiếu với số đã công bố của KNN‑MMD và CSI‑BERT2 |
| **D4** | **Dữ liệu thật của nhóm**, thu theo bảng kịch bản mục 5 | `logger.py` + firmware `tx/`, `rx/` | Kết quả chính của báo cáo và bài báo |

Lưu ý khi so với số công bố (D3): bài KNN‑MMD dùng mẫu 1 s, router nhà làm máy phát, chia "khác người, 1 mẫu mỗi lớp";
nhóm dùng window 3 s. Số của bài báo chỉ để **tham khảo cùng cỡ**, không so ngang hàng.

## 3. Baseline

Mỗi baseline chạy trên **cùng dữ liệu, cùng cách chia** với cách của nhóm.

| Mã | Baseline | Căn cứ | Công cụ | Trạng thái |
|---|---|---|---|---|
| **B1** | Phương pháp gốc: 4 thống kê × từng sóng mang con + RSSI (212 cột), RF + GB + XGBoost, bỏ phiếu mềm | Natarajan et al., IEEE TIM 2023 (PDF trong `tai_lieu/`) | `train.py --feature-set bai_bao --final bophieu`; cảnh báo: `danh_gia_canh_bao.py --cot6 bai_bao` | Có sẵn |
| **B2** | Chỉ RSSI so với chỉ CSI | Natarajan 2023: RSSI kém khi xuyên tường, khi nhiều người | `train.py --feature-set rssi` / `csi` | Có sẵn |
| **B3** | Một RX (chỉ RX1) | So với kiến trúc 2 RX của nhóm | `train.py --feature-set rx1…`; **cần thêm** tuỳ chọn 1 RX cho `danh_gia_canh_bao.py` | Một phần |
| **B4** | Gộp sớm: một mô hình trên cột của cả hai RX | Chang et al., arXiv 1608.05461 (gộp muộn 77,45 / 86,96 % so với gộp sớm 70,24 / 80,23 %) | `danh_gia_canh_bao.py --gop chung` | Có sẵn |
| **B5** | Đặt ngưỡng: trạng thái phòng bằng ngưỡng phương sai; ngã bằng ngưỡng năng lượng | Cách làm đơn giản phổ biến; `nguong` trong `train.py` | Trạng thái: `train.py --final nguong`; ngã: **cần viết** | Một phần |
| **B6** | Nhịp thở: FFT trên một sóng mang con | Cách đơn giản; COVID‑Beat (JCDE 2022) chọn vài sóng mang con dao động mạnh rồi tìm đỉnh phổ | `nhip_tho.py` (hàm `don_gian`, tự đánh giá khi chạy `python nhip_tho.py`) | Có sẵn (mô phỏng) |

## 4. Độ đo

| Phần | Độ đo | Ghi chú |
|---|---|---|
| Trạng thái phòng (tầng 0) | Accuracy, **F1 trung bình các lớp** (macro), ma trận nhầm lẫn | Báo riêng **Yên bị gọi là Trống** – lỗi nguy hiểm nhất |
| Đếm người (tầng 1) | Tỉ lệ **1 người bị gọi là nhiều người** (lỗi nguy hiểm: tắt phát hiện ngã); tỉ lệ nhận ra 2–3 người | |
| Động tác (tầng 2a) | F1 từng lớp; recall của Ngã | |
| Cảnh báo ngã | **Tỉ lệ bắt được** (cảnh báo trong 30 s sau lúc ngã), **báo giả mỗi giờ**, **độ trễ** trung bình | Theo sự kiện, `danh_gia_canh_bao.py` |
| Bất động lâu, thở bất thường, ngưng thở | Bắt được / tổng; báo giả mỗi giờ | |
| Nhịp thở | **Sai số tuyệt đối trung bình (MAE, nhịp/phút)**, tỉ lệ đúng ±2 nhịp/phút, tỉ lệ cửa sổ có trả lời | Đáp án: metronome (D4) hoặc `simulator.truth` (D1, D2) |
| Chi phí cho board | Số cột, số nút cây, dung lượng mô hình; thời gian mỗi window trên ESP32‑S3 | `danh_gia_canh_bao.py` in số nút; đo board: `firmware/thu_mo_hinh` |

## 5. Kịch bản thu dữ liệu thật (D4), cũng dùng cho mô phỏng D2

Bố trí: TX và hai RX cố định, cao khoảng 50 cm. Trước mỗi buổi chụp ảnh phòng, vẽ sơ đồ vị trí board và 3 vị trí
đánh dấu dưới sàn:
- **G**: giữa phòng;
- **S**: sát đường TX–RX1;
- **X**: góc xa cả hai đường sóng.

Ghi vào `meta.json` (`--room`, `--notes`).

| Nhóm | Kịch bản | Vị trí | Lặp | Mỗi lần | Phím nhãn |
|---|---|---|---|---|---|
| Trống | Phòng trống (người bấm phím ra ngoài) | – | 3 | 2 phút | `E` |
| Yên | Đứng yên | G, S, X | 3 mỗi chỗ | 1 phút | `S` |
| | Ngồi yên | G, S, X | 3 mỗi chỗ | 1 phút | `S` |
| | Nằm yên (thảm / nệm) | G, X | 3 mỗi chỗ | 1 phút | `S` |
| Hoạt động | Đi lại tự nhiên | khắp phòng | 3 | 2 phút | `A` |
| Động tác | Ngồi xuống, đứng dậy | G, X | 10 mỗi loại | – | `G`, `U` |
| | Nằm xuống | G | 10 | – | `L` |
| | Cúi nhặt đồ | G, X | 10 | – | `C` |
| Ngã (lên nệm, có người đỡ) | Ngã rồi nằm yên 20 s | G, X | 10 | – | `F` rồi `D` |
| | Ngã rồi giãy vài giây | G | 5 | – | `F` rồi `D` |
| Nhịp thở | Thở theo metronome 8, 12, 15, 20, 25, 30 nhịp/phút, ngồi | S, G | 1 mỗi mức | 2 phút | `S` + `R` (gõ nhịp) |
| | Như trên, nằm | S | 1 mỗi mức | 2 phút | `S` + `R` |
| | Nín thở 20–30 s xen giữa | S | 5 | – | `B` + `T` (ghi chú) |
| Nhiễu | Một máy khác tải dữ liệu cùng kênh, người ngồi yên | G | 2 | 2 phút | `S` + `T` |

- Mỗi buổi tối đa khoảng 40 phút. Chia ít nhất **2–3 buổi khác ngày** để chia train/test theo buổi.
- Một lần = một sự kiện; giữa hai lần bấm `P` (đang sắp xếp) để bỏ đoạn chuyển tiếp.
- Đếm nhịp đáp án: số lần lồng ngực phồng lên trong 60 s; metronome thì nhịp đã biết trước.

## 6. Chia dữ liệu, lặp và cách báo số

- **Luôn chia theo buổi** (GroupKFold hoặc để riêng từng buổi), không chia ngẫu nhiên theo window – window gần nhau
  giống nhau nên cho điểm cao ảo.
- Mô phỏng: chạy **5 seed** (0–4) cho mỗi cấu hình, báo **trung bình ± độ lệch chuẩn**.
- Dữ liệu thật: báo trung bình ± độ lệch qua các lượt để riêng từng buổi, kèm **số sự kiện** (vd 18/20 lần ngã).
- Mọi bảng ghi rõ: dữ liệu (D1–D4), số buổi / sự kiện, cách chia, ngưỡng đã dùng.

## 7. Lưu kết quả để có căn cứ

- Mỗi lần chạy lưu thư mục `results/<ngày giờ>_<tên>/` (các script đã tự làm), thêm file `lenh.txt` ghi đúng lệnh đã
  chạy và commit hiện tại (`git rev-parse --short HEAD`).
- Bảng tổng hợp các kết quả được dùng cho báo cáo: `bao_cao/ket_qua.md` – mỗi dòng: câu hỏi (Q), baseline (B), con số,
  thư mục `results/`, commit. Báo cáo, bài báo, slide chỉ lấy số từ bảng này.
- `results/` và `data/` không đưa lên Git; bảng tổng hợp và quy trình này thì có.

## 8. Thứ tự làm

| Tuần | Máy tính | Phần cứng |
|---|---|---|
| 30/11 – 6/12 | Viết phần còn thiếu (B3 cho cảnh báo, B5 ngã, tham số vị trí cho D2); chạy B1, B2, B4, B6 trên D1 với 5 seed; chạy nhóm trên D3 | Buổi thu 1 theo bảng mục 5 |
| 7/12 – 13/12 | Train lại trên D4, chạy lại toàn bộ baseline trên D4; sửa lỗi họa âm nhịp thở nếu metronome xác nhận | Buổi thu 2, 3 |
| 14/12 – 20/12 | Điền bảng `ket_qua.md`, viết kết quả vào bài báo | Đo board khi vừa thu CSI vừa tính (Q7) |
| 21/12 – 26/12 | Hoàn thiện bài báo, báo cáo, slide cuối | Demo |

## 9. Giới hạn đã biết (ghi luôn vào phần thảo luận)

- Một phòng, một bố trí board; chưa đánh giá khi đổi phòng.
- Số người tham gia thu ít (1–3 người trong nhóm).
- Ngã thật được thay bằng ngã có kiểm soát lên nệm.
- Mô phỏng chỉ để thử luồng và chọn thiết kế; mô hình train trên mô phỏng chạy kém trên dữ liệu thật (buổi thu
  26/11: 99/149 window ngồi yên bị gọi là Trống).
