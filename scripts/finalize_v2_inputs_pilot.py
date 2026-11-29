"""Compare pilot receipts with saved V2; no model or program execution."""
from collections import Counter
import json
from pathlib import Path

from final.src.audits.detection_kinds import classify_arm,kind_counts
from final.src.audits.detection_kinds import strongest_kind
from final.src.modular.call_builder import CallBuilder
from final.src.runtime.artifacts import save,digest


def merge(*maps):
    result={}
    for mapping in maps:
        for key,row in mapping.items():
            if key not in result or strongest_kind({result[key]['kind'],row['kind']})==row['kind']:
                result[key]=row
    return result


def collect(leaf,arm,tasks):
    mapping={}
    for key,row in classify_arm(leaf,arm).items():
        builder=CallBuilder.for_source(tasks[key[0]]['prompt'],tasks[key[0]]['entry_point'])
        witnesses=[]
        for witness in row['inputs']:
            try:builder.validate_call(witness)
            except (ValueError,TypeError,SyntaxError,KeyError,RecursionError):continue
            witnesses.append(witness)
        if witnesses:
            mapping[key]={**row,'inputs':witnesses,'kind':strongest_kind({w['kind'] for w in witnesses})}
    return mapping


def main(directory=None):
    out=Path(directory or Path(__file__).resolve().parent)
    cfg=json.loads((out/'config_snapshot.json').read_text());base=Path(cfg['baseline_source'])
    tasks={t['task_id']:t for t in [json.loads(line) for line in (out/'runtime/final/data/humaneval.jsonl').read_text().splitlines() if line.strip()]}
    maps={label:{a:{} for a in cfg['arms']} for label in ['baseline','inputs_only']}
    costs={label:Counter() for label in maps};task_costs={label:{} for label in maps}
    expected={};valid_baseline=Counter()
    def read(p):
        return json.loads(p.read_text())
    original_cohort=read(base/'cohort.json');assert read(out/'cohort.json')==original_cohort
    expected_puts={t['task_id']:{str(p['id']) for p in t['programs'] if p['base']['status']=='pass'}
                   for t in original_cohort['tasks'] if int(t['task_id'].split('/')[-1]) in cfg['task_numbers']}
    for number in cfg['task_numbers']:
        task=tasks[f'HumanEval/{number}'];builder=CallBuilder.for_source(task['prompt'],task['entry_point'])
        br=read(base/f'task_receipts/{number}.json');nr=read(out/f'task_receipts/{number}.json')
        for r in (br,nr):assert r['state']=='complete'
        for label,leaf in [('baseline',Path(br['generation_directory'])),('inputs_only',Path(nr['generation_directory']))]:
            for path in (leaf/f'tasks/{number}/evaluation').glob('*.json'):read(path)
            saved_result=read(leaf/f'tasks/{number}/result.json')
            assert set(map(str,saved_result['outcomes']))==expected_puts[task['task_id']]
            inputs=read(leaf/f'tasks/{number}/inputs.json')
            oracle=read(leaf/f'tasks/{number}/oracle_valid.json')
            for t in oracle['tests']:
                key=(task['task_id'],t['input_key']);assert expected.setdefault(key,t['expected'])==t['expected']
            for arm in cfg['arms']:
                maps[label][arm].update(collect(leaf,arm,tasks))
                response=read(leaf/f'tasks/{number}/calls/{arm}/response.json')
                read(leaf/f'tasks/{number}/calls/{arm}/request.json')
                costs[label]['calls']+=1
                local=task_costs[label].setdefault(number,Counter());local['calls']+=1
                for key in ['prompt_tokens','completion_tokens','total_tokens']:
                    value=response.get('usage',{}).get(key)
                    if type(value) in (int,float):costs[label][key]+=value;local[key]+=value
                    else:costs[label]['missing_usage_fields']+=1
                if label=='baseline':
                    for index in oracle['arm_indices'][arm]:
                        try:builder.validate_call(oracle['tests'][index])
                        except (ValueError,TypeError,SyntaxError,KeyError,RecursionError):continue
                        valid_baseline[arm]+=1
    unions={label:merge(*arms.values()) for label,arms in maps.items()}
    before=unions['baseline'];after=unions['inputs_only']
    diff={'gained':kind_counts({k:v for k,v in after.items() if k not in before}),
          'lost':kind_counts({k:v for k,v in before.items() if k not in after}),'shared':len(before.keys()&after.keys())}
    progress=read(out/'result_digest.json')
    assert progress['evaluated_base_pass']==cfg['base_pass_puts'] and not progress['generation_failures'] and not progress['evaluation_failures']
    result={'task_numbers':cfg['task_numbers'],'evaluated_base_pass':cfg['base_pass_puts'],
        'singles':{label:{a:kind_counts(m) for a,m in arms.items()} for label,arms in maps.items()},
        'unions':{label:kind_counts(m) for label,m in unions.items()},'comparison':diff,
        'known_costs':{k:dict(v) for k,v in costs.items()},'baseline_type_admitted_valid_inputs':dict(valid_baseline),
        'new_valid_inputs':{a:progress['arms'][a]['valid_inputs'] for a in cfg['arms']},
        'current_unknown_attempts':progress['unknown_attempt_records'],'concept_coverage':'off/unmeasured',
        'summarizer_model_calls':0,'summarizer_native_calls':0,
        'limits':f"{len(cfg['task_numbers'])}task historical comparison;not randomized causal or held-out confirmation"}
    if cfg.get('pilot_task_numbers'):
        pilot=set(cfg['pilot_task_numbers']);groups={}
        for label,numbers in [('pilot8',pilot),('remaining149',set(cfg['task_numbers'])-pilot)]:
            task_ids={f'HumanEval/{n}' for n in numbers}
            pools={name:{k:v for k,v in mapping.items() if k[0] in task_ids} for name,mapping in unions.items()}
            group_cost={name:dict(sum((counter for number,counter in mapping.items() if number in numbers),Counter()))
                        for name,mapping in task_costs.items()}
            groups[label]={'tasks':len(numbers),'PUTs':sum(len(expected_puts[t]) for t in task_ids),
                'unions':{name:kind_counts(m) for name,m in pools.items()},'known_costs':group_cost,
                'gained':kind_counts({k:v for k,v in pools['inputs_only'].items() if k not in pools['baseline']}),
                'lost':kind_counts({k:v for k,v in pools['baseline'].items() if k not in pools['inputs_only']})}
        result['groups']=groups
    save(out/'SAVED_COMPARISON.json',result)
    b=costs['baseline']['total_tokens'];n=costs['inputs_only']['total_tokens']
    task_count=len(cfg['task_numbers']);call_cap=cfg['logical_call_cap']
    lines=['# '+cfg['run_name'],'',
        f"Đủ{task_count}task/{cfg['base_pass_puts']}PUT. Union baseline{len(before)}PUT → inputs-only{len(after)}PUT; gained{diff['gained']['total']},lost{diff['lost']['total']},shared{diff['shared']}. "
        'Đây là historical saved V2 comparison,cùng public packets và settings;chưa chứng minh causal hoặc held-out generalization. Concept guidance giữ,mechanical coverage off/chưa đo.','',
        '| Pool/arm | PUT phát hiện | Wrong-value | Exception | Resource |','|---|---:|---:|---:|---:|']
    for label,arms in maps.items():
        for arm,m in {**arms,'union':unions[label]}.items():
            k=kind_counts(m);lines.append(f"|{label}/{arm}|{k['total']}|{k['wrong_value']}|{k['crash']}|{k['resource']}|")
    lines+=['',f'Known tokens baseline{b:,} → inputs-only{n:,};tỷ lệ{n/b:.3f}. '
        f'{call_cap}received calls/pool,4096completion/18192context tokens/call,20inputs/task/arm,native8giây,temp0.7,seeds314159/271828. '
        f"Baseline responses reuse,không gọi lại model. Cumulative cap{call_cap}logical/{cfg['completion_attempt_cap']}physical attempts,không feedback hoặc retryextension. "
        f"Run có{progress['unknown_attempt_records']}unknown attempts;usage chưa biết không tính0. Token là usage ghi nhận,không phải tiềnUSD.",
        '',f'Valid input records baseline(type-filter)={dict(valid_baseline)},inputs-only={result["new_valid_inputs"]}. '
        'DetectedPUT là reference disagreements theo oracle,không tự động là confirmed semantic bugs. '
        'Không tune theo known outcomes hoặc tự mở rộng cohort.','', 'Config/cost breakdown:', '```json',json.dumps(result,ensure_ascii=False,indent=2),'```']
    if cfg.get('imported_responses'):
        lines+=['',f"Đã import{cfg['imported_responses']}responses từ source{cfg.get('source_flow_run_id')};usage trên là cumulative,không cộng lần nữa. "
                f"Received responses mới={progress['received_responses']-cfg['imported_responses']}. "
                'Pilot8 và phần149task còn lại được báo riêng trong groups;không coi phần còn lại là held-out confirmation.']
    (out/'SAVED_COMPARISON_REPORT.md').write_text('\n'.join(lines)+'\n')


if __name__=='__main__':main()
