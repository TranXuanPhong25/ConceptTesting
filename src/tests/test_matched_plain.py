import pytest
from dataclasses import asdict
import json

from src.scripts import run_matched_plain as runner
from src.scripts.run_matched_plain import llm_inputs, quota_request
from src.modular.arm_names import REPAIRED_OBLIGATION_ARM_NAME, VF3_HYBRID_ARM_NAMES
from src.modular.context import PipelineSettings
from src.modular.artifacts import ArtifactStore
from src.modular.context import TaskContext
from src.models.core_model import ModelResponse
from src.runtime.artifacts import save, read


def test_quota_changes_only_requested_count_without_mutating_old_request():
    request = {'messages': [
        {'role': 'system', 'content': 'system'},
        {'role': 'user', 'content': 'Generate up to 20 distinct new calls\nSPEC PUT CONTRACT BASE TESTS'},
    ], 'temperature': .7, 'max_tokens': 65536, 'seed': 314159}
    modified = quota_request(request, 79)
    assert modified['messages'][1]['content'] == request['messages'][1]['content'].replace('up to 20', 'up to 79', 1)
    assert {k: v for k, v in modified.items() if k != 'messages'} == {k: v for k, v in request.items() if k != 'messages'}
    assert 'up to 20' in request['messages'][1]['content']
    assert modified['messages'][0] == request['messages'][0]
    with pytest.raises(ValueError):
        quota_request(request, 0)
    with pytest.raises(ValueError, match='Unexpected'):
        quota_request({**request, 'messages': request['messages'][:1]}, 3)


def test_source_budget_excludes_hypothesis_tail_and_validates_counts():
    vf3 = {'task_id': 'HumanEval/0', 'arms': {
        name: {'inputs': [{'args': f'({i},)', 'kwargs': '{}'}]} for i, name in enumerate(VF3_HYBRID_ARM_NAMES)}}
    cf = {'task_id': 'HumanEval/0', 'arms': {REPAIRED_OBLIGATION_ARM_NAME: {
        'inputs': [{'args': '(2,)', 'kwargs': '{}'}, {'args': '(999,)', 'kwargs': '{}'}],
        'llm_input_count': 1, 'hypothesis_input_count': 1,
    }}}
    assert [r['args'] for r in llm_inputs(vf3, cf)] == ['(0,)', '(1,)', '(2,)']
    cf['arms'][REPAIRED_OBLIGATION_ARM_NAME]['llm_input_count'] = -1
    with pytest.raises(ValueError, match='counts'):
        llm_inputs(vf3, cf)


@pytest.mark.parametrize('filling', [False, True, 'stalled'])
def test_run_uses_frozen_prompt_and_resumes_without_new_calls(tmp_path, monkeypatch, filling):
    task = {'task_id': 'HumanEval/0', 'entry_point': 'f', 'prompt': 'def f(x):\n    pass\n'}
    request = quota_request({'messages': [
        {'role': 'system', 'content': 'system'},
        {'role': 'user', 'content': 'Generate up to 20 distinct new calls\nALL PUT SPEC CONTRACT'},
    ], 'temperature': .7, 'max_tokens': 65536, 'seed': 314159}, 3)
    config = {
        'settings': asdict(PipelineSettings(input_tokens=65536, context_tokens=95664)),
        'model_name': 'z-ai/glm-5.3-flash', 'task_count': 1, 'generation_workers': 1,
        'evaluation_workers': 1, 'base_pass_put_count': 1,
    }
    if filling:
        config.update(generation_policy='fill_unique_input_quota', no_progress_limit=3)
    save(tmp_path / 'config_snapshot.json', config)
    save(tmp_path / 'status.json', {'state': 'prepared', 'phase': 'plain'})
    save(tmp_path / 'cohort.json', {'tasks': [{'task_id': task['task_id'], 'base_input_keys': [], 'programs': []}]})
    save(tmp_path / 'input_quotas.json', {task['task_id']: {'input_budget': 3}})
    save(tmp_path / 'comparison_sources.json', {'naive_20': [], 'concepttesting': []})
    save(tmp_path / 'tasks/0/planned_request.json', request)
    requests = []

    class Calls:
        def __init__(self, *args):
            pass

        def token_count(self, messages):
            return 10

        def complete(self, task_number, name, **kwargs):
            requests.append(kwargs)
            inputs = [{'arguments': {'x': x}} for x in (range(1, 4) if filling is True else [1])]
            return ModelResponse(text=json.dumps({'inputs': inputs}), finish_reason='stop', usage={})

    class Model:
        def check_endpoint(self):
            return {'ready': True}

    def evaluate(output, stage, store, contexts, references, lock, **kwargs):
        assert contexts[0].settings.input_budget == 3
        assert contexts[0].inputs['arms']['plain']['inputs'][0]['args'] == '(1,)'
        contexts[0].oracle = {'rejected': []}
        save(output / 'tasks/0/oracle_valid.json', contexts[0].oracle)
        row = {'task_id': task['task_id'], 'base_pass': 1,
               'arms': {'plain': {'valid_inputs': 1, 'detected_put_ids': ['0']}}}
        save(output / 'tasks/0/result.json', row)
        return store, [row]

    monkeypatch.setattr(runner, 'load_model_environment', lambda *args: None)
    monkeypatch.setattr(runner, 'create_model', lambda **kwargs: Model())
    monkeypatch.setattr(runner, 'RecordedModelCalls', Calls)
    monkeypatch.setattr(runner, 'write_report', lambda *args: None)
    monkeypatch.setattr(runner.DatasetLoader, 'load_pipeline_inputs', lambda _: ([task], {task['task_id']: {}}))
    monkeypatch.setattr(runner.DatasetLoader, 'load_reference_programs', lambda _: None)
    monkeypatch.setattr(runner, 'evaluate_stage', evaluate)
    runner.run(tmp_path)
    expected = [runner.fill_request(request, 3, [], 0)] if filling else [request]
    if filling == 'stalled':
        expected += [runner.fill_request(request, 2, [{'args': '(1,)', 'kwargs': '{}'}], i) for i in (1, 2, 3)]
    assert requests == expected
    assert read(tmp_path / 'result_digest.json')['diagnostics']['unique_input_shortfall'] == (0 if filling is True else 2)
    assert read(tmp_path / 'status.json')['state'] == 'complete'
    runner.run(tmp_path)
    assert requests == expected


def fill_context(tmp_path, calls, quota=3):
    context = TaskContext(
        {'task_id': 'HumanEval/0', 'entry_point': 'f', 'prompt': 'def f(x: int):\n    pass\n'},
        {}, ArtifactStore(tmp_path), PipelineSettings(input_budget=quota), calls=calls,
        cohort_task={'programs': [], 'base_input_keys': []})
    request = quota_request({'messages': [
        {'role': 'system', 'content': 'system'},
        {'role': 'user', 'content': 'Generate up to 20 distinct new calls\n'
         'Fewer valid calls are better than padding.\nFULL SPEC PUT CONTRACT BASE TESTS'},
    ], 'temperature': .7, 'max_tokens': 8192, 'seed': 314159}, quota)
    context.artifacts.write('tasks/0/planned_request.json', request)
    return context


class SequenceCalls:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.requests = []

    def token_count(self, messages):
        return 100

    def complete(self, number, name, **request):
        self.requests.append((name, request))
        result = next(self.responses)
        if isinstance(result, Exception):
            raise result
        return ModelResponse(text=json.dumps({'inputs': [{'arguments': {'x': value}} for value in result]}),
                             finish_reason='stop', usage={})


def test_fill_counts_only_distinct_typed_novel_inputs_and_requests_remaining(tmp_path):
    calls = SequenceCalls([[1, 1, 0], [2, 'wrong type'], [3, 4]])
    context = fill_context(tmp_path, calls)
    context.cohort_task['base_input_keys'] = [runner.bound_call_key({'x': 0})]
    result = runner.FillQuotaGenerator().generate(context)['arms']['plain']
    assert [r['args'] for r in result['inputs']] == ['(1,)', '(2,)', '(3,)']
    assert [name for name, _ in calls.requests] == ['plain', 'plain_topup_001', 'plain_topup_002']
    for index, (_, request) in enumerate(calls.requests):
        assert request['messages'][1]['content'].startswith(f'Generate exactly {3-index} distinct new calls')
        assert 'Fewer valid calls' not in request['messages'][1]['content']
        assert 'FULL SPEC PUT CONTRACT BASE TESTS' in request['messages'][1]['content']
        assert request['max_tokens'] == 8192 and request['temperature'] == .7
        assert request['seed'] == 314159 + index
        if index:
            assert 'ALREADY_GENERATED_INPUTS_DO_NOT_REPEAT' in request['messages'][1]['content']
            assert '(1,)' in request['messages'][1]['content']
    assert {'base_duplicate', 'duplicate_generated', 'argument_type_mismatch:x'} <= {r['reason'] for r in result['rejected']}
    assert read(tmp_path / 'tasks/0/quota_progress.json')['status'] == 'quota_reached'


def test_fill_resumes_after_error_without_repeating_completed_round(tmp_path):
    context = fill_context(tmp_path, SequenceCalls([[1], RuntimeError('interrupted')]), quota=2)
    with pytest.raises(RuntimeError, match='interrupted'):
        runner.FillQuotaGenerator().generate(context)
    context.calls = SequenceCalls([[2]])
    result = runner.FillQuotaGenerator().generate(context)
    assert len(result['arms']['plain']['inputs']) == 2
    assert context.calls.requests[0][0] == 'plain_topup_001'
    assert len(context.calls.requests) == 1


def test_fill_stops_without_false_completion_after_three_stalled_rounds(tmp_path):
    context = fill_context(tmp_path, SequenceCalls([[1], [1], [1], [1]]))
    result = runner.FillQuotaGenerator().generate(context)
    assert result['arms']['plain']['status'] == 'quota_not_reached'
    assert [row['args'] for row in result['arms']['plain']['inputs']] == ['(1,)']
    assert read(tmp_path / 'tasks/0/quota_progress.json')['status'] == 'quota_not_reached'
    assert not (tmp_path / 'tasks/0/inputs.json').exists()
    assert len(context.calls.requests) == 4
    context.calls = SequenceCalls([])
    assert runner.FillQuotaGenerator().generate(context) == result
    assert context.calls.requests == []


def test_fill_keeps_full_prompt_and_fails_instead_of_trimming_context(tmp_path):
    calls = SequenceCalls([])
    calls.token_count = lambda messages: 100000
    context = fill_context(tmp_path, calls)
    with pytest.raises(ValueError, match='refusing to trim'):
        runner.FillQuotaGenerator().generate(context)
    assert calls.requests == []


def test_evaluate_only_reconstructs_partial_and_empty_tasks_without_model(tmp_path, monkeypatch):
    settings = PipelineSettings(input_budget=3)
    tasks = [{'task_id': f'HumanEval/{number}', 'entry_point': 'f',
              'prompt': 'def f(x: int):\n    pass\n'} for number in range(2)]
    save(tmp_path / 'config_snapshot.json', {
        'settings': asdict(settings), 'generation_policy': 'fill_unique_input_quota',
        'no_progress_limit': 3, 'task_count': 2, 'generation_workers': 1, 'evaluation_workers': 1,
    })
    save(tmp_path / 'status.json', {'state': 'interrupted', 'phase': 'plain'})
    save(tmp_path / 'cohort.json', {'tasks': [
        {'task_id': task['task_id'], 'programs': [], 'base_input_keys': []} for task in tasks]})
    save(tmp_path / 'input_quotas.json', {task['task_id']: {'input_budget': 3} for task in tasks})
    save(tmp_path / 'comparison_sources.json', {'naive_20': [], 'concepttesting': []})
    for number in range(2):
        save(tmp_path / f'tasks/{number}/planned_request.json', {'unused': True})
        for round_number in range(3):
            save(tmp_path / f'tasks/{number}/plain_fill/round_{round_number:03d}.json', {
                'inputs': [{'args': '(1,)', 'kwargs': '{}'}] if number == 0 else [], 'rejected': []})
    rounds_before = {str(p): p.read_bytes() for p in tmp_path.glob('tasks/*/plain_fill/*.json')}

    def evaluate(output, stage, store, contexts, references, lock, **kwargs):
        assert [len(c.inputs['arms']['plain']['inputs']) for c in contexts] == [1, 0]
        assert all(c.calls is None for c in contexts)
        rows = []
        for c in contexts:
            save(output / c.task_directory / 'oracle_valid.json', {'rejected': []})
            row = {'task_id': c.task['task_id'], 'base_pass': 1,
                   'arms': {'plain': {'valid_inputs': len(c.inputs['arms']['plain']['inputs']), 'detected_put_ids': []}}}
            save(output / c.task_directory / 'result.json', row)
            rows.append(row)
        return store, rows

    monkeypatch.setattr(runner, 'load_model_environment', lambda *args: pytest.fail('loading model env in evaluation'))
    monkeypatch.setattr(runner, 'create_model', lambda **kwargs: pytest.fail('creating model in evaluation'))
    monkeypatch.setattr(runner, 'RecordedModelCalls', lambda *args: pytest.fail('model calls in evaluation'))
    monkeypatch.setattr(runner, 'write_report', lambda *args: None)
    monkeypatch.setattr(runner.DatasetLoader, 'load_pipeline_inputs',
                        lambda _: (tasks, {t['task_id']: {} for t in tasks}))
    monkeypatch.setattr(runner.DatasetLoader, 'load_reference_programs', lambda _: None)
    monkeypatch.setattr(runner, 'evaluate_stage', evaluate)
    runner.run(tmp_path, evaluate_only=True)
    assert read(tmp_path / 'status.json')['state'] == 'complete'
    assert read(tmp_path / 'evaluation_scope.json')['new_model_calls'] == 0
    assert read(tmp_path / 'result_digest.json')['diagnostics']['unique_input_shortfall'] == 5
    assert rounds_before == {str(p): p.read_bytes() for p in tmp_path.glob('tasks/*/plain_fill/*.json')}


def test_recovery_reparses_stalled_tasks_preserves_source_and_successful_inputs(tmp_path, monkeypatch):
    source, output = tmp_path / 'source', tmp_path / 'recovered'
    tasks = [{'task_id': f'HumanEval/{number}', 'entry_point': 'f',
              'prompt': 'def f(x: int):\n    pass\n'} for number in range(2)]
    settings = PipelineSettings(input_budget=3)
    save(source / 'config_snapshot.json', {'generation_policy': 'fill_unique_input_quota',
                                          'settings': asdict(settings)})
    save(source / 'cohort.json', {'tasks': [{'task_id': task['task_id'], 'programs': [],
                                           'base_input_keys': []} for task in tasks]})
    save(source / 'input_quotas.json', {t['task_id']: {'input_budget': 3} for t in tasks})
    for name in ['ast_representatives.json', 'comparison_sources.json']:
        save(source / name, {})
    kept = {'task_id': tasks[0]['task_id'], 'arms': {'plain': {
        'inputs': [{'args': '(7,)', 'kwargs': '{}'}], 'note': 'preserve byte-for-byte'}}}
    save(source / 'tasks/0/inputs.json', kept)
    save(source / 'tasks/0/result.json', {'stale': True})
    save(source / 'tasks/0/oracle_valid.json', {'stale': True})
    request = {'messages': [{'role': 'system', 'content': 'system'},
                            {'role': 'user', 'content': 'Generate exactly 3 distinct new calls\nSPEC'}],
               'seed': 1, 'max_tokens': 8192, 'temperature': .7}
    save(source / 'tasks/1/planned_request.json', request)
    save(source / 'tasks/1/calls/plain/request.json', request)
    save(source / 'tasks/1/calls/plain/response.json', {
        'text': '[{"arguments":{"x":1}},{"arguments":{"x":2}},{"arguments":{"x":',
        'usage': {}, 'finish_reason': 'length'})
    save(source / 'tasks/1/quota_progress.json', {'rounds': [{'round': 0}], 'unique_inputs': 0,
                                                'quota': 3, 'shortfall': 3, 'status': 'quota_not_reached'})
    save(source / 'tasks/1/plain_fill/round_000.json', {'inputs': [], 'rejected': [{'reason': 'invalid_response'}]})
    before = {str(p.relative_to(source)): p.read_bytes() for p in source.rglob('*') if p.is_file()}
    monkeypatch.setattr(runner.DatasetLoader, 'load_pipeline_inputs',
                        lambda _: (tasks, {t['task_id']: {} for t in tasks}))
    monkeypatch.setattr(runner, 'create_model', lambda **kwargs: pytest.fail('model during recovery'))
    monkeypatch.setattr(runner, 'write_report', lambda *args: None)
    rows = runner.recover_saved(source, output)
    assert rows == [{'task_id': tasks[1]['task_id'], 'before': 0, 'after': 2, 'quota': 3}]
    assert (output / 'tasks/0/inputs.json').read_bytes() == (source / 'tasks/0/inputs.json').read_bytes()
    assert [r['args'] for r in read(output / 'tasks/1/inputs.json')['arms']['plain']['inputs']] == ['(1,)', '(2,)']
    assert read(output / 'tasks/1/quota_progress.json')['shortfall'] == 1
    assert not list(output.glob('tasks/*/result.json'))
    assert not list(output.glob('tasks/*/oracle_valid.json'))
    assert (output / 'tasks/1/calls/plain/response.json').read_bytes() == (source / 'tasks/1/calls/plain/response.json').read_bytes()
    assert before == {str(p.relative_to(source)): p.read_bytes() for p in source.rglob('*') if p.is_file()}


@pytest.mark.parametrize('qwen', [False, True])
def test_prepare_continuation_preserves_inputs_without_copying_stale_evaluation(tmp_path, monkeypatch, qwen):
    source, baseline, previous, output = [tmp_path / name for name in ('ct', 'baseline', 'previous', 'new')]
    task = {'task_id': 'HumanEval/0', 'entry_point': 'f',
            'prompt': 'def f(x: int):\n    pass\n', 'test': 'assert f(0) == 0'}
    metadata = {'contract': ''}
    cohort = {'tasks': [{'task_id': task['task_id'], 'generated': 1, 'base_pass': 1,
                         'base_input_keys': [], 'programs': [
                             {'id': 0, 'code': 'def f(x):\n    return x\n', 'base': {'status': 'pass'}}]}]}
    tasks, metadata_by_task = [task], {task['task_id']: metadata}
    if qwen:
        skipped = {**task, 'task_id': 'HumanEval/145'}
        tasks.append(skipped)
        metadata_by_task[skipped['task_id']] = metadata
        cohort['tasks'].append({'task_id': skipped['task_id'], 'generated': 1, 'base_pass': 0,
                                'programs': [{'id': 0, 'code': 'def f(x):\n    return None\n',
                                              'base': {'status': 'fail'}}], 'base_input_keys': []})
        for stage in ['vf3', 'control_flow']:
            save(source / stage / 'tasks/145/inputs.json', {'task_id': skipped['task_id'], 'skip': 'no_base_pass'})
    save(tmp_path / 'cohort.json', cohort)
    source_config = {'dataset': 'he-py', 'model_name': 'qwen3.5-27b-awq' if qwen else 'z-ai/glm-5.3-flash',
                     'source_cohort': str(tmp_path / 'cohort.json')}
    if qwen:
        source_config.update(inputs_per_task=20, completion_tokens=10000, context_tokens=40128,
                             temperature=.7, seed=314159, reference_seed=271828,
                             timeout_seconds=8, scorer='confirm_first_failures', generation_workers=6)
    save(source / 'config_snapshot.json', source_config)
    save(baseline / 'modular_manifest.json', {'settings': asdict(PipelineSettings())})
    context = TaskContext(task, metadata, ArtifactStore(baseline), PipelineSettings(),
                          calls=SequenceCalls([]), cohort_task=cohort['tasks'][0])
    packet = runner.prepare_task_packet(context, [runner.PlainArm()])
    request = {'messages': runner.PlainArm().build_messages(packet),
               'temperature': .7, 'max_tokens': 8192, 'seed': 314159}
    if qwen:
        request['messages'][1]['content'] = request['messages'][1]['content'].replace(
            '\nCONTRACT:\n', '\nINPUT DOMAIN CONTRACT:\n', 1)
    save(baseline / 'tasks/0/calls/plain/request.json', request)
    vf3 = {'task_id': task['task_id'], 'arms': {name: {'inputs': [{'args': f'({i+1},)', 'kwargs': '{}'}]}
                                             for i, name in enumerate(VF3_HYBRID_ARM_NAMES)}}
    cf = {'task_id': task['task_id'], 'arms': {REPAIRED_OBLIGATION_ARM_NAME: {
        'inputs': [], 'llm_input_count': 0, 'hypothesis_input_count': 0}}}
    save(source / 'vf3/tasks/0/inputs.json', vf3)
    save(source / 'control_flow/tasks/0/inputs.json', cf)
    monkeypatch.setattr(runner.DatasetLoader, 'load_pipeline_inputs', lambda _: (tasks, metadata_by_task))
    monkeypatch.setattr(runner, 'saved_detections', lambda *args: set())
    monkeypatch.setattr(runner, 'write_report', lambda *args: None)
    monkeypatch.setattr(runner, 'create_model', lambda **kwargs: pytest.fail('model during prepare'))
    original = runner.prepare(source, baseline, previous)
    assert original['generation_policy'] == 'fill_unique_input_quota'
    if qwen:
        assert original['model_backend'] == 'qwen'
        assert original['settings']['input_tokens'] == 10000
        assert original['settings']['context_tokens'] == 40128
        assert read(previous / 'tasks/0/planned_request.json')['max_tokens'] == 10000
        assert read(previous / 'tasks/145/inputs.json')['skip'] == 'no_base_pass'
        assert original['eligible_task_count'] == 1 and original['task_count'] == 2
    original.pop('generation_policy')
    save(previous / 'config_snapshot.json', original)
    planned = read(previous / 'tasks/0/planned_request.json')
    save(previous / 'tasks/0/calls/plain/request.json', planned)
    batch = {'task_id': task['task_id'], 'arms': {'plain': {'inputs': [{'args': '(1,)', 'kwargs': '{}'}]}}}
    save(previous / 'tasks/0/inputs.json', batch)
    save(previous / 'tasks/0/result.json', {'old': 'evaluation'})
    save(previous / 'tasks/0/oracle_valid.json', {'old': 'oracle'})
    before = {str(p.relative_to(previous)): p.read_bytes() for p in previous.rglob('*') if p.is_file()}
    config = runner.prepare(source, baseline, output, continue_from=previous)
    assert config['continued_from'] == str(previous)
    assert config['target_input_count'] == 2
    assert config['logical_call_cap'] == 6
    assert read(output / 'tasks/0/plain_fill/round_000.json') == batch['arms']['plain']
    assert read(output / 'tasks/0/calls/plain/request.json') == planned
    assert not (output / 'tasks/0/inputs.json').exists()
    assert not (output / 'tasks/0/result.json').exists()
    assert not (output / 'tasks/0/oracle_valid.json').exists()
    assert before == {str(p.relative_to(previous)): p.read_bytes() for p in previous.rglob('*') if p.is_file()}
    config['settings']['input_budget'] = 100
    save(previous / 'config_snapshot.json', config)
    with pytest.raises(ValueError, match='Continuation requires'):
        runner.prepare(source, baseline, tmp_path / 'mismatch', continue_from=previous)
