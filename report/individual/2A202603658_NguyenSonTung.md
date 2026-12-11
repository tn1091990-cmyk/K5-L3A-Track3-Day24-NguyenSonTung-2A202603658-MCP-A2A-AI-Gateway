# Báo cáo Day 24 · Track 3 · NguyenSonTung · 2A202603658

Fork: [URL fork](https://github.com/tn1091990-cmyk/K5-L3A-Track3-Day24-NguyenSonTung-2A202603658-MCP-A2A-AI-Gateway)

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: f9e1e67

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | 	Server không chèn lỗi nên các lời gọi MCP dự kiến thành công ngay. |
| `fault=0.05` | ~20 | 0 | Với khoảng 400 lời gọi MCP ban đầu, tỷ lệ lỗi 5% tạo khoảng 20 lượt retry. |
| `fault=0.2` | ~100 | 0 | Tỷ lệ lỗi cao hơn làm tăng số lần retry, kể cả khi lần thử lại đầu tiên cũng lỗi. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

Commit `f9e1e67` được tạo lúc 09:00:48 ngày 11/12/2026 (UTC+7), trước lần đo `fault=0` lúc 09:14:54. Số retry đo được lần lượt là 0, 20 và 107. Dự đoán ở mức 0,2 thấp hơn 7 lượt. Dự đoán dùng khoảng 400 lời gọi ban đầu, còn lượt chạy có 339 yêu cầu. Mỗi yêu cầu có thể sinh hai lượt thử lại nếu lỗi lặp lại, nên số retry phụ thuộc cả số yêu cầu thực tế và chuỗi lỗi. Cả ba lần đều có `fallback_cases=0` vì workflow xử lý `ToolOutcome` ngay trong `solve_case`; CLI chỉ đếm `GatewayError` thoát ra ngoài.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `fcae4782b757` | 342 | 342 | 0 | 0 | 0 |
| `fault=0.05` | `fcae4782b757` | 342 | 362 | 20 | 0 | 0 |
| `fault=0.2` | `fcae4782b757` | 339 | 446 | 107 | 2 | 0 |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Ở `fault=0.05`, 20 lượt retry giúp hoàn tất các yêu cầu với `failures=0`. Ở `fault=0.2`, vẫn có hai yêu cầu lỗi sau ba lần thử.
- `requests` đếm yêu cầu của workflow, còn `server_calls` đếm cả các lần gửi lại. Với `cache_hits=0` trong cả ba lần, chênh lệch lần lượt là 0, 20 và 107, đúng bằng số retry mỗi lần.
- Audit của lượt `fault=0.2` ghi ba lỗi liên tiếp cho `L3A_MOCK_015` (`get_shipment`) và `L3A_MOCK_076` (`get_payments`). Theo nhánh xử lý tương ứng, cả hai trả `insufficient_evidence` với confidence 0,2 và không đề xuất hoàn tiền. Kết luận giảm cấp trong workflow nên `fallback_cases` của CLI vẫn bằng 0.
- Lượt `final` lúc 09:20:13 dùng cùng mã workflow, có 342 yêu cầu, 342 lần gọi server và 0 retry, failure hoặc fallback của CLI. Phân tích case bên dưới dùng output của lượt này.

## 2. Naive so với resilient (`day24 simulate`)

| Kịch bản | Naive | Calls | Resilient | Calls | Retry | Dedup | LLM |
|---|---|---:|---|---:|---:|---:|---|
| `happy_path` | OK | 4 | OK | 4 | 0 | 0 | — |
| `transient_timeout` | CRASH | 2 | OK | 3 | 1 | 0 | — |
| `server_503_twice` | CRASH | 1 | OK | 4 | 2 | 0 | — |
| `hung_call` | OK | 2 | OK | 3 | 1 | 0 | — |
| `full_outage` | CRASH | 2 | FALLBACK | 4 | 2 | 0 | — |
| `not_found` | CRASH | 1 | FALLBACK | 1 | 0 | 0 | — |
| `bad_response` | CRASH | 2 | FALLBACK | 2 | 0 | 0 | — |
| `duplicate_calls` | OK | 5 | OK | 2 | 0 | 3 | — |
| `llm_primary_down` | CRASH | 1 | OK | 1 | 0 | 0 | `secondary` |
| `llm_bad_json` | CRASH | 1 | OK | 1 | 0 | 0 | `secondary` |
| `llm_all_down` | CRASH | 1 | FALLBACK | 1 | 0 | 0 | `rule_fallback` |

Trong `server_503_twice`, naive dừng ở lỗi 503 đầu tiên. `ResilientGateway` phân loại 503 là lỗi tạm thời và thử lại hai lần, nên lần gọi thứ ba thành công và luồng tiếp tục. Trong `duplicate_calls`, cache theo `case_id`, tool và tham số giúp giảm từ 5 xuống 2 lần gọi server. Ba kịch bản LLM kiểm tra hạ tầng mô phỏng. Workflow điều tra dùng luật và không gọi LLM.

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

**`L3A_MOCK_007`.** Khách nói đã trả tiền nhưng không nhận được thông tin về đơn hàng. `order-agent` gọi `get_order`, nhận `found=false` với ref `ev_MOCK_TRIYcLyVLK2CtiaLTqNe1kMNw6i3fxXe`. Workflow trả `insufficient_evidence`, `needs_investigation`, confidence 0,2 và đề xuất chuyển kiểm tra thủ công. Khoản hoàn đề xuất là 0 BRL.

### 3.2 Một case có `data_conflicts`

**`L3A_MOCK_021`.** Khách báo đơn đến trễ 22 ngày và yêu cầu bồi thường. Ngày giao từ hồ sơ đơn và theo dõi vận chuyển khác nhau. Theo `data_sources`, workflow chọn `shipment.delivered_at` và ghi `PREFER_CARRIER_TRACKING`. Mốc bàn giao không vượt hạn giao cho hãng vận chuyển của item nên kết luận `late_delivery_logistics`, confidence 0,9, đề xuất hoàn 14,10 BRL phí vận chuyển.

| Agent | Tool | Evidence ref |
|---|---|---|
| `order-agent` | `get_order` | `ev_MOCK_Vv4gdIU9IZ3zNbhZ0RqMYWtk99Tv3Qtm` |
| `shipment-agent` | `get_shipment` | `ev_MOCK_4JbCuCKG57HWrSGnS1L13ZEXF6f0vyrC` |
| `policy-agent` | `get_policy` (`late_delivery`) | `ev_MOCK_S4nAtAY5FPg-_Ced6whtqF4T9XEsAGqS` |
| `policy-agent` | `get_policy` (`data_sources`) | `ev_MOCK_zfzHU9qhjCnUrWUEJRB_6VLw0F5WQwI6` |
| `order-agent` | `get_order_items` | `ev_MOCK_OcOdd0GzX3nYv2MSIZh8eLQumX6CsEh-` |

### 3.3 Một case bạn làm sai hoặc không chắc

**`L3A_MOCK_045`.** Khách nói chưa nhận đơn và yêu cầu hoàn tiền. `order-agent` dùng `get_order` (`ev_MOCK_hUjSgG0wP0YjxMYTpg03PUDCisSIyvV_`), `shipment-agent` dùng `get_shipment` (`ev_MOCK_zxPssBd1hqg3RKhjKk0KbIzuaWYM98Rh`), và `policy-agent` dùng `get_policy(late_delivery)` (`ev_MOCK_oUUias0VwV7sqhdJHM2ZQ0WhyLLN1j9Y`). Workflow trả `unsupported_claim`, `no_action`, confidence 0,9 và hoàn 0 BRL. Mức tin cậy này có thể quá cao cho khiếu nại không nhận hàng, vì trạng thái đã giao chưa xác nhận người nhận thực tế. Nếu gateway bổ sung bằng chứng giao nhận, có thể kiểm tra chữ ký hoặc người nhận. Khi thiếu thông tin đó, có thể giảm confidence hoặc yêu cầu điều tra tùy chính sách.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Tần suất trừ trùng và hoàn tiền lỗi trong bộ case phụ thuộc cách tạo bài, nên không dùng để ước lượng tần suất thực tế. |
| Lời khiếu nại sinh từ mẫu câu | Luật dựa trên cụm từ dễ bỏ sót khi khách diễn đạt khác hoặc nêu nhiều vấn đề cùng lúc. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Kết quả đo retry phản ánh các lỗi tiêm của từng lượt. Sự cố thực tế có thể kéo dài và ảnh hưởng nhiều lời gọi liên tiếp. |
| Chấm bằng scorer so với đáp án có sẵn | Kiểm tra schema và provenance xác nhận cấu trúc và nguồn evidence. Chất lượng xử lý còn phụ thuộc độ đúng của kết luận, chính sách và độ tin cậy trên những case chưa thấy. |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

Dùng OpenAI Codex để tham khảo cách viết `solve_case`, soạn dự đoán, đối chiếu lịch sử commit với `results/runs.csv`, chạy mô phỏng, phân tích output và audit, điền báo cáo và tài liệu kiến trúc, đồng thời đóng gói và kiểm tra bài nộp. Tài liệu tham khảo gồm `README.md`, `RULES.md`, `SUBMISSION.md`, `docs/GUIDE.md`, `docs/mock-server.md` và `docs/resilience.md`.

## 6. Bonus (nếu làm)

Không có bài bonus trong gói nộp này.
