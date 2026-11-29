# Dữ liệu thực nghiệm

[Naive LLM trên HumanEval Full164](plain-full164/README.md) gồm bộ PUT, đầu vào đã sinh, kết quả oracle, checkpoint chấm và hướng dẫn tính lại các số dùng trong khóa luận.

Hai cohort **4x4Strat** chứa mã PUT và verdict của base tests. Kết quả bộ test tăng cường EvalPlus còn pending.

| Cohort | Task | Tổng PUT | Pass base tests | Run Prefect |
|---|---:|---:|---:|---|
| [HumanEval+](4x4Strat/cohort_he-py.json) | 164 | 1.450 | 1.345 | [HumanEval gốc](http://127.0.0.1:4200/runs/flow-run/04f39509-70cd-492a-a582-4b2f8648df1b) |
| [MBPP+](4x4Strat/cohort_mbpp-py.json) | 378 | 3.279 | 2.561 | [MBPP+ v0.2.0 public tests](http://127.0.0.1:4200/runs/flow-run/5372d4bf-1a2c-48b9-926a-e000c0916beb) |

[Flint 4x4Strat trên HumanEval+](4x4Strat/cohort_flint_he-py.json) có 1.476 PUT trên 164/164 task. Base tests và EvalPlus còn pending. [Run Prefect](http://127.0.0.1:4200/runs/flow-run/1fd5d35a-0dd3-45fe-b92b-91447de8c0da).
