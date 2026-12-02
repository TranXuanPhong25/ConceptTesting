# Dữ liệu thực nghiệm

[Naive LLM trên HumanEval Full164](plain-full164/README.md) gồm bộ PUT, đầu vào đã sinh, kết quả oracle, checkpoint chấm và hướng dẫn tính lại các số dùng trong khóa luận.

Hai cohort **4x4Strat** chứa mã PUT và verdict của base tests. Kết quả bộ test tăng cường EvalPlus còn pending.

| Cohort | Task | Tổng PUT | Pass base tests | Bộ base test |
|---|---:|---:|---:|---|
| [HumanEval+](4x4Strat/cohort_he-py.json) | 164 | 1.450 | 1.345 | HumanEval gốc |
| [MBPP+](4x4Strat/cohort_mbpp-py.json) | 378 | 3.279 | 2.561 | MBPP+ v0.2.0 public tests |

[Flint 4x4Strat trên HumanEval+](4x4Strat/cohort_flint_he-py.json) có 1.476 PUT trên 164/164 task. Base tests và EvalPlus còn pending.
