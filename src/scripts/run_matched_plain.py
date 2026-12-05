"""HumanEval Plain with per-task quotas from saved ConceptTesting LLM inputs."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, replace
import fcntl
import json
import os
from pathlib import Path
import re
import shutil

from src.benchmarks.datasets import DatasetLoader
from src.benchmarks.vf3_control_flow import evaluate_stage, progress
from src.models import create_model
from src.models.core_model import ModelResponse
from src.models.environment import load_model_environment
from src.modular.arm_names import REPAIRED_OBLIGATION_ARM_NAME, VF3_HYBRID_ARM_NAMES
from src.modular.artifacts import ArtifactStore
from src.modular.calls import RecordedModelCalls
from src.modular.cohort import base_call_keys, call_usage
from src.modular.context import PipelineSettings, TaskContext
from src.modular.input_preparation import prepare_task_packet
from src.modular.pipeline import generate_task_inputs
from src.modular.plain import PlainArm
from src.modular.reporting import Reporter
from src.runtime.artifacts import read, save
from src.runtime.contracts import bound_call_key
from src.scripts.rerun_control_flow import deduplicate_cohort

ROOT = Path(__file__).resolve().parents[2]
NO_PROGRESS_LIMIT = 3


def llm_inputs(vf3, cf):
    if vf3['task_id'] != cf['task_id'] or vf3.get('skip') or cf.get('skip'):
        raise ValueError('Expected matching, non-skipped source task batches')
    rows = [row for name in VF3_HYBRID_ARM_NAMES for row in vf3['arms'][name]['inputs']]
    arm = cf['arms'][REPAIRED_OBLIGATION_ARM_NAME]
    count = arm['llm_input_count']
    if (type(count) is not int or count < 0 or
            count + arm['hypothesis_input_count'] != len(arm['inputs'])):
        raise ValueError('Invalid CF LLM/Hypothesis selection counts')
    # CF appends Hypothesis-only selections after its LLM selections.
    return rows + arm['inputs'][:count]


def quota_request(request, quota):
    if type(quota) is not int or quota < 1:
        raise ValueError('Expected a positive input quota')
    messages = [dict(message) for message in request['messages']]
    prefix = 'Generate up to 20 distinct new calls'
    if len(messages) != 2 or messages[1]['role'] != 'user' or not messages[1]['content'].startswith(prefix):
        raise ValueError('Unexpected saved Plain prompt')
    messages[1]['content'] = messages[1]['content'].replace(
        prefix, f'Generate up to {quota} distinct new calls', 1)
    return {**request, 'messages': messages}


def fill_request(request, remaining, retained, round_number):
    messages = [dict(message) for message in request['messages']]
    content, replacements = re.subn(
        r'^Generate up to \d+ distinct new calls',
        f'Generate exactly {remaining} distinct new calls', messages[1]['content'], count=1)
    if replacements != 1:
        raise ValueError('Unexpected saved Plain quota prompt')
    content = content.replace('Fewer valid calls are better than padding.',
                              'Fill the requested input count with valid, distinct calls.')
    if retained:
        content += ('\n\nALREADY_GENERATED_INPUTS_DO_NOT_REPEAT:\n' + json.dumps(retained) +
                    f'\nReturn exactly {remaining} additional inputs, excluding all calls above. '
                    'Keep the original JSON output format; do not return expected outputs.')
    messages[1]['content'] = content
    return {**request, 'messages': messages, 'seed': request['seed'] + round_number}


class FillQuotaGenerator:
    def __init__(self, *, saved_only=False):
        self.saved_only = saved_only

    def generate(self, context):
        store, quota = context.artifacts, context.settings.input_budget
        request = store.read(context.task_directory + '/planned_request.json')
        inputs, keys, rejected, rounds = [], set(), [], []
        base_keys = base_call_keys(context.cohort_task, context.call_builder.signature)
        no_progress = 0
        # Each productive round adds >=1 input; three stalled rounds stop the task.
        for number in range(NO_PROGRESS_LIMIT * quota):
            path = f'{context.task_directory}/plain_fill/round_{number:03d}.json'
            before = len(inputs)
            if store.exists(path):
                batch = store.read(path)
            else:
                if self.saved_only:
                    break
                remaining = quota - len(inputs)
                current = fill_request(request, remaining, inputs, number)
                limit = context.settings.context_tokens - context.settings.input_tokens - 128
                if context.calls.token_count(current['messages']) > limit:
                    raise ValueError('Full prompt and retained inputs exceed context; refusing to trim resources')
                name = 'plain' if number == 0 else f'plain_topup_{number:03d}'
                response = context.calls.complete(context.task_number, name, **current)
                decode_context = replace(context, settings=replace(context.settings, input_budget=remaining))
                batch = PlainArm().decode_response(response, decode_context)
                store.write(path, batch)
            rejected.extend({**row, 'round': number} for row in batch.get('rejected', []))
            for row in batch['inputs']:
                try:
                    key = bound_call_key(context.call_builder.validate_call(row))
                except (ValueError, TypeError, KeyError, SyntaxError, RecursionError):
                    rejected.append({'reason': 'invalid_call', 'round': number})
                    continue
                if key in base_keys or key in keys:
                    rejected.append({'reason': 'base_duplicate' if key in base_keys else 'duplicate_generated',
                                     'round': number})
                    continue
                keys.add(key)
                inputs.append(row)
                if len(inputs) == quota:
                    break
            added = len(inputs) - before
            no_progress = 0 if added else no_progress + 1
            rounds.append({'round': number, 'added': added, 'finish_reason': batch.get('finish_reason')})
            state = {'quota': quota, 'unique_inputs': len(inputs), 'shortfall': quota - len(inputs),
                     'consecutive_no_progress': no_progress, 'rounds': rounds,
                     'status': 'quota_reached' if len(inputs) == quota else 'filling'}
            if no_progress == NO_PROGRESS_LIMIT:
                state['status'] = 'quota_not_reached'
            if not self.saved_only:
                store.write_metadata(context.task_directory + '/quota_progress.json', state)
            if len(inputs) == quota:
                return {'task_id': context.task['task_id'], 'arms': {
                    'plain': {'inputs': inputs, 'rejected': rejected, 'rounds': rounds, 'status': 'quota_reached'}}}
            if no_progress == NO_PROGRESS_LIMIT:
                return {'task_id': context.task['task_id'], 'arms': {
                    'plain': {'inputs': inputs, 'rejected': rejected, 'rounds': rounds, 'status': 'quota_not_reached'}}}
        if self.saved_only:
            if not rounds:
                raise FileNotFoundError(f"No saved generation rounds for {context.task['task_id']}")
            return {'task_id': context.task['task_id'], 'arms': {
                'plain': {'inputs': inputs, 'rejected': rejected, 'rounds': rounds, 'status': 'quota_not_reached'}}}
        raise RuntimeError('Input quota not reached within bounded rounds')


def saved_detections(directory, representatives, task_count=164):
    found = set()
    paths = list(directory.glob('tasks/*/result.json'))
    if len(paths) != task_count:
        raise ValueError(f'Comparison source requires all {task_count} saved task results')
    for path in paths:
        row = read(path)
        found.update((row['task_id'], str(pid)) for arm in row.get('arms', {}).values()
                     for pid in arm['detected_put_ids'])
    return found & representatives


def recover_saved(source, output):
    source, output = source.resolve(), output.resolve()
    if output == source or source in output.parents:
        raise ValueError('Recovery requires a new output outside source run')
    config = read(source / 'config_snapshot.json')
    if config.get('generation_policy') != 'fill_unique_input_quota':
        raise ValueError('Recovery requires a saved fill-quota run')
    config.update(output_directory=str(output), continued_from=str(source), recovered_from=str(source),
                  inherited_usage=call_usage(source))
    tasks, metadata = DatasetLoader(config.get('dataset', 'he-py')).load_pipeline_inputs()
    cohort = {t['task_id']: t for t in read(source / 'cohort.json')['tasks']}
    quotas = read(source / 'input_quotas.json')
    settings = PipelineSettings.from_snapshot(config['settings'])
    output.mkdir(parents=True, exist_ok=False)
    store = ArtifactStore(output)
    save(output / 'config_snapshot.json', config)
    for name in ['cohort.json', 'input_quotas.json', 'ast_representatives.json', 'comparison_sources.json']:
        shutil.copy2(source / name, output / name)
    recovery_rows = []
    for task in tasks:
        number = task['task_id'].split('/')[-1]
        old, new = source / 'tasks' / number, output / 'tasks' / number
        new.mkdir(parents=True)
        if (old / 'calls').exists():
            shutil.copytree(old / 'calls', new / 'calls')
        for name in ['planned_request.json', 'quota_progress.json']:
            if (old / name).exists():
                shutil.copy2(old / name, new / name)
        if (old / 'inputs.json').exists():
            shutil.copy2(old / 'inputs.json', new / 'inputs.json')
            if (old / 'plain_fill').exists():
                shutil.copytree(old / 'plain_fill', new / 'plain_fill')
            continue
        context = TaskContext(task, metadata[task['task_id']], store,
                              replace(settings, input_budget=quotas[task['task_id']]['input_budget']),
                              cohort_task=cohort[task['task_id']])
        progress_before = read(old / 'quota_progress.json')
        for row in progress_before['rounds']:
            index = row['round']
            call = 'plain' if index == 0 else f'plain_topup_{index:03d}'
            request = read(old / 'calls' / call / 'request.json')
            match = re.match(r'Generate (?:exactly|up to) (\d+) distinct new calls', request['messages'][1]['content'])
            if not match:
                raise ValueError('Unexpected archived quota prompt')
            decode_context = replace(context, settings=replace(settings, input_budget=int(match[1])))
            response = ModelResponse(**read(old / 'calls' / call / 'response.json'))
            decoded = PlainArm().decode_response(response, decode_context)
            store.write(f'tasks/{number}/plain_fill/round_{index:03d}.json', decoded)
        batch = FillQuotaGenerator(saved_only=True).generate(context)
        store.write(f'tasks/{number}/inputs.json', batch)
        count = len(batch['arms']['plain']['inputs'])
        state = {**progress_before, 'unique_inputs': count, 'shortfall': context.settings.input_budget - count,
                 'status': 'quota_reached' if count == context.settings.input_budget else 'quota_not_reached',
                 'recovered_from_saved_responses': True}
        store.write_metadata(f'tasks/{number}/quota_progress.json', state)
        recovery_rows.append({'task_id': task['task_id'], 'before': progress_before['unique_inputs'],
                              'after': count, 'quota': context.settings.input_budget})
    save(output / 'recovery_audit.json', {'source_run': str(source), 'new_model_calls': 0, 'tasks': recovery_rows})
    progress(output, 'prepared', 'plain', step='saved_response_recovery', tasks_done=len(tasks))
    write_report(output)
    return recovery_rows


def prepare(source, baseline, output, *, continue_from=None):
    source, baseline, output = source.resolve(), baseline.resolve(), output.resolve()
    continue_from = continue_from.resolve() if continue_from is not None else None
    sources = [source, baseline] + ([continue_from] if continue_from else [])
    if any(output == path or path in output.parents for path in sources):
        raise ValueError('Use a new output outside source runs')
    original = read(source / 'config_snapshot.json')
    dataset_name = original['dataset']
    if dataset_name not in ('he-py', 'mbpp-py') or original['model_name'] not in ('z-ai/glm-5.3-flash', 'qwen3.5-27b-awq'):
        raise ValueError('Expected HumanEval or MBPP+ with GLM/Qwen')
    backend = 'qwen' if original['model_name'] == 'qwen3.5-27b-awq' else 'openrouter'
    baseline_settings = PipelineSettings.from_snapshot(read(baseline / 'modular_manifest.json')['settings'])
    settings = baseline_settings
    raw = read(Path(original['source_cohort']))
    cleaned, mapping = deduplicate_cohort(raw)
    representatives = {(t['task_id'], str(p['id'])) for t in cleaned['tasks']
                       for p in t['programs'] if p['base']['status'] == 'pass'}
    cohort = {t['task_id']: t for t in raw['tasks']}
    tasks, metadata = DatasetLoader(dataset_name).load_pipeline_inputs()
    contract_sha256 = None
    if dataset_name == 'mbpp-py':
        contract_path = ROOT / 'src/data/benchmarks/mbppplus_v0.2.0_contracts.json'
        if not all(metadata[t['task_id']]['contract'].strip() for t in tasks):
            raise ValueError('FullQuota MBPP+ requires the pinned contract for every task')
        import hashlib
        contract_sha256 = hashlib.sha256(contract_path.read_bytes()).hexdigest()
    if set(cohort) != {t['task_id'] for t in tasks}:
        raise ValueError(f'Source cohort does not cover {dataset_name}')
    plans, quotas = {}, {}

    class OfflineCalls:
        def token_count(self, messages):
            return 0

    for task in tasks:
        task_id = task['task_id']
        context = TaskContext(task, metadata[task_id], ArtifactStore(baseline, read_only=True),
                              baseline_settings, calls=OfflineCalls(), cohort_task=cohort[task_id])
        vf3 = read(source / f'vf3/{context.task_directory}/inputs.json')
        cf = read(source / f'control_flow/{context.task_directory}/inputs.json')
        if not cohort[task_id]['base_pass']:
            if vf3 != {'task_id': task_id, 'skip': 'no_base_pass'} or cf != vf3:
                raise ValueError('Inconsistent source task eligibility')
            quotas[task_id] = {'input_budget': 0, 'llm_records': 0, 'hypothesis_records_excluded': 0,
                               'visible_put_ids': [], 'skip': 'no_base_pass'}
            continue
        rows = llm_inputs(vf3, cf)
        quota = len({bound_call_key(context.call_builder.validate_call(row)) for row in rows})
        request = read(baseline / f'{context.task_directory}/calls/plain/request.json')
        packet = prepare_task_packet(context, [PlainArm()])
        baseline_messages = [{**message, 'content': message['content'].replace(
            '\nINPUT DOMAIN CONTRACT:\n', '\nCONTRACT:\n', 1)} for message in request['messages']]
        if (packet.get('skip') or PlainArm().build_messages(packet) != baseline_messages or
                request['max_tokens'] != settings.input_tokens or
                request['temperature'] != settings.input_temperature or
                request['seed'] != settings.input_seed + context.task_number):
            raise ValueError(f'Baseline prompt/settings mismatch: {task_id}')
        plans[context.task_directory] = quota_request(request, quota)
        quotas[task_id] = {'input_budget': quota, 'llm_records': len(rows),
                           'hypothesis_records_excluded': cf['arms'][REPAIRED_OBLIGATION_ARM_NAME]['hypothesis_input_count'],
                           'visible_put_ids': packet['visible_put_ids']}
    task_count = len(tasks)
    if dataset_name == 'mbpp-py':
        ct = saved_detections(source / 'evaluation', representatives, task_count)
    else:
        ct = saved_detections(source / 'vf3', representatives, task_count) | saved_detections(
            source / 'control_flow', representatives, task_count)
    naive = saved_detections(baseline, representatives, task_count)
    if 'settings' in original:
        settings = PipelineSettings.from_snapshot(original['settings'])
    elif backend == 'qwen':
        settings = PipelineSettings(
            input_budget=original['inputs_per_task'], input_tokens=original['completion_tokens'],
            context_tokens=original['context_tokens'], input_temperature=original['temperature'],
            input_seed=original['seed'], reference_seed=original['reference_seed'],
            timeout_seconds=original['timeout_seconds'], scorer=original['scorer'])
    for request in plans.values():
        request['max_tokens'] = settings.input_tokens
        request['temperature'] = settings.input_temperature
    config = {
        'dataset': dataset_name, 'model_backend': backend, 'model_name': original['model_name'],
        'provider': 'vllm_local' if backend == 'qwen' else 'relace',
        'reasoning_effort': None if backend == 'qwen' else 'high', 'source_run': str(source),
        'baseline_run': str(baseline), 'source_cohort': original['source_cohort'],
        'output_directory': str(output), 'settings': asdict(settings),
        'task_count': len(tasks), 'eligible_task_count': len(plans), 'base_pass_put_count': len(representatives),
        'prompt_base_pass_put_count': sum(t['base_pass'] for t in raw['tasks']),
        'source_put_count': sum(t['generated'] for t in cleaned['tasks']),
        'target_input_count': sum(q['input_budget'] for q in quotas.values()),
        'input_budget_definition': 'unique_selected_llm_calls_per_task_before_oracle_excluding_hypothesis_only',
        'prompt_cohort': 'original_raw_cohort_exact_saved_baseline_messages_except_quota',
        'evaluation_cohort': 'first_ast_representatives_without_locations',
        'generation_policy': 'fill_unique_input_quota', 'no_progress_limit': NO_PROGRESS_LIMIT,
        'logical_call_cap': NO_PROGRESS_LIMIT * sum(q['input_budget'] for q in quotas.values()),
        'transport_attempt_cap_per_call': 3,
        'generation_workers': original.get('generation_workers', 6), 'evaluation_workers': 1,
        'naive_20_detected': len(naive), 'concepttesting_detected': len(ct),
        'comparison_limitation': 'Unique novel typed inputs matched before oracle; calls/tokens and Hypothesis support are not matched.',
    }
    if contract_sha256:
        config.update(contract_sha256=contract_sha256,
                      contract_policy='Pinned MBPP+ v0.2.0 contract in generation prompt, input validation and oracle')
    if dataset_name == 'mbpp-py':
        import hashlib
        config.update(source_cohort_sha256=hashlib.sha256(Path(original['source_cohort']).read_bytes()).hexdigest(),
                      runner_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                      authorization='User: run Naive LLM FullQuota Qwen and GLM on MBPP+ with pinned contract, using HumanEval FullQuota quota policy')
    if continue_from:
        previous = read(continue_from / 'config_snapshot.json')
        if (previous['source_run'] != str(source) or previous['baseline_run'] != str(baseline) or
                previous['settings'] != asdict(settings) or read(continue_from / 'input_quotas.json') != quotas or
                previous.get('generation_policy')):
            raise ValueError('Continuation requires the original single-call run with matching quota/settings/sources')
        for directory, request in plans.items():
            batch = read(continue_from / directory / 'inputs.json')
            if (batch['task_id'] != 'HumanEval/' + directory.split('/')[-1] or
                    set(batch.get('arms', {})) != {'plain'} or
                    read(continue_from / directory / 'calls/plain/request.json') != request):
                raise ValueError('Continuation task/request mismatch')
        config['continued_from'] = str(continue_from)
        config['inherited_usage'] = call_usage(continue_from)
    output.mkdir(parents=True, exist_ok=False)
    save(output / 'config_snapshot.json', config)
    save(output / 'cohort.json', cleaned)
    save(output / 'ast_representatives.json', mapping)
    save(output / 'input_quotas.json', quotas)
    save(output / 'comparison_sources.json', {'naive_20': sorted(naive), 'concepttesting': sorted(ct)})
    for directory, request in plans.items():
        save(output / directory / 'planned_request.json', request)
        if continue_from:
            shutil.copytree(continue_from / directory / 'calls', output / directory / 'calls')
            batch = read(continue_from / directory / 'inputs.json')['arms']['plain']
            save(output / directory / 'plain_fill/round_000.json', batch)
    for task_id, quota in quotas.items():
        if quota.get('skip'):
            save(output / f"tasks/{task_id.split('/')[-1]}/inputs.json", {'task_id': task_id, 'skip': quota['skip']})
    progress(output, 'prepared', 'plain', step='generation', tasks_done=0)
    write_report(output)
    return config


def write_report(output):
    config, status = read(output / 'config_snapshot.json'), read(output / 'status.json')
    quotas = read(output / 'input_quotas.json')
    usage = call_usage(output)
    batches = [read(path) for path in output.glob('tasks/*/inputs.json')]
    generated = sum(len(arm['inputs']) for b in batches for arm in b.get('arms', {}).values())
    result = read(output / 'result_digest.json') if (output / 'result_digest.json').exists() else None
    count = config['base_pass_put_count']
    filling = config.get('generation_policy') == 'fill_unique_input_quota'
    policy = (f"Sinh bổ sung tới đủ quota input duy nhất, hợp lệ chữ ký và khác base tests trước oracle; "
              f"dừng chưa hoàn tất khi {config['no_progress_limit']} lượt liên tiếp không có input mới. "
              f"Trần {config['logical_call_cap']} logical calls toàn run (giới hạn suy ra từ quota và điều kiện dừng), "
              '3 transport attempts/call. Không gọi bù theo kết quả oracle.' if filling else
              f"Một logical call/task, cap {config['logical_call_cap']}, 3 transport attempts/call; "
              'không gọi bù khi model sinh thiếu, trùng hoặc bị oracle loại.')
    lines = [
        (f"Naive phát hiện {result['detected']}/{count} PUT ({100 * result['detected'] / count:.2f}%)."
         if result else f"Kết quả PUT pending; trạng thái {status['state']}, pha {status['phase']}."),
        'Chỉ cân bằng quota input LLM trước oracle theo từng task; số input thực tế, input qua oracle, '
        'calls và tokens có thể khác. ConceptTesting toàn bộ còn có Hypothesis; chưa cô lập hiệu ứng concept.',
        f"{config['dataset']} {config['model_name']}: {config['task_count']} task, {config['source_put_count']} PUT phân biệt AST, {count} PUT base-pass. "
        f"Prompt giữ đủ {config['prompt_base_pass_put_count']} PUT base-pass raw như Naive cũ.",
        f"Quota {config['target_input_count']} input duy nhất trước oracle; mỗi task "
        f"{min(q['input_budget'] for q in quotas.values())}–{max(q['input_budget'] for q in quotas.values())} input. "
        f"Loại khỏi quota {sum(q['hypothesis_records_excluded'] for q in quotas.values())} input Hypothesis-only.",
        f"Model {config['model_name']}, provider {config['provider']}, reasoning {config.get('reasoning_effort')}; settings {config['settings']}. " +
        policy + ' ' +
        f"{config['generation_workers']} generation worker, {config['evaluation_workers']} evaluation worker. "
        'Giữ đủ spec, PUT, contract và base tests trong mọi request.',
        f"Generation đã ghi {len(batches)}/{config['task_count']} task, {generated} input records. "
        f"Model usage: {usage}.",
        f"Đối chứng đã lưu: Naive20 {config['naive_20_detected']}/{count} PUT; "
        f"ConceptTesting toàn bộ {config['concepttesting_detected']}/{count} PUT.",
    ]
    if config.get('continued_from'):
        inherited = config['inherited_usage']
        new_usage = {key: usage['known_usage'][key] - inherited['known_usage'][key]
                     for key in usage['known_usage']}
        lines.append(f"Tiếp từ {config['continued_from']}; usage ở trên gồm checkpoint kế thừa {inherited}. "
                     f"Usage mới có ghi nhận: {new_usage}.")
    if config.get('recovered_from'):
        lines.append(f"Recovery từ response đã lưu tại {config['recovered_from']}; giữ nguyên input task đã thành công, "
                     'chỉ reparse task thiếu input. Không gọi model mới; không sao chép oracle/evaluation cũ.')
    if filling:
        quota_progress = [read(path) for path in output.glob('tasks/*/quota_progress.json')]
        lines.append(f"Checkpoint quota: {sum(r['status'] == 'quota_reached' for r in quota_progress)}/"
                     f"{config['task_count']} task đủ; {sum(r['status'] == 'quota_not_reached' for r in quota_progress)} "
                     'task dừng vì không thêm input mới.')
    if (output / 'evaluation_scope.json').exists():
        lines.append('Người dùng cho evaluation bộ input đã có, gồm task thiếu quota và task rỗng; '
                     'evaluation-only không tạo model hoặc gọi LLM. Trạng thái complete chỉ xác nhận '
                     'đã chấm đủ task, không khẳng định generation đã đủ quota.')
    if result:
        lines.extend([f"Input qua oracle {result['valid_inputs']}; task phát hiện {result['tasks_detected']}/{config['task_count']}. "
                      f"So Naive20: thêm {result['gain_over_naive_20']} PUT, mất {result['loss_vs_naive_20']} PUT. "
                      f"So ConceptTesting: chỉ Naive {result['naive_only_vs_concepttesting']} PUT, "
                      f"chỉ ConceptTesting {result['concepttesting_only']} PUT.",
                      f"Shortfall so quota và loại input: {result['diagnostics']}."])
    elif status.get('error_type'):
        lines.append(f"Lỗi {status['error_type']}; giữ checkpoint. Không ghi hoàn tất khi evaluation còn thiếu.")
    lines.extend([f"Nguồn ConceptTesting: {config['source_run']}",
                  f"Nguồn Naive20: {config['baseline_run']}", f"Artifact: {output}"])
    (output / 'REPORT.md').write_text('\n\n'.join(lines) + '\n')


def run(output, *, evaluate_only=False):
    with (output / '.run.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if read(output / 'status.json')['state'] == 'complete':
            return
        try:
            config, quotas = read(output / 'config_snapshot.json'), read(output / 'input_quotas.json')
            filling = config.get('generation_policy') == 'fill_unique_input_quota'
            if filling and config['no_progress_limit'] != NO_PROGRESS_LIMIT:
                raise ValueError('Saved quota stopping policy differs from runner')
            settings = PipelineSettings.from_snapshot(config['settings'])
            store, arm = ArtifactStore(output), PlainArm()
            calls = None
            if evaluate_only:
                if not filling:
                    raise ValueError('Partial saved evaluation requires a fill-quota run')
                store.write('evaluation_scope.json', {
                    'mode': 'saved_inputs_allow_shortfall', 'new_model_calls': 0,
                    'authorization': 'User: chạy evaluation đi',
                })
            else:
                backend = config.get('model_backend', 'openrouter')
                load_model_environment(ROOT, backend)
                if backend == 'openrouter':
                    os.environ['OPENROUTER_REASONING_EFFORT'] = 'high'
                model = create_model(backend=backend, model_name=config['model_name'], context=settings.context_tokens)
                save(output / 'endpoint_readiness.json', model.check_endpoint())
                calls = RecordedModelCalls(model, store)
            dataset = DatasetLoader(config.get('dataset', 'he-py'))
            if config.get('contract_sha256'):
                import hashlib
                contract_path = ROOT / 'src/data/benchmarks/mbppplus_v0.2.0_contracts.json'
                if hashlib.sha256(contract_path.read_bytes()).hexdigest() != config['contract_sha256']:
                    raise ValueError('Pinned MBPP+ contract changed after FullQuota preparation')
            tasks, metadata = dataset.load_pipeline_inputs()
            cohort = {t['task_id']: t for t in read(output / 'cohort.json')['tasks']}
            contexts = [TaskContext(t, metadata[t['task_id']], store,
                                    replace(settings, input_budget=quotas[t['task_id']]['input_budget']),
                                    calls=calls, cohort_task=cohort[t['task_id']]) for t in tasks]

            class SavedPromptGenerator:
                def generate(self, context):
                    request = store.read(context.task_directory + '/planned_request.json')
                    limit = settings.context_tokens - settings.input_tokens - 128
                    if calls.token_count(request['messages']) > limit:
                        raise ValueError('Full saved prompt exceeds context; refusing to trim resources')
                    response = calls.complete(context.task_number, 'plain', **request)
                    return {'task_id': context.task['task_id'], 'arms': {'plain': arm.decode_response(response, context)}}

            progress(output, 'running', 'plain', step='load_saved_inputs' if evaluate_only else 'generation', tasks_done=0)
            errors = []
            generator = FillQuotaGenerator(saved_only=evaluate_only) if filling else SavedPromptGenerator()
            with ThreadPoolExecutor(max_workers=config['generation_workers']) as pool:
                futures = [pool.submit(generate_task_inputs, c, generator) for c in contexts]
                for done, future in enumerate(as_completed(futures), 1):
                    try:
                        future.result()
                    except Exception as error:
                        errors.append(error)
                    progress(output, 'running', 'plain', step='load_saved_inputs' if evaluate_only else 'generation',
                             tasks_done=done, failed_tasks=len(errors))
                    write_report(output)
            if errors:
                raise errors[0]
            if filling:
                for context in contexts:
                    if context.inputs.get('skip'):
                        continue
                    records = context.inputs['arms']['plain']['inputs']
                    keys = {bound_call_key(context.call_builder.validate_call(r)) for r in records}
                    base_keys = base_call_keys(context.cohort_task, context.call_builder.signature)
                    if (len(records) > context.settings.input_budget or len(keys) != len(records) or keys & base_keys or
                            (not evaluate_only and len(records) != context.settings.input_budget
                             and context.inputs['arms']['plain'].get('status') != 'quota_not_reached')):
                        raise ValueError('Evaluation input batch does not satisfy quota/uniqueness policy')
            _, rows = evaluate_stage(output, 'plain', store, contexts, dataset.load_reference_programs(),
                                     output / '.native.lock', workers=config['evaluation_workers'])
            summary = Reporter.result_counts(rows)
            if summary['scored_tasks'] != config['task_count']:
                raise ValueError('Incomplete evaluation')
            store.write_metadata('modular_summary.json', summary)
            found = {(r['task_id'], str(pid)) for r in rows
                     for pid in r.get('arms', {}).get('plain', {}).get('detected_put_ids', [])}
            sources = read(output / 'comparison_sources.json')
            naive, ct = (set(map(tuple, sources[k])) for k in ('naive_20', 'concepttesting'))
            reasons = Counter(r['reason'] for c in contexts if not c.inputs.get('skip')
                              for r in store.read(c.task_directory + '/oracle_valid.json')['rejected'])
            shortfalls = []
            for context in contexts:
                if context.inputs.get('skip'):
                    continue
                inputs = context.inputs['arms']['plain']['inputs']
                keys = set()
                for record in inputs:
                    try:
                        keys.add(bound_call_key(context.call_builder.validate_call(record)))
                    except (ValueError, TypeError, KeyError, SyntaxError, RecursionError):
                        continue
                shortfalls.append({'task_id': context.task['task_id'], 'quota': context.settings.input_budget,
                                   'decoded_records': len(inputs), 'unique_inputs': len(keys),
                                   'shortfall': context.settings.input_budget - len(keys)})
            save(output / 'input_shortfalls.json', shortfalls)
            save(output / 'result_digest.json', {
                **summary['arms']['plain'], 'detected_pairs': sorted(found),
                'gain_over_naive_20': len(found - naive), 'loss_vs_naive_20': len(naive - found),
                'naive_only_vs_concepttesting': len(found - ct), 'concepttesting_only': len(ct - found),
                'diagnostics': {'oracle_rejections': dict(reasons),
                                'unique_input_shortfall': sum(s['shortfall'] for s in shortfalls),
                                'tasks_below_quota': sum(s['shortfall'] > 0 for s in shortfalls)},
                'tester_calls': call_usage(output),
            })
            progress(output, 'complete', 'plain', step='evaluation', tasks_done=len(rows))
        except BaseException as error:
            status = read(output / 'status.json')
            progress(output, 'interrupted', status['phase'], step=status.get('step'),
                     tasks_done=status.get('tasks_done', 0), error_type=type(error).__name__)
            raise
        finally:
            write_report(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--prepare', action='store_true')
    parser.add_argument('--source', type=Path)
    parser.add_argument('--baseline', type=Path)
    parser.add_argument('--continue-from', type=Path,
                        help='Prepare a new fill-quota run using input/call checkpoints from the original single-call run')
    parser.add_argument('--evaluate-only', action='store_true',
                        help='Evaluate saved fill-quota inputs, including shortfalls, without creating or calling a model')
    parser.add_argument('--recover-from', type=Path,
                        help='Prepare a new output by reparsing saved responses from stalled tasks, without model calls')
    args = parser.parse_args()
    if args.recover_from is not None:
        if args.prepare or args.evaluate_only or args.continue_from is not None or args.source or args.baseline:
            parser.error('--recover-from requires only a new output directory')
        recover_saved(args.recover_from, args.output)
        return
    if args.prepare:
        if args.evaluate_only:
            parser.error('--evaluate-only cannot be combined with --prepare')
        if args.source is None or args.baseline is None:
            parser.error('--prepare requires --source and --baseline')
        prepare(args.source, args.baseline, args.output, continue_from=args.continue_from)
    else:
        if args.continue_from is not None:
            parser.error('--continue-from requires --prepare and a new output directory')
        run(args.output.resolve(), evaluate_only=args.evaluate_only)


if __name__ == '__main__':
    main()
