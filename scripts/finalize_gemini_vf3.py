"""Historical VF3/replacement/rollback reader; never launches a retired generator."""
import json
from pathlib import Path
import sys

D=Path(__file__).resolve().parent
if (D/'runtime').exists():
    sys.path.insert(0,str(D/'runtime'))
else:
    D=Path(sys.argv[1]).resolve()
    sys.path.insert(0,str(D/'runtime'))
from final.src.audits.detection_kinds import classify_arm,kind_counts,strongest_kind
from final.src.runtime.artifacts import digest,save


def read(p):return json.loads(p.read_text())


def merge(*maps):
    result={}
    for mapping in maps:
        for k,v in mapping.items():
            if k not in result or strongest_kind({result[k]['kind'],v['kind']})==v['kind']:result[k]=v
    return result


def main():
    config=read(D/'config_snapshot.json');maps={};expected={};references={}
    cohort=read(D/'cohort.json')
    all_tasks={t['task_id'] for t in cohort['tasks']}
    eligible={t['task_id']:{str(p['id']) for p in t['programs'] if p['base']['status']=='pass'}
        for t in cohort['tasks'] if t['generated']==10 and t['base_pass']>0}
    assert len(all_tasks)==164 and len(eligible)==157 and sum(map(len,eligible.values()))==1454
    def collect(source,arms):
        summary=read(source/'result_digest.json');assert summary['evaluated_base_pass']==1454
        rows=[read(p) for p in (source/'task_receipts').glob('*.json')]
        assert len(rows)==164 and all(r['state'] in ('complete','skipped') for r in rows)
        result={arm:{} for arm in arms};seen=set()
        for receipt in rows:
            leaf=Path(receipt['generation_directory'])
            for path in (leaf/'tasks').glob('*/result.json'):
                r=read(path);task=r['task_id'];assert task not in seen;seen.add(task)
                if r.get('skip'):
                    assert task not in eligible
                    continue
                assert set(map(str,r['outcomes']))==eligible[task]
                tests=read(path.parent/'oracle_valid.json')['tests']
                for arm in arms:
                    for i in r['arm_indices'][arm]:
                        t=tests[i];k=(task,t['input_key'])
                        assert expected.setdefault(k,t['expected'])==t['expected']
            for arm in arms:result[arm]=merge(result[arm],classify_arm(leaf,arm))
        for arm in arms:assert len(result[arm])==summary['arms'][arm]['detected']
        assert seen==all_tasks
        return result
    maps.update(collect(D,config['arms']))
    baseline=Path(config['gemini_v2_source']);old=collect(baseline,['plain','ep_bva_v2','decision_table_v2']);maps.update(old)
    cf=collect(Path(config['gemini_cf_source']),['control_flow']);maps.update(cf)
    suites={'V2':['ep_bva_v2','decision_table_v2'],'VF3_cu':['ep_bva_vf3','decision_table_vf3'],
        'Replacement':['ep_bva_vf3_replace','decision_table_vf3_replace'],
        'EP_replace_DT_rollback':['ep_bva_vf3_replace','decision_table_vf3_prompt_rollback']}
    unions={}
    for label,arms in suites.items():
        for suffix,extra in [('',[]),('+Plain',['plain']),('+Plain+CF',['plain','control_flow'])]:
            unions[label+suffix]=kind_counts(merge(*(maps[a] for a in arms+extra)))
    result={'singles':{a:kind_counts(m) for a,m in maps.items()},'unions':unions,
        'new_model_calls':0,'new_native_calls':0,'baseline_source':str(baseline)}
    save(D/'SAVED_COMPARISON.json',result)
    lines=['# Gemini VF3 — so với saved V2, Plain và CF','',
        'Đủ157eligible tasks/1454PUT. DetectedPUT theo reference, chưa phải confirmed semantic bugs. '
        'BaselineV2 và Plain dùng Gemini catalogue full;CF dùng originalGemini full4. Reference data và expected outputs trùng khi gộp. '
        'Không chạy lại baseline hoặc oracle. Không call/input/context-matched; kết quả mô tả saved pools.','',
        '| Arm hoặc union | PUT /1454 | Wrong-value | Exception | Resource | Non-resource |',
        '|---|---:|---:|---:|---:|---:|']
    for label,r in {**result['singles'],**unions}.items():
        lines.append(f"| {label} | {r['total']} | {r['wrong_value']} | {r['crash']} | {r['resource']} | {r['non_resource']} |")
    lines+=['','Config/budget thực tế và usage gồm unknown attempts trong config_snapshot.json/result_digest.json. '
        'V2context18192,1call/task,20inputs;VF3context12288,tối đa2calls/task,20+10hoặc20fixed. '
        'Completion4096/native8s. Resource gồm timeout/MemoryError/RecursionError;kind mạnh nhất ưu tiênwrong-value.']
    (D/'SAVED_COMPARISON_REPORT.md').write_text('\n'.join(lines)+'\n')


if __name__=='__main__':main()
