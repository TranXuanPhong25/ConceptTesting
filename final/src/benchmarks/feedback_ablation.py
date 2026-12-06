"""Replay or change one component of a completed HumanEval+ VF3 → CF run."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
import fcntl
import json
import os
from pathlib import Path
import shutil
import sys

from final.src.benchmarks.datasets import DatasetLoader
from final.src.models import create_model
from final.src.models.core_model import ModelResponse
from final.src.modular import selected_arms
from final.src.modular.arm_names import REPAIRED_OBLIGATION_ARM_NAME as CF, VF3_HYBRID_ARM_NAMES as VF3
from final.src.modular.artifacts import ArtifactStore
from final.src.modular.calls import RecordedModelCalls
from final.src.modular.context import PipelineSettings, TaskContext
from final.src.modular.generators import MethodInputGenerator
from final.src.modular.input_contract import validate_generated_inputs
from final.src.modular.pipeline import generate_task_inputs
from final.src.modular.put_evaluation import evaluate_puts
from final.src.modular.reference_oracle import run_reference_oracle
from final.src.runtime.artifacts import save
from final.src.runtime.contracts import bound_call_key

ARMS = (*VF3, CF)
VARIANTS = (
    *(('cut', (arm,)) for arm in ARMS),
    *(('no_feedback', (arm,)) for arm in VF3),
    ('no_put', VF3),
)


def read(path):
    return json.loads(path.read_text())


def request_without_feedback(messages):
    modified = deepcopy(messages)
    payload = json.loads(modified[-1]['content'])
    if 'feedback' not in payload:
        return messages
    del payload['feedback']
    payload['instruction'] = payload['instruction'].replace(
        'Feedback shows catalogue matches before the benchmark contract is checked.\n', ''
    ).replace('1. Cover any missed_targets or unknown_targets listed below.\n', '')
    modified[-1]['content'] = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
    return modified


class PairedCalls(RecordedModelCalls):
    """Replay identical source calls and send modified follow-up requests once."""

    def __init__(self, model, store, source_task, arm):
        super().__init__(model, store)
        self.source_task = source_task
        self.arm = arm
        self.used = []

    def token_count(self, messages):
        call = self.source_task/'calls'/f'{self.arm}_feedback'
        if (call/'request.json').is_file() and read(call/'request.json')['messages'] == messages:
            count = read(call/'response.json')['usage'].get('prompt_tokens')
            if count:
                return count
        return super().token_count(messages)

    def complete(self, task_number, call_name, messages, *, temperature, max_tokens, seed, response_format=None):
        directory = self.source_task/'calls'/call_name
        original = read(directory/'request.json')
        options = {'temperature':temperature, 'max_tokens':max_tokens, 'seed':seed}
        assert all(original[key] == value for key,value in options.items()), call_name
        assert original.get('response_format') == response_format, call_name
        assert original['messages'] == messages, call_name
        if call_name.endswith('_feedback'):
            messages = request_without_feedback(messages)
        cached = original['messages'] == messages
        response = (ModelResponse(**read(directory/'response.json')) if cached else
                    super().complete(task_number,call_name,messages,response_format=response_format,**options))
        self.used.append({'call':call_name,'reused':cached,'usage':response.usage})
        return response


def packet_without_puts(packet, generator, calls):
    packet = deepcopy(packet)
    blocks = packet['prompt_blocks']
    context, marker, _ = blocks['task_context'].partition('\nBASE-PASSING IMPLEMENTATIONS (original line labels):\n')
    assert marker
    blocks['task_context'] = context + '\n'
    for key in ('intro','plain_intro','catalogue_intro'):
        blocks[key] = blocks[key].replace('in these base-passing implementations.', 'of the specified function.')
    packet['visible_put_ids'] = []
    packet['prompt_tokens'] = {arm.name:calls.token_count(arm.build_messages(packet)) for arm in generator.methods}
    return packet


def source_arm_result(row, arm):
    record = row.get('arms', {}).get(arm, {})
    return {'detected_put_ids':record.get('detected_put_ids', []), 'valid_inputs':record.get('valid_inputs', 0)}


def first_round_result(context, source_task, arm, result):
    """Project saved PUT outcomes onto calls that were retained before round 2."""
    oracle = read(source_task/'oracle_valid.json')
    full = read(source_task/'inputs.json')['arms'][arm]['inputs']
    r2 = source_task/'calls'/f'{arm}_feedback'/'request.json'
    first = (json.loads(read(r2)['messages'][-1]['content'])['retained_inputs']
             if r2.is_file() else full)
    assert first == [{key:row[key] for key in ('args','kwargs')} for row in full[:len(first)]], arm
    builder = context.typed_call_builder()
    survivor_indices = oracle['catalogue_valid_input_indices'][arm]
    first_keys = {bound_call_key(builder.validate_call(full[index]))
                  for index in survivor_indices if index < len(first)}
    selected = {i for i in oracle['arm_indices'][arm]
                if bound_call_key(builder.validate_call(oracle['tests'][i])) in first_keys}
    assert len(selected)==len(first_keys), arm
    return {'detected_put_ids':[put for put, outcome in result['outcomes'].items()
                               if selected.intersection(outcome['failing'])], 'valid_inputs':len(selected)}


def prepare_context(task, metadata, cohort, settings, store, model, source_task, mode, arm_names):
    arms = selected_arms(arm_names)
    generator = MethodInputGenerator(arms)
    calls = (RecordedModelCalls(model,store) if mode == 'no_put' else
             PairedCalls(model,store,source_task,arm_names[0]))
    context = TaskContext(task, metadata, store, settings, calls, cohort_task=cohort)
    context.packet = read(source_task/'packet.json')
    if context.packet.get('skip'):
        return context,generator
    if mode == 'no_put':
        context.packet = packet_without_puts(context.packet,generator,calls)
    if arm_names == (CF,):
        context.extensions['prior_stage_inputs'] = read(source_task/'vf3_prior_inputs.json')['inputs']
        requests = {}
        for phase in ('propose','propose_retry'):
            file = source_task/'calls'/f'{CF}_{phase}'/'request.json'
            if file.is_file():
                requests[phase] = read(file)['messages']
        context.extensions.update(ablation_requests=requests,cut_construct=True)
        for folder in ('prior','traces'):
            original = source_task/CF/folder
            if original.is_dir():
                shutil.copytree(original,store.path(f'{context.task_directory}/{CF}/{folder}'),dirs_exist_ok=True)
    packet_name=f'{context.task_directory}/packet.json'
    store.write(packet_name,context.packet)
    return context,generator


def stage_results(source, tasks):
    return {stage:{task['task_id']:read(source/stage/'tasks'/task['task_id'].split('/')[-1]/'result.json')
                   for task in tasks} for stage in ('vf3','control_flow')}


def summarize(task_results):
    found = {arm:set() for arm in ARMS}
    valid = dict.fromkeys(ARMS,0)
    for task_id, arms in task_results.items():
        for arm, result in arms.items():
            found[arm].update((task_id,str(put)) for put in result['detected_put_ids'])
            valid[arm] += result['valid_inputs']
    vf3 = found[VF3[0]] | found[VF3[1]]
    return {'arms':{arm:{'detected':len(found[arm]),'valid_inputs':valid[arm]} for arm in ARMS},
            'vf3_union':len(vf3),'full_union':len(vf3|found[CF]),
            'detected_puts':sorted(vf3|found[CF]),'vf3_detected_puts':sorted(vf3)}


def usage_summary(receipts):
    totals = {'new_responses':sum(not row['reused'] for row in receipts),
              'reused_responses':sum(row['reused'] for row in receipts)}
    for key in ('completion_tokens','prompt_tokens'):
        totals[key] = sum((row['usage'].get(key) or 0) for row in receipts)
    return totals


def generate_variant(tasks, metadata, cohort, settings, store, model, source, mode, names, workers, publish):
    def generate(task):
        key=task['task_id']
        directory=f"tasks/{key.split('/')[-1]}"
        source_task=source/directory
        if store.exists(f'{directory}/inputs.json'):
            context=TaskContext(task,metadata[key],store,settings,cohort_task=cohort[key])
            context.packet=store.read(f'{directory}/packet.json') if store.exists(f'{directory}/packet.json') else read(source_task/'packet.json')
            generate_task_inputs(context,None)
            return context
        context,generator=prepare_context(task,metadata[key],cohort[key],settings,store,model,source_task,mode,names)
        generate_task_inputs(context,generator)
        if isinstance(context.calls,PairedCalls):
            store.write(f'{context.task_directory}/paired_calls.json',context.calls.used)
        return context

    publish(0)
    contexts=[]
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures=[executor.submit(generate,task) for task in tasks]
        for done,future in enumerate(as_completed(futures),1):
            contexts.append(future.result())
            if done%10==0 or done==len(tasks):
                publish(done)
    return contexts


def evaluate_variant(contexts, references, publish):
    rows = {}
    publish(0)
    for done, context in enumerate(sorted(contexts, key=lambda item: item.task_number), 1):
        path = f'{context.task_directory}/result.json'
        if context.artifacts.exists(path):
            row = context.artifacts.read(path)
        else:
            run_reference_oracle(context, reference_programs=references)
            row = evaluate_puts(context)
        rows[row['task_id']] = row
        if done % 10 == 0 or done == len(contexts):
            publish(done)
    return rows


def run(output, plan, *, generation_only=False, evaluation_only=False):
    source = Path(plan['source'])
    config = read(source/'config_snapshot.json')
    source_plan = read(source/'launch_plan.json')
    os.environ['FINAL_ENDPOINT_ENV_FILE'] = source_plan['endpoint_env_file']
    os.environ['CONCEPTTESTER_WORKSPACE'] = source_plan['workspace']
    dataset = DatasetLoader('he-py')
    tasks, metadata = dataset.load_pipeline_inputs()
    cohort = {r['task_id']:r for r in read(Path(source_plan['runtime'])/'cohort.json')['tasks']}
    settings = PipelineSettings(input_budget=config['inputs_per_task'],input_tokens=config['completion_tokens'],
        context_tokens=config['context_tokens'],input_temperature=config['temperature'],input_seed=config['seed'],
        reference_seed=config['reference_seed'],timeout_seconds=config['timeout_seconds'],scorer=config['scorer'])
    live = create_model(backend='qwen',model_name=config['model_name'],context=settings.context_tokens)
    if generation_only:
        source_vf3=source/'vf3'
        assert sum(1 for _ in source_vf3.glob('tasks/*/inputs.json'))==len(tasks)
        assert sum(1 for _ in source_vf3.glob('tasks/*/calls/*/response.json'))==config['logical_call_cap_by_stage']['vf3']
        live.check_endpoint()
        completed=[]
        for mode,names in VARIANTS:
            if mode=='cut' or names==(CF,):
                continue
            label=mode+'_'+(names[0] if len(names)==1 else 'vf3')
            store=ArtifactStore(output/label)

            def progress(done):
                save(output/'status.json',{'state':'running','phase':'generation','variant':label,
                    'tasks_done':done,'total_tasks':len(tasks),'early_generation':True})

            generate_variant(tasks,metadata,cohort,settings,store,live,source_vf3,
                             mode,names,plan['generation_workers'],progress)
            completed.append(label)
        save(output/'early_vf3_generation.json',{'variants':completed,'tasks_per_variant':len(tasks)})
        save(output/'status.json',{'state':'waiting_baseline','early_generation_complete':True})
        return

    references = dataset.load_reference_programs()
    if evaluation_only:
        generated = read(output/'early_vf3_generation.json')
        assert generated['tasks_per_variant'] == len(tasks)
        completed = []
        for label in generated['variants']:
            store = ArtifactStore(output/label)
            contexts = [
                TaskContext(task, metadata[task['task_id']], store, settings, cohort_task=cohort[task['task_id']])
                for task in tasks
            ]
            for context in contexts:
                context.inputs = store.read(f'{context.task_directory}/inputs.json')
                validate_generated_inputs(context.inputs, task_id=context.task['task_id'])

            def progress(done):
                save(output/'status.json', {'state':'running','phase':'evaluation','variant':label,
                    'tasks_done':done,'total_tasks':len(tasks),'early_evaluation':True})

            evaluate_variant(contexts, references, progress)
            completed.append(label)
        save(output/'early_vf3_evaluation.json', {'variants':completed,'tasks_per_variant':len(tasks)})
        save(output/'status.json', {'state':'waiting_baseline','early_generation_complete':True,
                                    'early_evaluation_complete':True})
        return
    rows = stage_results(source,tasks)
    baseline = {k:{arm:source_arm_result(rows['control_flow' if arm==CF else 'vf3'][k],arm)
                   for arm in ARMS} for k in cohort}
    metrics = {'baseline':summarize(baseline)}
    expected = read(source/'result_digest.json')
    assert all(metrics['baseline'][key]==expected[key] for key in ('vf3_union','full_union'))

    def publish(variant, phase, done):
        save(output/'status.json',{'state':'running','variant':variant,'phase':phase,
                                   'tasks_done':done,'total_tasks':len(tasks)})
        save(output/'partial_results.json',metrics)

    for mode, names in VARIANTS:
        label = mode + '_' + (names[0] if len(names)==1 else 'vf3')
        stage = 'control_flow' if names==(CF,) else 'vf3'
        store = ArtifactStore(output/label)
        changed = deepcopy(baseline)
        if mode=='cut' and stage=='vf3':
            arm=names[0]
            receipts=[]
            for task in tasks:
                key=task['task_id']
                result=rows[stage][key]
                if result.get('skip'):
                    continue
                context=TaskContext(task,metadata[key],store,settings)
                source_task=source/stage/context.task_directory
                changed[key][arm]=first_round_result(context,source_task,arm,result)
                response=source_task/'calls'/f'{arm}_initial'/'response.json'
                if response.is_file():
                    receipts.append({'reused':True,'usage':read(response)['usage']})
            usage=usage_summary(receipts)
        else:
            contexts=generate_variant(tasks,metadata,cohort,settings,store,live,source/stage,
                mode,names,plan['generation_workers'],lambda done:publish(label,'generation',done))
            rows_for_variant=evaluate_variant(contexts,references,lambda done:publish(label,'evaluation',done))
            for key,row in rows_for_variant.items():
                for arm in names:
                    changed[key][arm]=source_arm_result(row,arm)
            receipts=[{'reused':False,'usage':read(path)['usage']}
                      for path in store.directory.glob('tasks/*/calls/*/response.json')]
            receipts.extend(item for path in store.directory.glob('tasks/*/paired_calls.json')
                            for item in read(path) if item['reused'])
            usage=usage_summary(receipts)
        metrics[label]={**summarize(changed), 'target_arms':list(names),'mode':mode,
                        'changed_arms_usage':usage}
        publish(label,'complete',len(tasks))
    result={'evaluable_puts':expected['evaluable_puts'],'tasks':len(tasks),'variants':metrics}
    save(output/'result_digest.json',result)
    save(output/'status.json',{'state':'complete','tasks_done':len(tasks)})
    return result


def main():
    output=Path(sys.argv[1]).resolve()
    with (output/'.worker.lock').open('a+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        try:
            run(output,read(output/'config_snapshot.json'),generation_only=sys.argv[2:]==['--generation-only'],
                evaluation_only=sys.argv[2:]==['--evaluation-only'])
        except BaseException as error:
            status=read(output/'status.json')
            save(output/'status.json',{**status,'state':'failed','error_type':type(error).__name__})
            raise


if __name__ == '__main__':
    main()
