# MBPP+ v0.2.0

`mbppplus_v0.2.0.jsonl.gz` là nguyên bản asset `MbppPlus-OriginFmt.jsonl.gz` (378 task):
https://github.com/evalplus/mbppplus_release/releases/tag/v0.2.0

SHA-256: `7a5aec547b134fa297ee6c45f829298aa3f58de02547b8d8a5c3d85d9cb10efc`.

Từ 2026-11-16, `DatasetLoader('mbpp-py')` và `load_mbpp()` mặc định đọc file này,
không dùng MBPP test split 500 task. Giữ ID `MBPP/<number>` tương thích cohort cũ.
Adapter dùng prompt, code reference và test_list/test_imports của release;
base tests không phải toàn bộ test tăng cường của MBPP+.
Asset nguồn giữ nguyên, bao gồm field `test` chứa full test harness.
MBPP gốc vẫn giữ ở `mbpp.jsonl`; chỉ đọc khi truyền path tường minh.

Từ 2026-12-05, `DatasetLoader('mbpp-py').load_metadata()` đọc thêm
`mbppplus_v0.2.0_contracts.json`: contract của đủ 378 bài từ bản
`MbppPlus.jsonl.gz` cùng release v0.2.0. `load_pipeline_inputs()` ghép theo
`MBPP/<number>`, kiểm tra entry point và chuyển contract tới prompt sinh input,
kiểm tra miền và reference oracle. Loader đọc offline; kiểm tra SHA-256 của
OriginFmt để tránh ghép metadata với một phiên bản dataset khác.

Metadata chỉ chứa contract và tên hàm, không chứa input ẩn hoặc expected của
EvalPlus. Contract được chuẩn hóa về thụt dòng 4 dấu cách; bài MBPP/427 thêm
`import re` bên trong phần contract vì guard dùng module này. Nguồn và checksum
nằm trong file metadata. Reference của cả 378 bài đã được đối chiếu với
OriginFmt trước khi xuất metadata. Chính sách `atol=0` hiện có được giữ nguyên;
thay đổi này chưa bổ sung special comparator của MBPP.

Run mới dùng loader này sẽ có contract; checkpoint và runtime snapshot lịch sử
vẫn theo cấu hình cũ. Không resume một run sinh input cũ bằng metadata mới như
thể request không thay đổi. Muốn đánh giá lại input đã lưu cần output riêng và
giữ rõ nguồn run; việc thêm metadata không tự lọc hoặc chấm lại kết quả cũ.

Sinh thêm PUT đã được dừng khỏi đường code hiện tại. Các cohort và output lịch sử
vẫn giữ nguyên để đọc lại.
