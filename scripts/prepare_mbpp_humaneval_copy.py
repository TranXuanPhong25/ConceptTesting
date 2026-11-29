"""Inspect pinned MBPP+ and copy a subset the size of HumanEval."""

import argparse
import ast
import csv
import gzip
import json
import random
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

from final.src.benchmarks.datasets import MBPP_PATH, ROOT, dataset_sha256, load_humaneval, load_mbpp


OVERLAPS = Path(__file__).with_name("mbpp_humaneval_overlap.tsv")
HUMANEVAL_PATH = ROOT / "data/humaneval.jsonl"
SEED = 314159
BRANCHES = (ast.If, ast.IfExp, ast.Match, ast.ExceptHandler)
LOOPS = (ast.For, ast.AsyncFor, ast.While)


def profile(task):
    source = task["canonical_solution"]
    if task["task_id"].startswith("HumanEval/"):
        source = task["prompt"] + source
    tree = ast.parse(source)
    nodes = list(ast.walk(tree))
    entry = next(node for node in tree.body
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and node.name == task["entry_point"])
    args = entry.args
    params = args.posonlyargs + args.args + args.kwonlyargs
    docstrings = {
        node.body[0] for node in nodes
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        and ast.get_docstring(node) is not None
    }
    result = {
        "task_id": task["task_id"],
        "entry_point": entry.name,
        "parameters": len(params),
        "annotated_input": any(arg.annotation is not None for arg in params),
        "statements": sum(isinstance(node, ast.stmt) and node not in docstrings for node in nodes),
        "branches": sum(isinstance(node, BRANCHES) for node in nodes)
        + sum(len(node.ifs) for node in nodes if isinstance(node, ast.comprehension)),
        "loops": sum(isinstance(node, LOOPS) for node in nodes),
        "comprehensions": sum(isinstance(node, ast.comprehension) for node in nodes),
        "asserts": sum(isinstance(node, ast.Assert) for node in ast.walk(ast.parse(task["test"]))),
    }
    return result


def stratum(row):
    return min(row["parameters"], 3), min(row["branches"] + row["loops"] + row["comprehensions"], 2)


def sample(eligible, size, seed):
    if not 0 < size <= len(eligible):
        raise ValueError("HumanEval size must fit in the eligible MBPP+ pool")
    groups = defaultdict(list)
    for row in eligible:
        groups[stratum(row)].append(row["task_id"])
    quotas = {key: divmod(size * len(ids), len(eligible)) for key, ids in groups.items()}
    remainder = size - sum(quota for quota, _ in quotas.values())
    extra = set(sorted(quotas, key=lambda key: (-quotas[key][1], key))[:remainder])
    rng = random.Random(seed)
    return {
        task_id
        for key, ids in sorted(groups.items())
        for task_id in rng.sample(ids, quotas[key][0] + (key in extra))
    }


def report(cohorts, overlaps, seed):
    checks = [
        (f"Số tham số cố định {label}", lambda row, arity=arity: min(row["parameters"], 3) == arity)
        for arity, label in enumerate(("0", "1", "2", "≥3"))
    ] + [
        ("Có annotation input", lambda row: row["annotated_input"]),
        ("Có nhánh tường minh hoặc điều kiện trong comprehension", lambda row: row["branches"] > 0),
        ("Có vòng lặp tường minh", lambda row: row["loops"] > 0),
        ("Có comprehension hoặc generator expression", lambda row: row["comprehensions"] > 0),
        ("Không có nhánh, loop hay comprehension theo AST", lambda row: stratum(row)[1] == 0),
    ]
    size = len(cohorts["Bản sao"])
    lines = [
        "# MBPP+ đối chiếu HumanEval",
        "",
        f"Bản sao có **{size} task**, bằng số task HumanEval. Đã loại **{len(overlaps)}/{len(cohorts['MBPP+'])} task MBPP+** do trùng hoặc gần về bài toán.",
        "Kết quả dựa trên rà soát đặc tả và phân tích AST. Số task bằng nhau, còn độ khó runtime và độ phủ test chưa được đo.",
        "",
        "Phạm vi là MBPP+ v0.2.0 mà loader hiện dùng. MBPP gốc trong repo có 974 task, với 500 task thuộc test split.",
        "Giữ nguyên dòng dữ liệu nguồn của từng task được chọn, gồm ID, prompt, reference và full test harness.",
        "",
        "## Đặc điểm task",
        "",
        "| Chỉ số | " + " | ".join(cohorts) + " |",
        "| --- |" + " ---: |" * len(cohorts),
        "| Số task | " + " | ".join(str(len(rows)) for rows in cohorts.values()) + " |",
    ]
    for label, check in checks:
        lines.append(f"| {label} | " + " | ".join(
            f"{sum(check(row) for row in rows)}/{len(rows)}" for rows in cohorts.values()) + " |")
    for label, field in [("Statements trong source, median/task", "statements"),
                         ("Assert trong base test, median/task", "asserts")]:
        lines.append(f"| {label} | " + " | ".join(
            str(median(row[field] for row in rows)) for rows in cohorts.values()) + " |")
    lines.extend([
        "",
        "Tham số cố định gồm positional và keyword-only. Annotation input tính theo ít nhất một tham số có annotation. Statements tính cả imports và helpers, bỏ docstring.",
        "Các chỉ số AST có thể cùng xuất hiện trong một task. Base test của MBPP+ gồm setup và test_list, còn HumanEval dùng harness gốc.",
        "",
        "## Lọc và lấy mẫu",
        "",
        "Rà từng prompt MBPP+ với danh mục HumanEval, đối chiếu reference và base test ở các cặp gần.",
        "Loại task cùng mục tiêu hoặc cùng phép biến đổi chính dù khác kiểu output, thêm một bước đơn giản hoặc giới hạn domain.",
        "Ví dụ giữ MBPP/224 (đếm bit 1) vì HumanEval/116 dùng nó làm khóa sort, và MBPP/721 vì bài toán đường đi khác HumanEval/129 về bước đi, đích và hàm mục tiêu.",
        f"Chia nhóm theo số tham số (0, 1, 2, ≥3) và số cấu trúc AST gồm nhánh, loop, comprehension (0, 1, ≥2). Phân quota theo tỷ lệ MBPP+ sau lọc, ưu tiên phần dư lớn nhất, rồi lấy mẫu trong từng nhóm với seed `{seed}`.",
        "",
        "| Tham số | Cấu trúc AST | Task sau lọc | Task trong bản sao |",
        "| ---: | ---: | ---: | ---: |",
    ])
    available = Counter(map(stratum, cohorts["MBPP+ sau lọc"]))
    selected = Counter(map(stratum, cohorts["Bản sao"]))
    for (arity, flow), count in sorted(available.items()):
        lines.append(f"| {('0', '1', '2', '≥3')[arity]} | {('0', '1', '≥2')[flow]} | {count} | {selected[arity, flow]} |")
    lines.extend(["", "### Các task bị loại", "", "| MBPP+ | HumanEval | Lý do |", "| --- | --- | --- |"])
    for mbpp, (he, reason) in overlaps.items():
        lines.append(f"| {mbpp} | {', '.join(he)} | {reason} |")
    lines.extend(["", "### Tạo lại bản sao", "", "```bash",
                  f"python -m scripts.prepare_mbpp_humaneval_copy --seed {seed} --output final/out/mbpp_humaneval_copy_new",
                  "```", "",
                  "`selection.json` lưu `task_numbers` cho adapter benchmark, `task_ids` cho PUT generation và SHA-256 của nguồn.",
                  "`task_profiles.csv` ghi số liệu của cả hai benchmark theo task cùng trạng thái chọn hoặc lý do loại.", ""])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="New output directory")
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args()
    with OVERLAPS.open(encoding="utf-8", newline="") as handle:
        reviewed = list(csv.DictReader(handle, delimiter="\t"))
    overlaps = {
        f"MBPP/{row['mbpp']}": ([f"HumanEval/{n}" for n in row["humaneval"].split(",")], row["reason"])
        for row in reviewed
    }
    mbpp = list(map(profile, load_mbpp()))
    human = list(map(profile, load_humaneval()))
    mbpp_ids = {row["task_id"] for row in mbpp}
    human_ids = {row["task_id"] for row in human}
    if (len(mbpp_ids) != len(mbpp) or len(human_ids) != len(human)
            or len(overlaps) != len(reviewed) or not overlaps.keys() <= mbpp_ids
            or any(not set(ids) <= human_ids or not reason for ids, reason in overlaps.values())):
        raise ValueError("Duplicate task IDs or invalid overlap mapping")
    eligible = [row for row in mbpp if row["task_id"] not in overlaps]
    selected = sample(eligible, len(human), args.seed)
    copied = [row for row in eligible if row["task_id"] in selected]
    assert len(copied) == len(human) and selected.isdisjoint(overlaps)
    with gzip.open(MBPP_PATH, "rt", encoding="utf-8", newline="") as handle:
        raw = {f"MBPP/{json.loads(line)['task_id']}": line for line in handle if line.strip()}
    ids = [row["task_id"] for row in copied]
    cohorts = {"MBPP+": mbpp, "MBPP+ sau lọc": eligible, "Bản sao": copied, "HumanEval": human}
    try:
        args.output.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        parser.error(f"Output already exists: {args.output}")
    with (args.output / "mbppplus.jsonl").open("w", encoding="utf-8", newline="") as handle:
        handle.writelines(raw[task_id] for task_id in ids)
    (args.output / "selection.json").write_text(json.dumps({
        "task_ids": ids,
        "task_numbers": [int(task_id.split("/")[1]) for task_id in ids],
        "seed": args.seed,
        "sha256": {path.name: dataset_sha256(path) for path in (MBPP_PATH, HUMANEVAL_PATH, OVERLAPS)},
    }, indent=2) + "\n", encoding="utf-8")
    with (args.output / "task_profiles.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=[*mbpp[0], "status", "overlaps_with", "reason"])
        writer.writeheader()
        for row in mbpp + human:
            task_id = row["task_id"]
            he, reason = overlaps.get(task_id, ([], ""))
            if task_id in human_ids:
                status = "comparison"
            elif task_id in overlaps:
                status = "overlap"
            else:
                status = "selected" if task_id in selected else "eligible"
            writer.writerow({**row, "status": status, "overlaps_with": ", ".join(he), "reason": reason})
    (args.output / "REPORT.md").write_text(report(cohorts, overlaps, args.seed), encoding="utf-8")


if __name__ == "__main__":
    main()
