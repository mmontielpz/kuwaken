"""Measurement records `ai-sdlc-measurement/1`: create, import, validate, aggregate and export.

EXPERIMENTAL. Offline, stdlib only. One record describes one attempt at one task. Records are closed,
content-free data: identifiers, enums, integers, digests and timestamps, never prose or file paths. A missing
quantity is stated as unknown with a reason; it is never zero. Nothing here observes an agent, runs a check or
authenticates a source: validation is structural and consistency checking of what a recorder declared.
See docs/MEASUREMENT_CONTRACT.md.
"""

import argparse
import collections
import csv
import datetime
import hashlib
import io
import json
import re
import sys
import time
from pathlib import Path

from .result_template import _vs  # the verifier's strict JSON loader, digest and exclusive writer

SCHEMA = 'ai-sdlc-measurement/1'
FRAGMENT_SCHEMA = 'ai-sdlc-measurement-fragment/1'
AGGREGATE_SCHEMA = 'ai-sdlc-measurement-aggregate/1'
MAX_RECORDS = 10000
MAX_ITEMS = 5000
MAX_INT = 2 ** 53

IDENT = re.compile(r'[A-Za-z0-9][A-Za-z0-9._+-]{0,95}')
SHA256 = re.compile(r'[0-9a-f]{64}')
REVISION = re.compile(r'[0-9a-f]{40}|[0-9a-f]{64}')
TIMESTAMP = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z')

CLASSIFICATIONS = ('synthetic', 'public-oss', 'internal', 'private')
CATEGORIES = ('defect-fix', 'feature', 'refactor', 'documentation', 'test', 'security', 'governance', 'release',
              'measurement', 'research', 'maintenance', 'other', 'unknown')
OUTCOMES_EXPECTED = ('integrated-change', 'reviewed-change', 'release', 'report', 'analysis', 'other', 'unknown')
SCOPES = ('single-file', 'multi-file', 'repository', 'cross-repository', 'unknown')
LEVELS = ('low', 'medium', 'high', 'unknown')
COMPLEXITY = ('trivial', 'small', 'medium', 'large', 'unknown')
COMPLEXITY_METHODS = ('operator-judgment', 'agent-judgment', 'unclassified')  # none is calibrated
FAMILIARITY = ('new', 'prior-sessions', 'maintainer', 'unknown')
DEPENDENCIES = ('none', 'present', 'unknown')
PLATFORMS = ('linux', 'macos', 'windows', 'unknown')
SESSIONS = ('fresh', 'persistent', 'unknown')
MODES = ('live', 'replay', 'mock', 'simulated', 'unknown')
BASELINE_STATES = ('clean', 'dirty', 'unknown')
TERMINATIONS = ('completed', 'interrupted', 'abandoned', 'crashed', 'timeout', 'in_progress', 'unknown')
STUDY_KINDS = ('observational', 'exploratory', 'confirmatory')
GOVERNANCE = ('current', 'optimized', 'none', 'unknown')
TOPOLOGY = ('single-agent', 'multi-agent', 'unknown')
EXPERIENCE = ('enabled', 'disabled', 'unknown')
DISPOSITIONS = ('accepted', 'rejected', 'failed', 'interrupted', 'abandoned', 'pending')
TERMINATION_FOR = {
    'accepted': ('completed',), 'rejected': ('completed',), 'failed': ('completed', 'crashed', 'timeout'),
    'interrupted': ('interrupted', 'timeout', 'crashed'), 'abandoned': ('abandoned',),
    'pending': ('completed', 'in_progress', 'unknown'),
}
DECIDERS = ('human', 'independent-evaluator')
EVALUATOR = ('none', 'pending', 'completed', 'unknown')
INTEGRITY = ('verified', 'partial', 'unverified', 'failed')
STAGES = ('baseline', 'final', 'hosted', 'post_integration', 'other')
RESULTS = ('pass', 'partial', 'fail', 'blocked', 'not_run', 'unknown')
INDEPENDENCE = ('none', 'same-actor-family', 'separate-person', 'ci-attested', 'unknown')
CAPTURES = ('concurrent', 'retrospective', 'unknown')  # only an explicit `concurrent` can be eligible
RECORDERS = ('agent', 'operator', 'tool')
COLLECTORS = ('agent', 'operator', 'tool', 'ci', 'independent')
SOURCE_KINDS = ('provider-transcript', 'provider-report', 'billing', 'tool-observed', 'ci-service', 'operator-log',
                'agent-reported', 'derived')
EVIDENCE_CLASSES = ('PUBLIC', 'INTERNAL', 'CONFIDENTIAL', 'RESTRICTED')  # least to most restrictive
PUBLIC_RECORDS = ('synthetic', 'public-oss')  # may cite only PUBLIC evidence and may be written into a repository
UNDECLARED_CONVENTIONS = ('unknown', 'unspecified', 'none')  # a number counted an unstated way is never summed
PHASES = ('context', 'planning', 'implementation', 'verification', 'governance', 'rework', 'integration',
          'external_wait', 'human_wait')
UNKNOWN_REASONS = ('not_exposed', 'not_recorded', 'not_collected', 'ambiguous', 'withheld')
COVERAGE = ('complete', 'partial')
USAGE_METRICS = ('uncached_input_tokens', 'cache_read_tokens', 'cache_write_tokens', 'output_tokens',
                 'reported_input_total_tokens', 'billed_units', 'model_responses', 'tool_calls', 'subagents',
                 'human_messages', 'corrective_interventions', 'governance_interventions', 'human_active_seconds',
                 'permission_prompts', 'manual_terminal_operations')
OUTCOME_METRICS = ('scope_violations', 'retries', 'recoveries', 'rework_cycles')
METRICS = USAGE_METRICS + OUTCOME_METRICS
INPUT_PARTS = ('uncached_input_tokens', 'cache_read_tokens', 'cache_write_tokens')
COST_BASES = ('billed', 'list_price_estimate')
# Fields that must match before two attempts are treated as comparable. `unknown` in any of them is reported.
GROUP_FIELDS = (
    ('conditions', 'study_id'), ('conditions', 'study_kind'), ('conditions', 'framework'),
    ('conditions', 'governance'), ('conditions', 'topology'), ('conditions', 'experience'),
    ('attempt', 'execution_mode'), ('attempt', 'framework_revision'), ('attempt', 'session'),
    ('attempt', 'provider'), ('attempt', 'agent'), ('attempt', 'agent_version'), ('attempt', 'models'),
    ('attempt', 'platform'), ('attempt', 'configuration_sha256'), ('attempt', 'baseline_state'),
    ('provenance', 'capture'),
)
# What a delegated record must state for its family to be structurally eligible.
DELEGATE_FIELDS = ('provider', 'agent', 'agent_version', 'models', 'platform', 'configuration_sha256',
                   'framework_revision')


class MeasurementError(Exception):
    """A refusal with a stable code. Its detail is a field name and an input position, never a file name,
    identifier or value."""

    def __init__(self, code, field=None):
        super().__init__(code)
        self.code = code
        self.field = field


def _fail(code, field=None):
    raise MeasurementError(code, field)


# ---------------------------------------------------------------------------------------------
# Structural validators: each takes (value, field) and raises MeasurementError
# ---------------------------------------------------------------------------------------------

def _closed(spec, optional=()):
    def check(value, field):
        if not isinstance(value, dict):
            _fail('schema_invalid', field)
        for key in value:
            if key not in spec:
                _fail('unknown_field', field)
        for key, rule in spec.items():
            if key in value:
                rule(value[key], field + '.' + key)
            elif key not in optional:
                _fail('missing_field', field + '.' + key)
    return check


def _enum(allowed):
    def check(value, field):
        if not isinstance(value, str) or value not in allowed:
            _fail('schema_invalid', field)
    return check


def _match(pattern, *also):
    def check(value, field):
        if not isinstance(value, str) or not (value in also or pattern.fullmatch(value)):
            _fail('schema_invalid', field)
    return check


def _boolean(value, field):
    if not isinstance(value, bool):
        _fail('schema_invalid', field)


def _count(value, field):
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= MAX_INT:
        _fail('schema_invalid', field)


def _list(item, unique=False):
    def check(value, field):
        if not isinstance(value, list) or len(value) > MAX_ITEMS:
            _fail('schema_invalid', field)
        for entry in value:
            item(entry, field + '[]')
        if unique and len({json.dumps(entry, sort_keys=True) for entry in value}) != len(value):
            _fail('duplicate_id', field)
    return check


def _nullable(rule):
    def check(value, field):
        if value is not None:
            rule(value, field)
    return check


_ident = _match(IDENT)


def _time(value, field):
    """A UTC timestamp, or the literal `unknown`."""
    if value == 'unknown':
        return
    if not isinstance(value, str) or not TIMESTAMP.fullmatch(value) or _moment(value) is None:
        _fail('invalid_timestamp', field)


def _known_time(value, field):
    if value == 'unknown':
        _fail('invalid_timestamp', field)
    _time(value, field)


def _moment(text):
    try:
        moment = datetime.datetime.strptime(text, '%Y-%m-%dT%H:%M:%S.%fZ' if '.' in text else '%Y-%m-%dT%H:%M:%SZ')
    except ValueError:
        return None
    return moment if 2000 <= moment.year <= 2999 else None


def _us(start, end):
    """Signed whole microseconds from start to end: the full timestamp precision, converted only for output."""
    delta = _moment(end) - _moment(start)
    return (delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds


def _recorded_through(recorded):
    """A truncated clock reading covers one tick at its stated decimal precision."""
    fraction = recorded[:-1].partition('.')[2]
    slack_us = 10 ** (6 - len(fraction)) - 1
    return _moment(recorded) + datetime.timedelta(microseconds=slack_us)


_UNKNOWN = _closed({'unknown': _enum(UNKNOWN_REASONS)})


def _measure(value, field):
    if isinstance(value, dict) and 'unknown' in value:
        _UNKNOWN(value, field)
    else:
        _closed({'value': _count, 'source': _ident, 'coverage': _enum(COVERAGE)})(value, field)


def _cost(value, field):
    if isinstance(value, dict) and 'unknown' in value:
        _UNKNOWN(value, field)
        return
    _closed({'basis': _enum(COST_BASES), 'amount_micro_usd': _count, 'source': _ident, 'coverage': _enum(COVERAGE),
             'price_reference': _ident}, optional=('price_reference',))(value, field)


_SOURCE = _closed({'id': _ident, 'kind': _enum(SOURCE_KINDS), 'convention': _ident,
                   'collected_by': _enum(COLLECTORS), 'evidence': _list(_ident, unique=True)})
_EVIDENCE = _closed({'id': _ident, 'kind': _ident, 'sha256': _match(SHA256, 'unknown'),
                     'classification': _enum(EVIDENCE_CLASSES), 'index_ref': _match(IDENT, 'none')})
_CHECK = _closed({'check_id': _ident, 'stage': _enum(STAGES), 'result': _enum(RESULTS), 'mode': _enum(MODES),
                  'independence': _enum(INDEPENDENCE), 'revision': _match(REVISION, 'unknown'),
                  'evidence': _list(_ident, unique=True)})
_INTERVAL = _closed({'phase': _enum(PHASES), 'started_at': _known_time, 'ended_at': _known_time, 'source': _ident})

_RECORD = _closed({
    'schema': _enum((SCHEMA,)),
    'classification': _enum(CLASSIFICATIONS),
    'task': _closed({
        'task_id': _ident, 'spec_sha256': _match(SHA256, 'unknown'), 'category': _enum(CATEGORIES),
        'expected_outcome': _enum(OUTCOMES_EXPECTED), 'scope': _enum(SCOPES), 'risk': _enum(LEVELS),
        'complexity': _closed({'level': _enum(COMPLEXITY), 'method': _enum(COMPLEXITY_METHODS)}),
        'familiarity': _enum(FAMILIARITY), 'dependencies': _enum(DEPENDENCIES), 'uncertainty': _enum(LEVELS),
        'acceptance_criteria': _list(_ident, unique=True),
    }),
    'attempt': _closed({
        'attempt_id': _ident, 'unit_id': _ident, 'parent_attempt_id': _nullable(_ident),
        'included_in_parent_usage': _boolean,
        'start_revision': _match(REVISION, 'unknown'), 'baseline_state': _enum(BASELINE_STATES),
        'framework_revision': _match(REVISION, 'none', 'unknown'), 'provider': _ident, 'agent': _ident,
        'agent_version': _ident, 'models': _list(_ident, unique=True), 'platform': _enum(PLATFORMS),
        'configuration_sha256': _match(SHA256, 'unknown'), 'session': _enum(SESSIONS), 'session_ref': _ident,
        'execution_mode': _enum(MODES), 'started_at': _time, 'ended_at': _time, 'termination': _enum(TERMINATIONS),
    }),
    'conditions': _closed({
        'study_id': _ident, 'study_kind': _enum(STUDY_KINDS), 'framework': _ident, 'governance': _enum(GOVERNANCE),
        'topology': _enum(TOPOLOGY), 'experience': _enum(EXPERIENCE),
    }),
    'usage': _closed({name: _measure for name in USAGE_METRICS}),
    'cost': _cost,
    'response_refs': _list(_ident, unique=True),
    'timeline': _list(_INTERVAL, unique=True),
    'outcome': _closed(dict({name: _measure for name in OUTCOME_METRICS}, **{
        'disposition': _enum(DISPOSITIONS),
        'decision': _nullable(_closed({'by': _enum(DECIDERS), 'at': _time, 'revision': _match(REVISION, 'unknown'),
                                       'evidence': _ident})),
        'evaluator': _enum(EVALUATOR), 'evidence_integrity': _enum(INTEGRITY), 'checks': _list(_CHECK),
    })),
    'provenance': _closed({'capture': _enum(CAPTURES), 'recorded_by': _enum(RECORDERS), 'recorded_at': _known_time,
                           'limitations': _list(_ident, unique=True)}),
    'sources': _list(_SOURCE),
    'evidence': _list(_EVIDENCE),
})


def _by_id(entries, field):
    found = {}
    for entry in entries:
        if entry['id'] in found:
            _fail('duplicate_id', field)
        found[entry['id']] = entry
    return found


def validate_record(record):
    """Raise MeasurementError on the first structural or consistency failure."""
    _RECORD(record, 'record')
    attempt, outcome = record['attempt'], record['outcome']
    evidence = _by_id(record['evidence'], 'record.evidence')
    sources = _by_id(record['sources'], 'record.sources')

    # provenance: every source cites evidence, and every reference resolves
    for source in sources.values():
        if not source['evidence']:
            _fail('missing_evidence', 'record.sources')
        if any(ref not in evidence for ref in source['evidence']):
            _fail('unresolved_reference', 'record.sources')
    for check in outcome['checks']:
        if any(ref not in evidence for ref in check['evidence']):
            _fail('unresolved_reference', 'record.outcome.checks')
        if check['result'] in ('pass', 'partial', 'fail', 'blocked') and not check['evidence']:
            _fail('missing_evidence', 'record.outcome.checks')
    keys = [(c['check_id'], c['stage'], c['revision']) for c in outcome['checks']]
    if len(set(keys)) != len(keys):
        _fail('duplicate_id', 'record.outcome.checks')

    values = {}
    for section, names in (('usage', USAGE_METRICS), ('outcome', OUTCOME_METRICS)):
        for name in names:
            measure = record[section][name]
            if 'value' in measure:
                if measure['source'] not in sources:
                    _fail('unresolved_reference', 'record.%s.%s' % (section, name))
                values[name] = measure

    # token accounting: the three input categories are disjoint and a provider total includes all three.
    # Every stated value is a lower bound; only a complete value is also an upper bound.
    total = values.get('reported_input_total_tokens')
    if total:
        parts = [values[name] for name in INPUT_PARTS if name in values]
        floor = sum(part['value'] for part in parts)
        exact = len(parts) == 3 and all(part['coverage'] == 'complete' for part in parts)
        complete = total['coverage'] == 'complete'
        if ((complete and floor > total['value']) or (complete and exact and floor != total['value'])
                or (exact and total['value'] > floor)):
            _fail('token_accounting', 'record.usage.reported_input_total_tokens')
    responses, output = values.get('model_responses'), values.get('output_tokens')
    if responses and output:
        for some, none in ((responses, output), (output, responses)):
            if some['value'] > 0 and none['value'] == 0 and none['coverage'] == 'complete':
                _fail('zero_placeholder', 'record.usage')
    refs = record['response_refs']
    if refs and responses and responses['coverage'] == 'complete' and len(refs) != responses['value']:
        _fail('response_accounting', 'record.response_refs')

    cost = record['cost']
    if 'basis' in cost:
        if cost['source'] not in sources:
            _fail('unresolved_reference', 'record.cost.source')
        kind = sources[cost['source']]['kind']
        if cost['basis'] == 'billed':
            if (kind not in ('billing', 'provider-report') or attempt['execution_mode'] != 'live'
                    or 'price_reference' in cost):
                _fail('unsupported_cost', 'record.cost')
        elif kind != 'derived' or cost.get('price_reference') not in evidence:
            _fail('unsupported_cost', 'record.cost')

    # execution mode
    mode = attempt['execution_mode']
    if record['classification'] == 'synthetic' and mode == 'live':
        _fail('mode_conflict', 'record.attempt.execution_mode')
    if mode in ('replay', 'mock', 'simulated') and any(c['mode'] == 'live' for c in outcome['checks']):
        _fail('mode_conflict', 'record.outcome.checks')

    if record['conditions']['study_kind'] != 'observational' and record['conditions']['study_id'] == 'none':
        _fail('schema_invalid', 'record.conditions.study_id')

    # time
    start, end = attempt['started_at'], attempt['ended_at']
    known = start != 'unknown' and end != 'unknown'
    if known and _us(start, end) < 0:
        _fail('invalid_timestamp', 'record.attempt.ended_at')
    recorded = record['provenance']['recorded_at']
    recorded_through = _recorded_through(recorded)
    for name, moment in (('started_at', start), ('ended_at', end)):
        if moment != 'unknown' and _moment(moment) > recorded_through:
            _fail('invalid_timestamp', 'record.attempt.' + name)
    interval_limit = recorded_through if end == 'unknown' else _moment(end)
    for interval in record['timeline']:
        if interval['source'] not in sources:
            _fail('unresolved_reference', 'record.timeline')
        if _us(interval['started_at'], interval['ended_at']) < 0:
            _fail('invalid_timestamp', 'record.timeline')
        if ((start != 'unknown' and _us(start, interval['started_at']) < 0)
                or _moment(interval['ended_at']) > interval_limit):
            _fail('interval_outside_attempt', 'record.timeline')
    decided = record['outcome']['decision']
    if decided and decided['at'] != 'unknown' and (
            _moment(decided['at']) > recorded_through
            or (start != 'unknown' and _us(start, decided['at']) < 0)):
        _fail('invalid_timestamp', 'record.outcome.decision.at')

    # outcome
    disposition, decision = outcome['disposition'], outcome['decision']
    if attempt['termination'] not in TERMINATION_FOR[disposition]:
        _fail('outcome_conflict', 'record.attempt.termination')
    if attempt['termination'] == 'in_progress' and end != 'unknown':
        _fail('outcome_conflict', 'record.attempt.ended_at')
    if disposition in ('accepted', 'rejected') and decision is None:
        _fail('outcome_conflict', 'record.outcome.decision')
    if disposition == 'pending' and decision is not None:
        _fail('outcome_conflict', 'record.outcome.decision')
    if decision is not None:
        if decision['evidence'] not in evidence:
            _fail('unresolved_reference', 'record.outcome.decision')
        if decision['by'] == 'independent-evaluator' and outcome['evaluator'] != 'completed':
            _fail('outcome_conflict', 'record.outcome.evaluator')
    if outcome['evidence_integrity'] == 'verified' and (
            not evidence or any(item['sha256'] == 'unknown' for item in evidence.values())):
        _fail('integrity_conflict', 'record.outcome.evidence_integrity')

    # delegation
    parent = attempt['parent_attempt_id']
    if parent == attempt['attempt_id'] or (parent is None and attempt['included_in_parent_usage']):
        _fail('delegation_conflict', 'record.attempt')

    # confidentiality: evidence keeps one classification, and a public or synthetic record cites public evidence only
    _one_classification(evidence.values(), {}, 'record.evidence')
    if record['classification'] in PUBLIC_RECORDS and any(
            item['classification'] != 'PUBLIC' for item in evidence.values()):
        _fail('classification_conflict', 'record.classification')


def _one_classification(evidence, seen, detail):
    """The same bytes (by digest) must not carry two classifications."""
    for item in evidence:
        if item['sha256'] != 'unknown' and seen.setdefault(item['sha256'], item['classification']) != item[
                'classification']:
            _fail('classification_conflict', detail)


# ---------------------------------------------------------------------------------------------
# Sets of records
# ---------------------------------------------------------------------------------------------

# Validated once per command: records by attempt id, each record's input position, delegation roots and children.
Families = collections.namedtuple('Families', 'attempts position root children')


def validate_set(records):
    """Cross-record checks on already valid records. Returns the validated Families."""
    attempts, position = {}, {}
    for index, record in enumerate(records, 1):
        name = record['attempt']['attempt_id']
        if name in attempts:
            _fail('duplicate_record' if attempts[name] == record else 'conflicting_record', 'input %d' % index)
        attempts[name], position[name] = record, index
    tasks, kinds, digests = {}, {}, {}
    for name, record in attempts.items():
        detail = 'input %d' % position[name]
        task, conditions = record['task'], record['conditions']
        if tasks.setdefault(task['task_id'], task) != task:
            _fail('task_profile_conflict', detail)
        if conditions['study_id'] != 'none' and kinds.setdefault(
                conditions['study_id'], conditions['study_kind']) != conditions['study_kind']:
            _fail('study_conflict', detail)
        _one_classification(record['evidence'], digests, detail)
    families = _families(attempts, position)
    _check_delegation(families)
    _check_units_and_baselines(families)
    _check_disjoint(families)
    for name, record in attempts.items():  # inclusive parents must not be below what they include
        if not record['attempt']['included_in_parent_usage']:
            for getter in _quantity_getters():
                _effective(families, name, getter)
    return families


def _families(attempts, position):
    root, children = {}, {name: [] for name in attempts}
    for name in sorted(attempts):
        seen, current = {name}, name
        while attempts[current]['attempt']['parent_attempt_id'] is not None:
            current = attempts[current]['attempt']['parent_attempt_id']
            if current not in attempts:
                _fail('unresolved_parent', 'input %d' % position[name])
            if current in seen:
                _fail('delegation_conflict', 'input %d' % position[name])
            seen.add(current)
        root[name] = current
        parent = attempts[name]['attempt']['parent_attempt_id']
        if parent is not None:
            children[parent].append(name)
    return Families(attempts, position, root, children)


def _ancestors(families, name):
    current = families.attempts[name]['attempt']['parent_attempt_id']
    while current is not None:
        yield current
        current = families.attempts[current]['attempt']['parent_attempt_id']


def _check_delegation(families):
    """A delegated record belongs to its parent's task, study, arm and mode, and ran inside its ancestors' time."""
    for name, record in families.attempts.items():
        attempt = record['attempt']
        parent_name = attempt['parent_attempt_id']
        if parent_name is None:
            continue
        detail = 'input %d' % families.position[name]
        parent = families.attempts[parent_name]
        if ((record['classification'] == 'synthetic') != (parent['classification'] == 'synthetic')
                or attempt['execution_mode'] != parent['attempt']['execution_mode']):
            _fail('mode_conflict', detail)
        revisions = {attempt['framework_revision'], parent['attempt']['framework_revision']} - {'unknown'}
        if (record['conditions'] != parent['conditions'] or record['task']['task_id'] != parent['task']['task_id']
                or attempt['unit_id'] not in ('unknown', parent['attempt']['unit_id']) or len(revisions) > 1):
            _fail('delegation_conflict', detail)
        moments = [m for m in (attempt['started_at'], attempt['ended_at']) if m != 'unknown']
        moments += [m for i in record['timeline'] for m in (i['started_at'], i['ended_at'])]
        for ancestor_name in _ancestors(families, name):
            ancestor = families.attempts[ancestor_name]
            start, end = ancestor['attempt']['started_at'], ancestor['attempt']['ended_at']
            bound = _recorded_through(ancestor['provenance']['recorded_at']) if end == 'unknown' else _moment(end)
            if any((start != 'unknown' and _us(start, m) < 0) or _moment(m) > bound for m in moments):
                _fail('delegation_window', detail)


def _group_key(record):
    key = {'synthetic': record['classification'] == 'synthetic'}
    key.update({field: record[section][field] for section, field in GROUP_FIELDS})
    key['models'] = sorted(key['models'])
    return key


def _check_units_and_baselines(families):
    """One experimental unit is one repetition of one task under one arm; a study task has one starting state."""
    units, starts = {}, {}
    for name in sorted(families.attempts, key=families.position.get):
        if families.root[name] != name:
            continue
        record = families.attempts[name]
        attempt, study = record['attempt'], record['conditions']
        detail = 'input %d' % families.position[name]
        if attempt['unit_id'] != 'unknown':
            unit = (record['task']['task_id'], _group_key(record))
            if units.setdefault((study['study_id'], attempt['unit_id']), unit) != unit:
                _fail('unit_conflict', detail)
        if study['study_kind'] != 'observational':
            for field in ('start_revision', 'baseline_state'):
                if attempt[field] != 'unknown' and starts.setdefault(
                        (study['study_id'], record['task']['task_id'], field), attempt[field]) != attempt[field]:
                    _fail('task_baseline_conflict', detail)


def _entry(record, measure):
    """(value, coverage, convention) of a known quantity, otherwise None."""
    if 'unknown' in measure:
        return None
    convention = next(s['convention'] for s in record['sources'] if s['id'] == measure['source'])
    return (measure.get('value', measure.get('amount_micro_usd')), measure['coverage'], convention)


def _usage_getter(name):
    return lambda record: _entry(record, record['usage'][name])


def _cost_getter(basis):
    return lambda record: _entry(record, record['cost']) if record['cost'].get('basis') == basis else None


def _quantity_getters():
    return [_usage_getter(name) for name in USAGE_METRICS] + [_cost_getter(basis) for basis in COST_BASES]


def _inclusive_ancestors(families, name):
    """Ancestors whose accounting includes this record through an unbroken inclusion chain."""
    while families.attempts[name]['attempt']['included_in_parent_usage']:
        name = families.attempts[name]['attempt']['parent_attempt_id']
        yield name


def _has_quantities(record):
    return 'basis' in record['cost'] or any('value' in record['usage'][name] for name in USAGE_METRICS)


def _responses_listed(record):
    """The record identifies every model response it counts."""
    measure = record['usage']['model_responses']
    return bool(record['response_refs']) and measure.get('value') == len(record['response_refs'])


def _transcript_digests(record):
    """Digests of the transcript evidence behind the record's usage and cost."""
    used = {record['usage'][m].get('source') for m in USAGE_METRICS} | {record['cost'].get('source')}
    evidence = {item['id']: item['sha256'] for item in record['evidence']}
    return [evidence[ref] for source in record['sources']
            if source['id'] in used and source['kind'] == 'provider-transcript' for ref in source['evidence']]


def _separate(first, second):
    """Overlapping records are accounted separately only on explicit evidence of disjoint provider usage."""
    if _responses_listed(first) and _responses_listed(second):
        return True  # shared references were already refused
    if _transcript_digests(first) or _transcript_digests(second):
        return False  # a copied or resumed transcript repeats responses under another session
    sessions = (first['attempt']['session_ref'], second['attempt']['session_ref'])
    return 'unknown' not in sessions and sessions[0] != sessions[1]


def _check_disjoint(families):
    """Refuse a response, a transcript window or an unbounded overlap that would be counted twice."""
    attempts = families.attempts
    included_by = {name: set(_inclusive_ancestors(families, name)) for name in attempts}

    def inclusive_pair(first, second):
        return first in included_by[second] or second in included_by[first]

    included_refs = {}
    responses, transcripts, windows = {}, {}, []
    for name, record in attempts.items():
        detail = 'input %d' % families.position[name]
        refs = set(record['response_refs'])
        for ancestor_name in included_by[name]:
            ancestor = attempts[ancestor_name]
            count = ancestor['usage']['model_responses']
            if refs and count.get('coverage') == 'complete':
                if ancestor_name not in included_refs:
                    included_refs[ancestor_name] = set(ancestor['response_refs'])
                known = included_refs[ancestor_name]
                known.update(refs)
                if len(known) > count['value']:
                    _fail('inclusion_conflict', detail)

        # Inclusion can share an observation vertically. Siblings contribute separately to the floor.
        for seen, identities, code in ((responses, refs, 'duplicate_response'),
                                       (transcripts, set(_transcript_digests(record)) - {'unknown'},
                                        'duplicate_usage_evidence')):
            for identity in identities:
                owners = seen.setdefault(identity, [])
                if any(not inclusive_pair(name, other) for other in owners):
                    _fail(code, detail)
                owners.append(name)
        if not _has_quantities(record):
            continue
        start, end = record['attempt']['started_at'], record['attempt']['ended_at']
        # An open snapshot can contain events anywhere within its recording tick.
        if end == 'unknown':
            stop = _recorded_through(record['provenance']['recorded_at']) + datetime.timedelta(microseconds=1)
        else:
            stop = _moment(end)
        windows.append((datetime.datetime.min if start == 'unknown' else _moment(start),
                        stop, families.position[name], name))
    windows.sort()
    for index, (start, end, _position, name) in enumerate(windows):
        for later_start, _end, position, other in windows[index + 1:]:
            if later_start >= end and later_start != start:
                break
            if not inclusive_pair(name, other) and not _separate(attempts[name], attempts[other]):
                _fail('overlapping_attempts', 'input %d' % position)


def _included_children(families, name):
    return [child for child in families.children[name]
            if families.attempts[child]['attempt']['included_in_parent_usage']]


def _floor(families, name, getter, convention):
    """The least an included subtree can amount to in one counting convention."""
    own = getter(families.attempts[name])
    below = sum(_floor(families, child, getter, convention) for child in _included_children(families, name))
    return max(own[0] if own is not None and own[2] == convention else 0, below)


def _effective(families, name, getter):
    """A record's quantity together with the delegated quantities it says it includes. A complete parent value
    may not be below comparable included values; a partial or unknown parent never hides a known included one.
    Convention None marks values that cannot be compared or combined."""
    own = getter(families.attempts[name])
    children = _included_children(families, name)
    below = [entry for child in children for entry in [_effective(families, child, getter)] if entry is not None]
    if not below:
        return own
    complete = own is not None and own[1] == 'complete'
    if complete and own[2].lower() not in UNDECLARED_CONVENTIONS:
        comparable_floor = sum(_floor(families, child, getter, own[2]) for child in children)
        if comparable_floor > own[0]:
            _fail('inclusion_conflict', 'input %d' % families.position[name])
    conventions = {entry[2] for entry in below} | ({own[2]} if own else set())
    if len(conventions) > 1 or None in conventions:
        return (0, 'partial', None)
    if complete:
        return own
    floor = sum(entry[0] for entry in below)
    return (max(floor, own[0]) if own else floor, 'partial', conventions.pop())


def _union(spans):
    """(start, end) microsecond-precision union length of timestamp pairs."""
    total, reach = 0, None
    for start, end in sorted((_moment(a), _moment(b)) for a, b in spans):
        if reach is None or start > reach:
            reach = start
        if end > reach:
            delta = end - reach
            total += (delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds
            reach = end
    return total


def _summary(entries):
    """entries: (value, coverage, convention) or None for unknown. A total exists only when every entry is
    known, complete and counted the same stated way; different or unstated conventions are never added."""
    known = [entry for entry in entries if entry is not None]
    conventions = sorted({entry[2] for entry in known if entry[2] is not None})
    out = {'known': len(known), 'unknown': len(entries) - len(known),
           'partial': sum(entry[1] == 'partial' for entry in known), 'conventions': conventions}
    if not known:
        out['status'] = 'unknown'
    elif any(entry[2] is None for entry in known) or len(conventions) > 1:
        out['status'] = 'incompatible_sources'
    elif conventions[0].lower() in UNDECLARED_CONVENTIONS:
        out['status'] = 'unknown_convention'
    elif out['unknown'] or out['partial']:
        out['status'] = 'lower_bound'
        out['known_sum'] = sum(entry[0] for entry in known)
    else:
        out['status'] = 'complete'
        out['total'] = sum(entry[0] for entry in known)
    return out


def _ratio(summary, denominator, none_accepted):
    if not denominator:
        return {'status': none_accepted}
    if summary['status'] != 'complete':
        return {'status': 'unknown'}
    return {'status': 'complete', 'numerator': summary['total'], 'denominator': denominator}


def _restriction(records):
    """The most restrictive record and evidence classifications among records."""
    order = ('synthetic', 'public-oss', 'internal', 'private')
    evidence = [item['classification'] for r in records for item in r['evidence']]
    return {'classification': max((r['classification'] for r in records), key=order.index),
            'evidence_classification': max(evidence, key=EVIDENCE_CLASSES.index) if evidence else 'none'}


def _timeline(families, roots, members):
    """Union of intervals per attempt family, then summed. Attempts without a closed window are kept apart
    because their coverage cannot be compared with elapsed time."""
    blocks = {name: {'attempts_with_intervals': 0, 'covered': 0, 'phases': dict.fromkeys(PHASES, 0)}
              for name in ('closed_attempts', 'open_attempts')}
    for root in roots:
        spans = [i for name in members if families.root[name] == root
                 for i in families.attempts[name]['timeline']]
        if not spans:
            continue
        attempt = families.attempts[root]['attempt']
        block = blocks['open_attempts' if 'unknown' in (attempt['started_at'], attempt['ended_at'])
                       else 'closed_attempts']
        block['attempts_with_intervals'] += 1
        block['covered'] += _union([(i['started_at'], i['ended_at']) for i in spans])
        for phase in PHASES:
            block['phases'][phase] += _union([(i['started_at'], i['ended_at']) for i in spans if i['phase'] == phase])
    out = {name: {'attempts_with_intervals': block['attempts_with_intervals'],
                  'covered_ms': block['covered'] // 1000,
                  'phase_ms': {phase: value // 1000 for phase, value in block['phases'].items()}}
           for name, block in blocks.items()}
    return dict(out, phases_additive=False)


def _group(families, roots, members):
    attempts = families.attempts
    records = [attempts[name] for name in roots]
    # Usage and cost a parent includes are folded into it once. Outcome counts are never dropped.
    counted = [name for name in members if not attempts[name]['attempt']['included_in_parent_usage']]
    metrics = {name: _summary([_effective(families, c, _usage_getter(name)) for c in counted])
               for name in USAGE_METRICS}
    for name in OUTCOME_METRICS:
        metrics[name] = _summary([_entry(attempts[n], attempts[n]['outcome'][name]) for n in members])
    by_basis = {basis: [_effective(families, c, _cost_getter(basis)) for c in counted] for basis in COST_BASES}
    # billed amounts and list-price estimates are separate quantities and are never added together
    cost = {basis: _summary(entries) for basis, entries in by_basis.items()}
    cost['unavailable'] = sum(all(by_basis[basis][i] is None for basis in COST_BASES) for i in range(len(counted)))
    elapsed = _summary([
        None if 'unknown' in (r['attempt']['started_at'], r['attempt']['ended_at'])
        else (_us(r['attempt']['started_at'], r['attempt']['ended_at']), 'complete', 'attempt-window')
        for r in records])
    for field in ('total', 'known_sum'):
        if field in elapsed:
            elapsed[field] //= 1000
    accepted = [r for r in records if r['outcome']['disposition'] == 'accepted']
    tasks = {r['task']['task_id']: r['task']['spec_sha256'] for r in records}
    accepted_tasks = len({r['task']['task_id'] for r in accepted})
    unplaced = sum(r['attempt']['unit_id'] == 'unknown' for r in records)
    if unplaced:
        units = {'status': 'unknown', 'attempts_without_unit': unplaced}
    else:
        count = len({(r['conditions']['study_id'], r['attempt']['unit_id']) for r in records})
        units = {'status': 'complete', 'count': count, 'retry_attempts': len(records) - count,
                 'accepted': len({(r['conditions']['study_id'], r['attempt']['unit_id']) for r in accepted})}
    quantities = dict(metrics, elapsed_ms=elapsed)
    quantities.update({basis + '_micro_usd': cost[basis] for basis in COST_BASES})
    dispositions = {value: sum(r['outcome']['disposition'] == value for r in records) for value in DISPOSITIONS}
    return {
        'attempts': len(roots), 'delegated_records': len(members) - len(roots),
        'distinct_tasks': len(tasks), 'accepted_distinct_tasks': accepted_tasks,
        'distinct_task_specifications': {'known': len(set(tasks.values()) - {'unknown'}),
                                         'tasks_without_specification': sum(v == 'unknown' for v in tasks.values())},
        'experimental_units': units,
        'dispositions': dispositions, 'provisional': bool(dispositions['pending']),
        'attempts_with_unaccepted_checks': sum(any(c['result'] in ('fail', 'blocked') for c in r['outcome']['checks'])
                                               for r in records),
        'metrics': metrics, 'cost_micro_usd': cost, 'elapsed_ms': elapsed,
        'timeline': _timeline(families, roots, members),
        # Numerators always hold every attempt, retry and delegation. The two denominators answer different questions.
        'per_accepted_unit': {
            name: {'status': 'unknown_units'} if unplaced else _ratio(summary, units['accepted'], 'no_unit_accepted')
            for name, summary in quantities.items()},
        'per_accepted_distinct_task': {name: _ratio(summary, accepted_tasks, 'no_task_accepted')
                                       for name, summary in quantities.items()},
    }


def _delegate_profile(record):
    profile = {field: record['attempt'][field] for field in DELEGATE_FIELDS}
    profile['models'] = sorted(profile['models'])
    return json.dumps(profile, sort_keys=True)


def _ineligible(families, key, roots, members, unverified):
    """Structural reasons a group cannot enter a comparison. Their absence is not scientific qualification."""
    records = [families.attempts[name] for name in members]
    delegated = [families.attempts[name] for name in members if families.root[name] != name]
    profiles = {frozenset(_delegate_profile(families.attempts[n]) for n in members
                          if families.root[n] == root and n != root) for root in roots} - {frozenset()}
    tests = (
        ('synthetic', key['synthetic']),
        ('not_live', key['execution_mode'] != 'live'),
        ('observational', key['study_kind'] == 'observational'),
        ('retrospective', any(r['provenance']['capture'] == 'retrospective' for r in records)),
        ('capture_not_declared', any(r['provenance']['capture'] == 'unknown' for r in records)),
        ('failed_evidence_integrity', any(r['outcome']['evidence_integrity'] == 'failed' for r in records)),
        ('unknown_specification', any(r['task']['spec_sha256'] == 'unknown' for r in records)),
        ('unknown_start_revision', any(r['attempt']['start_revision'] == 'unknown' for r in records)),
        ('unknown_baseline_state', any(r['attempt']['baseline_state'] == 'unknown' for r in records)),
        ('unknown_experimental_unit', any(families.attempts[n]['attempt']['unit_id'] == 'unknown' for n in roots)),
        ('unverified_delegated_conditions', any(
            any(r['attempt'][field] in ('unknown', []) for field in DELEGATE_FIELDS + ('started_at', 'ended_at'))
            for r in delegated)),
        ('topology_conflict', key['topology'] == 'single-agent' and (bool(delegated) or any(
            r['usage']['subagents'].get('value', 0) > 0 for r in records))),
        ('mixed_delegated_conditions', len(profiles) > 1),
        ('unverified_conditions', bool(unverified)),
    )
    return [reason for reason, applies in tests if applies]


def aggregate(records):
    """Group comparable root attempts. Delegated attempts count toward their root's group."""
    families = validate_set(records)
    attempts = families.attempts
    groups = {}
    for name in sorted(attempts):
        key = _group_key(attempts[families.root[name]])
        bucket = groups.setdefault(json.dumps(key, sort_keys=True), (key, [], []))
        bucket[2].append(name)
        if families.root[name] == name:
            bucket[1].append(name)
    result = []
    for _text, (key, roots, members) in sorted(groups.items()):
        unverified = sorted(field for field, value in key.items() if value in ('unknown', []))
        reasons = _ineligible(families, key, roots, members, unverified)
        group = {'key': key, 'comparability': 'unverified' if unverified else 'declared',
                 'unverified_fields': unverified, 'structurally_eligible': not reasons,
                 'ineligible_reasons': reasons, 'scientific_qualification': 'not_assessed',
                 'delegated_profiles': [json.loads(text) for text in sorted(
                     {_delegate_profile(attempts[n]) for n in members if families.root[n] != n})]}
        group.update(_restriction([attempts[n] for n in members]))
        group.update(_group(families, roots, members))
        result.append(group)
    out = {
        'schema': AGGREGATE_SCHEMA, 'records': len(attempts), 'authenticity': 'not verified',
        'inputs': [{'attempt_id': name, 'sha256': _vs.canonical_digest(attempts[name])} for name in sorted(attempts)],
        'groups': result,
    }
    if records:
        out.update(_restriction(records))
    return out


# ---------------------------------------------------------------------------------------------
# Export, creation and import
# ---------------------------------------------------------------------------------------------

def export_csv(records):
    """One row per record. An unknown quantity is the text UNKNOWN, never an empty cell or zero."""
    attempts = validate_set(records).attempts
    plain = (('classification', None), ('task', 'task_id'), ('task', 'category'), ('task', 'complexity'),
             ('task', 'spec_sha256'))
    attempt_fields = ('attempt_id', 'unit_id', 'parent_attempt_id', 'included_in_parent_usage', 'start_revision',
                      'baseline_state', 'framework_revision', 'provider', 'agent', 'agent_version', 'models',
                      'platform', 'configuration_sha256', 'session', 'execution_mode', 'started_at', 'ended_at',
                      'termination')
    condition_fields = ('study_id', 'study_kind', 'framework', 'governance', 'topology', 'experience')
    header = ['classification', 'task_id', 'category', 'complexity', 'task_spec_sha256']
    header += list(attempt_fields) + list(condition_fields) + ['capture', 'disposition', 'decided_by', 'evaluator',
                                                              'evidence_integrity', 'checks', 'limitations']
    for name in METRICS:
        header += [name, name + '_coverage', name + '_convention']
    header += ['cost_micro_usd', 'cost_basis', 'cost_coverage', 'response_ref_count', 'evidence_classification',
               'record_sha256']
    stream = io.StringIO()
    writer = csv.writer(stream, lineterminator='\n')
    writer.writerow(header)
    for name in sorted(attempts):
        record = attempts[name]
        row = []
        for section, field in plain:
            value = record[section] if field is None else record[section][field]
            row.append(value['level'] if field == 'complexity' else value)
        for field in attempt_fields:
            value = record['attempt'][field]
            if value is None:
                value = 'none'
            elif isinstance(value, bool):
                value = 'yes' if value else 'no'
            elif isinstance(value, list):
                value = ';'.join(value) or 'UNKNOWN'
            row.append(value)
        row += [record['conditions'][field] for field in condition_fields]
        outcome = record['outcome']
        row += [record['provenance']['capture'], outcome['disposition'],
                outcome['decision']['by'] if outcome['decision'] else 'none', outcome['evaluator'],
                outcome['evidence_integrity'],
                ';'.join('%s:%s:%s' % (c['stage'], c['check_id'], c['result']) for c in outcome['checks']) or 'none',
                ';'.join(record['provenance']['limitations']) or 'none']
        for metric in METRICS:
            entry = _entry(record, record['usage' if metric in USAGE_METRICS else 'outcome'][metric])
            row += list(entry) if entry else ['UNKNOWN', 'UNKNOWN', 'UNKNOWN']
        cost = record['cost']
        row += ([cost['amount_micro_usd'], cost['basis'], cost['coverage']] if 'basis' in cost
                else ['UNKNOWN', 'UNKNOWN', 'UNKNOWN'])
        row += [len(record['response_refs']), _restriction([record])['evidence_classification'],
                _vs.canonical_digest(record)]
        writer.writerow(['UNKNOWN' if cell == 'unknown' else cell for cell in row])
    return stream.getvalue()


def new_record(task_id, attempt_id, classification, recorded_at):
    """A valid starting record in which every observable fact is unknown."""
    unknown = {'unknown': 'not_collected'}
    return {
        'schema': SCHEMA, 'classification': classification,
        'task': {'task_id': task_id, 'spec_sha256': 'unknown', 'category': 'unknown', 'expected_outcome': 'unknown',
                 'scope': 'unknown', 'risk': 'unknown', 'complexity': {'level': 'unknown', 'method': 'unclassified'},
                 'familiarity': 'unknown', 'dependencies': 'unknown', 'uncertainty': 'unknown',
                 'acceptance_criteria': []},
        'attempt': {'attempt_id': attempt_id, 'unit_id': 'unknown', 'parent_attempt_id': None,
                    'included_in_parent_usage': False,
                    'start_revision': 'unknown', 'baseline_state': 'unknown', 'framework_revision': 'unknown',
                    'provider': 'unknown', 'agent': 'unknown', 'agent_version': 'unknown', 'models': [],
                    'platform': 'unknown', 'configuration_sha256': 'unknown', 'session': 'unknown',
                    'session_ref': 'unknown', 'execution_mode': 'unknown', 'started_at': 'unknown',
                    'ended_at': 'unknown', 'termination': 'unknown'},
        'conditions': {'study_id': 'none', 'study_kind': 'observational', 'framework': 'unknown',
                       'governance': 'unknown', 'topology': 'unknown', 'experience': 'unknown'},
        'usage': {name: dict(unknown) for name in USAGE_METRICS},
        'cost': dict(unknown),
        'response_refs': [],
        'timeline': [],
        'outcome': dict({name: dict(unknown) for name in OUTCOME_METRICS}, disposition='pending', decision=None,
                        evaluator='unknown', evidence_integrity='unverified', checks=[]),
        'provenance': {'capture': 'unknown', 'recorded_by': 'operator', 'recorded_at': recorded_at,
                       'limitations': []},
        'sources': [], 'evidence': [],
    }


_FRAGMENT_ATTEMPT = ('started_at', 'ended_at', 'models', 'agent_version', 'session_ref', 'provider', 'agent')
_FRAGMENT = _closed({
    'schema': _enum((FRAGMENT_SCHEMA,)), 'recorded_at': _known_time,
    'attempt': _closed({'started_at': _time, 'ended_at': _time, 'models': _list(_ident, unique=True),
                        'agent_version': _ident, 'session_ref': _ident, 'provider': _ident, 'agent': _ident},
                       optional=_FRAGMENT_ATTEMPT),
    'usage': _closed({name: _measure for name in USAGE_METRICS}, optional=USAGE_METRICS),
    'limitations': _list(_ident, unique=True), 'response_refs': _list(_ident, unique=True),
    'sources': _list(_SOURCE), 'evidence': _list(_EVIDENCE),
})


def import_fragment(record, fragment):
    """Fill unknown facts of a record from an extractor fragment. A known fact is never overwritten. The fragment
    carries its own evidence, whose classification the merged record must accept."""
    validate_record(record)
    _FRAGMENT(fragment, 'fragment')
    own = {item['id'] for item in fragment['evidence']}
    if not own:
        _fail('missing_evidence', 'fragment.evidence')
    if any(ref not in own for source in fragment['sources'] for ref in source['evidence']):
        _fail('unresolved_reference', 'fragment.sources')
    merged = json.loads(json.dumps(record))
    for field, value in fragment['attempt'].items():
        current = merged['attempt'][field]
        if value in ('unknown', []):
            continue
        if current not in ('unknown', []) and current != value:
            _fail('import_conflict', 'fragment.attempt.' + field)
        merged['attempt'][field] = value
    local_sources = {source['id'] for source in fragment['sources']}
    for name, measure in fragment['usage'].items():
        if 'unknown' in measure:
            continue
        if measure['source'] not in local_sources:
            _fail('unresolved_reference', 'fragment.usage.' + name)
        if 'unknown' not in merged['usage'][name]:
            _fail('import_conflict', 'fragment.usage.' + name)
        merged['usage'][name] = measure
    if fragment['response_refs']:
        if merged['response_refs'] and sorted(merged['response_refs']) != sorted(fragment['response_refs']):
            _fail('import_conflict', 'fragment.response_refs')
        merged['response_refs'] = fragment['response_refs']
    for section in ('sources', 'evidence'):
        merged[section] = merged[section] + fragment[section]  # a repeated id is refused by validation
    provenance = merged['provenance']
    provenance['limitations'] = sorted(set(provenance['limitations']) | set(fragment['limitations']))
    if _us(provenance['recorded_at'], fragment['recorded_at']) > 0:
        provenance['recorded_at'] = fragment['recorded_at']
    if merged['outcome']['evidence_integrity'] == 'verified':
        merged['outcome']['evidence_integrity'] = 'partial'  # newly added evidence has not been re-checked
    validate_record(merged)
    return merged


# ---------------------------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------------------------

USAGE = (
    'usage: ai-sdlc measure <command>   EXPERIMENTAL offline measurement records (docs/MEASUREMENT_CONTRACT.md)\n'
    '  new --task-id ID --attempt-id ID --classification synthetic|public-oss|internal|private --out F\n'
    '  import --record F --fragment F --out F\n'
    '  validate RECORD...\n'
    '  aggregate [--out F] RECORD...\n'
    '  export [--out F] RECORD...          CSV, one row per record\n'
    'internal or private records need --out, and the file must be outside any Git repository\n'
)


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise MeasurementError('usage')


def _parser():
    parser = _Parser(prog='ai-sdlc measure', add_help=False, allow_abbrev=False)
    commands = parser.add_subparsers(dest='command', parser_class=_Parser)
    commands.required = True
    new = commands.add_parser('new', add_help=False, allow_abbrev=False)
    for flag in ('--task-id', '--attempt-id', '--classification', '--out'):
        new.add_argument(flag, required=True)
    merge = commands.add_parser('import', add_help=False, allow_abbrev=False)
    for flag in ('--record', '--fragment', '--out'):
        merge.add_argument(flag, required=True)
    for name in ('validate', 'aggregate', 'export'):
        command = commands.add_parser(name, add_help=False, allow_abbrev=False)
        command.add_argument('files', nargs='+')
        if name != 'validate':
            command.add_argument('--out')
    return parser


def load(path, label):
    try:
        return _vs.load_json(path, 'measurement file')
    except (_vs.Blocked, RecursionError):  # whether deep nesting recurses or fails to parse depends on the host
        _fail('unreadable_file', label)


def _load_records(paths):
    if len(paths) > MAX_RECORDS:
        _fail('limit_exceeded', 'files')
    records = []
    for index, path in enumerate(paths, 1):
        label = 'input %d' % index
        record = load(path, label)
        try:
            validate_record(record)
        except MeasurementError as error:
            _fail(error.code, '%s, %s' % (label, error.field))
        records.append(record)
    return records


def _restricted(records):
    return any(r['classification'] not in PUBLIC_RECORDS
               or any(item['classification'] != 'PUBLIC' for item in r['evidence']) for r in records)


def _in_repository(target):
    """Inside a Git work tree, Git directory or bare repository, judged from the resolved ancestors."""
    return any((parent / '.git').exists() or all((parent / name).exists() for name in ('HEAD', 'objects', 'refs'))
               for parent in target.parents)


def _write(path, text, records):
    """Create a new file. Output holding non-public records or evidence is refused inside a repository."""
    if _restricted(records) and _in_repository(Path(path).expanduser().resolve()):
        _fail('confidential_output_in_repository', 'out')
    try:
        _vs.write_new(Path(path).expanduser(), text)
    except OSError:
        _fail('output_not_created', 'out')


def _json(value):
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=True) + '\n'


def _emit(text, out, records):
    if out is None:
        if _restricted(records):  # a redirected stream cannot be checked, so name a file that can
            _fail('confidential_output_requires_file', 'out')
        sys.stdout.write(text)
    else:
        _write(out, text, records)
        sys.stdout.write('measurement output written\n')


def main(argv):
    if list(argv) in ([], ['--help'], ['-h'], ['help']):
        (sys.stdout if argv else sys.stderr).write(USAGE)
        return 0 if argv else 2
    try:
        args = _parser().parse_args(list(argv))
        if args.command == 'new':
            record = new_record(args.task_id, args.attempt_id, args.classification,
                                time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()))
            validate_record(record)
            _emit(_json(record), args.out, [record])
        elif args.command == 'import':
            merged = import_fragment(load(args.record, 'record'), load(args.fragment, 'fragment'))
            _emit(_json(merged), args.out, [merged])
        else:
            records = _load_records(args.files)
            if args.command == 'validate':
                validate_set(records)
                sys.stdout.write('measurement records ok: records=%d\nauthenticity: not verified '
                                 '(structure and consistency only)\n' % len(records))
            elif args.command == 'aggregate':
                _emit(_json(aggregate(records)), args.out, records)
            else:
                _emit(export_csv(records), args.out, records)
        return 0
    except MeasurementError as error:
        if error.code == 'usage':
            sys.stderr.write('BLOCKED: usage\n' + USAGE)
        else:
            sys.stderr.write('MEASUREMENT-INVALID: %s%s\n' % (error.code, ' (%s)' % error.field if error.field else ''))
        return 2
    except Exception:  # fail closed on anything unexpected; never echo exception text
        sys.stderr.write('MEASUREMENT-INVALID: validation_or_io_failure\n')
        return 2
