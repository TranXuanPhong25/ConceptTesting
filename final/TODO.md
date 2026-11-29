
  ──────
  Nhóm 2 — Chạy LLM inference chính (cần GPU Qwen hoặc Vertex API Gemini)
  
  Đóng các ô trống cốt lõi của Bảng 4.3 và làm đối xứng so sánh giữa các mô hình:
  
  [ ] [P1] Chạy ConceptTesting dùng Qwen trên tập con MBPP+ 164 bài
      • Scope: 114 bài đủ điều kiện / 961 PUT đã vượt base test (cấu hình chính: EP/BVA hai lượt + DT hai lượt → ControlFlow tuần tự), kèm đo C1/C2.
      • Đóng lỗ hổng: Điền ô -- duy nhất ở cột ConceptTesting trong Bảng 4.3 (Thesis___Template__Copy_/chapters/c4/c4_chapter.tex:173), cho phép so sánh trực tiếp ConceptTesting vs Naive LLM (274 PUT)   
      của cùng Qwen trên MBPP+.
  [ ] [P2] Chạy ConceptTesting cấu hình chính (hai lượt + ControlFlow tuần tự) dùng Gemini trên HumanEval
      • Scope: 157 bài / 1.454 PUT HumanEval.
      • Đóng lỗ hổng: Hiện ở Bảng 4.3 và Bảng 4.11, Qwen dùng cấu hình hai lượt + ControlFlow tuần tự (164) trong khi Gemini mới chỉ có một lượt + ControlFlow gốc (132). Chạy thêm bản này giúp so sánh   
      Qwen vs Gemini ngang cấu hình trên HumanEval. (Tùy chọn mở rộng thêm sang MBPP+ 255 bài nếu muốn Gemini trên MBPP+ cũng là cấu hình chính hai lượt + tuần tự.)
  
  ──────
  Nhóm 3 — Ablation & thẩm định bổ sung cho RQ2 (tùy ngân sách & mức chặt mong muốn)
  
  [ ] [P2] Ablation kiểm soát phản hồi lượt hai với cùng ngân sách (HumanEval Qwen)
      • Scope: 157 bài / 1.454 PUT; chạy biến thể hai lượt không có phản hồi danh mục (cùng ngân sách 20 + 20 đầu vào, JSON tự do ở lượt hai) cho EP/BVA và DT để so trực tiếp với bản hai lượt có phản hồi.
      • Đóng lỗ hổng: Trả lời trực tiếp giới hạn đã nêu ở Mục 4.5.3 (Thesis___Template__Copy_/chapters/c4/c4_chapter.tex:367) và Thesis___Template__Copy_/chapters/conclusion.tex:21.                      
  [ ] [P3] Ablation bỏ từng tiêu chí trên đúng cấu hình tuần tự (HumanEval Qwen)                                                                                                                           
      • Scope: 2 run ControlFlow tuần tự riêng (một run chỉ nhận trace từ EP/BVA, một run chỉ nhận trace từ DT) trên 1.454 PUT.
      • Đóng lỗ hổng: Hiện Bảng 4.12 (Thesis___Template__Copy_/chapters/c4/c4_chapter.tex:325-355) phải thực hiện phép bỏ nhánh trên mốc sinh độc lập (174) thay vì cấu hình tuần tự chính (164).          
  [ ] [P3] Ablation tách riêng EP và BVA (HumanEval Qwen)
      • Scope: Chạy riêng EP và riêng BVA trên 157 bài / 1.454 PUT.
      • Đóng lỗ hổng: Hiện EP và BVA dùng chung một nhánh nên Mục 4.5.5 chưa tách riêng được đóng góp của EP so với BVA.
  [ ] [P3] Thẩm định miền đầu vào / đặc tả trên mẫu sai khác của MBPP+
      • Scope: Rà soát có kiểm soát (tương tự lượt rà 31 PUT trên HumanEval+ ở Mục 4.4.2) trên nhóm PUT ConceptTesting phát hiện riêng trên MBPP+ (150 PUT ngoài Naive LLM, hoặc các PUT ngoài MBPP+ sau   
      khi xong mục CPU #1).
      • Đóng lỗ hổng: Phân biệt rõ lỗi chức năng thật với đầu vào ngoài miền đặc tả trên MBPP+ (Thesis___Template__Copy_/chapters/c4/c4_chapter.tex:236).
  
  ──────