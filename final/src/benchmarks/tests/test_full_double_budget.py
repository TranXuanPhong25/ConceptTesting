import json
from pathlib import Path
import shutil
import subprocess
import sys

from final.src.benchmarks.full_double_budget import double_initial, pin_budget, TemplateCalls
from final.src.modular.arm_names import VF3_HYBRID_ARM_NAMES
from final.src.modular.artifacts import ArtifactStore
from final.src.modular.calls import RecordedModelCalls


def test_initial_budget_changes_without_rewriting_the_specification():
    original = [{'role': 'system', 'content': 'system'}, {'role': 'user', 'content':
        'Generate up to 20 small, distinct new calls\nSPECIFICATION:\nReturn 20 when x is zero.'}]
    result = double_initial(original)
    assert result[1]['content'].startswith('Generate up to 40 small, distinct new calls')
    assert result[1]['content'].endswith('Return 20 when x is zero.')
    assert original[1]['content'].startswith('Generate up to 20')


def test_template_uses_40_inputs_and_keeps_token_caps(tmp_path, monkeypatch):
    source, full = tmp_path / 'source', tmp_path / 'full'
    initial = {'messages': [{'role': 'system', 'content': 'system'}, {'role': 'user', 'content':
                'Generate up to 20 small, distinct new calls\nSPECIFICATION:\nf'}],
               'response_format': {'json_schema': {'schema': {'properties': {'inputs': {'maxItems': 20}}}}},
               'temperature': .7, 'seed': 314159, 'max_tokens': 10000}
    for arm in VF3_HYBRID_ARM_NAMES:
        path = source / f'vf3/tasks/0/calls/{arm}_initial/request.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(initial))
        path = full / f'tasks/0/calls/{arm}_feedback/request.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({'messages': [{'content': json.dumps({
            'instruction': 'Generate up to 20 new distinct concrete inputs; audit old catalogue.'})}]}))
    captured = {}
    def complete(self, number, name, messages, **kwargs):
        captured.update(messages=messages, **kwargs)
        return 'response'
    monkeypatch.setattr(RecordedModelCalls, 'complete', complete)
    calls = TemplateCalls(object(), ArtifactStore(tmp_path / 'out'),
                          {'source': str(source), 'full_sources': {arm: str(full) for arm in VF3_HYBRID_ARM_NAMES}}, 0)
    arm = VF3_HYBRID_ARM_NAMES[0]
    calls.complete(0, arm + '_initial', initial['messages'], temperature=.7, seed=314159, max_tokens=10000)
    assert captured['max_tokens'] == 10000
    assert captured['response_format']['json_schema']['schema']['properties']['inputs']['maxItems'] == 40
    assert initial['response_format']['json_schema']['schema']['properties']['inputs']['maxItems'] == 20
    payload = {'instruction': 'current', 'existing_classes': [{'id': 'NEW'}], 'retained_inputs': ['new input']}
    followup = calls.messages([*initial['messages'], {'content': json.dumps(payload)}], arm)
    actual = json.loads(followup[-1]['content'])
    assert '40 new distinct' in actual['instruction']
    assert actual['retained_inputs'] == ['new input'] and actual['existing_classes'] == [{'id': 'NEW'}]
    assert 'feedback' not in actual


def test_pinned_generator_really_retains_40_plus_40(tmp_path):
    source = Path(__file__).resolve().parents[2]
    target = tmp_path / 'final/src'
    shutil.copytree(source, target, ignore=shutil.ignore_patterns('tests', '__pycache__'))
    (tmp_path / 'final/__init__.py').touch()
    pin_budget(tmp_path)
    code = '''
import json,tempfile
from pathlib import Path
from final.src.models.core_model import ModelResponse
from final.src.modular.black_box import EpBvaArm
from final.src.modular.artifacts import ArtifactStore
from final.src.modular.context import PipelineSettings,TaskContext
from final.src.modular.input_prompts import input_prompt_blocks
from final.src.modular.spec_obligation import RepairedControlFlowObligationArm
task={'task_id':'HumanEval/0','entry_point':'f','prompt':'def f(n: int):\\n    pass\\n','test':''}
class Calls:
 def __init__(self):self.requests=[]
 def token_count(self,messages):return 100
 def complete(self,number,name,messages,**kwargs):
  self.requests.append(kwargs);start=1 if name.endswith('_initial') else 41
  raw={'inputs':[{'arguments':{'n':i}} for i in range(start,start+40)]}
  if start==1:raw['catalogue']={'status':'applicable','nominal':{'n':1},'classes':[{'id':'E1','predicate':'n>0'}],'boundaries':[{'id':'B1','parameter':'n','transform':'identity','numeric_kind':'integer','lower':1,'upper':None,'context':{}}]}
  return ModelResponse(json.dumps(raw),{},'stop')
calls=Calls();ctx=TaskContext(task,{},ArtifactStore(Path(tempfile.mkdtemp())),PipelineSettings(input_budget=40,input_tokens=10000,context_tokens=40128),calls=calls,cohort_task={'base_input_keys':[],'programs':[]})
ctx.packet={'prompt_blocks':input_prompt_blocks(task,[],'',40)}
batch=EpBvaArm().run(ctx)
assert len(batch['inputs'])==80,len(batch['inputs'])
assert calls.requests[0]['response_format']['json_schema']['schema']['properties']['inputs']['maxItems']==40
assert RepairedControlFlowObligationArm().configuration()['selected_input_limit']==40
print('40+40 retained; CF cap 40; output token cap unchanged')
'''
    import os
    result = subprocess.run([sys.executable, '-P', '-c', code], env={**os.environ, 'PYTHONPATH': str(tmp_path)},
                            cwd=tmp_path, text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr
