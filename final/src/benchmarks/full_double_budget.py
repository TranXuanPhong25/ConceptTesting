"""Full EP/BVA + DT -> CF with doubled input caps and unchanged token caps."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
import fcntl
import json
import os
from pathlib import Path
import sys

from final.src.benchmarks.datasets import DatasetLoader
from final.src.benchmarks.feedback_ablation import evaluate_variant
from final.src.benchmarks.normal_ablation import first_round_result
from final.src.benchmarks.vf3_control_flow import handoff, progress, summarize
from final.src.models import create_model
from final.src.modular import selected_arms
from final.src.modular.arm_names import VF3_HYBRID_ARM_NAMES as VF3, REPAIRED_OBLIGATION_ARM_NAME as CF
from final.src.modular.artifacts import ArtifactStore
from final.src.modular.black_box import EpBvaArm, DecisionTableArm
from final.src.modular.calls import RecordedModelCalls
from final.src.modular.context import PipelineSettings, TaskContext
from final.src.modular.generators import MethodInputGenerator
from final.src.modular.pipeline import generate_task_inputs
from final.src.runtime.artifacts import save


def read(path):
    return json.loads(Path(path).read_text())


def double_initial(messages):
    messages = deepcopy(messages)
    content = messages[1]['content']
    before, marker, after = content.partition('SPECIFICATION:\n')
    assert marker and 'Generate up to 20 small, distinct new calls' in before
    before = before.replace('Generate up to 20 small, distinct new calls', 'Generate up to 40 small, distinct new calls', 1)
    messages[1]['content'] = before + marker + after
    return messages


class TemplateCalls(RecordedModelCalls):
    """Keep the exact 1x prompt context; change only the input budget and generated state."""

    def __init__(self, model, artifacts, config, number):
        super().__init__(model, artifacts)
        self.original = {}
        self.instructions = {}
        for arm in VF3:
            base = Path(config['source']) / 'vf3/tasks' / str(number)
            self.original[arm] = read(base / 'calls' / f'{arm}_initial/request.json')
            source = Path(config['full_sources'][arm]) / 'tasks' / str(number)
            followup = read(source / 'calls' / f'{arm}_feedback/request.json')
            old = json.loads(followup['messages'][-1]['content'])
            assert 'feedback' not in old
            instruction = old['instruction']
            assert 'Generate up to 20 new distinct concrete inputs' in instruction
            self.instructions[arm] = instruction.replace('Generate up to 20 new distinct concrete inputs',
                                                         'Generate up to 40 new distinct concrete inputs')

    def messages(self, messages, arm):
        first = double_initial(self.original[arm]['messages'])
        if len(messages) == 2:
            return first
        payload = json.loads(messages[-1]['content'])
        assert 'feedback' not in payload
        payload['instruction'] = self.instructions[arm]
        return [*first, {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}]

    def token_count(self, messages):
        for arm in (EpBvaArm(), DecisionTableArm()):
            if messages[1]['content'].endswith(arm.round1_instruction):
                return self.model.tokens(self.messages(messages, arm.name))
        raise ValueError('Cannot identify full arm for prompt accounting')

    def complete(self, task_number, call_name, messages, **kwargs):
        arm = call_name.rsplit('_', 1)[0]
        if call_name.endswith('_initial'):
            original = self.original[arm]
            for key in ('temperature', 'seed', 'max_tokens'):
                assert kwargs[key] == original[key]
            schema = deepcopy(original['response_format'])
            schema['json_schema']['schema']['properties']['inputs']['maxItems'] = 40
            kwargs['response_format'] = schema
        return super().complete(task_number, call_name, self.messages(messages, arm), **kwargs)


def pin_budget(runtime):
    """Change fixed input caps in this run's snapshot only."""
    root = Path(runtime) / 'final/src/modular'
    path = root / 'arm_names.py'
    text = path.read_text()
    assert text.count('VF3_INPUTS_PER_ROUND = 20') == 1
    path.write_text(text.replace('VF3_INPUTS_PER_ROUND = 20', 'VF3_INPUTS_PER_ROUND = 40'))
    path = root / 'spec_obligation/arm.py'
    text = path.read_text()
    assert text.count('min(20, context.settings.input_budget)') == 1
    assert text.count("'selected_input_limit': 20") == 1
    text = text.replace('min(20, context.settings.input_budget)', 'min(40, context.settings.input_budget)')
    text = text.replace("'selected_input_limit': 20", "'selected_input_limit': 40")
    compile(text, str(path), 'exec')
    path.write_text(text)


def run(output, config, profile):
    os.environ['FINAL_ENDPOINT_ENV_FILE'] = str(profile)
    os.environ['CONCEPTTESTER_WORKSPACE'] = config['workspace']
    model = create_model(backend='qwen', model_name=config['model_name'], context=40128)
    save(output / 'endpoint_readiness.json', model.check_endpoint())
    dataset = DatasetLoader('he-py')
    tasks, metadata = dataset.load_pipeline_inputs()
    cohort = {row['task_id']: row for row in read(Path(config['runtime']) / 'cohort.json')['tasks']}
    assert len(tasks) == 164 and sum(row['base_pass'] for row in cohort.values()) == 1345
    settings = PipelineSettings(input_budget=40, input_tokens=10000, context_tokens=40128,
                                input_temperature=.7, input_seed=314159, reference_seed=271828,
                                timeout_seconds=8, scorer='confirm_first_failures')
    generated = {}
    for stage, names in config['stages'].items():
        store = ArtifactStore(output / stage)
        contexts = []
        generator = MethodInputGenerator(selected_arms(names), prepare_packet=False)
        errors = []

        def generate(task):
            context = TaskContext(task, metadata[task['task_id']], store, settings, cohort_task=cohort[task['task_id']])
            base = Path(config['source']) / 'vf3' / context.task_directory
            context.packet = (read(base / 'packet.json') if (base / 'packet.json').exists()
                              else {'task_id': task['task_id'], 'skip': read(base / 'inputs.json')['skip']})
            for key in ('intro', 'plain_intro', 'catalogue_intro'):
                blocks = context.packet.get('prompt_blocks', {})
                if key in blocks:
                    blocks[key] = blocks[key].replace('Generate up to 20', 'Generate up to 40', 1)
            if not context.packet.get('skip'):
                context.calls = (TemplateCalls(model, store, config, context.task_number)
                                 if stage == 'vf3' else RecordedModelCalls(model, store))
                if stage == 'control_flow':
                    handoff(generated['vf3'][0], context)
                    context.extensions.update(ablation_concept=True, ablation_sampling=True)
                else:
                    context.packet['prompt_tokens'] = {arm.name: context.calls.token_count(arm.build_messages(context.packet))
                                                        for arm in generator.methods}
            store.write(f'{context.task_directory}/packet.json', context.packet)
            generate_task_inputs(context, generator)
            return context

        progress(output, 'running', stage, step='generation', tasks_done=0, total_tasks=164)
        with ThreadPoolExecutor(max_workers=config['generation_workers']) as pool:
            futures = {pool.submit(generate, task): task['task_id'] for task in tasks}
            for done, future in enumerate(as_completed(futures), 1):
                try:
                    contexts.append(future.result())
                except Exception as error:
                    errors.append({'task_id': futures[future], 'error_type': type(error).__name__, 'error_message': str(error)[:500]})
                progress(output, 'running', stage, step='generation', tasks_done=done, total_tasks=164, errors=errors)
        if errors:
            save(output / stage / 'generation_errors.json', errors)
            raise RuntimeError(f'{stage}: {len(errors)} task lỗi, giữ nguyên checkpoint và retry cap.')
        generated[stage] = store, contexts
    evaluated = {}
    references = dataset.load_reference_programs()
    for stage, (store, contexts) in generated.items():
        progress(output, 'waiting_native_lock', stage, step='evaluation', tasks_done=0, total_tasks=164)
        with Path(config['native_lock']).open('a+') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            def update(done):
                progress(output, 'running', stage, step='evaluation', tasks_done=done, total_tasks=164)
            rows = evaluate_variant(contexts, references, update)
            evaluated[stage] = store, list(rows.values())
    result = summarize(config, evaluated)
    result['first_round_arms'] = {}
    for arm in VF3:
        found, inputs = set(), 0
        for context in generated['vf3'][1]:
            row = context.artifacts.read(f'{context.task_directory}/result.json')
            first = first_round_result(context, arm, row)
            found.update((context.task['task_id'], str(put)) for put in first['detected_put_ids'])
            inputs += first['valid_inputs']
        result['first_round_arms'][arm] = {'detected_puts': sorted(found), 'valid_inputs': inputs}
    save(output / 'result_digest.json', result)
    progress(output, 'complete', 'all', step='complete', tasks_done=164, total_tasks=164)


if __name__ == '__main__':
    output, profile = map(Path, sys.argv[1:])
    with (output / '.worker.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            run(output, read(output / 'config_snapshot.json'), profile)
        except BaseException as error:
            status = read(output / 'status.json')
            save(output / 'status.json', {**status, 'state': 'failed', 'error_type': type(error).__name__})
            raise
