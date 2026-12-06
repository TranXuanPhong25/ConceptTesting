"""Change only concurrency in an inactive frozen evaluation, keeping its checkpoints."""
import argparse
import fcntl
from pathlib import Path
import shutil
import time

from src.runtime.artifacts import read, save
from src.scripts.download_results import sha256


def change(output, workers):
    if not 1 <= workers <= 32:
        raise ValueError('workers must be between 1 and 32')
    output = Path(output).resolve()
    with output.with_name(output.name + '.lock').open('a+') as outer, (output / 'evaluation/.run.lock').open('a+') as inner:
        for handle in (outer, inner):
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        plan = read(output / 'plan.json')
        config_path = output / 'evaluation/config_snapshot.json'
        config = read(config_path)
        for rel, expected in {**plan['evaluation_files_sha256'], **read(output / 'runtime_sources.json')}.items():
            if sha256(output / rel) != expected:
                raise ValueError(f'Frozen file changed: {rel}')
        if config['evaluation_workers'] != plan['evaluation_workers']:
            raise ValueError('Config and plan worker counts differ')
        previous = plan['evaluation_workers']
        if previous == workers:
            print(f'Already configured for {workers} workers; checkpoints unchanged.')
            return
        backup = output / f'worker_change_{previous}_to_{workers}_{time.time_ns()}'
        backup.mkdir()
        shutil.copy2(output / 'plan.json', backup / 'plan.json')
        shutil.copy2(config_path, backup / 'config_snapshot.json')
        config['evaluation_workers'] = workers
        save(config_path, config)
        plan['evaluation_workers'] = workers
        plan['evaluation_files_sha256']['evaluation/config_snapshot.json'] = sha256(config_path)
        save(output / 'plan.json', plan)
        save(backup / 'receipt.json', {'previous_workers': previous, 'workers': workers,
             'checkpoint_results_kept': len(list((output / 'evaluation/tasks').glob('*/result.json'))),
             'timeout_seconds': config['timeout_seconds'], 'scorer': config['scorer'],
             'runtime_inputs_expected_unchanged': True, 'new_native_calls': 0, 'new_model_calls': 0})
        print(f'Workers {previous} → {workers}; checkpoints kept. Backup: {backup}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--workers', type=int, required=True)
    args = parser.parse_args()
    change(args.output, args.workers)
