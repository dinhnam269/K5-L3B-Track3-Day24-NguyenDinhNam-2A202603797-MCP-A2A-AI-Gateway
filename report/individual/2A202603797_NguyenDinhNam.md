# Báo cáo Day 24 · Track 3 · Nguyễn Đình Nam · 2A202603797

Fork: https://github.com/dinhnam269/K5-L3B-Track3-Day24-NguyenDinhNam-2A202603797-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: sẽ cập nhật mã commit sau khi commit file này (xem `git log`).

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | `0` | `0` | Server không tiêm lỗi 503 nên cả 370 requests đều thành công ngay ở lần gọi đầu tiên, không cần retry và không có case nào rơi vào fallback. |
| `fault=0.05` | `~19` (khoảng `15–25`) | `0` | Với 370 requests và xác suất lỗi `p = 0.05` mỗi lần gọi, số lần cần retry lần 1 khoảng `370 * 0.05 = 18.5` (cộng thêm ~1 lần retry bậc 2). Xác suất một request lỗi cả 3 lần liên tiếp là `0.05^3 = 0.000125`, nhân với 370 requests chỉ ra `~0.046` case, nên gần như chắc chắn `fallback_cases = 0`. |
| `fault=0.2` | `~89` (khoảng `80–98`) | `~3` (khoảng `2–4`) | Với `p = 0.2`, kỳ vọng lần 1 lỗi `370 * 0.2 = 74` lần, lần 2 lỗi tiếp `74 * 0.2 = 14.8` lần, tổng `retries ≈ 89`. Xác suất một request trượt cả 3 lần thử là `0.2^3 = 0.008`, trên 370 requests kỳ vọng khoảng `370 * 0.008 = 2.96` case bị `GatewayError(transient)` và rơi vào fallback. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền bảng kết quả `day24 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | <điền> |
| Lời khiếu nại sinh từ mẫu câu | <điền> |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | <điền> |
| Chấm bằng scorer so với đáp án có sẵn | <điền> |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

<điền>

## 6. Bonus (nếu làm)

Không làm phần bonus.
