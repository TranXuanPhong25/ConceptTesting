"""Summarize frozen Gemini outputs and typed saved baselines; never execute workload."""
import json
from pathlib import Path

from final.src.audits.detection_kinds import classify_arm, kind_counts, strongest_kind
from final.src.modular.call_builder import CallBuilder
from final.src.benchmarks.datasets import load_tasks
from final.src.runtime.artifacts import digest, save


def merge(*maps):
    result={}
    for mapping in maps:
        for key,row in mapping.items():
            if key not in result or strongest_kind({result[key]['kind'],row['kind']})==row['kind']:
                result[key]=row
    return result


def typed(mapping,tasks):
    result={}
    for key,row in mapping.items():
        task=tasks[key[0]];builder=CallBuilder.for_source(task['prompt'],task['entry_point'])
        witnesses=[]
        for witness in row['inputs']:
            try:builder.validate_call(witness)
            except (ValueError,TypeError,SyntaxError,KeyError,RecursionError):continue
            witnesses.append(witness)
        if witnesses:result[key]={**row,'inputs':witnesses,'kind':strongest_kind({w['kind'] for w in witnesses})}
    return result


def main(directory=None):
    output=Path(directory or Path(__file__).resolve().parent)
    config=json.loads((output/'config_snapshot.json').read_text())
    tasks={t['task_id']:t for t in load_tasks()}
    cohort=json.loads((output/'cohort.json').read_text())
    eligible={t['task_id']:{str(p['id']) for p in t['programs'] if p['base']['status']=='pass'}
              for t in cohort['tasks'] if t['generated']==10 and t['base_pass']>0}
    expectations={};maps={};raw_counts={};mechanism={}
    def read(path):
        return json.loads(path.read_text())
    sources=[{'label':'current','directory':str(output),'arms':{a:a for a in config['arms']}},*config['saved_comparison_sources']]
    for source in sources:
        root=Path(source['directory']);summary=read(root/'result_digest.json')
        assert summary['evaluated_base_pass']==sum(map(len,eligible.values()))
        receipts=[read(p) for p in (root/'task_receipts').glob('*.json')]
        assert len(receipts)==164 and all(r['state'] in ('complete','skipped') for r in receipts)
        owned={a:{} for a in source['arms']};seen=set()
        for receipt in receipts:
            leaf=Path(receipt['generation_directory'])
            for path in (leaf/'tasks').glob('*/result.json'):
                row=read(path);task=row['task_id'];assert task not in seen;seen.add(task)
                if row.get('skip'):assert task not in eligible;continue
                assert set(map(str,row['outcomes']))==eligible[task]
                for test in read(path.parent/'oracle_valid.json')['tests']:
                    identity=(task,test['input_key'])
                    assert expectations.setdefault(identity,test['expected'])==test['expected']
                for p in (path.parent/'evaluation').glob('*.json'):read(p)
                if source['label']=='current':
                    for arm in config['arms']:
                        gp=path.parent/arm/'generation.json'
                        if not gp.exists():continue
                        batch=read(gp)
                        stats=mechanism.setdefault(arm,{'tasks':0,'membership_ready_tasks':0,'swap_tasks':0,'swaps':0,
                            'targets':0,'target_hits':0,'obligations':0,'obligation_hits':0,'observations':0})
                        stats['tasks']+=1;stats['membership_ready_tasks']+=bool(batch.get('membership_ready'))
                        swaps=batch.get('replacement',{}).get('replacements',[])
                        stats['swap_tasks']+=bool(swaps);stats['swaps']+=len(swaps)
                        coverage=batch.get('target_coverage',{})
                        stats['targets']+=coverage.get('total') or 0
                        stats['target_hits']+=coverage.get('selected_covered',coverage.get('covered')) or 0
                        stats['observations']+=batch.get('observation_count',0)
                        stats['ordered_trace_observations']=stats.get('ordered_trace_observations',0)+sum(
                            'line_events' in r for r in batch.get('candidate_receipts',[]))
                        stats['guard_events']=stats.get('guard_events',0)+sum(
                            len(r.get('line_events',[])) for r in batch.get('candidate_receipts',[]))
                        stats['feedback_rounds']=stats.get('feedback_rounds',0)+sum(
                            r.get('round',0)>0 for r in batch.get('rounds',[]))
                        for obligation in batch.get('obligations',[]):
                            stats['obligations']+=1
                            stats['obligation_hits']+=obligation.get('new_membership',{}).get('status')=='hit'
            for alias,arm in source['arms'].items():owned[alias]=merge(owned[alias],classify_arm(leaf,arm))
        assert seen==set(tasks)
        for alias,arm in source['arms'].items():
            assert len(owned[alias])==summary['arms'][arm]['detected']
            raw_counts[alias]=kind_counts(owned[alias]);maps[alias]=typed(owned[alias],tasks)
    baseline=merge(*(maps[a] for a in ('plain','ep_bva_v2','decision_table_v2','old_cf')))
    current=merge(*(maps[a] for a in config['arms']))
    current_label='current_replacement_pair' if len(config['arms'])==2 else 'current_four_arms' if len(config['arms'])==4 else 'current_arms'
    unions={'saved_baseline':kind_counts(baseline),current_label:kind_counts(current),
            'saved_baseline_plus_current':kind_counts(merge(baseline,current))}
    novelty={arm:kind_counts({k:r for k,r in maps[arm].items() if k not in baseline}) for arm in config['arms']}
    comparisons={new:{'gained':kind_counts({k:r for k,r in maps[new].items() if k not in maps[old]}),
                      'lost':kind_counts({k:r for k,r in maps[old].items() if k not in maps[new]}),
                      'shared':len(maps[new].keys()&maps[old].keys())}
                 for new,old in config['saved_arm_pairs'].items()}
    incremental={}
    for label,pool in {'plain':maps['plain'], 'ep_bva_dt':merge(maps['ep_bva_v2'],maps['decision_table_v2']),
                       'plain_ep_bva_dt_cf':baseline}.items():
        incremental[label]={'baseline':kind_counts(pool),
            'added':kind_counts({k:r for k,r in current.items() if k not in pool}),
            'baseline_only':kind_counts({k:r for k,r in pool.items() if k not in current}),
            'shared':len(current.keys()&pool.keys()),'union':kind_counts(merge(pool,current))}
    result={'singles':{a:kind_counts(m) for a,m in maps.items()},'raw_before_type_filter':raw_counts,
        'unions':unions,'novel_over_saved_baseline':novelty,'old_to_new':comparisons,
        'incremental_vs_saved':incremental,
        'mechanism':mechanism,'source_artifacts_verified':None,'new_model_calls':0,'new_native_calls':0}
    save(output/'SAVED_COMPARISON.json',result)
    lines=['# '+config['run_name'],'',
        'Kết quả mô tả saved input pools; chưa chứng minh causal superiority. '
        'Đủ157eligible tasks/1454PUT trên164slots. Baseline được lọc lại bằng type admission hiện tại trên saved '
        'confirming witnesses, không chạy lại model/reference/PUT. Dataset/contracts/reference và expected outputs '
        'được đối chiếu; không cộng raw totals cũ chưa lọc. DetectedPUT theo oracle, chưa phải confirmed semantic bugs.',
        '', '| Arm/union | PUT /1454 | Wrong-value | Exception | Resource |','|---|---:|---:|---:|---:|']
    for label,row in {**result['singles'],**unions}.items():
        lines.append(f"| {label} | {row['total']} | {row['wrong_value']} | {row['crash']} | {row['resource']} |")
    lines+=['','Gain ngoài từng saved baseline (đơn vị PUT, không phải input; không có baseline workload mới):',
        '```json',json.dumps(incremental,ensure_ascii=False,indent=2),'```']
    lines+=['',f"Mỗi arm mới tối đa2calls/task,20retained inputs;{config['settings']['input_tokens']}completion/"
        f"{config['settings']['context_tokens']}context/native{config['settings']['timeout_seconds']}s. "
        f"Cap{config['logical_call_cap']}logical/{config['completion_attempt_cap']}physical attempts, không reset retry history. Usage/tokens/unknown attempts "
        'thực tế trong progress.json. VF3 dùng JSON-object+local schema validator; CF/Obligation dùng native feedback '
        'không PUT return values. Các run cũ khác input/call/context budgets và type admission; không matched-causal claim.',
        '', 'Treatment: số task có membership và swap, số input được thay; target hits/selected targets và '
        'obligation hits/declared obligations là diagnostics, không phải số bugs. Zero selected targets không là100%.',
        '```json',json.dumps(mechanism,ensure_ascii=False,indent=2),'```']
    (output/'SAVED_COMPARISON_REPORT.md').write_text('\n'.join(lines)+'\n')


if __name__=='__main__':main()
