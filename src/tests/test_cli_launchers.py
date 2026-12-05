"""Check CLI bookkeeping with worker subprocesses replaced by local fixtures."""
import json
from pathlib import Path
import subprocess

import pytest

from scripts import run_adapt_humaneval, run_flint_humaneval_puts


def test_adapt_writes_a_report_when_the_local_worker_fails(tmp_path, monkeypatch):
    def fail(command, **options):
        output = Path(command[-1])
        config = json.loads((output / 'config.json').read_text())
        assert config['task_numbers'] == [1]
        assert Path(command[1]).parent == output / 'runtime' == options['cwd']
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(run_adapt_humaneval.subprocess, 'run', fail)
    with pytest.raises(subprocess.CalledProcessError):
        run_adapt_humaneval.run(str(tmp_path), task_numbers=[1])
    output, = tmp_path.iterdir()
    assert json.loads((output / 'status.json').read_text()) == {'state': 'failed', 'evaluation': 'pending'}
    assert (output / 'REPORT.md').is_file()


def test_flint_reports_saved_counts_from_the_worker_output(tmp_path, monkeypatch):
    def generate(command, **options):
        assert 'src.benchmarks.PUT_generation' in command
        assert command[command.index('--puts-per-task') + 1] == '1'
        path = Path(command[command.index('--output') + 1])
        path.write_text(json.dumps({'tasks': [{'programs': [{}], 'base_pass': 1}]}))

    monkeypatch.setattr(run_flint_humaneval_puts.subprocess, 'run', generate)
    run_flint_humaneval_puts.run_flint(str(tmp_path), 1)
    output, = tmp_path.iterdir()
    status = json.loads((output / 'status.json').read_text())
    assert status['programs'] == status['tasks_saved'] == status['base_pass'] == 1
    assert (output / 'REPORT.md').is_file()
