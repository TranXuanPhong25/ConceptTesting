"""Stop the five transferred DeepSeek jobs and restart in a separate Python 3.11 venv."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import time

ROOT = Path(__file__).resolve().parents[2]
OUTPUTS = (
    'deepseek-mbpp-contract-full-glm',
    'deepseek-mbpp-contract-full-qwen',
    'deepseek-mbpp-contract-cf-only-glm',
    'deepseek-he-tools-glm',
    'deepseek-mbpp-tools-contract-qwen-glm',
)


def restart_script(source, python, *, keep_full_glm=False):
    source = re.sub(r'^tar -xzf "\$package_dir/unpacked/mbpp-remaining-transfer/mbpp-(?:full-qwen|cf-only-glm)-transfer.tar.gz"[^\n]*\n',
                    '', source, flags=re.MULTILINE)
    for name in ('full-qwen', 'cf-only-glm'):
        source = source.replace(f'$package_dir/unpacked/mbpp-{name}-transfer"',
                                f'$package_dir/unpacked/mbpp-remaining-transfer/mbpp-{name}-transfer"')
    source, count = re.subn(r'^python3? -m src\.scripts\.evaluate_deepseek_from_drive',
                           f'"{python}" -m src.scripts.evaluate_deepseek_from_drive', source, flags=re.MULTILINE)
    if count != 5:
        raise ValueError(f'Expected five evaluator commands, found {count}')
    source = source.replace(' --finalize-saved', '')
    source = source.replace('$package_dir/logs', '$package_dir/logs-py311')
    source = source.replace('%s/logs/', '%s/logs-py311/')
    source = source.replace('$package_dir/native-locks', '$package_dir/native-locks-py311')
    for name in OUTPUTS:
        source, count = re.subn(r'(--output src/results/)' + re.escape(name) + r'(?=\s)',
                               r'\g<1>' + name + '-py311', source)
        if count != 1:
            raise ValueError(f'Expected one output for {name}, found {count}')
    if keep_full_glm:
        start = source.index(f'"{python}" -m src.scripts.evaluate_deepseek_from_drive')
        end = source.index('\np1=$!', start) + len('\np1=$!\n')
        source = source[:start] + source[end:]
        source = source.replace("for item in 'full-glm:'\"$p1\" ", 'for item in ')
        source = source.replace('Launched five DeepSeek evaluations', 'Launched four DeepSeek evaluations')
    return source


def evaluator_output(args, cwd):
    try:
        index = args.index('-m')
        module = args[index + 1]
        if module == 'src.scripts.evaluate_deepseek_from_drive':
            value = args[args.index('--output') + 1]
        elif module == 'src.scripts.cross_evaluate_saved':
            value = args[index + 2]
        else:
            return None
        return (cwd / value).resolve()
    except (ValueError, IndexError):
        return None


def processes_for(outputs):
    targets = outputs | {p / 'evaluation' for p in outputs}
    selected = []
    for process in Path('/proc').iterdir():
        if not process.name.isdigit():
            continue
        try:
            if process.stat().st_uid != os.getuid():
                continue
            command = process.joinpath('cmdline').read_bytes()
            args = [x.decode(errors='replace') for x in command.split(b'\0') if x]
            if evaluator_output(args, process.joinpath('cwd').resolve()) in targets:
                selected.append((int(process.name), command))
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue
    return selected


def stop_old_jobs(*, keep_full_glm=False):
    old = {ROOT / 'src/results' / name for name in OUTPUTS}
    # Includes the standalone 3.11 command suggested before this coordinated restart.
    old.add(ROOT / 'src/results/deepseek-full-glm-py311')
    if keep_full_glm:
        old.discard(ROOT / 'src/results/deepseek-mbpp-contract-full-glm')
        old.discard(ROOT / 'src/results/deepseek-full-glm-py311')
    selected = processes_for(old)
    for pid, command in selected:
        try:
            if Path(f'/proc/{pid}/cmdline').read_bytes() == command:
                os.kill(pid, signal.SIGTERM)
                print(f'Đã gửi SIGTERM cho evaluator cũ PID {pid}.', flush=True)
        except (ProcessLookupError, FileNotFoundError):
            pass

    def alive(pid, command):
        try:
            return Path(f'/proc/{pid}/cmdline').read_bytes() == command
        except FileNotFoundError:
            return False

    deadline = time.monotonic() + 15
    while any(alive(pid, command) for pid, command in selected):
        if time.monotonic() > deadline:
            raise RuntimeError('Evaluator cũ chưa dừng; chưa launch run mới. Kiểm tra PID phía trên.')
        time.sleep(0.2)
    for folder in old:
        for status in (folder / 'status.json', folder / 'evaluation/status.json'):
            if not status.is_file():
                continue
            data = json.loads(status.read_text())
            if data.get('state') in ('running', 'waiting_native_lock'):
                data.update(state='interrupted', stop_reason='User requested restart with isolated Python 3.11',
                            updated_utc=time.time())
                temporary = status.with_suffix('.restart.tmp')
                temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
                temporary.replace(status)
    return [pid for pid, _ in selected]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--package-dir', type=Path, default=Path('deepseek-all-parallel'))
    parser.add_argument('--keep-full-glm', action='store_true',
                        help='Keep the already restarted Full GLM job; restart only the other four in another venv')
    args = parser.parse_args()
    package = args.package_dir.resolve()
    original = package / 'run_parallel.sh'
    environment = ROOT / ('.venv311-parallel' if args.keep_full_glm else '.venv311')
    python = environment / 'bin/python'
    content = restart_script(original.read_text(), python, keep_full_glm=args.keep_full_glm)
    if not shutil.which('uv'):
        raise RuntimeError('uv is required to install the separate Python 3.11 environment')
    for name in ('mbpp-full-glm-transfer.tar.gz', 'mbpp-remaining-transfer.tar.gz', 'tool-deepseek-transfer.tar.gz'):
        if not (package / name).is_file():
            raise FileNotFoundError(package / name)
    names = OUTPUTS[1:] if args.keep_full_glm else OUTPUTS
    new_outputs = {ROOT / 'src/results' / (name + '-py311') for name in names}
    if processes_for(new_outputs):
        raise RuntimeError('Các evaluation Python 3.11 đang chạy; không thay venv hoặc launch trùng.')
    # Prepare the new environment before stopping working jobs, without replacing .venv.
    subprocess.run(['uv', 'sync', '--frozen', '--python', '3.11'], cwd=ROOT,
                   env={**os.environ, 'UV_PROJECT_ENVIRONMENT': str(environment)}, check=True)
    # The existing HumanEval find_zero comparator imports this pinned dependency.
    subprocess.run(['uv', 'pip', 'install', '--python', str(python), 'evalplus==0.3.1'], check=True)
    subprocess.run([str(python), '-c', 'import sys,tqdm,numpy,evalplus; assert sys.version_info[:2] == (3,11)'], check=True)
    version = subprocess.check_output([str(python), '--version'], text=True).strip()
    script = package / 'run_parallel_py311.sh'
    script.write_text(content)
    subprocess.run(['bash', '-n', str(script)], check=True)
    stopped = stop_old_jobs(keep_full_glm=args.keep_full_glm)
    receipt = {'stopped_pids': stopped, 'old_checkpoints_kept': True, 'python': str(python), 'python_version': version,
               'kept_full_glm': args.keep_full_glm,
               'new_outputs': [str(ROOT / 'src/results' / (name + '-py311')) for name in names],
               'script': str(script), 'updated_utc': time.time()}
    (package / 'restart_py311_receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
    print(f'Đã dừng run cũ, giữ checkpoint. Khởi chạy {len(names)} evaluation Python 3.11, mỗi job 1 worker.', flush=True)
    os.chdir(ROOT)
    os.execvp('bash', ['bash', str(script)])


if __name__ == '__main__':
    main()
