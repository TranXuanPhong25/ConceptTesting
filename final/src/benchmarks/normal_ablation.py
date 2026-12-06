"""Paired concept ablations using the shared benchmark decoder, oracle and scorer."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
import fcntl
import json
import os
from pathlib import Path
import shutil
import sys
import time

from pydantic import Field, create_model as pydantic_model

from final.src.benchmarks.datasets import DatasetLoader
from final.src.benchmarks.vf3_control_flow import handoff
from final.src.models import create_model
from final.src.models.core_model import ModelResponse
from final.src.modular.arm_names import REPAIRED_OBLIGATION_ARM_NAME as CF, VF3_HYBRID_ARM_NAMES as VF3
from final.src.modular.artifacts import ArtifactStore
from final.src.modular.black_box import EpBvaArm, DecisionTableArm
from final.src.modular.black_box.catalogue import Schema
from final.src.modular.black_box.vf3_hybrid import StructuredCatalogueArm
from final.src.modular.calls import RecordedModelCalls, structured_format
from final.src.modular.cohort import call_usage
from final.src.modular.context import PipelineSettings, TaskContext
from final.src.modular.generators import MethodInputGenerator
from final.src.modular.input_prompts import render_input_prompt
from final.src.modular.pipeline import generate_task_inputs
from final.src.modular.plain import PlainArm
from final.src.modular.put_evaluation import evaluate_puts
from final.src.modular.reference_oracle import run_reference_oracle
from final.src.modular.spec_obligation import RepairedControlFlowObligationArm
from final.src.runtime.artifacts import save
from final.src.runtime.contracts import bound_call_key


def read(path):
    return json.loads(Path(path).read_text())


INPUT_AUDIT = (
    'Review the specification and visible implementations for cases missed by the retained inputs. '
    'Apply the same testing technique as in the original request. '
    'Return only JSON {"inputs":[{"arguments":{"exact_parameter_name":"value"}}]}. '
    'Generate up to 20 new distinct inputs. Do not repeat base examples or retained_inputs. '
    'Do not return a catalogue, predicates, coverage labels, assertions or expected outputs.'
)

CF_SYSTEM = (
    'Generate novel contract-valid function inputs using the specification, numbered source, '
    'CFG and supplied observations. Treat missing traces as unknown. '
    'Follow the response contract. Do not generate expected outputs, assertions or executable code.'
)


class InputsOnlyArm(StructuredCatalogueArm):
    """Keep technique guidance and two calls, without structured concept output."""

    def __init__(self, base):
        self.base = base
        self.name = base.name

    def build_prompt(self, packet):
        return self.base.build_prompt(packet) if isinstance(self.base, PlainArm) else render_input_prompt(packet)

    def build_guidance(self, packet):
        if isinstance(self.base, PlainArm):
            return ''
        guidance = self.base.guidance.replace(' List classes and boundaries in the catalogue.', '')
        guidance = guidance.replace(' List the rules in the catalogue.', '')
        return guidance + '\n\nSOFT EXAMPLE (another domain; adapt only useful ideas):\n' + self.base.soft_example

    def build_catalogue_type(self, *args):
        return self.base.build_catalogue_type(*args)

    def normalize_catalogue(self, *args, **kwargs):
        return self.base.normalize_catalogue(*args, **kwargs)

    def summarize_catalogue(self, catalogue):
        return {}

    def response_type(self, task, *, builder=None):
        response = EpBvaArm().response_type(task, builder=builder)
        original_input = response.model_fields['inputs'].annotation.__args__[0]
        arguments = original_input.model_fields['arguments'].annotation
        record = pydantic_model('ArgumentsOnlyInput', __base__=Schema, arguments=(arguments, ...))
        return pydantic_model('InputsOnlyResponse', __base__=Schema,
                              inputs=(list[record], Field(max_length=20)))

    def generate(self, context):
        settings = context.settings
        request = self.build_messages(context.packet)
        response = context.calls.complete(
            context.task_number, f'{self.name}_initial', request,
            temperature=settings.input_temperature, max_tokens=settings.input_tokens,
            seed=settings.input_seed + context.task_number,
            response_format=(None if isinstance(self.base, PlainArm) else structured_format(
                self.response_type(context.task, builder=context.call_builder).model_json_schema())),
        )
        first, _ = self._decode_inputs(response, context)
        first = self._novel_inputs(context, first)
        inputs = list(first['inputs'])
        rounds = [{'call_name': f'{self.name}_initial'}]
        context.artifacts.write(f'{context.task_directory}/{self.name}/first_round_inputs.json', inputs)
        request = [*request, {'role': 'user', 'content': json.dumps({
            'instruction': INPUT_AUDIT,
            'retained_inputs': [{key: row[key] for key in ('args', 'kwargs')} for row in inputs],
        }, ensure_ascii=False, separators=(',', ':'))}]
        result = dict(first)
        if context.calls.token_count(request) + settings.input_tokens + 128 <= settings.context_tokens:
            second = self._novel_inputs(context, self._run_round2(
                context, call_name=f'{self.name}_feedback', messages=request), inputs)
            inputs.extend(second['inputs'])
            result['rejected'] = first['rejected'] + second['rejected']
            result['response_repairs'] = first.get('response_repairs', []) + second.get('response_repairs', [])
            rounds.append({'call_name': f'{self.name}_feedback'})
        else:
            result['feedback_skip'] = 'prompt_too_large'
        return {**result, 'inputs': inputs, 'rounds': rounds, 'status': 'generated',
                'catalogue_status': 'off', 'catalogue': None}


def cf_payload(context, payload):
    """Keep structural evidence and feedback identical in scope across CF variants."""
    payload = deepcopy(payload)
    concept = context.extensions['ablation_concept']
    old_contract = payload['response_contract']
    retry = ''
    for marker in (' Previous propose response failed (', ' The previous proposal failed to parse ('):
        if marker in old_contract:
            retry = old_contract[old_contract.index(marker):]
            break
    contract = (
        'Return a JSON object with inputs FIRST. Every input has arguments keyed by exact parameter '
        'names and target_id (an ID from coverage_targets or null). '
        'Use the specification, source, CFG, baseline and seed_feedback when supplied. '
        'For an arc, satisfy the preceding guards and work backward from its destination. '
        'Generate up to input_budget distinct contract-valid inputs, avoiding prior and base calls. '
        'Even with no uncovered structural targets, use the budget for distinct functional contrasts '
        'supported by the specification and visible implementations. Keep inputs reasonably sized. '
    )
    if concept:
        if payload['phase'] == 'propose':
            contract += (
                'After inputs, return up to 6 obligations with program_id, line, requirement, pattern, '
                'scenario, instruction, counterexample, predicate and strategies. '
                'Use Python predicates over exact parameter names; strategies must be an object, use {} when unsupported. '
            )
        else:
            contract += 'Use the supplied obligations to construct additional functional contrasts. '
            if 'predicate_review' in old_contract:
                contract += (
                    'Review each supplied predicate against the specification, draft_inputs and seed_feedback. '
                    'After inputs, return predicate_review records with obligation_id and concise feedback '
                    'explaining any issue and the correction reflected in the returned inputs. '
                )
    else:
        payload.pop('obligations', None)
        payload.pop('soft_examples', None)
        payload['mode'] = 'structural_coverage'
        contract += 'Return inputs only; do not output obligations, predicates or sampling strategies. '
    payload['response_contract'] = contract + retry
    return payload


def pin_cf(runtime):
    """Apply experiment-only controls without changing the production CF implementation."""
    root = Path(runtime) / 'final/src/modular/spec_obligation'
    path = root / 'prompts.py'
    text = path.read_text()
    old = "json.dumps(payload, ensure_ascii=False, separators=(',', ':'))"
    assert text.count(old) == 1
    text = text.replace(old, "json.dumps(cf_payload(context, payload), ensure_ascii=False, separators=(',', ':'))")
    old = '    budget = context.settings.context_tokens - context.settings.input_tokens - 128\n'
    assert text.count(old) == 1
    text = text.replace(old, '    from final.src.benchmarks.normal_ablation import CF_SYSTEM, cf_payload\n'
                              '    system = CF_SYSTEM\n' + old)
    path.write_text(text)
    path = root / 'arm.py'
    text = path.read_text()
    edits = {
        "            if phase == 'construct' and not (targets or selected_obligations or failed_proposal):\n                break\n": '',
        "supplied_obligations = {row['id'] for row in payload['obligations']}":
            "supplied_obligations = {row['id'] for row in payload.get('obligations', [])}",
        '                obligations, errors = parse_obligations(raw, evidence, limit=OBLIGATION_LIMIT)':
            "                obligations, errors = (parse_obligations(raw, evidence, limit=OBLIGATION_LIMIT)\n                                       if context.extensions['ablation_concept'] else ([], []))",
        '        targets = list(prompted_targets.values())\n        for obligation in selected_obligations:':
            "        targets = list(prompted_targets.values())\n        for obligation in (selected_obligations if context.extensions['ablation_sampling'] else ()):",
    }
    for old, new in edits.items():
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    compile(text, str(path), 'exec')
    path.write_text(text)


class ReplayCalls(RecordedModelCalls):
    def complete(self, task_number, call_name, messages, **kwargs):
        prefix = f'tasks/{task_number}/calls/{call_name}'
        expected = {'messages': messages, **kwargs}
        if expected.get('response_format') is None:
            expected.pop('response_format', None)
        assert self.artifacts.read(prefix + '/request.json') == expected, (task_number, call_name)
        return ModelResponse(**self.artifacts.read(prefix + '/response.json'))


def first_round_result(context, arm, result):
    """Attribute already evaluated failures to the first-round input subset."""
    if context.inputs.get('skip'):
        return {'detected_put_ids': [], 'valid_inputs': 0}
    prefix = f'{context.task_directory}/{arm}'
    if context.artifacts.exists(prefix + '/first_round_inputs.json'):
        first = context.artifacts.read(prefix + '/first_round_inputs.json')
    else:
        request = context.artifacts.read(f'{context.task_directory}/calls/{arm}_feedback/request.json')
        first = json.loads(request['messages'][-1]['content'])['retained_inputs']
    keys = {bound_call_key(context.call_builder.bind_call(row)) for row in first}
    oracle = context.artifacts.read(f'{context.task_directory}/oracle_valid.json')
    indices = {i for i in oracle['arm_indices'][arm]
               if bound_call_key(context.call_builder.bind_call(oracle['tests'][i])) in keys}
    return {'valid_inputs': len(indices), 'detected_put_ids': [
        put for put, outcome in result['outcomes'].items() if indices.intersection(outcome['failing'])]}


def reuse_full(output, config, tasks):
    """Combine the two already generated no-feedback arms; never regenerate responses."""
    destination = output / 'vf3_full'
    if (destination / 'reuse_receipt.json').exists():
        return
    for task in tasks:
        number = task['task_id'].split('/')[-1]
        folder = destination / 'tasks' / number
        folder.mkdir(parents=True, exist_ok=True)
        arms = {}
        for arm in VF3:
            source = Path(config['full_sources'][arm]) / 'tasks' / number
            batch = read(source / 'inputs.json')
            if batch.get('skip'):
                save(folder / 'inputs.json', batch)
                save(folder / 'packet.json', {'task_id': task['task_id'], 'skip': batch['skip']})
                break
            arms[arm] = batch['arms'][arm]
            shutil.copytree(source / arm, folder / arm, dirs_exist_ok=True)
            for call in (f'{arm}_initial', f'{arm}_feedback'):
                call_source = source / 'calls' / call
                if not call_source.exists():
                    call_source = Path(config['source']) / 'vf3/tasks' / number / 'calls' / call
                shutil.copytree(call_source, folder / 'calls' / call, dirs_exist_ok=True)
            shutil.copyfile(source / 'packet.json', folder / 'packet.json')
        else:
            save(folder / 'inputs.json', {'task_id': task['task_id'], 'arms': arms})
    save(destination / 'reuse_receipt.json', {'sources': config['full_sources'], 'new_model_calls': 0,
                                             'note': 'Hợp hai arm không feedback đã sinh độc lập; giữ nguyên request/response.'})


VARIANTS = (
    ('ep_no_concept', VF3[0]), ('dt_no_concept', VF3[1]), ('plain_two_rounds', 'plain'),
    ('cf_regular', CF), ('cf_concept', CF), ('cf_concept_no_sampling', CF),
)


def run(output, config, profile):
    os.environ['FINAL_ENDPOINT_ENV_FILE'] = str(profile)
    os.environ['CONCEPTTESTER_WORKSPACE'] = config['workspace']
    dataset = DatasetLoader('he-py')
    tasks, metadata = dataset.load_pipeline_inputs()
    cohort = {row['task_id']: row for row in read(Path(config['runtime']) / 'cohort.json')['tasks']}
    assert len(tasks) == len(cohort) == 164
    settings = PipelineSettings(input_budget=20, input_tokens=10000, context_tokens=40128,
                                input_temperature=.7, input_seed=314159, reference_seed=271828,
                                timeout_seconds=8, scorer='confirm_first_failures')
    model = create_model(backend='qwen', model_name=config['model_name'], context=settings.context_tokens)
    save(output / 'endpoint_readiness.json', model.check_endpoint())
    reuse_full(output, config, tasks)

    def progress(variant, phase, done=0, errors=()):
        save(output / 'status.json', {'state': 'running', 'variant': variant, 'phase': phase,
             'tasks_done': done, 'total_tasks': 164, 'errors': list(errors), 'pid': os.getpid(), 'updated_utc': time.time()})

    def context_for(task, store, calls):
        key = task['task_id']
        context = TaskContext(task, metadata[key], store, settings, calls=calls, cohort_task=cohort[key])
        source_task = Path(config['source']) / 'vf3' / context.task_directory
        context.packet = (read(source_task / 'packet.json') if (source_task / 'packet.json').exists()
                          else {'task_id': key, 'skip': read(source_task / 'inputs.json')['skip']})
        return context

    stores = {'vf3_full': ArtifactStore(output / 'vf3_full')}
    for variant, arm in VARIANTS:
        store = ArtifactStore(output / variant)
        stores[variant] = store
        errors = []

        def generate(task):
            calls = (ReplayCalls if variant == 'cf_concept_no_sampling' else RecordedModelCalls)(model, store)
            context = context_for(task, store, calls)
            if not context.packet.get('skip'):
                if arm == CF:
                    handoff(stores['vf3_full'], context)
                    context.extensions.update(ablation_concept=variant != 'cf_regular',
                                              ablation_sampling=variant == 'cf_concept')
                    method = RepairedControlFlowObligationArm()
                    if variant == 'cf_concept_no_sampling':
                        source = output / 'cf_concept' / context.task_directory
                        target = store.path(context.task_directory)
                        for name in ('calls', CF + '/prior', CF + '/traces'):
                            if (source / name).exists() and not (target / name).exists():
                                shutil.copytree(source / name, target / name)
                else:
                    base = PlainArm() if arm == 'plain' else EpBvaArm() if arm == VF3[0] else DecisionTableArm()
                    method = InputsOnlyArm(base)
                    context.packet['prompt_tokens'] = {arm: calls.token_count(method.build_messages(context.packet))}
            else:
                method = InputsOnlyArm(PlainArm())
            store.write(context.task_directory + '/packet.json', context.packet)
            generate_task_inputs(context, MethodInputGenerator((method,), prepare_packet=False))

        progress(variant, 'generation')
        with ThreadPoolExecutor(max_workers=config['generation_workers']) as pool:
            futures = {pool.submit(generate, task): task['task_id'] for task in tasks}
            for done, future in enumerate(as_completed(futures), 1):
                try:
                    future.result()
                except Exception as error:
                    errors.append({'task_id': futures[future], 'error_type': type(error).__name__,
                                   'error_message': str(error)[:500]})
                    save(output / variant / 'generation_errors.json', errors)
                progress(variant, 'generation', done, errors)
        if errors:
            raise RuntimeError(f'{variant}: {len(errors)} task generation lỗi; giữ checkpoint để kiểm tra.')

    references = dataset.load_reference_programs()
    results = {}
    for variant, store in stores.items():
        names = VF3 if variant == 'vf3_full' else (dict(VARIANTS)[variant],)
        if variant == 'vf3_full':
            arms = {}
            for arm in VF3:
                hits, first_hits, count, first_count = set(), set(), 0, 0
                source_store = ArtifactStore(Path(config['full_sources'][arm]), read_only=True)
                for task in tasks:
                    context = context_for(task, source_store, None)
                    generate_task_inputs(context, None)
                    row = source_store.read(f'{context.task_directory}/result.json')
                    found = row.get('arms', {}).get(arm, {})
                    hits.update((task['task_id'], str(put)) for put in found.get('detected_put_ids', []))
                    count += found.get('valid_inputs', 0)
                    first = first_round_result(context, arm, row)
                    first_hits.update((task['task_id'], str(put)) for put in first['detected_put_ids'])
                    first_count += first['valid_inputs']
                arms[arm] = {'detected_puts': sorted(hits), 'valid_inputs': count,
                             'first_round_detected_puts': sorted(first_hits), 'first_round_valid_inputs': first_count}
            results[variant] = {'arms': arms, 'usage': call_usage(store.directory),
                                'evaluation_reused': True, 'new_model_calls': 0}
            save(output / 'partial_results.json', results)
            continue
        progress(variant, 'waiting_native_lock')
        with Path(config['native_lock']).open('a+') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            first, full = {arm: set() for arm in names}, {arm: set() for arm in names}
            first_inputs, valid_inputs = dict.fromkeys(names, 0), dict.fromkeys(names, 0)
            skips = {}
            for done, task in enumerate(tasks, 1):
                context = context_for(task, store, None)
                generate_task_inputs(context, None)
                path = f'{context.task_directory}/result.json'
                if store.exists(path):
                    result = store.read(path)
                else:
                    run_reference_oracle(context, reference_programs=references)
                    result = evaluate_puts(context)
                if result.get('skip'):
                    reason = result['skip']
                    skips[reason] = skips.get(reason, 0) + 1
                for arm in names:
                    row = result.get('arms', {}).get(arm, {})
                    full[arm].update((task['task_id'], str(put)) for put in row.get('detected_put_ids', []))
                    valid_inputs[arm] += row.get('valid_inputs', 0)
                    if arm != CF:
                        cut = first_round_result(context, arm, result)
                        first[arm].update((task['task_id'], str(put)) for put in cut['detected_put_ids'])
                        first_inputs[arm] += cut['valid_inputs']
                progress(variant, 'evaluation', done)
            results[variant] = {'arms': {arm: {'detected_puts': sorted(full[arm]), 'valid_inputs': valid_inputs[arm],
                          **({'first_round_detected_puts': sorted(first[arm]), 'first_round_valid_inputs': first_inputs[arm]}
                             if arm != CF else {})}
                          for arm in names}, 'skips': skips, 'usage': call_usage(store.directory)}
            save(output / 'partial_results.json', results)
    vf3 = set().union(*(set(map(tuple, row['detected_puts'])) for row in results['vf3_full']['arms'].values()))
    for variant in ('cf_regular', 'cf_concept', 'cf_concept_no_sampling'):
        own = set(map(tuple, results[variant]['arms'][CF]['detected_puts']))
        results[variant]['additional_to_full_vf3'] = sorted(own - vf3)
        results[variant]['vf3_cf_union'] = len(vf3 | own)
    save(output / 'result_digest.json', {'evaluable_puts': 1345, 'vf3_full_union': len(vf3), 'variants': results})
    progress('all', 'complete', 164)
    save(output / 'status.json', {**read(output / 'status.json'), 'state': 'complete'})


if __name__ == '__main__':
    output, profile = map(Path, sys.argv[1:])
    with (output / '.worker.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            run(output, read(output / 'config_snapshot.json'), profile)
        except BaseException as error:
            status = read(output / 'status.json') if (output / 'status.json').exists() else {}
            save(output / 'status.json', {**status, 'state': 'failed', 'error_type': type(error).__name__})
            raise
