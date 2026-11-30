# Khóa luận ConceptTesting

[Mở bản PDF](thesis.pdf) · [Sửa bản LaTeX](thesis.tex)

[Dữ liệu thực nghiệm](../src/results/README.md)

Chương 1 giới thiệu bài toán và hướng tiếp cận. Chương 2 trình bày sinh mã bằng LLM, các tiêu chí kiểm thử và các nghiên cứu liên quan. Chương 3 giải thích cách ConceptTesting xây dựng concept và sinh ca kiểm thử. Chương 4 trình bày kết quả phát hiện sai khác, pass@k, độ phủ và ablation.

Cấu hình đầy đủ của ConceptTesting gồm EP/BVA, DT và ControlFlow. EP và BVA dùng chung một nhánh. Naive LLM đứng riêng làm baseline. Danh mục tài liệu tham khảo chỉ gồm công bố và tài liệu chính thức bên ngoài.

EP/BVA và DT sinh đầu vào trước. ControlFlow đọc trực tiếp các bộ đối số của hai pha để đo C1/C2 trên PUT và sinh thêm đầu vào. Oracle gán đáp án cho bộ kiểm thử bổ sung. Danh mục concept của EP/BVA và DT được đưa lại vào lượt hai để mô hình tự rà soát cùng các đầu vào đã sinh. Phần ablation khảo sát ảnh hưởng của concept, lượt sinh, mã PUT và nghĩa vụ theo đặc tả.

Mỗi lượt sinh PUT yêu cầu tối đa bốn lời giải và mỗi bài có tối đa bốn lần gọi. Quá trình giữ cả lời giải trùng và dừng khi đủ chín PUT hoặc hết lượt. Bước sàng lọc dùng bộ kiểm thử gốc của HumanEval hoặc các ca cơ sở đi kèm MBPP+ v0.2.0. Oracle HumanEval dùng contract và lời giải tham chiếu của HumanEval+ v0.1.10.

Các bảng độ phủ dùng dấu vết trên cùng tập PUT khi chạy bộ kiểm thử cơ sở và khi bổ sung các đầu vào đã qua oracle. Chỉ số C2 tính trên PUT có nhánh.

Kết quả và cấu hình đã lưu trên Prefect. [ConceptTesting Qwen](http://127.0.0.1:4200/runs/flow-run/35ce674c-29f1-4187-ac63-5321fbd7561e) · [ConceptTesting DeepSeek](http://127.0.0.1:4200/runs/flow-run/532f7b07-9f53-40f8-a406-9ff837db16bd) · [Pass@k và độ phủ](http://127.0.0.1:4200/runs/flow-run/9fe276ff-63f5-4f54-a15d-ea6afdb976d9)

[Ablation concept một/hai lượt của Qwen](http://127.0.0.1:4200/runs/flow-run/47df6bfc-7a4f-447e-9162-e48020a43e4b) dùng cùng tập HumanEval và giữ prior EP/BVA full ∪ DT full cho các đối chứng ControlFlow. Các bảng ablation được cập nhật từ artifact sau khi evaluation hoàn tất.

## Sơ đồ

Các sơ đồ PlantUML dùng tông xám theo [thesis-style.iuml](diagrams/thesis-style.iuml).

| Sơ đồ | Bản để đọc | Nguồn chỉnh sửa |
|---|---|---|
| Đồ thị luồng điều khiển (CFG) | [PDF](diagrams/cfg.pdf) | [SVG](diagrams/cfg.svg) |
| Tổng quan ConceptTesting | [Hình 3.2](diagrams/pipeline.pdf) | [PlantUML](diagrams/pipeline.puml) |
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
