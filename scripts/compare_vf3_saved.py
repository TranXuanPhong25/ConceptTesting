"""Historical V2/VF3/replacement/rollback pools; no model/reference/PUT execution."""
import itertools
import json
from pathlib import Path

from final.src.audits.detection_kinds import classify_arm, kind_counts, strongest_kind
from final.src.runtime.artifacts import digest, save

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT/'final/out/vf3_v2_saved_comparison_20261116'
SOURCES = {
    'v2':ROOT/'final/out/console_resume_7557c4df-b77a-47d4-bfc0-8810d6baf73c',
    'vf3':ROOT/'final/out/qwen_vf3_isolated_resume11_20261115_101041',
    'ep_replace':ROOT/'final/out/console_277cec47-1b91-4e54-be18-9170a5f8c0c9/run',
    'dt_replace':ROOT/'final/out/console_884841ed-6a5f-45ff-9d7c-527c435186de/run',
    'dt_rollback':ROOT/'final/out/console_8cf80a90-4f91-4cdb-8b1b-96f4d280953f/run',
    'cf':ROOT/'final/out/qwen_cf_v1_finish3_20261115/variants/original_cf',
    'obligation':ROOT/'final/out/qwen_cf_v1_finish3_20261115/variants/obligation_v1',
}
ARMS = {'v2':{'ep_v2':'ep_bva_v2','dt_v2':'decision_table_v2'},
    'vf3':{'plain':'plain','ep_vf3':'ep_bva_vf3','dt_vf3':'decision_table_vf3'},
    'ep_replace':{'ep_replace':'ep_bva_vf3_replace'},
    'dt_replace':{'dt_replace':'decision_table_vf3_replace'},
    'dt_rollback':{'dt_rollback':'decision_table_vf3_prompt_rollback'},
    'cf':{'cf':'control_flow'},'obligation':{'obligation':'control_flow_obligation'}}


def merge(*maps):
    result={}
    for mapping in maps:
        for key,row in mapping.items():
            if key not in result or strongest_kind({result[key]['kind'],row['kind']})==row['kind']:
                result[key]=row
    return result


def counts(mapping):
    return {**kind_counts(mapping),'tasks_detected':len({k[0] for k in mapping})}


def main():
    expected={};maps={};inputs={};costs={}
    def read(path):
        return json.loads(path.read_text())
    cohort=read(SOURCES['vf3']/'cohort.json')
    eligible={t['task_id']:{str(p['id']) for p in t['programs'] if p['base']['status']=='pass'}
        for t in cohort['tasks'] if t['generated']==10 and t['base_pass']>0}
    assert len(eligible)==157 and sum(map(len,eligible.values()))==1454
    for label,source in SOURCES.items():
        summary=read(source/'result_digest.json')
        assert summary['evaluated_base_pass']==1454
        if (source/'task_receipts').exists():
            receipts=[read(p) for p in (source/'task_receipts').glob('*.json')]
            assert len(receipts)==164
            assert all(r['state'] in ('complete','skipped') for r in receipts)
            leaves=[Path(r['generation_directory']) for r in receipts]
        else:
            leaves=[source]
        owned={arm:{} for arm in ARMS[label]};pools={arm:set() for arm in ARMS[label]}
        seen=set();call_dirs=set()
        for leaf in leaves:
            for p in (leaf/'tasks').glob('*/result.json'):
                row=read(p);task_id=row['task_id'];assert task_id not in seen;seen.add(task_id)
                call_dirs.add(p.parent/'calls')
                if row.get('skip'):continue
                assert set(map(str,row['outcomes']))==eligible[task_id]
                tests=read(p.parent/'oracle_valid.json')['tests']
                for alias,arm in ARMS[label].items():
                    for i in row['arm_indices'][arm]:
                        test=tests[i];key=(task_id,test['input_key'])
                        if key in expected:assert expected[key]==test['expected']
                        else:expected[key]=test['expected']
                        pools[alias].add(key)
                for evidence in (p.parent/'evaluation').glob('*.json'):read(evidence)
            for alias,arm in ARMS[label].items():owned[alias]=merge(owned[alias],classify_arm(leaf,arm))
        assert len(seen)==164
        for alias,arm in ARMS[label].items():
            assert len(owned[alias])==summary['arms'][arm]['detected']
            maps[alias]=owned[alias];inputs[alias]=pools[alias]
            calls=[];attempts=[]
            names=(arm,arm+'_initial',arm+'_feedback',arm+'_propose',arm+'_construct',arm+'_round_0',arm+'_round_1')
            for directory in call_dirs:
                for call in directory.iterdir() if directory.exists() else []:
                    if call.name in names or any(call.name.startswith(n+'_unknown_attempt_') for n in names):
                        if (call/'response.json').exists():calls.append(read(call/'response.json'))
                        if (call/'attempt.json').exists():attempts.append(read(call/'attempt.json'))
            costs[alias]={'received_responses':len(calls),'attempts':len(attempts),
                'known_tokens':sum(c.get('usage',{}).get('total_tokens',0) for c in calls),
                'unknown_attempts':sum(a.get('state')!='received' for a in attempts)}
    suites={'V2':['ep_v2','dt_v2'],'VF3_cu':['ep_vf3','dt_vf3'],
        'Replacement':['ep_replace','dt_replace'],'EP_replace_DT_rollback':['ep_replace','dt_rollback'],
        'EP_v2_DT_replace':['ep_v2','dt_replace'],'EP_v2_DT_rollback':['ep_v2','dt_rollback'],
        'EP_vf3_DT_replace':['ep_vf3','dt_replace']}
    combinations={};extras={}
    for name,arms in suites.items():
        for suffix,additions in [('',[]),('+Plain',['plain']),('+Plain+CF_goc',['plain','cf']),
                                 ('+Plain+Obligation_V1',['plain','obligation']),
                                 ('+Plain+CF_goc+Obligation_V1',['plain','cf','obligation'])]:
            names=arms+additions;mapping=merge(*(maps[n] for n in names))
            combinations[name+suffix]={**counts(mapping),'unique_valid_inputs':len(set().union(*(inputs[n] for n in names)))}
        for addition in ('plain','cf','obligation'):
            base=merge(*(maps[n] for n in arms+(['plain'] if addition!='plain' else [])))
            extra={k:v for k,v in maps[addition].items() if k not in base}
            extras[name+'+'+addition]={'counts':counts(extra),'puts':[{'task_id':k[0],'put_id':k[1],**v} for k,v in sorted(extra.items())]}
    baseline=merge(*(maps[n] for n in ('ep_v2','dt_v2','plain','cf')))
    novel={}
    for name in ('ep_vf3','dt_vf3','ep_replace','dt_replace','dt_rollback'):
        extra={k:v for k,v in maps[name].items() if k not in baseline}
        novel[name]={'counts':counts(extra),'puts':[{'task_id':k[0],'put_id':k[1],**v} for k,v in sorted(extra.items())]}
    comparisons={}
    for left,right in [('ep_v2','ep_vf3'),('ep_v2','ep_replace'),('dt_v2','dt_vf3'),('dt_v2','dt_replace'),('dt_v2','dt_rollback'),('dt_rollback','dt_replace')]:
        comparisons[left+'_to_'+right]={'gained':counts({k:v for k,v in maps[right].items() if k not in maps[left]}),
            'lost':counts({k:v for k,v in maps[left].items() if k not in maps[right]}),'shared':len(maps[left].keys()&maps[right].keys())}
    assert counts(maps['ep_v2'])['total']==81 and counts(maps['dt_v2'])['total']==96
    assert combinations['V2']['total']==113 and combinations['VF3_cu']['total']==145
    result={'singles':{n:{**counts(m),'unique_valid_inputs':len(inputs[n]),**costs[n]} for n,m in maps.items()},
        'combinations':combinations,'marginal_gains':extras,'novel_over_V2_Plain_CF':novel,'comparisons':comparisons,
        'sources':{n:str(p) for n,p in SOURCES.items()},'verified_data_hashes':None,
        'verified_artifact_count':None,'new_model_calls':0,'new_native_calls':0}
    save(OUT/'RESULTS.json',result)
    lines=['# V2 và VF3 — Qwen, saved-only comparison','',
        'Đủ157eligible tasks/1454PUT,164task slots. Detection theo reference oracle, chưa phải confirmed semantic bugs. '
        'Plain cố định là VF3 Plain101PUT; CF gốc39PUT và obligationV153PUT được báo riêng. '
        'Tổng hợp saved outcomes theo task/PUT và expected outputs; không kiểm source hash hoặc input freeze. '
        'Không model/native calls mới.','',
        '| Arm | PUT /1454 | Wrong-value | Exception | Resource | Non-resource | Valid unique inputs | Responses | Known tokens |',
        '|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for name,row in result['singles'].items():
        lines.append(f"| {name} | {row['total']} | {row['wrong_value']} | {row['crash']} | {row['resource']} | {row['non_resource']} | {row['unique_valid_inputs']} | {row['received_responses']} | {row['known_tokens']} |")
    lines+=['','| Bộ / union | PUT /1454 | Wrong-value | Exception | Resource | Non-resource |',
        '|---|---:|---:|---:|---:|---:|']
    for name,row in combinations.items():lines.append(f"| {name} | {row['total']} | {row['wrong_value']} | {row['crash']} | {row['resource']} | {row['non_resource']} |")
    lines+=['','## Giới hạn kết luận','',
        'V2:20inputs/1call/context8192. VF3 cũ:20+10inputs/tối đa2calls/context12288, prompt khuyến khích large inputs. '
        'Replacement:20retained inputs/tối đa2calls/context12288, wording small/bounded; DTrollback:20+10/context12288 cùng wording rollback. '
        'Completion4096/native8s giữ nguyên. Input pools, calls và tokens không matched; random variation cùng thay đổi prompt/schema/feedback không được tách causal. '
        'Unknown historical attempts không tính chi phí bằng0. Union là hợp saved detections; không chạy lại combined suite dưới timeout mới. '
        'Strongest kind: wrong-value > exception > resource; resource không chỉ timeout. Gained/lost và marginal PUT evidence trong RESULTS.json.']
    (OUT/'REPORT.md').write_text('\n'.join(lines)+'\n')
    print(json.dumps({'singles':result['singles'],'combinations':combinations,'comparisons':comparisons},ensure_ascii=False))


if __name__=='__main__':main()
