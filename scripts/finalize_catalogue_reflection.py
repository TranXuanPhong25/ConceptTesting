"""Saved-only full reflection comparison and mechanism accounting."""
from collections import Counter
import json
from pathlib import Path

from final.src.audits.detection_kinds import classify_arm, kind_counts, strongest_kind
from final.src.modular.call_builder import CallBuilder
from final.src.runtime.artifacts import save


def merge(*maps):
    result={}
    for mapping in maps:
        for key,row in mapping.items():
            if key not in result or strongest_kind({result[key]['kind'],row['kind']})==row['kind']:
                result[key]=row
    return result


def collect(leaf,arm,tasks):
    result={}
    for key,row in classify_arm(leaf,arm).items():
        builder=CallBuilder.for_source(tasks[key[0]]['prompt'],tasks[key[0]]['entry_point'])
        witnesses=[]
        for witness in row['inputs']:
            try:builder.validate_call(witness)
            except (ValueError,TypeError,SyntaxError,KeyError,RecursionError):continue
            witnesses.append(witness)
        if witnesses:result[key]={**row,'inputs':witnesses,'kind':strongest_kind({w['kind'] for w in witnesses})}
    return result


def main(directory=None):
    out=Path(directory or Path(__file__).resolve().parent)
    def read(path):
        return json.loads(path.read_text())
    cfg=read(out/'config_snapshot.json');progress=read(out/'result_digest.json')
    assert progress['evaluated_base_pass']==cfg['base_pass_puts'] and not progress['generation_failures'] and not progress['evaluation_failures']
    tasks={t['task_id']:t for t in map(json.loads,(out/'runtime/final/data/humaneval.jsonl').read_text().splitlines())}
    current_label=cfg.get('comparison_pool_label','reflection')
    phases=cfg.get('call_phases',['initial','reflection'])
    sources={**{k:Path(v) for k,v in cfg['saved_comparison_sources'].items()},current_label:out}
    maps={label:{arm:{} for arm in cfg['arms']} for label in sources}
    costs={label:Counter() for label in sources};mechanism=Counter();expected={};references={};valid={label:Counter() for label in sources}
    cohort=read(out/'cohort.json')
    eligible={t['task_id']:{str(p['id']) for p in t['programs'] if p['base']['status']=='pass'} for t in cohort['tasks']}
    for label,source in sources.items():
        assert read(source/'cohort.json')==cohort
        for number in cfg['task_numbers']:
            receipt=read(source/f'task_receipts/{number}.json')
            assert receipt['state']=='complete'
            leaf=Path(receipt['generation_directory']);task=tasks[f'HumanEval/{number}']
            saved=read(leaf/f'tasks/{number}/result.json')
            assert set(map(str,saved['outcomes']))==eligible[task['task_id']]
            oracle=read(leaf/f'tasks/{number}/oracle_valid.json')
            for row in oracle['tests']:
                key=(number,row['input_key']);assert expected.setdefault(key,row['expected'])==row['expected']
            inputs=read(leaf/f'tasks/{number}/inputs.json')
            builder=CallBuilder.for_source(task['prompt'],task['entry_point'])
            for arm in cfg['arms']:
                name=arm if label==current_label else cfg.get('saved_source_arm_pairs',{}).get(label,cfg['saved_arm_pairs'])[arm]
                maps[label][arm].update(collect(leaf,name,tasks))
                for index in oracle['arm_indices'][name]:
                    try:builder.validate_call(oracle['tests'][index])
                    except (ValueError,TypeError,SyntaxError,KeyError,RecursionError):continue
                    valid[label][arm]+=1
                if label==current_label:
                    batch=inputs['arms'][name];material=batch.get('catalogue_stage',batch.get('initial_review_material',{}))
                    calls=leaf/f'tasks/{number}/calls'
                    call_names=[f'{name}_{phase}' for phase in phases if (calls/f'{name}_{phase}'/'response.json').is_file()]
                    mechanism['task_arm_batches']+=1
                    mechanism['two_call_batches']+=len(call_names)==2
                    for field in ('public_rationale_present','catalogue_present'):mechanism[field]+=bool(material.get(field))
                    skip=batch.get('generation_skip',batch.get('reflection_skip'))
                    if skip:mechanism['skipped_'+skip]+=1
                    mechanism['unexpected_inputs_ignored']+=bool(material.get('unexpected_inputs_ignored'))
                    if len(call_names)==2:
                        a=read(leaf/f'tasks/{number}/calls/{call_names[0]}/request.json')
                        b=read(leaf/f'tasks/{number}/calls/{call_names[1]}/request.json')
                        raw=read(leaf/f'tasks/{number}/calls/{call_names[0]}/response.json')
                        assert b['messages'][:-2]==a['messages'] and b['messages'][-2]=={'role':'assistant','content':raw['text']}
                        mechanism['exact_history_verified']+=1
                elif label=='prior_reflection':call_names=[name+'_initial',name+'_reflection']
                else:call_names=[name]
                for call in call_names:
                    response=read(leaf/f'tasks/{number}/calls/{call}/response.json')
                    read(leaf/f'tasks/{number}/calls/{call}/request.json');costs[label]['calls']+=1
                    for field in ('prompt_tokens','completion_tokens','total_tokens'):
                        value=response.get('usage',{}).get(field)
                        if type(value) in (int,float):costs[label][field]+=value
                        else:costs[label]['missing_usage_fields']+=1
    unions={label:merge(*arms.values()) for label,arms in maps.items()};after=unions[current_label]
    comparisons={label:{'gained':kind_counts({k:v for k,v in after.items() if k not in before}),
        'lost':kind_counts({k:v for k,v in before.items() if k not in after}),
        'shared':len(after.keys()&before.keys()),'union':kind_counts(merge(before,after))}
        for label,before in unions.items() if label!=current_label}
    prior=merge(unions['catalogue_on'],unions['inputs_only'])
    all_prior=merge(*(mapping for label,mapping in unions.items() if label!=current_label))
    result={'evaluated_base_pass':cfg['base_pass_puts'],'tasks':len(cfg['task_numbers']),
        'singles':{label:{a:kind_counts(m) for a,m in arms.items()} for label,arms in maps.items()},
        'unions':{label:kind_counts(m) for label,m in unions.items()},'comparisons':comparisons,
        'outside_both_saved_pools':kind_counts({k:v for k,v in after.items() if k not in prior}),
        'outside_all_saved_pools':kind_counts({k:v for k,v in after.items() if k not in all_prior}),
        'known_costs':{k:dict(v) for k,v in costs.items()},'valid_input_records':{k:dict(v) for k,v in valid.items()},
        'mechanism':dict(mechanism),'concept_coverage':'unverified-model-design' if current_label=='catalogue_then_inputs' else 'unverified-model-review',
        'unknown_attempts':progress['unknown_attempt_records'],'summarizer_model_calls':0,'summarizer_native_calls':0}
    lines=['# '+cfg['run_name'],'',
        f"{current_label} phát hiện {len(after)}/{cfg['base_pass_puts']} PUT trên {len(cfg['task_numbers'])} task; "
        f"ngoài cả hai saved pools: {result['outside_both_saved_pools']['total']} PUT. "
        'Historical comparison;callbudget vàprompt khác nhau,không chứng minh causal gain hoặc concept compliance.','',
        '| Pool | PUT phát hiện | Wrong-value | Exception | Resource |','|---|---:|---:|---:|---:|']
    for label,mapping in unions.items():
        k=kind_counts(mapping);lines.append(f"|{label}|{k['total']}|{k['wrong_value']}|{k['crash']}|{k['resource']}|")
    lines+=['',cfg['report_explanation'],'',
        'Known tokens là usage ghi nhận,không phải chi phí USD;missing/unknown usage không tính0. '
        'Catalogue/rationale presence và exact history được kiểm cấu trúc;EP completeness/BVA/DT semantics vẫn unverified. '
        'Known oracle issue HumanEval4/MAD có thể tạo falsepositive;không tune inputs theo outcome này.',
        '', '```json',json.dumps(result,ensure_ascii=False,indent=2),'```']
    save(out/'SAVED_COMPARISON.json',result);(out/'SAVED_COMPARISON_REPORT.md').write_text('\n'.join(lines)+'\n')


if __name__=='__main__':main()
