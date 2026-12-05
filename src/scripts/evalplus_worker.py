"""Invoke unchanged EvalPlus correctness checks inside a bwrap task workspace."""
import json
import os
from pathlib import Path
import pickle
import random
import resource

import numpy as np
from evalplus.eval import untrusted_check
from evalplus.evaluate import check_correctness


def matched_suite(job, program, suite):
    """Use upstream comparison with exactly eight seconds per fresh input process."""
    problem = job['problem']
    seed = 271828 + int(problem['task_id'].split('/')[-1])
    assert len(problem[suite + '_input']) == len(job['expected'][suite])
    code = (problem['prompt'] + '\n' + program['code'] +
            f'\nimport random as _evalplus_random\n_evalplus_random.seed({seed})\n'
            f'import numpy as _evalplus_numpy\n_evalplus_numpy.random.seed({seed})\n')
    checked, unstable = 0, []
    for index, (arguments, expected) in enumerate(zip(problem[suite + '_input'], job['expected'][suite])):
        def trial():
            random.seed(seed)
            np.random.seed(seed)
            return untrusted_check(
                job['dataset'], code, [arguments],
                problem['entry_point'], [expected], problem['atol'], [0.0], fast_check=True,
                min_time_limit=8.0, gt_time_limit_factor=0.0,
            )[0]

        first = trial()
        assert first in ('pass', 'fail', 'timeout')
        checked += 1
        if first not in ('fail', 'timeout'):
            continue
        second = trial()
        assert second in ('pass', 'fail', 'timeout')
        if second in ('fail', 'timeout'):
            return {'status': first, 'tests_checked': checked, 'fail_indices': [index],
                    'confirmation_statuses': [first, second], 'unstable_indices': unstable}
        unstable.append(index)
    return {'status': 'pass', 'tests_checked': checked, 'fail_indices': [],
            'confirmation_statuses': [], 'unstable_indices': unstable}


def main():
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (16 << 20, 16 << 20))
    os.environ['EVALPLUS_MAX_MEMORY_BYTES'] = str(4 * 1024**3)
    with Path('job.pkl').open('rb') as handle:
        job = pickle.load(handle)
    matched = job.get('evaluation_policy') == 'matched_8s_confirm_first_failures'
    if matched:
        os.environ['EVALPLUS_MAX_MEMORY_BYTES'] = str(2 * 1024**3)
    for program in job['programs']:
        path = Path(f"put_{program['id']}.json")
        if path.exists():
            continue
        if matched:
            payload = {'task_id': job['task_id'], 'put_id': str(program['id']),
                       'policy': job['evaluation_policy']}
            if program['base']['status'] != 'pass':
                payload.update(base_status=program['base']['status'], plus_status='not_evaluated',
                               source_base_failed=True)
            else:
                base = matched_suite(job, program, 'base')
                payload.update(base_status=base['status'], base=base)
                if base['status'] != 'pass':
                    payload['plus_status'] = 'not_evaluated_due_confirmed_base_failure'
                else:
                    plus = matched_suite(job, program, 'plus')
                    payload.update(plus_status=plus['status'], plus=plus)
            temporary = path.with_suffix('.json.tmp')
            temporary.write_text(json.dumps(payload) + '\n')
            temporary.replace(path)
            continue
        result = check_correctness(
            job['dataset'], int(program['id']), job['problem'],
            job['problem']['prompt'] + '\n' + program['code'], job['expected'],
            base_only=False, fast_check=True, identifier=str(program['id']),
            min_time_limit=1.0, gt_time_limit_factor=4.0,
        )
        payload = {'task_id': job.get('task_id', job['problem']['task_id']), 'put_id': str(program['id']),
                   'base_status': result['base'][0], 'plus_status': result['plus'][0],
                   'base_tests_checked': len(result['base'][1]), 'plus_tests_checked': len(result['plus'][1]),
                   'base_fail_indices': [i for i, value in enumerate(result['base'][1]) if not value],
                   'plus_fail_indices': [i for i, value in enumerate(result['plus'][1]) if not value]}
        temporary = path.with_suffix('.json.tmp')
        temporary.write_text(json.dumps(payload) + '\n')
        temporary.replace(path)


if __name__ == '__main__':
    main()
