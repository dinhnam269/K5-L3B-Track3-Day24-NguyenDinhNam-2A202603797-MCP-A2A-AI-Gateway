# Báo cáo Day 24 · Track 3 · Nguyễn Đình Nam · 2A202603797

Fork: https://github.com/dinhnam269/K5-L3B-Track3-Day24-NguyenDinhNam-2A202603797-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `858950a`

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | `0` | `0` | Server không tiêm lỗi 503 nên cả 370 requests đều thành công ngay ở lần gọi đầu tiên, không cần retry và không có case nào rơi vào fallback. |
| `fault=0.05` | `~19` (khoảng `15–25`) | `0` | Với 370 requests và xác suất lỗi `p = 0.05` mỗi lần gọi, số lần cần retry lần 1 khoảng `370 * 0.05 = 18.5` (cộng thêm ~1 lần retry bậc 2). Xác suất một request lỗi cả 3 lần liên tiếp là `0.05^3 = 0.000125`, nhân với 370 requests chỉ ra `~0.046` case, nên gần như chắc chắn `fallback_cases = 0`. |
| `fault=0.2` | `~89` (khoảng `80–98`) | `~3` (khoảng `2–4`) | Với `p = 0.2`, kỳ vọng lần 1 lỗi `370 * 0.2 = 74` lần, lần 2 lỗi tiếp `74 * 0.2 = 14.8` lần, tổng `retries ≈ 89`. Xác suất một request trượt cả 3 lần thử là `0.2^3 = 0.008`, trên 370 requests kỳ vọng khoảng `370 * 0.008 = 2.96` case bị `GatewayError(transient)` và rơi vào fallback. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

- Ở `fault=0`: dự đoán khớp hoàn toàn (`retries = 0`, `fallback_cases = 0`).
- Ở `fault=0.05`: dự đoán `~19` (khoảng `15–25`) và `0` fallback; thực tế `retries = 24`, `fallback_cases = 0` — nằm trong khoảng dự đoán, hơi cao hơn trung bình 19 một chút do biến động ngẫu nhiên (Bernoulli) trên 370 lần thử.
- Ở `fault=0.2`: dự đoán `~89` (khoảng `80–98`) retries và `~3` (khoảng `2–4`) fallback; thực tế `retries = 82` (nằm trong khoảng dự đoán), còn `fallback_cases = 1` (thấp hơn kỳ vọng `2.96` một chút vì phân phối nhị thức với `n = 369, p = 0.008` có độ lệch chuẩn khoảng `1.7`, nên ra `1` hay `3` đều bình thường). Ngoài ra, `requests` ở `fault=0.2` giảm từ `370` xuống `369` vì case `L3A_MOCK_074` bị lỗi ở `get_payments` nên dừng sớm trước khi gọi `get_policy`.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `bb3482fca4a2` | 370 | 370 | 0 | 0 | 0 |
| `fault=0.05` | `bb3482fca4a2` | 370 | 394 | 24 | 0 | 0 |
| `fault=0.2` | `bb3482fca4a2` | 369 | 451 | 82 | 1 | 1 |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?** Ở điều kiện `fault=0.05` (100 case, 370 requests), `ResilientGateway` thực hiện `24` lần retry và che hết hoàn toàn lỗi (`failures = 0`, `fallback_cases = 0`). Đến điều kiện `fault=0.2` (100 case, 369 requests), dù `82` lần retry đã cứu được phần lớn lỗi tạm thời, vẫn có `1` request trượt cả 3 lần thử (`max_attempts = 3`), khiến `failures = 1` và `fallback_cases = 1`.
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu?** Mỗi khi gặp lỗi tạm thời `503 service unavailable`, hàm `_call_with_retry` trong `resilience.py` gọi lại server thêm một lần mà không tăng `requests` (vốn chỉ đếm lời gọi logic từ agent). Do đó luôn có đẳng thức `server_calls = requests + retries` (khi `cache_hits = 0` và `inflight_joins = 0`): ở `fault=0`, `370 = 370 + 0`; ở `fault=0.05`, `server_calls = 394` lớn hơn `requests = 370` đúng `24` lần (`+6.5%`); ở `fault=0.2`, `server_calls = 451` lớn hơn `requests = 369` đúng `82` lần (`+22.2%`).
- **Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case?** Case `L3A_MOCK_074` bị fallback do `get_payments [transient] after 3 attempt(s): 503 service unavailable`. Thay vì kết luận đúng là `canceled_order_paid` (`action_required`, `confidence = 0.95`, hoàn `185.22 BRL`, như ở lần chạy `fault=0` / `final`), ở lần chạy `fault=0.2` case này bị hạ về fallback `insufficient_evidence` / `needs_investigation`, `confidence = 0.2`, hoàn `0.0 BRL` và không trích dẫn evidence nào. Vì vậy sau thí nghiệm bắt buộc phải chạy lại `day24 run --note "final"` với server `fault=0`.

## 2. Naive so với resilient (`day24 simulate`)

Kết quả chạy `day24 simulate`:

| `scenario` | `naive` | `naive calls` | `resilient` | `resilient calls` | `retry` | `dedup` | `llm` | Ghi chú |
|---|---|---|---|---|---|---|---|---|
| `happy_path` | `OK` | 4 | `OK` | 4 | 0 | 0 | `-` | — |
| `transient_timeout` | `CRASH` | 2 | `OK` | 3 | 1 | 0 | `-` | `naive: TimeoutError: MCP tool get_payments timed out` |
| `server_503_twice` | `CRASH` | 1 | `OK` | 4 | 2 | 0 | `-` | `naive: RuntimeError: MCP tool get_order failed: 503 service unavailable` |
| `hung_call` | `OK` | 2 | `OK` | 3 | 1 | 0 | `-` | Cắt treo bằng `call_timeout` rồi retry |
| `full_outage` | `CRASH` | 2 | `FALLBACK` | 4 | 2 | 0 | `-` | `transient -> insufficient_evidence` |
| `not_found` | `CRASH` | 1 | `FALLBACK` | 1 | 0 | 0 | `-` | `not_found -> insufficient_evidence` |
| `bad_response` | `CRASH` | 2 | `FALLBACK` | 2 | 0 | 0 | `-` | `invalid_response -> insufficient_evidence` |
| `duplicate_calls` | `OK` | 5 | `OK` | 2 | 0 | 3 | `-` | Giảm từ 5 xuống 2 server calls |
| `llm_primary_down` | `CRASH` | 1 | `OK` | 1 | 0 | 0 | `secondary` | `naive: LLMError: overloaded` |
| `llm_bad_json` | `CRASH` | 1 | `OK` | 1 | 0 | 0 | `secondary` | `naive: ValueError: no JSON object in response` |
| `llm_all_down` | `CRASH` | 1 | `FALLBACK` | 1 | 0 | 0 | `rule_fallback` | `LLM down -> rule` |

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:
- Kịch bản `server_503_twice`: bản naive không có cơ chế thử lại nên `CRASH` ngay ở `server_calls = 1` khi gặp `RuntimeError: 503 service unavailable`. Trong `resilience.py`, hàm `classify()` nhận diện chuỗi `"503"` và `"unavailable"` thuộc `TRANSIENT_MARKERS` thành `ErrorKind.TRANSIENT`, sau đó `_call_with_retry()` thực hiện retry với exponential backoff + jitter (tối đa `max_attempts = 3`), giúp hệ resilient vượt qua 2 lần lỗi 503 (`retry = 2`, `calls = 4`) và trả kết quả `OK`.
- Ngoài ra ở kịch bản `duplicate_calls`, naive gọi server `5` lần cho cùng yêu cầu, còn `ResilientGateway` dùng `idempotency_key(case_id, tool_name, arguments)` kết hợp cache `_results` và gộp lời gọi song song `_inflight`, giảm xuống chỉ còn `2` lần gọi server (`dedup = 3`).

## 3. Phân tích 3 case

Mỗi case dưới đây lấy từ lần chạy `final` (`fault=0`, 100 case, 370 requests).

### 3.1 Một case `insufficient_evidence`

- **Case**: `L3A_MOCK_007`
- **Lời khách**: `"I paid for order 17730abfa8d9d28e57620c6e99043790 and never heard back. What happened?"`
- **Luồng agent & tool**: `coordinator` giao `order-agent` kiểm tra đơn (`task_assigned: LOOKUP_ORDER`). `order-agent` gọi `get_order(order_id="17730abfa8d9d28e57620c6e99043790")`, nhận về `data.found = false` kèm `evidence_ref = "ev_MOCK_SQlME-YjwrqYLsYDt418YUkBtd-yPGd_"`, emit `tool_result_consumed` và handoff `ORDER_NOT_FOUND`. `verifier` kiểm tra thấy `primary_issue = insufficient_evidence` có tiền hoàn `0.0 BRL` và `confidence <= 0.4`, emit `verification_completed (PASS)`.
- **Kết luận**: `primary_issue = "insufficient_evidence"`, `case_status = "needs_investigation"`, `confidence = 0.4`, `recommended_refund_brl = 0.0`, `resolution_actions = ["ESCALATE_TO_MANUAL_REVIEW"]`. Không bịa dữ liệu vì đơn không tồn tại trong hệ thống.

### 3.2 Một case có `data_conflicts`

- **Case**: `L3A_MOCK_021`
- **Lời khách**: `"Order be8e82214fcaada34c6b645f54e20737 arrived 22 days late. I want compensation."`
- **Luồng agent & tool**:
  1. `order-agent` gọi `get_order` (`ev_MOCK_Ry8WcW-ovqNV_LdWjFDpvbvOZ6ZUBjky`) và `get_order_items` (`ev_MOCK_w0_SGsM0e8C9BIz7_0SlvP4BeNWBKxL-`), lấy được `freight_value = 14.1` BRL, `seller_id = "f214d28e8d8e3ef068748498ccc2f813"`, và `shipping_limit_date`.
  2. `shipment-agent` gọi `get_shipment` (`ev_MOCK_jlSerhHgJicoPPaHh3MykyM50VTeJdtx`), thấy `shipment.delivered_at` khác với `order.order_delivered_customer_date`.
  3. `policy-agent` được giao `RESOLVE_DATA_CONFLICT`, gọi `get_policy(topic="data_sources")` (`ev_MOCK_IoefrfP5eAQeol5lxDfwGRRJHj-Rb8VH`) xác nhận `shipment` là nguồn chuẩn (`SHIPMENT_AUTHORITATIVE`), ghi vào `data_conflicts` trường `delivered_at`.
  4. `policy-agent` gọi tiếp `get_policy(topic="late_delivery")` (`ev_MOCK_oYwQjleTUDWmN038NBpn51GDw95YzvKY`); đối chiếu thấy giao trễ so với ngày hẹn nhưng `handed_to_carrier_at <= shipping_limit_date` nên lỗi thuộc về hãng vận chuyển `carrier_loggi`.
- **Kết luận**: `primary_issue = "late_delivery_logistics"`, `case_status = "action_required"`, `confidence = 0.95`, `responsible_parties = [{"party_type": "logistics_provider", "party_id": "carrier_loggi"}]`, `recommended_refund_brl = 14.1`, `resolution_actions = ["REFUND_SHIPPING_FEE"]`.

### 3.3 Một case bạn làm sai hoặc không chắc

- **Case lúc đầu làm sai**: `L3A_MOCK_013` (và nhóm 7 case có câu `"I see the same charge twice for order ..."`, cùng nhóm câu có chữ `"refund"` như `L3A_MOCK_017`, `L3A_MOCK_033`).
- **Vì sao sai**: Ở bản code `dev` đầu tiên, hàm `_classify_intent` chỉ bắt từ khoá `"charged twice"` và `"duplicate"`, không bắt `"same charge"` hay `"twice"`, và kiểm tra từ khoá `"refund"` quá rộng. Hệ quả là `L3A_MOCK_013` bị rơi nhầm sang nhánh `delivery`, chỉ gọi `get_shipment` rồi kết luận sai thành `unsupported_claim` (`DELIVERED_ON_OR_BEFORE_ESTIMATE`) thay vì gọi `get_payments` để phát hiện `duplicate_charge`.
- **Cách đã sửa và hướng cải thiện**: Đã cập nhật thứ tự ưu tiên và bổ sung bộ từ khoá trong `_classify_intent` (ưu tiên `payment` với `"same charge"`, `"twice"`, `"double charge"`, `"more than one charge"`, `"extra"` trước nhánh `delivery` và `refund`), giúp phân loại đúng cả 9/9 case `duplicate_charge`. Nếu mở rộng cho tin nhắn tự do ngoài mẫu câu, có thể kết hợp thêm `llm_gateway.py` (với `rule_fallback` bắt buộc) hoặc kiểm tra chéo thêm `get_payments` khi kết quả nhánh đầu chưa khớp lời khiếu nại.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Các tình huống hoàn tiền, trừ tiền trùng, thu thừa và xung đột nguồn là dữ liệu được ghép thêm vào bộ Olist 2016–2018, nên kết luận hoàn tiền và trách nhiệm chỉ phản ánh đúng bộ luật của bài lab chứ không thể suy rộng trực tiếp ra tỷ lệ lỗi vận hành thật của một sàn thương mại điện tử hiện nay. |
| Lời khiếu nại sinh từ mẫu câu | Bộ phân loại intent bằng từ khoá (`_classify_intent`) đạt độ chính xác cao trên 100 lời khai tiếng Anh sinh từ mẫu câu, nhưng sẽ dễ định tuyến sai nếu gặp tin nhắn khách hàng thật viết tắt, đa ngôn ngữ, sai chính tả hoặc phàn nàn nhiều vấn đề trong cùng một câu. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi tiêm là `503` ngẫu nhiên độc lập giữa các lần gọi trên localhost (không có độ trễ mạng thật, lỗi mất gói kéo dài hay outage theo cụm dịch vụ), nên việc `retry = 24` che hết `fault=0.05` chưa đảm bảo hệ thống chịu được sự cố gián đoạn kéo dài ngoài thực tế. |
| Chấm bằng scorer so với đáp án có sẵn | Scorer đánh giá theo các trường chuẩn hoá và `evidence_ref` đối chiếu với đáp án của bộ case, chứ không đo được mức độ hài lòng của khách hàng thật hay tính hợp lý của câu trả lời chăm sóc khách hàng bằng ngôn ngữ tự nhiên. |

## 5. Ghi nhận hỗ trợ

- **AI đã dùng**: Sử dụng trợ lý AI để hỗ trợ rà soát cấu trúc schema (`contracts/schemas/`), thiết kế khung `solve_case` trong `src/student_agent/workflow.py`, phát hiện lỗi phân loại từ khoá ở nhánh `payment` khi kiểm tra kết quả 100 case, và biên tập nội dung `ARCHITECTURE.md` cùng báo cáo dựa trên số liệu thực đo từ `results/runs.csv`.
- **Tài liệu đã đọc**: `README.md`, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`, `RULES.md`, `RUBRIC.md`, `SUBMISSION.md`.
- **Người đã trao đổi**: Không trao đổi code với học viên khác (bài làm cá nhân).

## 6. Bonus (nếu làm)

Không làm phần bonus.
