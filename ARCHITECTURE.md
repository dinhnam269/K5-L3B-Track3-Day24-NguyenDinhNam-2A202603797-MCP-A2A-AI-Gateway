# Architecture Record · Day 24 · Track 3

Tài liệu mô tả thiết kế hệ multi-agent điều tra khiếu nại (`src/student_agent/workflow.py`) chạy trên hạ tầng `ResilientGateway` và `TraceWriter`.

## 1. System overview

Luồng xử lý một case từ đầu vào đến kết quả cuối:

```text
inputs/<case_id>.json
   │
   ▼
Coordinator (đọc case_id, referenced_order_ids, phân loại intent từ customer_message)
   │
   ├──► order-agent     ──► get_order, get_order_items, get_seller ──┐
   ├──► payment-agent   ──► get_payments                           ──┼──► ResilientGateway ──► MCP Server
   ├──► shipment-agent  ──► get_shipment                           ──┤    (idempotency,
   ├──► refund-agent    ──► get_refunds                            ──┤     retry, timeout)
   └──► policy-agent    ──► get_policy(topic)                      ──┘
   │
   ▼ (handoff + evidence_refs)
Verifier (kiểm tra bất biến trước khi chốt)
   │
   ▼
outputs/<case_id>.json + traces/trace.jsonl (ghi verification_completed, case_finalized)
```

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output / handoff | Tool được phép gọi |
| --- | --- | --- | --- | --- |
| `coordinator` | `case` (`case_id`, `referenced_order_ids`, `customer_message`) | Phân loại sơ bộ intent từ lời khiếu nại, giao việc theo thứ tự hợp lý, tổng hợp kết quả và `data_conflicts` | `task_assigned` cho các specialist, dựng output nháp gửi `verifier` | Không gọi tool MCP |
| `order-agent` | `case_id`, `order_id` (và `seller_id` nếu có item) | Kiểm tra đơn hàng có tồn tại không, lấy trạng thái đơn, danh sách item, `shipping_limit_date`, `freight_value`, và thông tin seller (khi đơn `unavailable` có item) | `ORDER_NOT_FOUND` / `ORDER_FOUND` / `ITEMS_CHECKED` | `get_order`, `get_order_items`, `get_seller` |
| `payment-agent` | `case_id`, `order_id` | Lấy danh sách giao dịch thanh toán, lọc các lần `captured`, phát hiện `duplicate_capture` (cùng `authorization_id` và `payment_value`), tính chênh lệch `payment_mismatch` hay `valid_split_payment` | `PAYMENTS_CHECKED` | `get_payments` |
| `shipment-agent` | `case_id`, `order_id` | Lấy thông tin vận chuyển, ngày bàn giao cho hãng (`handed_to_carrier_at`), ngày giao thực tế (`delivered_at`), so sánh xung đột với dữ liệu từ `order` | `SHIPMENT_NOT_FOUND` / `SHIPMENT_FOUND` | `get_shipment` |
| `refund-agent` | `case_id`, `order_id` | Kiểm tra trạng thái hoàn tiền (`pending`, `failed`, hoặc chưa có bản ghi hoàn tiền) | `REFUNDS_CHECKED` | `get_refunds` |
| `policy-agent` | `case_id`, `topic` (`refund`, `late_delivery`, `refund_sla`, `payments`, `data_sources`) | Tra cứu luật nghiệp vụ tương ứng và xác định nguồn tin cậy khi có xung đột dữ liệu | `policy_decided` + `POLICY_APPLIED` / `CONFLICT_RESOLVED` | `get_policy` |
| `verifier` | Output nháp + danh sách `evidence_refs` đã thu thập trong case | Kiểm tra chéo các invariant (tổng tiền, status/action, phạm vi evidence, confidence); hạ cấp nếu vi phạm | `verification_completed` (`PASS` hoặc `DOWNGRADED_*`) | Không gọi tool MCP |

Mỗi specialist chỉ gọi đúng tool thuộc miền của mình; không agent nào gọi dư các tool ngoài phạm vi cần thiết để tránh nhiễu evidence và tốn call budget.

## 3. Giao tiếp giữa các agent

- **Message envelope & correlation**: Coordinator và các specialist giao tiếp trong cùng hàm `solve_case(case, gateway, trace)` và gắn chặt theo `case_id`. Mọi sự kiện giao việc và trả kết quả đều được ghi vào `TraceWriter` dưới dạng event chuẩn `day24-trace-event-v1` (chỉ gồm `event_type`, `actor`, `target`, `decision_code`, `tool_name`, `evidence_refs`; tuyệt đối không ghi prompt hay suy luận riêng).
- **Điều kiện handoff**:
  1. `order-agent` chạy trước: nếu `get_order` trả `found=false`, handoff `ORDER_NOT_FOUND` và dừng ngay ở `insufficient_evidence` (không gọi thêm agent khác).
  2. Nếu `ORDER_FOUND`, coordinator dựa vào `order_status` và `intent` để giao đúng specialist cần thiết (`refund-agent` / `payment-agent` / `shipment-agent`).
  3. Khi hai nguồn `order` và `shipment` lệch nhau ở `delivered_at`, coordinator gọi `policy-agent` với `topic="data_sources"`, ghi vào `data_conflicts` và handoff `CONFLICT_RESOLVED`.
  4. Cuối cùng `policy-agent` áp luật nghiệp vụ rồi handoff `POLICY_APPLIED` để coordinator ghép output gửi `verifier`.
- **Timeout & chống lặp**: Mỗi agent chạy tuần tự một lượt theo luồng cây quyết định nên không có vòng lặp giữa các agent. Mỗi lời gọi MCP qua `ResilientGateway` đều bị giới hạn bởi `call_timeout = 60s` và `max_attempts = 3`.

## 4. Evidence lifecycle

1. **Xác thực MCP response**: Mọi response trả về từ `connect_gateway` được kiểm tra hợp lệ theo schema `day24-mcp-evidence-response-v1` trước khi đưa vào `solve_case`.
2. **Lưu `evidence_ref` và emit `tool_result_consumed`**: Ngay khi specialist nhận được evidence và dùng để suy luận, hệ thống gọi `consumed(agent, tool, evidence)` để thêm `evidence_ref` vào danh sách `cited_refs` của case và emit ngay event `tool_result_consumed` với `tool_name` và `evidence_refs=[ref]`.
3. **Liên kết vào output**: Chỉ những `evidence_ref` nằm trong `cited_refs` của chính case đó mới được đưa vào `output["evidence_refs"]` (tối đa 30 ref, loại trùng).
4. **Cách ly giữa các case**: `idempotency_key` luôn băm kèm `case_id`, và `cli.py` gọi `gateway.forget_case(case_id)` trong khối `finally` sau mỗi case nên evidence không bao giờ bị dùng chéo giữa các case.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 (`503 service unavailable, try again`) | Có: tối đa 3 lần, exponential backoff + jitter (`base_delay=0.5s`, `max_delay=8.0s`), `call_timeout=60s` (`resilience.py`) | Hết 3 lần retry vẫn lỗi thì raise `GatewayError(transient)`, CLI bắt lỗi và ghi output `insufficient_evidence` / `needs_investigation`, `confidence=0.2`, hoàn `0 BRL` (`fallback.py`) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found (`data.found=false` hoặc 404 / `not_found`) | Không: trả evidence `found=false` hoặc cache âm theo idempotency key | Nếu `get_order` hoặc `get_shipment` trả `found=false`, kết luận `insufficient_evidence` và trích dẫn chính `evidence_ref` vắng mặt đó; nếu `GatewayError(not_found)` thì CLI fallback | `ORDER_NOT_FOUND` / `SHIPMENT_NOT_FOUND` hoặc `FALLBACK_TOOL_NOT_FOUND` |
| Response sai evidence contract | Không | Dừng nhánh xử lý, rơi về fallback `insufficient_evidence`, không dùng dữ liệu hỏng | `verification_completed`, `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Failover qua provider kế tiếp, circuit breaker (`llm_gateway.py`) | Hệ thống hiện dùng rule-based intent classification (`_classify_intent`) làm luồng chính nên không phụ thuộc LLM | Không ghi prompt vào trace |
| Source conflict (`order.order_delivered_customer_date != shipment.delivered_at`) | Không (đây là xung đột dữ liệu, không phải lỗi mạng) | `policy-agent` gọi `get_policy(topic="data_sources")`, chọn `shipment` làm nguồn chuẩn (`SHIPMENT_AUTHORITATIVE`), ghi đầy đủ vào `data_conflicts` | `policy_decided` (`POLICY_DATA_SOURCE_SHIPMENT_AUTHORITATIVE`), `handoff` (`CONFLICT_RESOLVED`) |
| Invalid specialist result / Verifier phát hiện mâu thuẫn | Không | Verifier hạ cấp `case_status` về `needs_investigation` và giới hạn `confidence <= 0.4` (nếu `insufficient_evidence` mà có tiền hoàn thì ép về `0.0`) | `verification_completed` với `decision_code="DOWNGRADED_<ISSUE>"` |

Kiểm thử offline: `day24 simulate` và `pytest` (xem `docs/resilience.md`).

Retry phải có giới hạn và idempotent. Không chuyển missing evidence thành dữ liệu phỏng đoán.

## 6. Verification invariants

Trước khi finalize, `_verify_and_finalize` kiểm tra 6 bất biến sau:
1. **Schema**: Output tuân thủ `day24-l3a-output-v2.schema.json` (được `cli.py` validate lại bằng `Contracts.validate_output`).
2. **Money totals**: `round(recommended_refund_brl, 2) == round(sum(line.amount_brl for line in refund_lines), 2)`.
3. **Status / action / refund consistency**: `case_status == "no_action"` thì `recommended_refund_brl == 0`; `case_status == "action_required"` thì `resolution_actions` không được rỗng.
4. **Evidence ownership & scope**: Mọi `evidence_ref` trong `output["evidence_refs"]` đều phải nằm trong tập `valid_refs` thu được từ gateway trong chính case hiện tại (và đều đã có `tool_result_consumed` tương ứng).
5. **Insufficient evidence rule**: Nếu `primary_issue == "insufficient_evidence"` thì `recommended_refund_brl == 0.0`, `refund_lines == []`, và `confidence <= 0.4`.
6. **Confidence bounds**: `confidence` nằm trong `[0.0, 1.0]` (làm tròn 2 chữ số) và bị hạ cấp về `<= 0.4` nếu bất kỳ invariant nào không đạt.

## 7. Reproducibility

- **Chế độ phân loại**: Rule-based deterministic (`_classify_intent` trong `workflow.py`), không dùng LLM (`LLM_PROVIDER=` để trống trong `.env`), nên kết quả phân tích hoàn toàn tái lập được ở `fault=0`.
- **Phiên bản & phụ thuộc**: Python 3.12.7, cài đặt từ `pyproject.toml` qua `pip install -e ".[dev]"`.
- **Cấu hình retry (`RetryPolicy`)**: `max_attempts=3`, `base_delay=0.5`, `max_delay=8.0`, `jitter=0.25`, `call_timeout=60.0`.
- **Concurrency**: Các case chạy tuần tự trong `day24 run`, mỗi case chỉ gọi các tool cần thiết theo nhánh quyết định.
- **Lệnh tái lập kết quả**:
  ```sh
  day24 mock-server                 # terminal 1 (không fault-rate)
  day24 run --note "final"          # terminal 2
  day24 validate
  day24 package
  day24 verify --mssv 2A202603797
  ```
- **Bảo mật**: Không commit `.env`, token Kaggle hay API key.
