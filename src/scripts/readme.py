"""Short README commands; edit the settings below instead of passing CLI flags."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
DATA_ROOT = ROOT / 'src/results/restored-thesis-20261206'
BUNDLE = ROOT / 'src/results/download_cache/concepttesting-results-20261206.zip'
BUNDLE_URL = ''
SOURCE_MAP = ROOT / 'src/scripts/thesis_sources.json'
RUNS = ROOT / 'src/results/runs'
COHORTS = ROOT / 'src/results/cohorts'

DEMO = {'dataset': 'he-py', 'task': 'HumanEval/0', 'backend': 'qwen',
        'model': 'qwen3.5-27b-awq', 'input_budget': 3}
DEMO_OUTPUT = RUNS / 'demo-he0'
PUT_GENERATION = {'dataset': 'he-py', 'backend': 'openrouter', 'model': 'deepseek/deepseek-v4-flash',
                  'puts_per_task': 9, 'seed': 20261030, 'timeout': 8}
PUT_OUTPUT = RUNS / 'put-generation-he/cohort.json'
PIPELINE = {'dataset': 'he-py', 'backend': 'openrouter', 'model': 'deepseek/deepseek-v4-flash'}
PIPELINE_OUTPUT = RUNS / 'vf3-cf-he'
PIPELINE_COHORT = None  # Set to PUT_OUTPUT to use the newly generated cohort.
RESCORE_SUITE = 'he_qwen_ct'
RESCORE_OUTPUT = RUNS / 'rescore-he-qwen'
DEEPSEEK = {'dataset': 'mbpp-py', 'suites': ['mbpp_glm_naive', 'mbpp_glm_ct'], 'workers': 4}
DEEPSEEK_OUTPUT = RUNS / 'deepseek-mbpp-evaluation'

TABLES = ('all', 'cohorts', 'overall', 'overlap', 'tools', 'passk', 'phases')
COMMANDS = (*TABLES, 'sources', 'download', 'demo', 'run_demo', 'replay_demo',
            'preview_puts', 'generate_puts',
            'prepare_pipeline', 'run_pipeline', 'replay_ct', 'prepare_rescore', 'rescore',
            'replay_rescore', 'prepare_deepseek', 'evaluate_deepseek', 'check_expected',
            'finalize_deepseek', 'package', 'package_tests', 'setup', 'setup_tools', 'test_smoke', 'test', 'lock')


def bundle_arguments():
    if BUNDLE.is_file():
        return ['--bundle', str(BUNDLE)]
    url = BUNDLE_URL or json.loads((ROOT / 'src/scripts/results_download.json').read_text()).get('url')
    if not url:
        raise ValueError('Đặt ZIP tại đường dẫn BUNDLE hoặc điền BUNDLE_URL ở đầu src/scripts/readme.py')
    return ['--url', url]


def commands(name):
    python = [sys.executable, '-m']
    if name in TABLES or name == 'sources':
        args = ['--sources', str(SOURCE_MAP)]
        if name == 'sources':
            args += ['--list-sources']
        else:
            args += ['--data-root', str(DATA_ROOT), '--table', name]
            if name == 'all':
                stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
                args += ['--output', str(RUNS / ('thesis-tables-' + stamp))]
            else:
                args += ['--json']
        return [[*python, 'src.scripts.reproduce_thesis', *args]]
    if name == 'download':
        return [[*python, 'src.scripts.download_results', *bundle_arguments(), '--output', str(DATA_ROOT),
                 '--cohorts-output', str(COHORTS)]]
    if name in ('preview_puts', 'generate_puts'):
        from src.benchmarks.datasets import DatasetLoader

        if name == 'generate_puts' and PUT_OUTPUT.exists():
            raise ValueError('PUT_OUTPUT đã tồn tại; chọn output mới để không ghi đè cohort')
        count = len(DatasetLoader(PUT_GENERATION['dataset']).load_tasks())
        return [[*python, 'src.scripts.generate_puts', '--datatype', PUT_GENERATION['dataset'],
                 '--mode', 'dry-run' if name == 'preview_puts' else 'fresh', '--num-tasks', str(count),
                 '--puts-per-task', str(PUT_GENERATION['puts_per_task']),
                 '--model-backend', PUT_GENERATION['backend'], '--model-name', PUT_GENERATION['model'],
                 '--seed', str(PUT_GENERATION['seed']), '--timeout', str(PUT_GENERATION['timeout']),
                 '--output', str(PUT_OUTPUT)]]
    if name in ('prepare_deepseek', 'evaluate_deepseek', 'finalize_deepseek'):
        args = ['--dataset', DEEPSEEK['dataset'], '--suites', *DEEPSEEK['suites'],
                '--data-root', str(DATA_ROOT), '--source-map', str(SOURCE_MAP),
                '--output', str(DEEPSEEK_OUTPUT), '--workers', str(DEEPSEEK['workers'])]
        if not (DEEPSEEK_OUTPUT / 'plan.json').is_file():
            args += bundle_arguments()
        if name == 'prepare_deepseek':
            args += ['--prepare-only']
        elif name == 'finalize_deepseek':
            args += ['--finalize-saved']
        return [[*python, 'src.scripts.evaluate_deepseek_from_drive', *args]]
    if name == 'replay_ct':
        sources = json.loads(SOURCE_MAP.read_text())
        return [[*python, 'src.modular.run', '--mode', 'replay', '--artifacts',
                 str(DATA_ROOT / run['directory'])] for run in sources['suites']['he_qwen_ct']['runs']]
    if name == 'run_demo' and DEMO_OUTPUT.exists():
        raise ValueError('DEMO_OUTPUT đã tồn tại; chọn output mới trước khi chạy model')
    if name == 'setup_tools':
        steps = [['uv', 'sync', '--locked', '--python', '3.11', '--extra', 'test', '--extra', 'vertex']]
        tool_python = ROOT / '.venv_pynguin/bin/python'
        if not tool_python.is_file():
            steps.append(['uv', 'venv', '--python', '3.11', str(ROOT / '.venv_pynguin')])
        return [*steps, ['uv', 'pip', 'install', '--python', str(tool_python), '-r', 'src/pynguin-requirements.txt']]
    presets = {
        'package_tests': [[*python, 'src.scripts.package_tests']],
        'demo': [[*python, 'src.modular.run', '--mode', 'replay', '--artifacts',
                  str(DATA_ROOT / 'src/results/plain-full164/run')]],
        'run_demo': [[*python, 'src.modular.run', '--mode', 'run', '--dataset', DEMO['dataset'],
                      '--cohort', str(COHORTS / ('he_qwen.json' if DEMO['dataset'] == 'he-py' else 'mbpp_qwen.json')),
                      '--task-ids', DEMO['task'], '--arms', 'plain', '--input-budget', str(DEMO['input_budget']),
                      '--model-backend', DEMO['backend'], '--model-name', DEMO['model'], '--artifacts', str(DEMO_OUTPUT)]],
        'replay_demo': [[*python, 'src.modular.run', '--mode', 'replay', '--artifacts', str(DEMO_OUTPUT)]],
        'prepare_pipeline': [[*python, 'src.benchmarks.vf3_control_flow', str(PIPELINE_OUTPUT), '--prepare',
                              '--dataset', PIPELINE['dataset'], '--model-backend', PIPELINE['backend'],
                              '--model-name', PIPELINE['model'], '--cohort',
                              str(PIPELINE_COHORT if PIPELINE_COHORT is not None else
                                  COHORTS / ('he_qwen.json' if PIPELINE['dataset'] == 'he-py' else 'mbpp_qwen.json'))]],
        'run_pipeline': [[*python, 'src.benchmarks.vf3_control_flow', str(PIPELINE_OUTPUT)]],
        'prepare_rescore': [[*python, 'src.scripts.rescore_thesis', str(RESCORE_OUTPUT), '--prepare',
                             '--suite', RESCORE_SUITE, '--data-root', str(DATA_ROOT), '--sources', str(SOURCE_MAP)]],
        'rescore': [[*python, 'src.scripts.rescore_thesis', str(RESCORE_OUTPUT)]],
        'replay_rescore': [[*python, 'src.modular.run', '--mode', 'replay', '--artifacts', str(RESCORE_OUTPUT / 'evaluation')]],
        'check_expected': [[*python, 'src.scripts.cross_evaluate_saved', str(DEEPSEEK_OUTPUT / 'evaluation'), '--check-expected']],
        'package': [[*python, 'src.scripts.prepare_results_upload', '--output', str(RUNS / ('results-upload-' +
                    datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')))]],
        'setup': [['uv', 'sync', '--locked', '--python', '3.11', '--extra', 'test']],
        'test_smoke': [[*python, 'pytest', '-q',
                       'src/modular/tests/test_input_type_admission.py::test_wrong_declared_types_never_reach_reference_oracle',
                       'src/modular/tests/test_control_flow.py::test_native_trace_preserves_source_and_checks_domain',
                       'src/tests/test_runtime_safety.py::test_random_base_inputs_and_signature_binding_are_reproducible']],
        'test': [[*python, 'pytest', '-q']],
        'lock': [['uv', 'lock'], ['uv', 'export', '--locked', '--no-hashes', '--no-annotate',
                                 '--no-emit-project', '--output-file', 'src/runtime/requirements.txt']],
    }
    return presets[name]


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=COMMANDS)
    name = parser.parse_args(arguments).command
    try:
        for command in commands(name):
            subprocess.run(command, cwd=ROOT, check=True)
    except (OSError, ValueError) as error:
        parser.exit(1, f'{error}\n')
    except subprocess.CalledProcessError as error:
        return error.returncode
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
