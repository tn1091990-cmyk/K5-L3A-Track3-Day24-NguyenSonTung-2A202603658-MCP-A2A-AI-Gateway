# Architecture Record · Day 24 · Track 3

## 1. Luồng xử lý

CLI đọc từng case, ghi `case_received` và gọi `solve_case`. Coordinator lấy đơn hàng qua order-agent, sau đó dùng cụm từ trong khiếu nại để chọn nhánh hoàn tiền, giao hàng hoặc thanh toán. Mỗi specialist lấy evidence qua `ResilientGateway`. Coordinator áp dụng chính sách và lập kết quả, verifier kiểm tra các ràng buộc trước khi trả output. CLI kiểm schema, ghi `outputs/<case_id>.json` và kết thúc bằng `case_finalized`.

## 2. Phạm vi của các actor

| Actor | Dữ liệu đầu vào | Trách nhiệm và kết quả |
|---|---|---|
| `coordinator` | Case ID, order ID và lời khiếu nại | Chọn nhánh và giao tool cho specialist, tổng hợp kết luận, số tiền, trách nhiệm và hành động. |
| `order-agent` | Order ID hoặc seller ID lấy từ item | Gọi `get_order`, `get_order_items` hoặc `get_seller` để lấy trạng thái, mặt hàng, mốc bàn giao và định danh. |
| `payment-agent` | Order ID | Gọi `get_payments` để lấy capture, số tiền và authorization ID. |
| `shipment-agent` | Order ID | Gọi `get_shipment` để lấy mốc bàn giao và giao hàng, cùng với mã hãng vận chuyển. |
| `refund-agent` | Order ID | Gọi `get_refunds` để lấy trạng thái, số tiền, mốc yêu cầu và định danh hoàn tiền. |
| `policy-agent` | Chủ đề chính sách | Gọi `get_policy` cho `refund`, `refund_sla`, `late_delivery`, `data_sources` hoặc `payments`. |
| `verifier` | Kết quả tạm và evidence đã thu thập | Kiểm định trước khi hoàn tất, ghi `verification_completed`. |

Các specialist là vai trò trong hàm Python và được gọi tuần tự. Phạm vi tool theo actor do các điểm gọi trong workflow xác định. Gateway phía server kiểm phạm vi entity theo case.

## 3. Giao việc và evidence

Hàm `lookup` nhận actor, tên tool và tham số, gắn `case_id` vào mỗi yêu cầu. Coordinator ghi `task_assigned`, specialist gọi `try_call` rồi trả `data` hoặc `None`. Với response hợp lệ, helper lưu ref duy nhất trong bộ nhớ của case, ghi `tool_result_consumed` với ref gốc và ghi `handoff` với `LOOKUP_COMPLETE`. Khi nguồn lỗi, helper ghi `handoff` với `SOURCE_UNAVAILABLE`. Trace dùng mã quyết định và ref để liên kết dữ liệu. CLI giải phóng cache của case sau mỗi lượt xử lý.

MCP client kiểm schema của envelope. Output chỉ trích refs lấy từ các lookup trong case. `day24 package` chọn audit entry của refs đã trích, và `day24 verify` kiểm nguồn gốc và key sở hữu. Workflow chỉ truy cập dữ liệu nghiệp vụ qua MCP.

## 4. Luật nghiệp vụ

- Thanh toán dùng đơn vị cent để đối chiếu capture với giá hàng và phí giao. Capture sau trùng authorization ID và số tiền được xét trước chênh lệch tổng thanh toán. Với đơn hủy hoặc hết hàng, chính sách cho phép hoàn tiền đã capture.
- Giao trễ được tính theo ngày lịch. Khi giao trễ, thời điểm bàn giao được so với hạn muộn nhất của các item, tính cả giờ. Khoản bồi thường là tổng phí vận chuyển.
- Với hoàn tiền, SLA được tính từ thời điểm yêu cầu và số ngày trong chính sách. Khoản pending trong SLA nhận thông báo dự kiến. Khoản failed được đề xuất hoàn lại theo khoản đã ghi nhận.

## 5. Xử lý lỗi

| Tình huống | Xử lý | Trace |
|---|---|---|
| Timeout, 5xx hoặc 429 | Gateway mặc định có tối đa ba lần thử với backoff lũy thừa và jitter. Timeout mỗi lần thử là 60 giây. Khi hết lần thử, nhánh liên quan giảm cấp thành `insufficient_evidence`. | `SOURCE_UNAVAILABLE`, sau đó `verification_completed` với mã thiếu evidence tương ứng. |
| Không tìm thấy đơn | Response `found=false` được lưu làm bằng chứng. Workflow dừng nhánh và đề xuất kiểm tra thủ công. | `tool_result_consumed` và `ORDER_NOT_FOUND`. |
| Response sai hợp đồng | Gateway trả outcome lỗi, workflow giảm cấp dựa trên dữ liệu đã nhận. | `SOURCE_UNAVAILABLE`, sau đó mã giảm cấp của nhánh. |
| Mâu thuẫn ngày giao | Hỏi chính sách `data_sources` và chọn ngày từ shipment khi chính sách xác nhận. Nếu thiếu chính sách để xử lý, giảm cấp. | Ref của chính sách đi vào trace. Output ghi `PREFER_CARRIER_TRACKING` hoặc verifier ghi `DELIVERY_SOURCE_CONFLICT`. |
| Kết quả vượt giới hạn hoặc có tiền hoàn với `no_action` | Verifier trả `insufficient_evidence` và đề xuất kiểm tra thủ công. | `verification_completed` với `OUTPUT_VERIFICATION_FAILED`. |

## 6. Kiểm trước khi hoàn tất

Workflow tính tổng tiền hoàn từ các dòng hoàn tiền và kiểm giới hạn số ref, entity và dòng hoàn. Mã hành động và bên chịu trách nhiệm được gán trong từng nhánh. Entity lấy từ dữ liệu MCP, còn confidence hiện dùng 0,9 cho nhánh có kết luận và 0,2 khi thiếu evidence. CLI kiểm schema output và trace. `day24 verify` kiểm liên kết output với audit và nội dung ZIP.

## 7. Tái lập

Workflow dùng luật Python, chạy tuần tự trên 100 case và không gọi LLM. Dùng Python 3.11 trở lên cùng các khoảng phiên bản thư viện trong `pyproject.toml` và dữ liệu `olist-v2`. Dùng lại cùng workflow khi thay đổi tỷ lệ lỗi. Lỗi tiêm phụ thuộc chuỗi ngẫu nhiên của mock server, nên số retry có thể thay đổi giữa các lượt.

```sh
pytest -q
day24 simulate
# Mỗi điều kiện dùng một phiên mock-server mới.
day24 mock-server --fault-rate F
day24 run --note "fault=F"
# Lượt cuối dùng phiên mock-server mới, mặc định fault-rate 0.
day24 mock-server
day24 run --note "final"
day24 validate
day24 package
day24 verify --mssv 2A202603658
```
