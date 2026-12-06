"""Disable obligation membership measurement while retaining concepts and CFG trace feedback."""
import fcntl
import json
from pathlib import Path
import shutil
import sys

from final.src.benchmarks import normal_ablation as normal
from final.src.models.core_model import ModelResponse
from final.src.modular.calls import RecordedModelCalls
from final.src.modular.spec_obligation.evidence import Evidence
from final.src.runtime.artifacts import save

VARIANT = 'cf_concept_no_predicate'


def unmeasured_scenario(self, obligation, call, observation=None, *, base=False):
    return None, 'predicate_measurement_disabled'


class PairedCalls(RecordedModelCalls):
    def __init__(self, model, artifacts):
        super().__init__(model, artifacts)
        self.config = normal.read(artifacts.directory.parent / 'config_snapshot.json')

    def complete(self, task_number, call_name, messages, **kwargs):
        source_task = Path(self.config['paired_source']) / f'tasks/{task_number}'
        source = source_task / 'calls' / call_name
        request = {'messages': messages, **kwargs}
        if request.get('response_format') is None:
            request.pop('response_format', None)
        reused = source.exists() and normal.read(source / 'request.json') == request
        if call_name.endswith(('_propose', '_propose_retry')):
            assert reused, f'Paired proposal mismatch: task {task_number}, {call_name}'
        if reused:
            target = self.artifacts.path(f'tasks/{task_number}/calls/{call_name}')
            if not target.exists():
                shutil.copytree(source, target)
            response = ModelResponse(**normal.read(target / 'response.json'))
        else:
            response = super().complete(task_number, call_name, messages, **kwargs)
        self.artifacts.write(f'tasks/{task_number}/reuse/{call_name}.json', {
            'reused': reused, 'source': str(source) if reused else None,
            'new_model_call': not reused,
        })
        return response


def run(output, config, profile):
    source = Path(config['paired_source'])
    for task in (source / 'tasks').iterdir():
        if not task.is_dir():
            continue
        for name in ('prior', 'traces'):
            original = task / normal.CF / name
            target = output / VARIANT / 'tasks' / task.name / normal.CF / name
            if original.exists() and not target.exists():
                shutil.copytree(original, target)
    Evidence.scenario = unmeasured_scenario
    normal.RecordedModelCalls = PairedCalls
    normal.VARIANTS = ((VARIANT, normal.CF),)
    normal.run(output, config, profile)


if __name__ == '__main__':
    output, profile = map(Path, sys.argv[1:])
    with (output / '.worker.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            run(output, normal.read(output / 'config_snapshot.json'), profile)
        except BaseException as error:
            status = normal.read(output / 'status.json') if (output / 'status.json').exists() else {}
            save(output / 'status.json', {**status, 'state': 'failed', 'error_type': type(error).__name__})
            raise
