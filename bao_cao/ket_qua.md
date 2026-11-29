# Bảng kết quả dùng cho báo cáo, bài báo, slide

Chỉ ghi kết quả chạy theo `QUY_TRINH_DANH_GIA.md`. Báo cáo, bài báo và slide chỉ lấy số từ bảng này.
Cột "Kết quả" trỏ tới thư mục `results/` trên máy chạy (không đưa lên Git).

| Câu hỏi | So sánh | Dữ liệu, cách chia | Con số | Kết quả | Commit |
|---|---|---|---|---|---|
| Q4 (luồng cảnh báo, chưa có baseline) | Cách B, biến thể b, có cờ kênh, vòng 3 | D1, 40 buổi, GroupKFold 5, seed 0 | Ngã 44/53, báo ngã giả 5,1/giờ, bất động lâu 5/8, thở bất thường 6/21, nín thở 1/12, lỗi đếm nguy hiểm 0,1 % | `results/20261126_092749_canh_bao/` | chạy trước commit 8d0e43c |
| Q7 | Mô hình động tác 25 cột trên ESP32‑S3 N16R8 | 40 window mô phỏng không dùng để train | Khớp Python 40/40; 69 ms + 13 ms mỗi window | `firmware/thu_mo_hinh/README.md` | fb0eea2 |
