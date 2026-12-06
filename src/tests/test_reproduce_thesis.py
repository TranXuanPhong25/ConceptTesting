"""Saved-artifact reproduction must preserve AST and independent-sample denominators."""
import json
import hashlib
from pathlib import Path

import pytest

from src.scripts import reproduce_thesis as reproduce


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def fixture_sources(tmp_path):
    tasks = []
    for task_id in ('HumanEval/0', 'HumanEval/1'):
        tasks.append({'task_id': task_id, 'generated': 10, 'base_pass': 10,
                      'programs': [{'id': n, 'code': 'def f(x):\n    return x\n', 'base': {'status': 'pass'}}
                                   for n in range(10)]})
    write(tmp_path / 'cohort.json', {'tasks': tasks})
    sources = {'cohorts': {'target': {'path': 'cohort.json', 'tasks': 2,
                                     'benchmark': 'HumanEval', 'model': 'deepseek'}},
               'suites': {}, 'overall': [], 'phases': {}, 'passk_candidates': {}, 'overlap': [], 'tools': []}
    for name, puts in [('few', [0]), ('many', [0, 1, 2])]:
        sources['suites'][name] = {'cohort': 'target', 'runs': [{'directory': name, 'arms': ['plain']}]}
        for task in tasks:
            directory = tmp_path / name / 'tasks' / task['task_id'].split('/')[-1]
            outcomes = {str(n): {'failing': [0] if n in puts else [], 'retested': [0] if n in puts else []}
                        for n in range(10)}
            write(directory / 'result.json', {
                'task_id': task['task_id'], 'base_pass': 10,
                'arms': {'plain': {'valid_inputs': 1, 'detected_put_ids': puts}},
                'arm_indices': {'plain': [0]}, 'outcomes': outcomes,
            })
            write(directory / 'oracle_valid.json', {'tests': [{'input_key': 'fixture'}]})
            write(directory / 'evaluation/0_0.json', {'tests': [{'status': 'fail'}]})
            write(directory / 'evaluation/0_retry_1.json', {'tests': [{'status': 'fail'}]})
    sources['passk_candidates'] = {'target': {'Naive LLM': ['few', 'many']}}
    sources['overall'] = [{'source': 'many', 'target': 'few', 'method': 'Naive LLM'}]
    return sources


def test_ast_counts_and_passk_keep_different_units(tmp_path):
    sources = fixture_sources(tmp_path)
    results = reproduce.SavedResults(tmp_path, sources)
    cohort = results.cohort('target')
    assert len(cohort['passing']) == 2
    suite = results.suite('many')
    assert len(suite['raw']) == 6
    assert len(suite['detected']) == 2
    assert len(suite['inputs']) == 2  # Identical literals in different tasks remain distinct.
    assert reproduce.counts_by_kind(suite['evidence'], suite['detected']) == {
        'SG': 2, 'NL': 0, 'QTG': 0, 'mixed': 0,
    }
    cohort_row = reproduce.make_tables(results, 'cohorts')['cohorts'][0]
    assert cohort_row['total_puts'] == cohort_row['base_pass'] == 20
    passk = reproduce.make_tables(results, 'passk')['passk']
    assert passk[1]['selected_suite'] == 'many'
    assert passk[1]['surviving_puts'] == 14
    assert passk[1]['pass@1'] == 70.0
    assert passk[1]['pass@5'] == 100.0
    assert passk[1]['pass@10'] == 100.0


def test_missing_task_and_inconsistent_ast_fail_explicitly(tmp_path):
    sources = fixture_sources(tmp_path)
    (tmp_path / 'many/tasks/1/result.json').unlink()
    with pytest.raises(FileNotFoundError, match='many/tasks/1/result.json'):
        reproduce.SavedResults(tmp_path, sources).suite('many')
    cohort = reproduce.read(tmp_path / 'cohort.json')
    cohort['tasks'][0]['programs'][1]['base']['status'] = 'fail'
    cohort['tasks'][0]['base_pass'] = 9
    write(tmp_path / 'cohort.json', cohort)
    with pytest.raises(ValueError, match='inconsistent base verdicts'):
        reproduce.SavedResults(tmp_path, sources).cohort('target')


def test_cli_writes_computed_tables_and_preserves_inputs(tmp_path, capsys):
    sources = fixture_sources(tmp_path)
    write(tmp_path / 'sources.json', sources)
    before = {p: p.read_bytes() for p in tmp_path.rglob('*.json')}
    output = tmp_path / 'report'
    args = ['--table', 'overall', '--sources', str(tmp_path / 'sources.json'),
            '--data-root', str(tmp_path), '--output', str(output)]
    assert reproduce.main(args) == 0
    assert 'tab:overall-comparison' in capsys.readouterr().out
    row = reproduce.read(output / 'results.json')['overall'][0]
    assert row['source_detected'] == row['source_base'] == 2
    assert reproduce.read(output / 'thesis_sources.json') == sources
    assert all(path.read_bytes() == content for path, content in before.items())
    with pytest.raises(SystemExit):
        reproduce.main(args)


def test_syntax_failed_samples_stay_in_independent_cohort(tmp_path):
    sources = fixture_sources(tmp_path)
    cohort = reproduce.read(tmp_path / 'cohort.json')
    cohort['tasks'][0]['programs'][9].update(code='def broken(', base={'status': 'error'})
    cohort['tasks'][0]['base_pass'] = 9
    write(tmp_path / 'cohort.json', cohort)
    row = reproduce.make_tables(reproduce.SavedResults(tmp_path, sources), 'cohorts')['cohorts'][0]
    assert row['total_puts'] == 20
    assert row['base_pass'] == 19
    assert row['base_error'] == 1


def test_phase_tables_count_union_inputs_and_classify_only_selected_phase_evidence(tmp_path):
    sources = fixture_sources(tmp_path)
    phases = {}
    for phase, task_numbers, status in [('ep_bva', [0], 'fail'), ('dt', [0, 1], 'error'), ('cf', [1], 'timeout')]:
        phases[phase] = phase
        sources['suites'][phase] = {'cohort': 'target', 'runs': [{'directory': phase, 'arms': ['plain']}]}
        for number in (0, 1):
            directory = tmp_path / phase / 'tasks' / str(number)
            found = number in task_numbers
            write(directory / 'result.json', {
                'task_id': f'HumanEval/{number}', 'base_pass': 10,
                'arms': {'plain': {'valid_inputs': 1, 'detected_put_ids': [0] if found else []}},
                'arm_indices': {'plain': [0]},
                'outcomes': {'0': {'failing': [0] if found else [], 'retested': [0] if found else []}},
            })
            write(directory / 'oracle_valid.json', {'tests': [{'input_key': 'shared' if phase != 'cf' else 'cf'}]})
            for filename in ('0_0.json', '0_retry_1.json'):
                write(directory / 'evaluation' / filename, {'tests': [{'status': status}]})
    sources['suites']['target_ct'] = {'cohort': 'target', 'runs': [
        {'directory': phase, 'arms': ['plain']} for phase in phases]}
    sources['suites']['pair'] = {'cohort': 'target', 'runs': [
        {'directory': phase, 'arms': ['plain']} for phase in ('ep_bva', 'dt')]}
    sources['phases'] = {'target': [
        {'phase': label, 'suite': name} for label, name in
        [('EP/BVA', 'ep_bva'), ('DT', 'dt'), ('ControlFlow', 'cf'),
         ('EP/BVA + DT', 'pair'), ('ConceptTesting', 'target_ct')]]}
    tables = reproduce.make_tables(reproduce.SavedResults(tmp_path, sources), 'phases')
    counts = {row['phase']: row for row in tables['phases']}
    assert counts['EP/BVA + DT']['valid_inputs'] == 2
    assert counts['ConceptTesting']['valid_inputs'] == 4
    kinds = counts
    assert kinds['DT']['NL'] == 2 and kinds['DT']['SG'] == 0
    assert kinds['EP/BVA + DT']['SG'] == kinds['EP/BVA + DT']['NL'] == 1
    assert kinds['ControlFlow']['QTG'] == 1
    report = reproduce.markdown(tables)
    assert 'tab:glm-phase-ablation' in report and 'tab:glm-phase-ablation-mbpp' in report


def test_tool_projection_uses_source_input_membership_instead_of_combined_detections(tmp_path):
    sources = fixture_sources(tmp_path)
    sources['suites']['many']['runs'][0]['input_membership'] = {'directory': 'tool', 'arm': 'crosshair'}
    for number, key in [(0, 'fixture'), (1, 'different-input')]:
        directory = tmp_path / f'tool/tasks/{number}'
        write(directory / 'result.json', {'task_id': f'HumanEval/{number}'})
        write(directory / 'oracle_valid.json', {'tests': [{'input_key': key}], 'arm_indices': {'crosshair': [0]}})
    before = {p: p.read_bytes() for p in tmp_path.rglob('*.json')}
    suite = reproduce.SavedResults(tmp_path, sources).suite('many')
    assert suite['raw'] == {('HumanEval/0', str(n)) for n in range(3)}
    assert suite['detected'] == {('HumanEval/0', '0')}
    assert suite['inputs'] == {('HumanEval/0', 'fixture')}
    assert reproduce.counts_by_kind(suite['evidence'], suite['detected'])['SG'] == 1
    assert all(p.read_bytes() == data for p, data in before.items())
    (tmp_path / 'tool/tasks/1/result.json').unlink()
    with pytest.raises(FileNotFoundError):
        reproduce.SavedResults(tmp_path, sources).suite('many')


def test_rerun_ablation_uses_its_own_suite_instead_of_omitting_full_run_inputs(tmp_path):
    sources = fixture_sources(tmp_path)
    path = tmp_path / 'few/tasks/1/result.json'
    row = reproduce.read(path)
    row['arms']['plain']['detected_put_ids'] = []
    for outcome in row['outcomes'].values():
        outcome.update(failing=[], retested=[])
    write(path, row)
    sources['phases'] = {'target': [{'phase': 'ConceptTesting', 'suite': 'many'},
                                  {'phase': 'Chỉ ControlFlow', 'suite': 'few'}]}
    rows = reproduce.make_tables(reproduce.SavedResults(tmp_path, sources), 'phases')['phases']
    assert rows[0]['detected'] == 2 and rows[1]['detected'] == 1
    assert rows[1]['valid_inputs'] == 2
    assert rows[1]['percent'] == 50.0


def test_cli_rejects_a_restore_from_a_different_snapshot(tmp_path, capsys):
    sources = fixture_sources(tmp_path)
    sources['snapshot_date'] = '2026-12-06'
    write(tmp_path / 'sources.json', sources)
    write(tmp_path / '.concepttesting-results.json', {'sha256': 'old-bundle'})
    with pytest.raises(SystemExit):
        reproduce.main(['--sources', str(tmp_path / 'sources.json'), '--data-root', str(tmp_path)])
    assert 'cần tải bundle kết quả mới' in capsys.readouterr().err
    write(tmp_path / '.concepttesting-results.json',
          {'snapshot_date': '2026-12-06', 'source_map_sha256': 'wrong-map'})
    arguments = ['--sources', str(tmp_path / 'sources.json'), '--data-root', str(tmp_path), '--table', 'overall']
    with pytest.raises(SystemExit):
        reproduce.main(arguments)
    assert 'Source map khác bản trong bundle' in capsys.readouterr().err
    write(tmp_path / '.concepttesting-results.json', {'snapshot_date': '2026-12-06',
          'source_map_sha256': hashlib.sha256((tmp_path / 'sources.json').read_bytes()).hexdigest()})
    assert reproduce.main(arguments) == 0
