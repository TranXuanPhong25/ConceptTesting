"""Prepare the authorized MBPP+ original-CF run without model or benchmark calls."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / 'final/out/gemini_mbppplus_cf_v1_20261117_160807'
ORIGINAL = ROOT / 'final/out/gemini_cf_scenario_resume_20261114/variants/original_cf/runtime'
BASELINE = ROOT / 'final/out/adapters_e048b188-0b00-4863-bfc8-eb2fdcde73d1'


def read(path):
    return json.loads(path.read_text())


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def edit(path, old, new):
    text = path.read_text()
    assert old in text, (path, old)
    path.chmod(0o644)
    path.write_text(text.replace(old, new))


def prepare(output):
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    shutil.copytree(TEMPLATE / 'runtime', output / 'runtime')
    runtime = output / 'runtime'
    # Reuse the MBPP bridge/evaluator, but run the exact original CF, not obligation V1.
    algorithm = ['final/src/modular/arms/control_flow.py',
                 'final/src/modular/control_flow/prompts.py',
                 'final/src/modular/control_flow/schema.py',
                 'final/src/modular/control_flow/analysis.py']
    for name in algorithm:
        target = runtime / name
        target.chmod(0o644)
        shutil.copyfile(ORIGINAL / name, target)
    for name in ('config_snapshot.json', 'tasks_snapshot.json', 'cohort.json', 'source_records.json'):
        shutil.copyfile(TEMPLATE / name, output / name)
    config = read(output / 'config_snapshot.json')
    config['arms'] = ['control_flow']
    save(output / 'config_snapshot.json', config)
    tasks = read(output / 'tasks_snapshot.json')
    population = {row['task_id']: row for path in BASELINE.glob('tasks/*/result.json')
                  if not (row := read(path)).get('skip')}
    assert {task['task_id'] for task in tasks} == set(population)
    assert len(tasks) == 255 and sum(row['base_pass'] for row in population.values()) == 2140
    for task in tasks:
        number = task['task_id'].split('/')[1]
        shutil.copytree(BASELINE / f'tasks/{number}/base', output / f'tasks/{number}/base')
    save(output / 'launch_plan.json', {'runtime': str(runtime), 'workspace': str(ROOT), 'dataset': 'mbpp',
        'baseline_directory': str(BASELINE), 'baseline_flow_run_id': 'e048b188-0b00-4863-bfc8-eb2fdcde73d1'})
    save(output / 'provenance.json', {'source_directory': str(ORIGINAL), 'bridge_source_directory': str(TEMPLATE),
        'baseline_directory': str(BASELINE), 'output_directory': str(output), 'config': config,
        'authorization': 'User2026-11-18: cho chạy Gemini với CF gốc; scope MBPP+ cùng baseline',
        'expected_tasks': 255, 'expected_base_pass_PUTs': 2140, 'logical_call_cap': 510,
        'physical_attempt_cap': 1530, 'selected_input_cap': 5100, 'imported_responses': 0,
        'algorithm': 'coverage-concept-discovery-v1; original frozen CF, no obligations/engine/construction',
        'algorithm_sha256': {name: hashlib.sha256((runtime / name).read_bytes()).hexdigest() for name in algorithm}})
    pipeline = runtime / 'final/src/benchmarks/pipeline.py'
    edit(pipeline, 'control_flow_obligation_v1', 'control_flow')
    bridge = runtime / 'final/src/benchmarks/legacy_cf_v1.py'
    edit(bridge, 'from final.src.modular.arms.spec_obligation import ControlFlowObligationArm',
         'from final.src.modular.arms.control_flow import ControlFlowArm')
    edit(bridge, 'from final.src.modular.spec_obligation import evidence as evidence_module',
         'from final.src.modular.arms import control_flow as evidence_module')
    edit(bridge, 'ControlFlowObligationArm()', 'ControlFlowArm()')
    edit(bridge, 'control_flow_obligation', 'control_flow')
    edit(bridge, "'source-obligations-v1'", "'coverage-concept-discovery-v1'")
    edit(bridge, "batch['model_calls']", "len(batch['rounds'])")
    edit(bridge, "batch['observation_count']", "len(batch['candidate_receipts'])")
    edit(bridge, '    original_execute = evidence_module.execute', '''    original_parser = evidence_module.parse_response
    def json_safe_parser(raw, targets, names):
        parsed = original_parser(raw, targets, names)
        retained = []
        for concept in parsed['concepts']:
            try:
                json.dumps(concept, allow_nan=False)
            except (ValueError, TypeError, RecursionError):
                parsed['errors'].append('unsupported_non_json_concept:' + concept['id'])
            else:
                retained.append(concept)
        parsed['concepts'] = retained
        return parsed
    evidence_module.parse_response = json_safe_parser
    original_execute = evidence_module.execute''')
    edit(bridge, '        evidence_module.execute = original_execute',
         '        evidence_module.execute = original_execute\n        evidence_module.parse_response = original_parser')
    comparison = runtime / 'final/src/benchmarks/cf_v1_comparison.py'
    edit(comparison, 'control_flow_obligation_v1', 'control_flow')
    edit(comparison, 'control_flow_obligation', 'control_flow')
    edit(comparison, "batch['observation_count']", "len(batch['candidate_receipts'])")
    edit(comparison, "batch['obligations']", "batch.get('obligations', [])")
    edit(comparison, "batch['model_calls']", "len(batch['rounds'])")
    edit(comparison, "targets=batch['target_coverage']['total'],target_hits=batch['target_coverage']['covered']",
         "targets=batch['target_coverage']['total'] or 0,target_hits=batch['target_coverage']['covered'] or 0,\n"
         "            coverage_unknown_tasks=batch['target_coverage']['total'] is None")
    edit(comparison, 'CF + obligation V1', 'CF gốc')
    edit(comparison, 'source-obligations-v1', 'coverage-concept-discovery-v1')
    edit(comparison, '32Hypothesisdraws/2s mỗi obligation', '32Hypothesisdraws/2s mỗi concept')
    edit(comparison, 'Nếu tasks_with_obligations=0 thì semantic treatment chưa được thực hiện, không claim hiệu quả obligation.',
         'CF gốc không tạo semantic obligations; target hits/concept labels không phải proof về specification hoặc số bugs.')
    launcher = (TEMPLATE / 'launch.py').read_text()
    launcher = launcher.replace('CF obligation V1', 'CF gốc').replace('CF + obligation V1', 'CF gốc')
    launcher = launcher.replace('cf-v1-comparison', 'original-cf-comparison')
    launcher = launcher.replace('Run CF + obligation V1 thật từ frozen snapshot, không phải current control_flow hoặc V2.',
        'Run CF gốc thật từ frozen coverage-concept-discovery-v1, không obligation/engine/construction.')
    launcher = launcher.replace('source-obligations-v1', 'coverage-concept-discovery-v1')
    launcher = launcher.replace('32Hypothesisdraws/2s mỗiobligation', '32Hypothesisdraws/2s mỗiconcept')
    launcher = launcher.replace('thuật toán/prompt/parser/sampling V1 giữ byte-identical',
                                'CF arm/prompt/schema/analysis gốc giữ byte-identical')
    launcher = launcher.replace('CF V1', 'CF gốc')
    launcher = launcher.replace('best_v1_flow_run_id', 'original_cf_matrix_flow_run_id')
    launcher = launcher.replace('không phải current control_flow hoặc V2', 'không obligation/engine/construction')
    launcher = launcher.replace('CF arm/prompt/schema/analysis gốc giữ byte-identical',
        'CF arm/prompt/schema/analysis gốc giữ byte-identical; bridge reject concept metadata không JSON-safe, giữ direct inputs')
    (output / 'launch.py').write_text(launcher)
    save(output / 'source_snapshot.json', {'sources': {str(path): hashlib.sha256(path.read_bytes()).hexdigest()
         for path in [*runtime.rglob('*.py'), *runtime.rglob('*.json'), *runtime.rglob('*.gz'),
                      *runtime.rglob('*.jsonl'), *runtime.rglob('*.cpp'), *runtime.rglob('*.java'),
                      *(output / name for name in ('config_snapshot.json', 'tasks_snapshot.json', 'cohort.json',
                                                  'source_records.json', 'launch_plan.json', 'provenance.json'))]
         if path.is_file()}, 'archive': {}})
    save(output / 'status.json', {'state': 'prepared', 'new_model_calls': 0})
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    print(prepare(parser.parse_args().output))
