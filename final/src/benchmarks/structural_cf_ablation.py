"""Pin the baseline CF runner with semantic obligations removed."""
from pathlib import Path

SYSTEM = (
    'Use the specification, numbered source, CFG arcs and static may-def-use to construct '
    'test inputs for structural coverage targets. Treat missing traces as unknown. '
    'Return data only. Do not generate expected outputs, assertions, executable Python or '
    'imports. Keep calls novel and within the signature and trusted contract.'
)

CONTRACT = (
    'Return a JSON object with an inputs array. Every row has arguments (a JSON object '
    'keyed by exact parameter names) and target_id (an ID from coverage_targets or null). '
    'Use the supplied coverage targets, baseline and seed_feedback when available. '
    'For an arc, work backward from the destination and satisfy the preceding guards. '
    'Give distinct inputs up to input_budget. Use reasonably sized inputs.'
)


def structural_payload(payload):
    visible = {key:value for key,value in payload.items() if key not in ('obligations','soft_examples')}
    visible['mode'] = 'structural_coverage'
    original_contract = payload['response_contract']
    retry = ''
    for marker in (' Previous propose response failed (', ' The previous proposal failed to parse ('):
        if marker in original_contract:
            retry = original_contract[original_contract.index(marker):]
            break
    if 'prior_stage_summary' in payload:
        prior = ' The baseline includes prior VF3 calls. Use the remaining gaps and avoid duplicates.'
    else:
        prior = ''
    visible['response_contract'] = CONTRACT + prior + retry
    return visible


def replace(path, old, new, *, append=''):
    source = path.read_text()
    assert source.count(old) == 1, (path, old)
    source = source.replace(old, new, 1) + append
    compile(source, str(path), 'exec')
    path.write_text(source)


def pin(runtime):
    root = Path(runtime)/'final/src'
    module = root/'modular/spec_obligation'
    replace(module/'prompts.py',
            "'content': json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}",
            "'content': json.dumps(structural_payload(payload), ensure_ascii=False, separators=(',', ':'))}",
            append='\n\nfrom final.src.benchmarks.structural_cf_ablation import structural_payload\n')
    replace(module/'prompts.py',
            "request = [{'role': 'system', 'content': system}, *history,",
            "request = [{'role': 'system', 'content': STRUCTURAL_SYSTEM}, *history,",
            append='from final.src.benchmarks.structural_cf_ablation import SYSTEM as STRUCTURAL_SYSTEM\n')
    replace(module/'arm.py',
            '                obligations, errors = parse_obligations(raw, evidence, limit=OBLIGATION_LIMIT)',
            '                obligations, errors = [], []')
    replace(module/'arm.py',
            "supplied_obligations = {row['id'] for row in payload['obligations']}",
            "supplied_obligations = set()")
    path = root/'benchmarks/vf3_control_flow.py'
    text = path.read_text()
    start = text.index('def handoff(')
    end = text.index('\n\ndef generate_stage', start)
    replace(path, text[start:end], '''def handoff(prior_store, context):
    relative = f'{context.task_directory}/vf3_prior_inputs.json'
    receipt = prior_store.read(relative)
    context.extensions['prior_stage_inputs'] = receipt['inputs']
    context.artifacts.write(relative, receipt)
''')


if __name__ == '__main__':
    import sys
    pin(sys.argv[1])
