# Naive20 MBPP+ có contract → DeepSeek

Hai file JSON trong thư mục này đi kèm ZIP
`mbpp-contract-naive20-qwen-glm-deepseek-20261205.zip` (6.268.676 byte).
Chúng chỉ áp dụng cho hai suite Naive20 Qwen/GLM có contract, không phải bundle
lịch sử 672 MB hoặc full ConceptTesting/ablation.

Từ root repo đã cài dependency và Bubblewrap trên Linux:

```bash
python -m src.scripts.evaluate_deepseek_from_drive \
  --index mbpp-transfer/results_download.json \
  --source-map mbpp-transfer/thesis_sources.json \
  --dataset mbpp-py --suites mbpp_qwen_naive mbpp_glm_naive \
  --data-root restored-mbpp-contract \
  --output src/results/deepseek-mbpp-contract-naive20 --workers 4
```

Dán link Google Drive của ZIP khi được hỏi, hoặc thêm `--url 'LINK_DRIVE'`.
Checksum phải khớp `results_download.json`. Thêm `--prepare-only` để tải/freeze
mà chưa chạy oracle hoặc PUT. Resume bằng đúng lệnh và output cũ.

Runtime hiện hành tái kiểm contract; `atol` và special comparator MBPP chưa
khớp hoàn toàn EvalPlus. Không gọi model hoặc sinh lại input/PUT.
