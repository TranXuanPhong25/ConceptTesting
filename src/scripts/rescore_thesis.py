"""Prepare historical thesis suites for the existing saved-input rescorer."""
import argparse
import json
from pathlib import Path
import shutil

from src.modular.input_contract import validate_generated_inputs
from src.runtime.artifacts import save
from src.scripts.reproduce_thesis import ROOT, SOURCE_MAP, SavedResults, read, selected_indices


def prepare(suite_name, output, data_root, sources):
    output = Path(output).resolve()
    if output.exists():
        raise FileExistsError('Rescore preparation requires a new output directory')
    definition = sources['suites'][suite_name]
    cohort_definition = sources['cohorts'][definition['cohort']]
    cohort_path = Path(data_root).resolve() / cohort_definition['path']
    cohort = SavedResults(Path(data_root).resolve(), sources).cohort(definition['cohort'])
    batches, origins = {}, []
    methods = []
    for source in definition['runs']:
        directory = Path(data_root).resolve() / source['directory']
        originals = [directory]
        if source.get('input_membership'):
            originals.append(Path(data_root).resolve() / source['input_membership']['directory'])
        if any(output == original or original in output.parents or output in original.parents for original in originals):
            raise ValueError('Preparation must be outside the original run')
        for arm in source['arms']:
            if arm in methods:
                raise ValueError(f'Duplicate selected arm: {arm}')
            methods.append(arm)
        kinds = set()
        for task_id, task in cohort['tasks'].items():
            number = task_id.split('/')[-1]
            task_directory = directory / 'tasks' / number
            result = read(task_directory / 'result.json')
            if result['task_id'] != task_id:
                raise ValueError(f'Wrong task ID in {task_directory}')
            batch = batches.setdefault(number, {'task_id': task_id, 'arms': {}})
            if task['base_pass'] == 0:
                batches[number] = {'task_id': task_id, 'skip': 'no_base_pass'}
                continue
            if result.get('skip'):
                raise ValueError(f'Unresolved source task: {task_directory}')
            inputs_path = task_directory / 'inputs.json'
            if source.get('input_membership'):
                oracle = read(task_directory / 'oracle_valid.json')
                indices = selected_indices(Path(data_root).resolve(), source, task_id, result, oracle)
                records = {
                    arm: [{key: oracle['tests'][index][key] for key in ('args', 'kwargs')}
                          for index in sorted(indices & set(result['arm_indices'][arm]))]
                    for arm in source['arms']
                }
                kinds.add('saved_oracle_accepted_inputs_projected')
            elif inputs_path.is_file():
                original = read(inputs_path)
                validate_generated_inputs(original, task_id=task_id)
                records = {arm: original['arms'][arm]['inputs'] for arm in source['arms']}
                kinds.add('saved_inputs')
            else:
                oracle = read(task_directory / 'oracle_valid.json')
                records = {
                    arm: [{key: oracle['tests'][index][key] for key in ('args', 'kwargs')}
                          for index in oracle['arm_indices'][arm]]
                    for arm in source['arms']
                }
                kinds.add('saved_oracle_accepted_inputs')
            batch['arms'].update({arm: {'inputs': values} for arm, values in records.items()})
        origins.append({**source, 'input_sources': sorted(kinds)})
    for batch in batches.values():
        validate_generated_inputs(batch, task_id=batch['task_id'])
    settings = sources['evaluation']
    receipt = {'suite': suite_name, 'source_cohort': str(cohort_path), 'source_runs': origins,
               'dataset': cohort_definition['benchmark'], 'settings': settings,
               'task_count': len(batches), 'new_model_calls': 0, 'new_native_calls': 0}
    output.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(cohort_path, output / 'cohort.json')
    prepared = output / 'saved_inputs'
    prepared.mkdir()
    manifest = {'tasks': list(cohort['tasks']), 'settings': settings,
                'arms': [{'name': arm, 'configuration': {}} for arm in methods]}
    save(prepared / 'modular_manifest.json', manifest)
    for number, batch in batches.items():
        target = prepared / 'tasks' / number
        target.mkdir(parents=True)
        save(target / 'inputs.json', batch)
    save(output / 'preparation.json', receipt)
    return receipt


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--prepare', action='store_true', help='Copy only saved inputs and cohort, with zero native/model calls')
    parser.add_argument('--suite', help='Suite ID from thesis_sources.json, required for preparation')
    parser.add_argument('--sources', type=Path, default=SOURCE_MAP)
    parser.add_argument('--data-root', type=Path, default=ROOT)
    args = parser.parse_args(arguments)
    if args.prepare:
        if not args.suite:
            parser.error('--suite is required with --prepare')
        try:
            receipt = prepare(args.suite, args.output, args.data_root, read(args.sources))
        except (OSError, KeyError, ValueError) as error:
            parser.exit(1, f'Không chuẩn bị được rescore: {error}\n')
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
        return 0
    if args.suite:
        parser.error('Select --suite when preparing the run')
    output = args.output.resolve()
    read(output / 'preparation.json')
    from src.modular.rescore import main as rescore
    return rescore(['--source-run', str(output / 'saved_inputs'), '--cohort', str(output / 'cohort.json'),
                    '--artifacts', str(output / 'evaluation')])


if __name__ == '__main__':
    raise SystemExit(main())
