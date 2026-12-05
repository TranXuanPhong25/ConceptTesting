"""Source-bound CFG/DFG, recorded base inventory and bounded native witnesses."""
import ast
import copy
import time

from coverage.parser import PythonParser

from ..call_builder import entry_function
from ..cohort import recorded_base_calls
from ..common.membership import membership_row
from ..control_flow.analysis import analyze, control_flow_trace_job
from ..control_flow.arm import ControlFlowArm
from ..control_flow.tool_inputs import compact_prompt_prior_inputs
from ..tool_sampling.ledger import predicate_status
from src.runtime.artifacts import digest
from src.runtime.execution import execute


def frozen_value(value):
    """Type-preserving identity, independent of dict/set iteration order."""
    if type(value) is dict:
        items = [(frozen_value(key), frozen_value(item)) for key, item in value.items()]
        return ("dict", tuple(sorted(items, key=repr)))
    if type(value) in (list, tuple, set):
        items = [frozen_value(item) for item in value]
        if type(value) is set:
            items.sort(key=repr)
        return (type(value).__name__, tuple(items))
    return (type(value).__name__, value)


def _add_static_def_use(source, result):
    result.update(def_use=[], data_flow_status='static_may_flow')
    try:
        from python_graphs import program_graph, program_graph_dataclasses as graph_types
        graph = program_graph.get_program_graph(source)
        pairs = set()
        for edge in graph.edges:
            if edge.type != graph_types.EdgeType.LAST_WRITE:
                continue
            use, definition = graph.nodes[edge.id1].ast_node, graph.nodes[edge.id2].ast_node
            # python-graphs stores gast nodes, not stdlib ast nodes.
            if (type(use).__name__ == 'Name' and type(use.ctx).__name__ == 'Load'
                    and getattr(definition, 'lineno', None) is not None):
                pairs.add((use.id, definition.lineno, use.lineno))
        result['def_use'] = [{'variable': variable, 'definition': definition, 'use': use}
                             for variable, definition, use in sorted(pairs)]
    except Exception as error:
        result.update(data_flow_status='unsupported', graph_error=type(error).__name__)


class Evidence:
    def __init__(self, context, arm):
        self.context, self.arm = context, arm
        self.specification = context.task['prompt']
        self.builder = context.call_builder
        self.programs = [
            copy.deepcopy(p)
            for p in context.base_pass_programs(visible_only=True)
        ]
        self.by_id = {p['id']: p for p in self.programs}
        self.base_keys, self.base_records, self.base_complete = set(), {}, {}
        self.analyses, self.errors, self.base_receipts = {}, [], []
        self.observations = {}
        prior = context.extensions.get('prior_stage_inputs', ())
        self.prior_calls = [self.standard_call(row) for row in prior]
        self.base_keys.update(self.key(call) for call in self.prior_calls)
        self.prior_reminder, self.prior_summary = compact_prompt_prior_inputs(list(prior))
        self.base_observations = 0
        self.predicate_checks, self.predicate_seconds = 0, 0
        self.predicate_results = {}
        # Controller dedup uses every recorded base call; prompt visibility remains separate.
        for record in recorded_base_calls(context.cohort_task['programs']):
            try:
                self.base_keys.add(self.key(self.standard_call(record)))
            except (ValueError, TypeError, KeyError, SyntaxError, RecursionError):
                pass
        for program in self.programs:
            identifier, base = program['id'], program['base']
            self.base_records[identifier] = []
            self.base_complete[identifier] = isinstance(base.get('calls'), list)
            for index, record in enumerate(base.get('calls', [])):
                try:
                    call = self.standard_call(record)
                    self.base_keys.add(self.key(call))
                    self.base_records[identifier].append({'index': index, 'call': call})
                except (ValueError, TypeError, SyntaxError, RecursionError) as error:
                    self.base_complete[identifier] = False
                    self.errors.append({'program_id': identifier, 'base_index': index, 'reason': str(error)[:400]})
            import hashlib
            source_hash = hashlib.sha256(program['code'].encode()).hexdigest()
            if base.get('source_sha256') not in (None, source_hash):
                base.pop('coverage', None)
                self.errors.append({'program_id': identifier, 'reason': 'base_source_hash_mismatch'})
            if base.get('coverage') is None and self.base_records[identifier]:
                observations = [self.observe(program, row['call'], base=True) for row in self.base_records[identifier]]
                if (self.base_complete[identifier] and
                        all(row.get('domain') == 'valid' and row.get('status') == 'executed'
                            and 'coverage' in row for row in observations)):
                    base['coverage'] = {'lines': sorted({line for row in observations for line in row['coverage']['lines']}),
                        'arcs': [list(arc) for arc in sorted({tuple(arc) for row in observations for arc in row['coverage']['arcs']})]}
            if self.prior_calls:
                self.add_prior_observations(program)
            try:
                analysis = analyze(program, context.task['entry_point'])
                _add_static_def_use(program['code'], analysis)
                analysis['targets'].sort(key=lambda target: target['criterion'] != 'C2')
                parser = PythonParser(text=program['code'])
                parser.parse_source()
                function = entry_function(program['code'], context.task['entry_point'])
            except (ValueError, SyntaxError, TypeError, RecursionError) as error:
                self.errors.append({'program_id': identifier, 'reason': str(error)[:400],
                                    'stage': 'source_analysis'})
                continue
            analysis['executable_lines'] = sorted(line for line in parser.statements
                                                  if function.lineno < line <= function.end_lineno)
            coverage = base.get('coverage')
            analysis['baseline_scope'] = ('recorded_base_and_vf3_calls' if self.prior_calls else
                                          'recorded_calls_only; cached aggregate may lack per-input reach')
            analysis['base_inventory_complete'] = self.base_complete[identifier]
            analysis['line_coverage'] = [{'line': line, 'status': 'unknown' if coverage is None else
                'hit' if line in coverage['lines'] else 'miss'} for line in analysis['executable_lines']]
            analysis['branch_coverage'] = [{'arc': arc, 'status': 'unknown' if coverage is None else
                'hit' if arc in coverage['arcs'] else 'miss'} for arc in analysis['cfg_arcs']
                if function.lineno < arc[0] <= function.end_lineno]
            for target in analysis['targets']:
                target['source_sha256'] = analysis['source_sha256']
            self.analyses[identifier] = analysis
        self.programs = [p for p in self.programs if p['id'] in self.analyses]
        self.by_id = {p['id']: p for p in self.programs}

    def add_prior_observations(self, program):
        identifier = program['id']
        path = self.context.task_directory + f'/{self.arm}/prior/{digest((identifier, self.prior_calls))}.json'
        observations = self.context.artifacts.load_or_compute(path, lambda: ControlFlowArm().trace_prior(
            self.context, program, self.prior_calls))
        records = self.base_records[identifier]
        for call, observation in zip(self.prior_calls, observations, strict=True):
            records.append({'index': len(records), 'call': call, 'source': 'vf3_hybrid'})
            self.observations[digest((identifier, program['code'], call))] = observation
        coverage = program['base'].get('coverage')
        if coverage is not None:
            measured = [coverage, *(row['coverage'] for row in observations
                                    if row.get('domain') == 'valid' and 'coverage' in row)]
            program['base']['coverage'] = {
                'lines': sorted({line for row in measured for line in row['lines']}),
                'arcs': [list(arc) for arc in sorted({tuple(arc) for row in measured for arc in row['arcs']})],
            }

    def standard_call(self, record):
        if not isinstance(record, dict):
            raise ValueError('call_object_required')
        if 'arguments' in record:
            return self.builder.build(record['arguments'])
        literals = {}
        for field, default in (('args', None), ('kwargs', '{}')):
            value = record.get(field, default)
            if isinstance(value, (list, dict)):
                value = repr(value)
            if not isinstance(value, str) or len(value) > 16000:
                raise ValueError('bounded_literal_required')
            literals[field] = ast.literal_eval(value)
        args, kwargs = literals['args'], literals['kwargs']
        if not isinstance(args, (tuple, list)) or not isinstance(kwargs, dict):
            raise ValueError('invalid_args_kwargs')
        bound = self.builder.signature.bind(*args, **kwargs)
        bound.apply_defaults()
        return self.builder.build_values(dict(bound.arguments))

    def arguments(self, call):
        return self.builder.bind_call(call)

    def key(self, call):
        return repr(frozen_value(self.arguments(call)))

    def base_reminder(self):
        result = [{key: row[key] for key in ('args', 'kwargs', 'source_stage')} for row in self.prior_reminder]
        seen = {self.key(row) for row in result}
        for rows in self.base_records.values():
            for row in rows:
                if row.get('source') == 'vf3_hybrid':
                    continue
                key = self.key(row['call'])
                if key not in seen:
                    seen.add(key)
                    result.append({key: row['call'][key] for key in ('args', 'kwargs')})
        return result

    def observe(self, program, call, *, base=False):
        key = digest((program['id'], program['code'], call))
        if key in self.observations:
            return self.observations[key]
        if base and self.base_observations >= 300:
            return {'domain': 'unknown', 'status': 'base_replay_budget_exhausted'}
        path = self.context.task_directory + f'/{self.arm}/traces/{key}.json'
        result = self.context.artifacts.load_or_compute(
            path,
            lambda: execute(
                control_flow_trace_job(
                    self.context,
                    program,
                    [call],
                    timeout_cap=1,
                )
            )['tests'][0],
        )
        self.observations[key] = result
        if base:
            self.base_observations += 1
            self.base_receipts.append({'program_id': program['id'], 'call': call, **result})
        return result

    def scenario(self, obligation, call, observation=None, *, base=False):
        if obligation['predicate_status'] != 'supported':
            return None, obligation.get('predicate_error', 'unsupported_predicate')
        predicate_key = (obligation['predicate'], self.key(call))
        if predicate_key not in self.predicate_results:
            if self.predicate_checks >= 512 or self.predicate_seconds >= 5:
                return None, 'predicate_budget_exhausted'
            self.predicate_checks += 1
            started = time.monotonic()
            self.predicate_results[predicate_key] = predicate_status(obligation['predicate'], self.arguments(call))
            self.predicate_seconds += time.monotonic() - started
        status, detail = self.predicate_results[predicate_key]
        if status == 'false':
            return False, None
        if status != 'true':
            return None, detail or status
        if observation is None and base:
            observation = self.observe(self.by_id[obligation['program_id']], call, base=True)
        if observation is None or observation.get('domain') != 'valid' or 'coverage' not in observation:
            return None, 'missing_valid_site_trace'
        if obligation['line'] in observation['coverage'].get('lines', []):
            return True, None
        if observation.get('status') != 'executed':
            return None, 'partial_trace_cannot_prove_miss'
        return False, None

    def base_membership(self, obligation):
        identifier = obligation['program_id']
        rows = self.base_records[identifier]
        outcomes = [self.scenario(obligation, row['call'], base=True) for row in rows]
        return membership_row(obligation['id'], outcomes, [row['index'] for row in rows],
                              checkable=self.base_complete[identifier])

    def targets(self):
        selected = []
        rows = list(self.analyses.values())
        for index in range(6):
            for analysis in rows:
                if index < len(analysis['targets']) and len(selected) < 6:
                    selected.append(analysis['targets'][index])
        return selected
