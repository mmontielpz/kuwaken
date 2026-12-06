"""Measurement records (`ai-sdlc-measurement/1`): validation, aggregation, export, import and extraction.

Every record here is synthetic. Nothing in this module reads a real session or evidence package."""

import ast
from contextlib import redirect_stderr, redirect_stdout
import copy
import csv
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kuwaken import measurement as m  # noqa: E402

_SPEC = importlib.util.spec_from_file_location('claude_extract_usage',
                                               ROOT / 'adapters/agents/claude-code/extract_usage.py')
extractor = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(extractor)

T0, T1, T2, T3 = ('2026-01-01T00:00:00Z', '2026-01-01T00:10:00Z', '2026-01-01T00:20:00Z', '2026-01-01T00:30:00Z')
SHA = 'a' * 40
DIGEST = 'b' * 64


def value(number, source='s1', coverage='complete'):
    return {'value': number, 'source': source, 'coverage': coverage}


def at(minute, second=0):
    return '2026-01-01T00:%02d:%02dZ' % (minute, second)


def outside_repository_directory(case):
    """A temporary directory with no repository above it, even when TMPDIR points inside a checkout."""
    for parent in (None, '/tmp', '/dev/shm'):
        if parent is not None and not os.path.isdir(parent):
            continue
        temp = tempfile.TemporaryDirectory(prefix='ai-sdlc-measure-', dir=parent)
        base = Path(temp.name).resolve()
        if not any((p / '.git').exists() for p in (base, *base.parents)):
            case.addCleanup(temp.cleanup)
            return base
        temp.cleanup()
    case.fail('no temporary directory outside a repository; set TMPDIR outside any checkout')


def record(attempt_id='a1', task_id='task-1', disposition='accepted', **attempt):
    """A complete, valid synthetic record with declared conditions."""
    data = m.new_record(task_id, attempt_id, 'synthetic', T3)
    data['provenance']['capture'] = 'concurrent'
    data['attempt']['unit_id'] = 'unit-' + attempt_id
    data['attempt'].update(
        {'start_revision': SHA, 'baseline_state': 'clean', 'framework_revision': SHA, 'provider': 'example-provider',
         'agent': 'example-agent', 'agent_version': '1.0', 'models': ['example-model'], 'platform': 'linux',
         'configuration_sha256': DIGEST, 'session': 'fresh', 'session_ref': 'session-' + attempt_id,
         'execution_mode': 'simulated', 'started_at': T0, 'ended_at': T1, 'termination': 'completed'})
    data['attempt'].update(attempt)
    data['conditions'] = {'study_id': 'study-1', 'study_kind': 'exploratory', 'framework': 'ai-sdlc-lite',
                          'governance': 'current', 'topology': 'single-agent', 'experience': 'disabled'}
    data['evidence'] = [{'id': 'e1', 'kind': 'synthetic-log', 'sha256': DIGEST, 'classification': 'PUBLIC',
                         'index_ref': 'none'}]
    data['sources'] = [{'id': 's1', 'kind': 'provider-report', 'convention': 'example.v1', 'collected_by': 'tool',
                        'evidence': ['e1']}]
    for name, number in (('uncached_input_tokens', 100), ('cache_read_tokens', 900), ('cache_write_tokens', 50),
                         ('output_tokens', 200), ('model_responses', 4)):
        data['usage'][name] = value(number)
    data['outcome']['disposition'] = disposition
    if disposition in ('accepted', 'rejected'):
        data['outcome']['decision'] = {'by': 'human', 'at': T2, 'revision': SHA, 'evidence': 'e1'}
    return data


class Case(unittest.TestCase):
    def refused(self, code, function, *args):
        with self.assertRaises(m.MeasurementError) as caught:
            function(*args)
        self.assertEqual(caught.exception.code, code, caught.exception.field)
        return caught.exception

    def invalid(self, code, data):
        return self.refused(code, m.validate_record, data)

    def only_group(self, records):
        groups = m.aggregate(records)['groups']
        self.assertEqual(len(groups), 1, [g['key'] for g in groups])
        return groups[0]


class Structure(Case):
    def test_new_record_is_valid_and_states_nothing_as_zero(self):
        data = m.new_record('task-1', 'a1', 'internal', T0)
        m.validate_record(data)
        for name in m.USAGE_METRICS:
            self.assertEqual(data['usage'][name], {'unknown': 'not_collected'})
        self.assertEqual(data['cost'], {'unknown': 'not_collected'})
        self.assertEqual(data['outcome']['disposition'], 'pending')

    def test_every_missing_field_is_refused(self):
        data = record()
        paths = [(key,) for key in data]
        paths += [(section, key) for section in ('task', 'attempt', 'conditions', 'usage', 'outcome', 'provenance')
                  for key in data[section]]
        for path in paths:
            broken = copy.deepcopy(data)
            target = broken
            for key in path[:-1]:
                target = target[key]
            del target[path[-1]]
            self.invalid('missing_field', broken)

    def test_unknown_fields_types_and_free_text_are_refused(self):
        data = record()
        data['task']['summary'] = 'x'
        self.invalid('unknown_field', data)
        for bad in (-1, True, 1.5, float('nan'), '7', None, 2 ** 53 + 1):
            data = record()
            data['usage']['output_tokens'] = value(bad)
            self.invalid('schema_invalid', data)
        for bad in ('two words', '/home/user/project', 'person@example.com', 'line\n', '', 'x' * 97, '=1+1',
                    'né'):
            data = record()
            data['task']['task_id'] = bad
            self.invalid('schema_invalid', data)

    def test_refusals_never_echo_record_values(self):
        data = record()
        data['attempt']['agent'] = 'secret value/with path'
        error = self.invalid('schema_invalid', data)
        self.assertNotIn('secret', '%s %s' % (error, error.field))


class UnknownAndTokens(Case):
    def test_unknown_requires_a_reason_and_a_value_requires_source_and_coverage(self):
        for bad in ({}, {'unknown': 'because'}, {'value': 0}, {'value': 0, 'source': 's1'},
                    {'unknown': 'not_exposed', 'value': 0}, None, 0):
            data = record()
            data['usage']['tool_calls'] = bad
            with self.assertRaises(m.MeasurementError):
                m.validate_record(data)

    def test_observed_zero_differs_from_unknown(self):
        zero, unknown = record('a1'), record('a2')
        zero['usage']['tool_calls'] = value(0)
        unknown['usage']['tool_calls'] = {'unknown': 'not_exposed'}
        summary = self.only_group([zero])['metrics']['tool_calls']
        self.assertEqual((summary['status'], summary['total']), ('complete', 0))
        summary = self.only_group([unknown])['metrics']['tool_calls']
        self.assertEqual(summary['status'], 'unknown')
        self.assertNotIn('total', summary)
        self.assertNotIn('known_sum', summary)
        summary = self.only_group([zero, unknown])['metrics']['tool_calls']
        self.assertEqual((summary['status'], summary['known_sum'], summary['unknown']), ('lower_bound', 0, 1))
        self.assertNotIn('total', summary)

    def test_partial_coverage_never_gives_a_total(self):
        data = record()
        data['usage']['output_tokens'] = value(5, coverage='partial')
        summary = self.only_group([data])['metrics']['output_tokens']
        self.assertEqual((summary['status'], summary['known_sum']), ('lower_bound', 5))
        self.assertNotIn('total', summary)

    def test_zero_placeholder_is_refused(self):
        for responses, output in ((4, 0), (0, 200)):
            data = record()
            data['usage']['model_responses'] = value(responses)
            data['usage']['output_tokens'] = value(output)
            self.invalid('zero_placeholder', data)

    def test_cached_and_uncached_input_are_disjoint(self):
        data = record()
        data['usage']['reported_input_total_tokens'] = value(1050)
        m.validate_record(data)
        for total in (1049, 1051, 100):  # includes a total that counted cached tokens twice or not at all
            data['usage']['reported_input_total_tokens'] = value(total)
            self.invalid('token_accounting', data)
        data['usage']['cache_write_tokens'] = {'unknown': 'not_exposed'}
        data['usage']['reported_input_total_tokens'] = value(5000)
        m.validate_record(data)
        data['usage']['reported_input_total_tokens'] = value(999)
        self.invalid('token_accounting', data)

    def test_token_categories_stay_separate(self):
        group = self.only_group([record('a1'), record('a2', task_id='task-2')])
        self.assertEqual([group['metrics'][name]['total'] for name in m.INPUT_PARTS + ('output_tokens',)],
                         [200, 1800, 100, 400])
        self.assertEqual(group['metrics']['reported_input_total_tokens']['status'], 'unknown')


class Provenance(Case):
    def test_references_must_resolve_and_sources_need_evidence(self):
        data = record()
        data['usage']['output_tokens'] = value(1, source='nowhere')
        self.invalid('unresolved_reference', data)
        data = record()
        data['sources'][0]['evidence'] = []
        self.invalid('missing_evidence', data)
        data = record()
        data['sources'][0]['evidence'] = ['e9']
        self.invalid('unresolved_reference', data)
        data = record()
        data['sources'] *= 2
        self.invalid('duplicate_id', data)
        data = record()
        data['evidence'] *= 2
        self.invalid('duplicate_id', data)

    def test_a_check_result_needs_evidence(self):
        check = {'check_id': 'suite', 'stage': 'final', 'result': 'pass', 'mode': 'simulated',
                 'independence': 'none', 'revision': SHA, 'evidence': []}
        data = record()
        data['outcome']['checks'] = [check]
        self.invalid('missing_evidence', data)
        check['result'] = 'not_run'
        m.validate_record(data)
        data['outcome']['checks'] = [check, dict(check)]
        self.invalid('duplicate_id', data)

    def test_verified_integrity_requires_digests(self):
        data = record()
        data['outcome']['evidence_integrity'] = 'verified'
        m.validate_record(data)
        data['evidence'][0]['sha256'] = 'unknown'
        self.invalid('integrity_conflict', data)

    def test_confidentiality_boundary(self):
        data = record(execution_mode='live')
        data['classification'] = 'public-oss'
        data['evidence'][0]['classification'] = 'INTERNAL'
        self.invalid('classification_conflict', data)
        data['evidence'][0]['classification'] = 'PUBLIC'
        m.validate_record(data)


class Cost(Case):
    def billed(self, **attempt):
        data = record(**attempt)
        data['classification'] = 'internal'
        data['cost'] = {'basis': 'billed', 'amount_micro_usd': 2500000, 'source': 's1', 'coverage': 'complete'}
        return data

    def estimate(self, attempt_id='a2'):
        data = record(attempt_id, execution_mode='live')
        data['classification'] = 'internal'
        data['sources'].append({'id': 's2', 'kind': 'derived', 'convention': 'list-price.v1', 'collected_by': 'tool',
                                'evidence': ['e1']})
        data['cost'] = {'basis': 'list_price_estimate', 'amount_micro_usd': 9, 'source': 's2', 'coverage': 'complete',
                        'price_reference': 'e1'}
        return data

    def test_supported_claims(self):
        m.validate_record(self.billed(execution_mode='live'))
        m.validate_record(self.estimate())

    def test_unsupported_claims(self):
        for mode in ('simulated', 'mock', 'replay', 'unknown'):
            self.invalid('unsupported_cost', self.billed(execution_mode=mode))
        for kind in ('derived', 'agent-reported', 'provider-transcript', 'operator-log'):
            data = self.billed(execution_mode='live')
            data['sources'][0]['kind'] = kind
            self.invalid('unsupported_cost', data)
        data = self.estimate()
        del data['cost']['price_reference']
        self.invalid('unsupported_cost', data)
        data = self.estimate()
        data['cost']['source'] = 's1'
        self.invalid('unsupported_cost', data)

    def test_billed_and_estimates_are_never_added(self):
        billed = self.billed(execution_mode='live')
        group = self.only_group([billed, self.estimate()])
        cost = group['cost_micro_usd']
        self.assertEqual((cost['billed']['status'], cost['billed']['known_sum']), ('lower_bound', 2500000))
        self.assertEqual(cost['list_price_estimate']['known_sum'], 9)
        self.assertEqual(group['per_accepted_unit']['billed_micro_usd'], {'status': 'unknown'})

    def test_unavailable_cost_stays_unavailable(self):
        group = self.only_group([record()])
        self.assertEqual(group['cost_micro_usd']['unavailable'], 1)
        self.assertEqual(group['cost_micro_usd']['billed']['status'], 'unknown')
        self.assertNotIn('total', group['cost_micro_usd']['billed'])


class ModesAndOutcomes(Case):
    def test_synthetic_is_never_live_and_modes_never_mix(self):
        self.invalid('mode_conflict', record(execution_mode='live'))
        data = record()
        data['outcome']['checks'] = [{'check_id': 'c', 'stage': 'final', 'result': 'pass', 'mode': 'live',
                                      'independence': 'none', 'revision': SHA, 'evidence': ['e1']}]
        self.invalid('mode_conflict', data)
        live = record('a2', execution_mode='live')
        live['classification'] = 'internal'
        groups = m.aggregate([record('a1'), live])['groups']
        self.assertEqual(sorted((g['key']['execution_mode'], g['key']['synthetic']) for g in groups),
                         [('live', False), ('simulated', True)])
        simulated = next(g for g in groups if g['key']['synthetic'])
        self.assertFalse(simulated['structurally_eligible'])
        self.assertEqual(simulated['ineligible_reasons'], ['synthetic', 'not_live', 'unknown_specification'])

    def test_eligibility_needs_declared_live_concurrent_study_records(self):
        live = record(execution_mode='live')
        live['classification'] = 'internal'
        live['task']['spec_sha256'] = DIGEST
        self.assertTrue(self.only_group([live])['structurally_eligible'])
        for change, reason in ((('conditions', 'study_kind', 'observational'), 'observational'),
                               (('provenance', 'capture', 'retrospective'), 'retrospective'),
                               (('attempt', 'session', 'unknown'), 'unverified_conditions')):
            data = copy.deepcopy(live)
            data[change[0]][change[1]] = change[2]
            group = self.only_group([data])
            self.assertFalse(group['structurally_eligible'])
            self.assertIn(reason, group['ineligible_reasons'])
        live['conditions']['study_id'] = 'none'
        self.invalid('schema_invalid', live)

    def test_delegated_provenance_and_failed_integrity_remove_eligibility(self):
        parent = record(execution_mode='live', session_ref='shared')
        child = record('a2', disposition='pending', execution_mode='live', session_ref='shared', unit_id='unknown',
                       parent_attempt_id='a1', included_in_parent_usage=True)
        for item in (parent, child):
            item['conditions']['topology'] = 'multi-agent'
            item['classification'], item['task']['spec_sha256'] = 'internal', DIGEST
        self.assertTrue(self.only_group([parent, child])['structurally_eligible'])
        child['provenance']['capture'] = 'retrospective'
        child['outcome']['evidence_integrity'] = 'failed'
        group = self.only_group([parent, child])
        self.assertEqual(group['ineligible_reasons'], ['retrospective', 'failed_evidence_integrity'])
        self.assertEqual(group['attempts'], 1)

    def test_each_benchmark_condition_separates_groups(self):
        for section, key, other in (('conditions', 'framework', 'native'), ('attempt', 'session', 'persistent'),
                                    ('conditions', 'governance', 'optimized'),
                                    ('conditions', 'topology', 'multi-agent'),
                                    ('conditions', 'experience', 'enabled'), ('attempt', 'models', ['other-model']),
                                    ('attempt', 'configuration_sha256', 'c' * 64)):
            data = record('a2')
            data[section][key] = other
            self.assertEqual(len(m.aggregate([record('a1'), data])['groups']), 2, key)

    def test_unsuccessful_attempts_are_retained_in_totals(self):
        records = [record('a1'), record('a2', disposition='failed', termination='crashed'),
                   record('a3', disposition='interrupted', termination='interrupted'),
                   record('a4', disposition='abandoned', termination='abandoned'),
                   record('a5', disposition='rejected')]
        group = self.only_group(records)
        self.assertEqual(group['attempts'], 5)
        self.assertEqual(group['dispositions'], {'accepted': 1, 'rejected': 1, 'failed': 1, 'interrupted': 1,
                                                 'abandoned': 1, 'pending': 0})
        self.assertEqual(group['metrics']['output_tokens']['total'], 1000)
        for name in ('per_accepted_unit', 'per_accepted_distinct_task'):
            self.assertEqual(group[name]['output_tokens'],
                             {'status': 'complete', 'numerator': 1000, 'denominator': 1})
        self.assertEqual(group['elapsed_ms']['total'], 5 * 600000)

    def test_zero_accepted_tasks_and_unknown_totals(self):
        group = self.only_group([record(disposition='failed')])
        self.assertEqual(group['per_accepted_distinct_task']['output_tokens'], {'status': 'no_task_accepted'})
        unfinished = record('a2', disposition='interrupted', termination='interrupted', ended_at='unknown')
        group = self.only_group([record('a1'), unfinished])
        self.assertEqual(group['per_accepted_unit']['elapsed_ms'], {'status': 'unknown'})

    def test_disposition_must_agree_with_termination_and_decision(self):
        for disposition, termination in (('accepted', 'interrupted'), ('interrupted', 'completed'),
                                         ('abandoned', 'completed'), ('failed', 'in_progress'),
                                         ('pending', 'crashed')):
            data = record(disposition=disposition, termination=termination)
            self.invalid('outcome_conflict', data)
        data = record()
        data['outcome']['decision'] = None
        self.invalid('outcome_conflict', data)
        data = record(disposition='pending')
        data['outcome']['decision'] = {'by': 'human', 'at': T2, 'revision': SHA, 'evidence': 'e1'}
        self.invalid('outcome_conflict', data)
        data = record()
        data['outcome']['decision']['by'] = 'agent'
        self.invalid('schema_invalid', data)
        data['outcome']['decision']['by'] = 'independent-evaluator'
        self.invalid('outcome_conflict', data)
        data['outcome']['evaluator'] = 'completed'
        m.validate_record(data)


class Time(Case):
    def test_invalid_timestamps(self):
        for bad in ('2026-02-30T00:00:00Z', '2026-01-01 00:00:00Z', '2026-01-01T00:00:00+00:00',
                    '2026-01-01T00:00:00', '1999-01-01T00:00:00Z', 5):
            data = record(started_at=bad)
            self.invalid('invalid_timestamp', data)
        self.invalid('invalid_timestamp', record(started_at=T1, ended_at=T0))
        self.invalid('invalid_timestamp', record(ended_at='2026-01-02T00:00:00Z'))  # after the recording time
        m.validate_record(record(started_at='2026-01-01T00:00:00.250Z'))

    def interval(self, phase, start, end):
        return {'phase': phase, 'started_at': at(start), 'ended_at': at(end), 'source': 's1'}

    def test_decision_and_open_intervals_are_bounded_by_the_recording_time(self):
        for moment in ('2025-12-31T23:00:00Z', '2026-01-02T00:00:00Z'):
            data = record()
            data['outcome']['decision']['at'] = moment
            self.invalid('invalid_timestamp', data)
        data = record(disposition='pending', ended_at='unknown', termination='in_progress')
        data['timeline'] = [self.interval('verification', 29, 31)]
        self.invalid('interval_outside_attempt', data)

    def test_interval_bounds(self):
        data = record()
        data['timeline'] = [self.interval('verification', 5, 11)]
        self.invalid('interval_outside_attempt', data)
        data['timeline'] = [self.interval('verification', 6, 5)]
        self.invalid('invalid_timestamp', data)
        data['timeline'] = [self.interval('verification', 5, 6)] * 2
        self.invalid('duplicate_id', data)
        data['timeline'] = [{'phase': 'thinking', 'started_at': at(1), 'ended_at': at(2), 'source': 's1'}]
        self.invalid('schema_invalid', data)

    def test_overlapping_intervals_are_not_double_counted(self):
        data = record()
        data['timeline'] = [self.interval('implementation', 0, 6), self.interval('external_wait', 4, 8),
                            self.interval('implementation', 5, 7)]
        timeline = self.only_group([data])['timeline']
        closed = timeline['closed_attempts']
        self.assertEqual(closed['phase_ms']['implementation'], 7 * 60000)
        self.assertEqual(closed['phase_ms']['external_wait'], 4 * 60000)
        self.assertEqual(closed['covered_ms'], 8 * 60000)  # not 11: phases are not additive
        self.assertEqual(closed['phase_ms']['planning'], 0)
        self.assertFalse(timeline['phases_additive'])

    def test_no_intervals_is_not_a_measured_zero(self):
        timeline = self.only_group([record()])['timeline']
        self.assertEqual([timeline[k]['attempts_with_intervals'] for k in ('closed_attempts', 'open_attempts')],
                         [0, 0])


class Sets(Case):
    def test_duplicates_and_conflicts(self):
        self.refused('duplicate_record', m.validate_set, [record(), record()])
        changed = record()
        changed['usage']['output_tokens'] = value(201)
        self.refused('conflicting_record', m.aggregate, [record(), changed])
        other = record('a2')
        other['task']['risk'] = 'high'
        self.refused('task_profile_conflict', m.validate_set, [record(), other])
        self.refused('task_baseline_conflict', m.validate_set, [record(), record('a2', start_revision='d' * 40)])

    def test_overlapping_attempts_of_one_session_are_refused(self):
        first = record('a1', session_ref='shared')
        second = record('a2', session_ref='shared', started_at=at(5), ended_at=at(15))
        self.refused('overlapping_attempts', m.validate_set, [first, second])
        second['attempt']['started_at'] = T1  # adjacent windows are not an overlap
        m.validate_set([first, second])

    def test_snapshots_of_one_session_are_not_counted_twice(self):
        snapshot = dict(session_ref='shared', ended_at='unknown', termination='in_progress', disposition='pending')
        first, second = record('a1', **snapshot), record('a2', started_at=at(5), **snapshot)
        self.refused('overlapping_attempts', m.validate_set, [first, second])
        unplaced = record('a3', session_ref='shared', started_at='unknown')
        self.refused('overlapping_attempts', m.validate_set, [record('a1', session_ref='shared'), unplaced])

    def family(self, included):
        parent = record('a1', session_ref='shared')
        child = record('a2', disposition='pending', session_ref='shared', parent_attempt_id='a1',
                       unit_id='unknown', included_in_parent_usage=included, started_at=at(2), ended_at=at(4))
        if not included:  # separate accounting needs the responses each record counts
            parent['response_refs'] = ['p1', 'p2', 'p3', 'p4']
            child['response_refs'] = ['c1', 'c2', 'c3', 'c4']
        return parent, child

    def test_delegated_usage_is_counted_exactly_once(self):
        for included, tokens in ((True, 200), (False, 400)):
            group = self.only_group(list(self.family(included)))
            self.assertEqual((group['attempts'], group['delegated_records'], group['provisional']), (1, 1, False))
            self.assertEqual(group['metrics']['output_tokens']['total'], tokens)
            self.assertEqual(group['elapsed_ms']['total'], 600000)

    def test_delegated_outcomes_are_not_dropped(self):
        parent, child = self.family(True)
        parent['outcome']['scope_violations'] = value(0)
        child['outcome']['scope_violations'] = value(2)
        self.assertEqual(self.only_group([parent, child])['metrics']['scope_violations']['total'], 2)

    def test_delegation_must_be_consistent(self):
        parent, child = self.family(False)
        self.refused('unresolved_parent', m.validate_set, [child])
        parent['attempt']['parent_attempt_id'] = 'a2'
        self.refused('delegation_conflict', m.validate_set, [parent, child])
        self.invalid('delegation_conflict', record(parent_attempt_id='a1'))
        self.invalid('delegation_conflict', record(included_in_parent_usage=True))
        parent, child = self.family(False)
        child['attempt']['execution_mode'] = 'mock'
        self.refused('mode_conflict', m.validate_set, [parent, child])

    def test_incompatible_sources_are_not_added(self):
        other = record('a2')
        other['sources'][0]['convention'] = 'another-counting.v1'
        group = self.only_group([record('a1'), other])
        summary = group['metrics']['output_tokens']
        self.assertEqual(summary['status'], 'incompatible_sources')
        self.assertNotIn('total', summary)
        self.assertNotIn('known_sum', summary)
        self.assertEqual(group['per_accepted_unit']['output_tokens'], {'status': 'unknown'})

    def test_aggregate_is_deterministic_and_float_free(self):
        records = [record('a1'), record('a2')]
        first = m.aggregate(records)
        self.assertEqual(first, m.aggregate(records[::-1]))
        self.assertEqual(first['authenticity'], 'not verified')
        json.loads(json.dumps(first), parse_float=lambda text: self.fail('float ' + text))


class ExportAndImport(Case):
    def test_export_writes_unknown_explicitly(self):
        data = record(disposition='failed', agent_version='unknown', models=[])
        rows = list(csv.DictReader(io.StringIO(m.export_csv([data, record('a2', task_id='t2')]))))
        self.assertEqual([r['attempt_id'] for r in rows], ['a1', 'a2'])
        self.assertEqual((rows[0]['disposition'], rows[0]['agent_version'], rows[0]['models']),
                         ('failed', 'UNKNOWN', 'UNKNOWN'))
        self.assertEqual((rows[0]['tool_calls'], rows[0]['cost_micro_usd']), ('UNKNOWN', 'UNKNOWN'))
        self.assertEqual((rows[0]['output_tokens'], rows[0]['output_tokens_convention']), ('200', 'example.v1'))
        self.assertNotIn('', rows[0].values())

    def fragment(self):
        return {'schema': m.FRAGMENT_SCHEMA, 'recorded_at': T3, 'attempt': {'agent_version': '2.0'},
                'usage': {'tool_calls': value(3, source='s2')}, 'limitations': ['snapshot'], 'response_refs': [],
                'sources': [{'id': 's2', 'kind': 'tool-observed', 'convention': 'x.v1', 'collected_by': 'tool',
                             'evidence': ['e2']}],
                'evidence': [{'id': 'e2', 'kind': 'log', 'sha256': DIGEST, 'classification': 'PUBLIC',
                              'index_ref': 'none'}]}

    def test_import_fills_unknowns_only(self):
        base = record(agent_version='unknown')
        base['outcome']['evidence_integrity'] = 'verified'
        before = copy.deepcopy(base)
        merged = m.import_fragment(base, self.fragment())
        self.assertEqual(base, before)
        self.assertEqual((merged['attempt']['agent_version'], merged['usage']['tool_calls']['value']), ('2.0', 3))
        self.assertEqual(merged['provenance']['limitations'], ['snapshot'])
        self.assertEqual(merged['outcome']['evidence_integrity'], 'partial')
        self.refused('import_conflict', m.import_fragment, record(), self.fragment())
        known = self.fragment()
        known['attempt'] = {}
        known['usage'] = {'output_tokens': value(1, source='s2')}
        self.refused('import_conflict', m.import_fragment, record(), known)
        clash = self.fragment()
        clash['attempt'] = {}
        clash['evidence'][0]['id'] = 'e1'
        clash['sources'][0]['evidence'] = ['e1']
        self.refused('duplicate_id', m.import_fragment, record(), clash)


class CommandLine(Case):
    def setUp(self):
        self.base = outside_repository_directory(self)

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = m.main([str(a) for a in args])
        return code, out.getvalue(), err.getvalue()

    def save(self, name, data):
        path = self.base / name
        path.write_text(data if isinstance(data, str) else json.dumps(data))
        return path

    def test_new_validate_aggregate_export_through_the_cli(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}

        def run(*args):
            return subprocess.run([sys.executable, '-B', '-m', 'kuwaken', 'measure', *map(str, args)], cwd=ROOT,
                                  env=env, capture_output=True, text=True)

        path = self.base / 'r.json'
        done = run('new', '--task-id', 't', '--attempt-id', 'a', '--classification', 'internal', '--out', path)
        self.assertEqual((done.returncode, done.stderr), (0, ''))
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        done = run('validate', path)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('records=1', done.stdout)
        self.assertIn('authenticity: not verified', done.stdout)
        done = run('aggregate', '--out', self.base / 'a.json', path)
        self.assertEqual(done.returncode, 0, done.stderr)
        summary = json.loads((self.base / 'a.json').read_text())
        self.assertEqual(summary['groups'][0]['metrics']['output_tokens']['status'], 'unknown')
        done = run('export', '--out', self.base / 't.csv', path)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('UNKNOWN', (self.base / 't.csv').read_text())

    def test_refusals_are_stable_and_write_nothing(self):
        good = self.save('good.json', record())
        cases = (
            ('{"schema": 1, "schema": 2}', 'unreadable_file'), ('{', 'unreadable_file'), ('[]', 'unreadable_file'),
            ('[' * 100000, 'unreadable_file'), (json.dumps({'schema': 'other'}), 'schema_invalid'),
        )
        for text, code in cases:
            code_, out, err = self.run_main('validate', self.save('bad.json', text))
            self.assertEqual((code_, out), (2, ''), text[:20])
            self.assertTrue(err.startswith('MEASUREMENT-INVALID: '), err)
            if code != 'schema_invalid':
                self.assertIn(code, err)
        # both ways an interpreter can reject deep nesting give one code; anything unexpected stays closed and silent
        for failure, code in ((RecursionError(), 'unreadable_file'),
                              (RuntimeError('CANARY'), 'validation_or_io_failure')):
            with mock.patch.object(m._vs, 'load_json', side_effect=failure):
                code_, out, err = self.run_main('validate', good)
            self.assertEqual((code_, out), (2, ''))
            self.assertIn(code, err)
            self.assertNotIn('CANARY', err)
        (self.base / 'link.json').symlink_to(good)
        self.assertEqual(self.run_main('validate', self.base / 'link.json')[0], 2)
        before = good.read_bytes()
        code, _, err = self.run_main('export', '--out', good, good)
        self.assertEqual((code, good.read_bytes()), (2, before))
        self.assertIn('output_not_created', err)
        for args in (('frobnicate',), ('new',), ('validate',), ('aggregate', '--bogus', good), ('--out',)):
            code, out, err = self.run_main(*args)
            self.assertEqual((code, out), (2, ''), args)
            self.assertTrue(err.startswith('BLOCKED: usage\n'), err)
        self.assertEqual(self.run_main('--help')[0], 0)
        self.assertEqual(self.run_main()[0], 2)

    def test_non_public_output_is_refused_inside_a_repository(self):
        repo = self.base / 'repo'
        (repo / '.git').mkdir(parents=True)
        (self.base / 'alias').symlink_to(repo)
        internal = self.run_main('new', '--task-id', 't', '--attempt-id', 'a', '--classification', 'internal',
                                 '--out', repo / 'r.json')
        self.assertIn('confidential_output_in_repository', internal[2])
        path = self.save('r.json', m.new_record('t', 'a', 'private', T0))
        for command in ('aggregate', 'export'):
            code, _, err = self.run_main(command, '--out', self.base / 'alias' / 'o', path)
            self.assertEqual(code, 2)
            self.assertIn('confidential_output_in_repository', err)
        self.assertEqual(sorted(p.name for p in repo.iterdir()), ['.git'])
        synthetic = self.save('s.json', record())
        self.assertEqual(self.run_main('export', '--out', repo / 'ok.csv', synthetic)[0], 0)

    def test_module_has_no_network_process_or_dynamic_execution_imports(self):
        for path in (ROOT / 'kuwaken/measurement.py', ROOT / 'adapters/agents/claude-code/extract_usage.py'):
            imported = set()
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                if isinstance(node, ast.Import):
                    imported.update(alias.name.split('.')[0] for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.add(node.module.split('.')[0])
            self.assertFalse(imported & {'socket', 'http', 'urllib', 'ssl', 'subprocess', 'sqlite3', 'kuwaken'}, path)


class ClaudeCodeExtraction(Case):
    """Synthetic transcript lines in the shape the extractor understands."""

    def line(self, kind, stamp, **extra):
        return dict({'type': kind, 'timestamp': stamp, 'sessionId': 'synthetic-session', 'version': '9.9.9',
                     'cwd': '/home/someone/private-project', 'gitBranch': 'secret-branch'}, **extra)

    def reply(self, stamp, identifier, tool=None, output=20):
        content = [{'type': 'text', 'text': 'CANARY response text'}]
        if tool:
            content.append({'type': 'tool_use', 'id': tool[0], 'name': tool[1], 'input': {'command': 'CANARY'}})
        usage = {'input_tokens': 2, 'cache_creation_input_tokens': 30, 'cache_read_input_tokens': 400,
                 'output_tokens': output}
        return self.line('assistant', stamp, message={'id': identifier, 'model': 'example-model', 'usage': usage,
                                                      'content': content})

    def data(self, *entries):
        return b''.join(json.dumps(entry).encode() + b'\n' for entry in entries)

    def sample(self, tool='Bash'):
        return self.data(
            self.line('user', at(0), message={'content': 'CANARY prompt for person@example.com'}),
            self.reply(at(1), 'm1'), self.reply(at(1, 1), 'm1', tool=('t1', tool)),
            self.reply(at(2), 'm2', output=5),
            self.line('assistant', at(3), message={'id': 'x', 'model': '<synthetic>', 'content': []}),
            self.line('queue-operation', at(4)))

    def test_counts_once_per_response_and_keeps_no_content(self):
        fragment = extractor.extract(self.sample(), recorded_at=T3)
        got = {name: item['value'] for name, item in fragment['usage'].items()}
        self.assertEqual(got, {'uncached_input_tokens': 4, 'cache_write_tokens': 60, 'cache_read_tokens': 800,
                               'output_tokens': 25, 'model_responses': 2, 'tool_calls': 1, 'subagents': 0})
        self.assertEqual({item['coverage'] for item in fragment['usage'].values()}, {'partial'})
        self.assertEqual(fragment['attempt']['ended_at'], 'unknown')
        self.assertEqual(len(fragment['response_refs']), 2)
        text = json.dumps(fragment)
        for secret in ('CANARY', 'private-project', 'secret-branch', 'synthetic-session', '@'):
            self.assertNotIn(secret, text)

    def test_fragment_imports_into_a_record(self):
        base = m.new_record('t', 'a', 'internal', T0)
        merged = m.import_fragment(base, extractor.extract(self.sample(), final=True, recorded_at=T3))
        self.assertEqual(merged['attempt']['ended_at'], at(3))
        self.assertEqual(merged['usage']['output_tokens']['coverage'], 'partial')
        self.assertEqual(len(merged['response_refs']), 2)
        self.assertEqual(merged['usage']['permission_prompts'], {'unknown': 'not_collected'})
        self.assertEqual(merged['cost'], {'unknown': 'not_collected'})

    def test_delegation_keeps_totals_partial(self):
        fragment = extractor.extract(self.sample(tool='Agent'), final=True, recorded_at=T3)
        self.assertEqual(fragment['usage']['subagents']['value'], 1)
        self.assertEqual(fragment['usage']['output_tokens']['coverage'], 'partial')
        self.assertIn('subagent-usage-not-included', fragment['limitations'])

    def test_window_and_refusals(self):
        fragment = extractor.extract(self.sample(), since=at(2), recorded_at=T3)
        self.assertEqual(fragment['usage']['model_responses']['value'], 1)
        live = self.sample() + b'{"type": "assist'
        self.assertEqual(extractor.extract(live, recorded_at=T3)['usage']['model_responses']['value'], 2)
        broken = self.reply(at(1), 'm1')
        del broken['message']['usage']['output_tokens']
        other = self.reply(at(2), 'm9')
        other['sessionId'] = 'second'
        for args, reason in (((live, None, None, True), 'truncated_transcript'),
                             ((b'not json\n',), 'malformed_transcript'),
                             ((self.data(self.line('user', at(0))),), 'no_model_responses'),
                             ((self.data(broken),), 'missing_usage'),
                             ((self.data(self.reply(at(1), 'm1'), other),), 'mixed_sessions')):
            with self.assertRaises(extractor.Refused) as caught:
                extractor.extract(*args)
            self.assertEqual(str(caught.exception), reason)

    def test_command_writes_a_new_file_outside_repositories_only(self):
        tmp = outside_repository_directory(self)
        (tmp / 'in.jsonl').write_bytes(self.sample())
        (tmp / 'repo' / '.git').mkdir(parents=True)
        args = ['--transcript', str(tmp / 'in.jsonl'), '--out']
        for out, code in ((tmp / 'f.json', 0), (tmp / 'f.json', 2), (tmp / 'repo' / 'f.json', 2)):
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(extractor.main(args + [str(out)]), code, out)


if __name__ == '__main__':
    unittest.main()
