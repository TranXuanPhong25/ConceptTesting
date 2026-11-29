# Khóa luận ConceptTesting

[Mở bản PDF](thesis.pdf) · [Sửa bản LaTeX](thesis.tex)

[Dữ liệu và cách tái lập Naive LLM trên HumanEval Full164](../src/results/plain-full164/README.md)

Chương 1 giới thiệu bài toán và hướng tiếp cận. Chương 2 trình bày sinh mã bằng LLM, các tiêu chí kiểm thử, tự động sinh ca kiểm thử và các nghiên cứu liên quan. Chương 3 giải thích cách ConceptTesting dùng tiêu chí để xây dựng concept và sinh ca kiểm thử. Chương 4 đối chiếu kết quả của bộ kiểm thử hợp nhất trên HumanEval và MBPP+, khảo sát các cấu hình ablation và chấm lại mã GPT-6 Luna, Flint, GPT-4o.

Cấu hình đầy đủ của ConceptTesting gồm EP/BVA, DT và ControlFlow. EP và BVA dùng chung một nhánh. Naive LLM đứng riêng làm baseline. Danh mục tài liệu tham khảo chỉ gồm công bố và tài liệu chính thức bên ngoài.

Chương 3 mô tả hai nhánh EP/BVA và DT sinh đầu vào trước, sau đó ControlFlow trace các đầu vào này trên PUT để cập nhật mốc C1/C2 và sinh ca bổ sung. Kết quả chính trên HumanEval với Qwen dùng cấu hình tuần tự này. Các cấu hình một lượt và hợp với ControlFlow sinh độc lập được trình bày trong phần ablation.

Phần chuẩn bị dữ liệu trình bày ý tưởng sinh PUT, lọc trùng AST, chạy base test và lưu tập PUT theo task. Sơ đồ quy trình bắt đầu từ ngữ cảnh và tập PUT đã chuẩn bị. Phần này cũng giải thích prompt theo lô khác với cách lấy completion độc lập của HumanEval chuẩn, cùng lý do chọn tập MBPP+ 164 task và giới hạn về phân bố bài.

Phần coverage đối chiếu bộ kiểm thử hợp nhất với base test và Naive LLM trên cùng tập PUT. Các bảng ghi số PUT đạt 100%, trên 95%, p10/p25/p90 và số PUT tăng phủ cho C1 và C2. PUT không có nhánh được báo ngoài mẫu số C2.

## Sơ đồ

Các sơ đồ PlantUML dùng tông xám theo [thesis-style.iuml](diagrams/thesis-style.iuml).

| Sơ đồ | Bản để đọc | Nguồn chỉnh sửa |
|---|---|---|
| Đồ thị luồng điều khiển (CFG) | [PDF](diagrams/cfg.pdf) | [PlantUML](diagrams/cfg.puml) |
| Tổng quan ConceptTesting | [Hình 3.1](diagrams/pipeline.pdf) | [PlantUML](diagrams/pipeline.puml) |
| Ngữ cảnh chung EP/BVA và DT | [PDF](diagrams/ep-bva.pdf) | [PlantUML](diagrams/ep-bva.puml) |
| Luồng sinh hai lượt của EP/BVA và DT | [PDF](diagrams/ep-bva-dt-flow.pdf) | [PlantUML](diagrams/ep-bva-dt-flow.puml) |
| Ngữ cảnh ControlFlow | [PDF](diagrams/control-flow-context.pdf) | [PlantUML](diagrams/control-flow-context.puml) |
| Vòng phản hồi ControlFlow | [PDF](diagrams/control-flow.pdf) | [PlantUML](diagrams/control-flow.puml) |
| Nghĩa vụ theo đặc tả và đích C1/C2 | [PDF](diagrams/obligation.pdf) | [PlantUML](diagrams/obligation.puml) |
| Oracle và chấm PUT | [PDF](diagrams/evaluation.pdf) | [PlantUML](diagrams/evaluation.puml) |

Trong các sơ đồ ngữ cảnh, mỗi dòng `$block` ghi nhãn và số token. Số token quyết định chiều cao khối. Quy tắc căn chiều rộng, chiều cao và màu nằm trong [mẫu dùng chung](diagrams/context-blocks.iuml).

## Biên dịch

Từ thư mục này, chạy `tectonic thesis.tex` để tạo PDF. Các hình vector đã có sẵn. Khi sửa sơ đồ, có thể tạo lại chúng bằng PlantUML và librsvg.

```bash
diagram_build=$(mktemp -d)
plantuml -charset UTF-8 -failfast2 -tsvg -o "$diagram_build" diagrams/*.puml
for svg in "$diagram_build"/*.svg; do
    name=$(basename "$svg" .svg)
    rsvg-convert --format=pdf1.5 "$svg" -o "diagrams/$name.pdf"
done
tectonic thesis.tex
```

Thông tin bìa nằm trong `metadata.tex`. Phần cam đoan và chữ ký dành cho sinh viên hoàn thiện trước khi nộp.

Lời cam đoan ghi phạm vi Codex hỗ trợ chuẩn bị báo cáo. Dùng bản PDF cuối để lấy báo cáo trùng lặp từ DoiT hoặc công cụ do khoa chỉ định.
