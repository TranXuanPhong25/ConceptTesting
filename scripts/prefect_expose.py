#!/usr/bin/env python3
"""Bật/tắt ngrok cho Prefect; không khởi chạy experiment."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import time
import urllib.request

STATE = Path.home() / '.local/state/concepttester-prefect-expose'
API = 'http://127.0.0.1:4040/api/tunnels'
TARGET = 'http://127.0.0.1:4200'


def tunnels():
    try:
        with urllib.request.urlopen(API, timeout=2) as response:
            return json.load(response)['tunnels']
    except OSError:
        return None


def prefect_tunnel(items):
    for item in items or []:
        if item.get('config', {}).get('addr', '').rstrip('/') == TARGET:
            return item
    return None


def token(pid):
    try:
        return Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def alive(record):
    return bool(record and token(record['pid']) == record['token'])


def load_record():
    try:
        return json.loads((STATE / 'process.json').read_text())
    except (OSError, ValueError):
        return None


def remember(pid):
    record = {'pid': pid, 'token': token(pid)}
    (STATE / 'process.json').write_text(json.dumps(record))
    return record


def adopt_existing():
    # Only adopt the exact single-tunnel command used in this workspace.
    for entry in Path('/proc').iterdir():
        if not entry.name.isdigit():
            continue
        try:
            args = (entry / 'cmdline').read_bytes().decode().rstrip('\0').split('\0')
            if (Path(args[0]).name == 'ngrok' and
                    args[1:] == ['http', TARGET, '--log=false']):
                return remember(int(entry.name))
        except (OSError, UnicodeError, IndexError):
            continue
    return None


def main(action):
    items = tunnels()
    tunnel = prefect_tunnel(items)
    record = load_record()
    if not alive(record) and tunnel:
        record = adopt_existing()
    if action == 'status':
        print('Prefect expose: ' + ('đang bật' if tunnel else 'đang tắt'))
        if tunnel:
            print(tunnel['public_url'])
        return
    if action == 'stop':
        if not alive(record):
            if tunnel:
                raise RuntimeError('Tunnel do process khác quản lý; không tự dừng process đó.')
            print('Prefect expose đã tắt.')
            return
        if items is None or len(items) != 1 or not tunnel:
            raise RuntimeError('Không xác nhận được tunnel riêng của Prefect; giữ nguyên process.')
        os.kill(record['pid'], signal.SIGTERM)
        for _ in range(50):
            if not alive(record) or tunnels() is None:
                break
            time.sleep(.1)
        else:
            raise RuntimeError('ngrok chưa dừng; kiểm tra lại status.')
        (STATE / 'process.json').unlink(missing_ok=True)
        print('Đã tắt expose; Prefect local vẫn chạy.')
        return
    if tunnel:
        print('Prefect expose đang bật:')
        print(tunnel['public_url'])
        return
    if items is not None or alive(record):
        raise RuntimeError('ngrok/cổng 4040 đang được dùng; không khởi chạy trùng agent.')
    with urllib.request.urlopen(TARGET + '/api/health', timeout=3) as response:
        if response.status != 200:
            raise RuntimeError('Prefect chưa sẵn sàng.')
    executable = shutil.which('ngrok') or str(Path.home() / '.local/bin/ngrok')
    subprocess.run([executable, 'config', 'check'], check=True, stdout=subprocess.DEVNULL)
    process = subprocess.Popen([executable, 'http', TARGET, '--log=false'],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, start_new_session=True)
    remember(process.pid)
    for _ in range(30):
        tunnel = prefect_tunnel(tunnels())
        if tunnel:
            print('Đã bật Prefect expose:')
            print(tunnel['public_url'])
            return
        if process.poll() is not None:
            break
        time.sleep(1)
    if process.poll() is None:
        process.terminate()
        process.wait(timeout=10)
    (STATE / 'process.json').unlink(missing_ok=True)
    raise RuntimeError('Không mở được tunnel. Kiểm tra authtoken, network hoặc giới hạn ngrok account.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['start', 'stop', 'status'])
    args = parser.parse_args()
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (STATE / 'lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            main(args.action)
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            parser.exit(1, f'Lỗi: {error}\n')
