"""Deterministic test runner, parallel by module. Standard library only; run from the repository root.

    python -B tests/run.py                       L2: full regression (before delivery, and in required CI)
    python -B tests/run.py --level 1 test_cli    L1: the named modules plus fixed invariants and the diff check
    python -B tests/run.py --level 3             L3: L2 plus release artifact and installation lifecycle verification
    python -B tests/run.py --release             release artifact and installation lifecycle verification alone

Run --level 3 or --release before delivery when a change touches bundled resources, the Skill, packaging, the
installer, delivery or mission code, the verifier, contracts or CI. When in doubt, run it. L3 certification also
needs Python 3.9, security review and provider qualification; this runner does not perform or claim them.

--ci applies the hosted policy: Copilot absent, UPDATE_GOLDEN unset and exactly the expected skips. Otherwise
only the expected skips are tolerated. There are no retries: any failure, crash or coverage difference fails.
"""
import argparse
import collections
import concurrent.futures
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

# Deleting or renaming a test module must be a reviewed change to this list.
# New modules need not be listed; they are reported and must still pass.
EXPECTED_MODULES = frozenset((
    'test_adapter_contract', 'test_autonomous_governance_dev3', 'test_cli', 'test_codex_adapter',
    'test_controlled_autonomy', 'test_delivery', 'test_delivery_execute_cli', 'test_delivery_executor',
    'test_delivery_native_integration', 'test_delivery_recover_cli', 'test_delivery_reporting',
    'test_distribution', 'test_dx_autonomy', 'test_dx_refinement', 'test_mission_lifecycle', 'test_experience_cli', 'test_experience_events', 'test_experience_journal',
    'test_experience_record', 'test_experience_record_verify', 'test_first_five_minutes', 'test_godot_adapter',
    'test_impact',
    'test_init', 'test_init_claude_target', 'test_init_journal', 'test_init_mcp', 'test_init_task_targets', 'test_install_skill',
    'test_installer_recovery', 'test_micro_cycles', 'test_native_git', 'test_result_template',
    'test_verify_contract', 'test_verify_foundation', 'test_verify_scope', 'test_verify_summary',
    'test_readiness', 'test_adaptive_methodology', 'test_forgi_migration', 'test_m04_onboarding', 'test_measurement',
    'test_mission', 'test_mission_run', 'test_knowledge_foundation', 'test_measurement_review',
    'test_verification_study', 'test_verify_cross_agent', 'test_runner', 'test_worker_exec', 'test_maintenance',
))
EXPECTED_SKIPS = frozenset((
    'test_install_skill.InstallerTests.test_native_cli_discovery_and_rollback',
    'test_install_skill.InstallerTests.test_native_cli_recognizes_isolated_sandbox_settings',
))
MAINTENANCE_SKIPS = frozenset((
    'test_mission_run.LifecycleTests.test_guided_worker_uses_checked_native_policy_before_starting',
    'test_adapter_contract.ClaudeAgyLauncherTests.test_a_relative_path_entry_probes_and_starts_the_same_executable',
    'test_delivery_native_integration.NativeCLITests.test_push_guard_against_real_receive_pack_and_cleanup',
    'test_delivery_native_integration.RealAdapterLaunchTests.test_a_missing_or_invalid_authority_fails_closed_without_a_process',
    'test_delivery_native_integration.RealAdapterLaunchTests.test_an_adapter_without_a_grant_still_launches_and_read_only_calls_never_ask',
    'test_delivery_native_integration.RealAdapterLaunchTests.test_authority_is_asked_after_argument_and_environment_preparation',
    'test_delivery_native_integration.RealAdapterLaunchTests.test_each_launch_asks_authority_first_and_expiry_creates_no_process',
    'test_mission_run.LifecycleTests.test_a_candidate_replaced_during_the_gate_two_question_is_not_accepted',
    'test_mission_run.LifecycleTests.test_a_correction_refused_for_a_replacement_ref_spends_no_attempt',
    'test_mission_run.LifecycleTests.test_a_failed_closure_journal_sync_stops_closure_without_a_further_append',
    'test_mission_run.LifecycleTests.test_a_failure_at_or_after_launch_stays_pending_and_is_never_redispatched',
    'test_mission_run.LifecycleTests.test_a_failure_before_launch_leaves_nothing_pending_and_resume_sends_each_effect_once',
    'test_mission_run.LifecycleTests.test_a_fresh_process_resumes_from_the_mission_directory_alone',
    'test_mission_run.LifecycleTests.test_a_grant_relabelled_with_the_other_backend_is_refused_by_its_journal',
    'test_mission_run.LifecycleTests.test_a_head_that_moves_while_required_checks_are_read_is_refused_before_acceptance',
    'test_mission_run.LifecycleTests.test_a_launch_refused_for_expiry_is_never_redispatched',
    'test_mission_run.LifecycleTests.test_a_lock_at_commit_recovery_records_nothing_and_resume_continues_after_it_is_removed',
    'test_mission_run.LifecycleTests.test_a_loose_or_packed_replacement_ref_is_refused_before_any_mutation',
    'test_mission_run.LifecycleTests.test_a_proposal_must_match_in_bytes_not_only_in_python_equality',
    'test_mission_run.LifecycleTests.test_a_proposal_that_ages_out_during_derivation_is_not_recorded',
    'test_mission_run.LifecycleTests.test_a_record_that_appears_before_the_lock_is_acquired_owns_the_journal',
    'test_mission_run.LifecycleTests.test_a_recorded_done_without_the_observed_effect_is_never_success',
    'test_mission_run.LifecycleTests.test_a_replacement_ref_packed_after_the_commit_stops_the_push',
    'test_mission_run.LifecycleTests.test_a_replacement_ref_refuses_initial_delivery_before_any_delivery_artifact',
    'test_mission_run.LifecycleTests.test_a_reply_echoed_verbatim_is_recorded_at_both_gates',
    'test_mission_run.LifecycleTests.test_a_retained_branch_offers_no_misleading_next',
    'test_mission_run.LifecycleTests.test_a_stale_or_altered_gate_two_proposal_is_not_recorded',
    'test_mission_run.LifecycleTests.test_acceptance_drift_mutates_nothing',
    'test_mission_run.LifecycleTests.test_acceptance_publication_refuses_while_the_mission_lock_is_held_and_works_after',
    'test_mission_run.LifecycleTests.test_altered_expired_relocated_or_substituted_acceptance_never_merges',
    'test_mission_run.LifecycleTests.test_an_acceptance_never_carries_over_to_another_candidate',
    'test_mission_run.LifecycleTests.test_an_empty_gate_two_proposal_is_rejected_and_records_nothing',
    'test_mission_run.LifecycleTests.test_changes_outside_the_envelope_and_foreign_git_variables_refuse',
    'test_mission_run.LifecycleTests.test_ci_states_stay_distinct_through_delivery_and_acceptance',
    'test_mission_run.LifecycleTests.test_closure_admission_refuses_while_the_mission_lock_is_held_and_works_after',
    'test_mission_run.LifecycleTests.test_closure_reads_remote_identity_only_for_the_merge_and_the_candidate',
    'test_mission_run.LifecycleTests.test_closure_refuses_contradictory_remote_identity_evidence',
    'test_mission_run.LifecycleTests.test_closure_run_on_the_same_object_after_a_failed_sync_returns_nothing_and_does_nothing',
    'test_mission_run.LifecycleTests.test_correction_refuses_without_spending_anything',
    'test_mission_run.LifecycleTests.test_denied_merge_is_not_retried_and_a_native_merge_is_reconciled',
    'test_mission_run.LifecycleTests.test_each_missing_retirement_prerequisite_retains_the_branch',
    'test_mission_run.LifecycleTests.test_every_phase_states_outcome_limits_decision_and_next_on_stderr',
    'test_mission_run.LifecycleTests.test_expired_acceptance_cannot_mutate',
    'test_mission_run.LifecycleTests.test_expired_grant_allows_no_correction',
    'test_mission_run.LifecycleTests.test_expiry_between_the_closure_check_and_the_launch_dispatches_nothing_and_is_not_redispatched',
    'test_mission_run.LifecycleTests.test_explicit_trunk_closure_decides_from_one_check_run_response',
    'test_mission_run.LifecycleTests.test_explicit_trunk_closure_refuses_namesakes_of_required_ci_too',
    'test_mission_run.LifecycleTests.test_fresh_load_after_a_failed_sync_closes_once_whether_the_trailing_entry_survives_or_not',
    'test_mission_run.LifecycleTests.test_freshness_boundaries_hold_through_the_mcp_handlers',
    'test_mission_run.LifecycleTests.test_gate_two_freshness_is_checked_at_the_last_boundary_before_any_mutation',
    'test_mission_run.LifecycleTests.test_generated_grant_command_initializes_absent_default_directory',
    'test_mission_run.LifecycleTests.test_grant_authority_is_bound_to_delivery_and_closure_launches',
    'test_mission_run.LifecycleTests.test_grant_resume_accept_reaches_verified_closure_without_prompts_or_files',
    'test_mission_run.LifecycleTests.test_guided_copilot_blocks_missing_context_second_worker_and_invalid_artifacts',
    'test_mission_run.LifecycleTests.test_guided_copilot_end_to_end_reuses_lifecycle_with_narrow_profile_and_fresh_usage',
    'test_mission_run.LifecycleTests.test_guided_copilot_starts_nothing_when_the_grant_stops_being_valid_during_preparation',
    'test_mission_run.LifecycleTests.test_guided_copilot_verify_runner_execution_revalidation_and_tamper_controls',
    'test_mission_run.LifecycleTests.test_guided_declined_gate_two_leaves_exact_candidate',
    'test_mission_run.LifecycleTests.test_guided_declined_grant_does_not_start_worker',
    'test_mission_run.LifecycleTests.test_guided_explicit_trunk_security_closes_on_a_trunk_without_the_candidate_aggregate',
    'test_mission_run.LifecycleTests.test_guided_failing_candidate_security_prevents_gate_two',
    'test_mission_run.LifecycleTests.test_guided_fixture_closes_with_one_invocation_two_prompts_and_one_worker',
    'test_mission_run.LifecycleTests.test_guided_requires_result_before_any_delivery',
    'test_mission_run.LifecycleTests.test_guided_waits_for_trunk_security_and_resumes_without_replay',
    'test_mission_run.LifecycleTests.test_guided_without_trunk_names_keeps_records_and_stays_fail_closed',
    'test_mission_run.LifecycleTests.test_interrupted_delivery_resumes_through_the_one_command',
    'test_mission_run.LifecycleTests.test_interrupted_gate_two_capture_is_preserved_and_captured_again',
    'test_mission_run.LifecycleTests.test_interruption_around_ready_and_merge_never_replays',
    'test_mission_run.LifecycleTests.test_interruption_around_the_receipt_reconciles',
    'test_mission_run.LifecycleTests.test_launcher_lost_at_the_gate_one_prompt_starts_and_records_nothing',
    'test_mission_run.LifecycleTests.test_launcher_lost_during_the_last_grant_read_starts_nothing',
    'test_mission_run.LifecycleTests.test_missing_grant_prints_the_complete_command_from_the_given_facts',
    'test_mission_run.LifecycleTests.test_native_lifecycle_closes_with_two_native_decisions_and_no_terminal',
    'test_mission_run.LifecycleTests.test_neither_backend_can_stand_in_for_the_other_at_either_gate',
    'test_mission_run.LifecycleTests.test_no_changes_to_deliver_surfaces_actionable_guidance',
    'test_mission_run.LifecycleTests.test_no_entry_point_can_confirm_a_gate_without_a_terminal',
    'test_mission_run.LifecycleTests.test_no_flag_stands_in_for_the_typed_confirmation',
    'test_mission_run.LifecycleTests.test_no_supported_command_line_route_reaches_the_native_backend',
    'test_mission_run.LifecycleTests.test_one_correction_gets_its_own_identity_journal_and_evidence_then_closes',
    'test_mission_run.LifecycleTests.test_only_the_exact_note_is_set_aside_and_every_other_difference_is_refused',
    'test_mission_run.LifecycleTests.test_replay_and_duplicate_confirmation_record_nothing_more',
    'test_mission_run.LifecycleTests.test_resume_without_a_description_or_a_terminal_says_exactly_what_next',
    'test_mission_run.LifecycleTests.test_retirement_interruption_and_denial_never_replay',
    'test_mission_run.LifecycleTests.test_the_double_detects_a_closure_that_asks_about_the_wrong_commit',
    'test_mission_run.LifecycleTests.test_the_grant_named_checks_are_decided_on_the_candidate_commit_not_the_pull_request_read',
    'test_mission_run.LifecycleTests.test_the_same_closure_launch_boundary_dispatches_while_the_acceptance_is_live',
    'test_mission_run.LifecycleTests.test_trunk_closure_consistently_refuses_namesakes_without_explicit_trunk_names',
    'test_mission_run.LifecycleTests.test_trunk_names_cannot_be_changed_after_gate_one',
    'test_mission_run.LifecycleTests.test_trunk_names_cannot_be_changed_after_gate_two',
    'test_mission_run.LifecycleTests.test_trunk_names_do_not_weaken_candidate_security',
    'test_mission_run.LifecycleTests.test_trunk_results_gate_closure',
    'test_mission_run.LifecycleTests.test_trunk_security_rejects_missing_pending_skipped_failed_and_ambiguous_checks',
    'test_mission_run.LifecycleTests.test_trunk_security_usage_is_refused_before_any_authority',
    'test_mission_run.LifecycleTests.test_unavailable_capability_hands_off_the_one_resume_command',
    'test_mission_run.LifecycleTests.test_unsettled_first_attempt_cannot_be_corrected',
    'test_mission_run.MissionCheckScopeTests.test_f4_consistent_pre_merge_and_post_merge_ruleset_and_classic_ci_policy',
    'test_mission_run.MissionCheckScopeTests.test_f4_legacy_acceptance_without_policy_snapshot_stays_compatible_without_migration',
    'test_mission_run.MissionCheckScopeTests.test_i1_gate2_observes_policy_once_and_persists_exact_verified_snapshot',
    'test_mission_run.MissionCheckScopeTests.test_i3_post_receipt_resume_validates_sealed_receipt_under_policy_drift_and_guards_retirement',
    'test_mission_run.MissionCheckScopeTests.test_mission_check_scope_01_accepts_and_closes_when_non_ruleset_checks_pass_on_exact_sha',
    'test_mission_run.MissionCheckScopeTests.test_mission_check_scope_01_blocks_unauthorized_producer_and_pending_non_ruleset_check',
    'test_mission_run.MissionCheckScopeTests.test_r5_receipt_type_exact_identity_and_pre_seal_private_mode',
    'test_mission_run.MissionCheckScopeTests.test_s2_dir_fsync_closure_journal_order_and_aud04_replacements',
    'test_worker_exec.WorkerExecTests.test_bwrap_os_enforced_protected_path_readonly',
    'test_worker_exec.WorkerExecTests.test_codewhale_mock_execution_complete_stream',
    'test_worker_exec.WorkerExecTests.test_copilot_mock_execution_usage_and_denials',
    'test_worker_exec.WorkerExecTests.test_negative_controls_auth_and_spec_rejection',
    'test_worker_exec.WorkerExecTests.test_non_replay_blocks_second_run_without_spawning_agent',
    'test_worker_exec.WorkerExecTests.test_process_group_signal_during_final_git_check',
    'test_worker_exec.WorkerExecTests.test_scope_violation_out_of_scope_and_protected_path',
    'test_worker_exec.WorkerExecTests.test_scope_violation_unauthorized_git_commit',
    'test_worker_exec.WorkerExecTests.test_timeout_sigkill_preserves_codewhale_partial_usage_and_ambiguous_outcome',
    'test_worker_exec.WorkerExecTests.test_valid_hmac_auth_and_codex_mock_execution',
    'test_worker_exec.WorkerExecTests.test_worker_signals_before_provider_run',
    'test_worker_exec.WorkerExecTests.test_worker_signals_terminate_provider_group',
))
EXPECTED_SKIPS |= MAINTENANCE_SKIPS
INVARIANTS = ('test_experience_cli', 'test_verify_scope')
SLOW_FIRST = ('test_install_skill', 'test_cli', 'test_experience_journal', 'test_distribution',
              'test_result_template', 'test_mission_run', 'test_init_task_targets', 'test_verify_scope')
REFERENCE_SHA = 'ba2d5835b87fc568ffb5c4761710938fa6a8d25f'
MODULE_TIMEOUT = 600


def walk(items):
    for item in items:
        if isinstance(item, unittest.TestSuite):
            yield from walk(item)
        else:
            yield item


class RecordingResult(unittest.TextTestResult):
    # One clock per test around the existing result callbacks. setUp and tearDown stay inside that interval.
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.started, self.seconds = [], 0.0
        self._t0 = None

    def startTest(self, test):
        self.started.append(test.id())
        self._t0 = time.monotonic()
        super().startTest(test)

    def stopTest(self, test):
        try:
            super().stopTest(test)
        finally:
            if self._t0 is not None:
                self.seconds += time.monotonic() - self._t0
                self._t0 = None


def worker(tests_dir, module, report):
    """Run one module in this process and write what actually ran."""
    suite = unittest.TestLoader().discover(tests_dir, pattern=module + '.py')
    result = unittest.TextTestRunner(verbosity=2, resultclass=RecordingResult).run(suite)
    usage = {}
    try:
        import resource
        own, children = resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN)
        usage = dict(cpu=own.ru_utime + own.ru_stime + children.ru_utime + children.ru_stime,
                     max_rss=max(own.ru_maxrss, children.ru_maxrss))
    except ImportError:
        pass
    value = dict(module=module, started=result.started, run=result.testsRun, seconds=result.seconds,
                 skipped=[test.id() for test, _ in result.skipped], successful=result.wasSuccessful(),
                 expected_failures=len(result.expectedFailures), usage=usage)
    partial = report + '.partial'
    with open(partial, 'w', encoding='utf-8') as stream:
        json.dump(value, stream)
    os.replace(partial, report)
    return 0 if result.wasSuccessful() else 1


def _run_module(tests_dir, module, folder):
    report = os.path.join(folder, module + '.json')
    command = [sys.executable, '-B', os.path.abspath(__file__), '--worker', module, '--report', report,
               '--tests-dir', tests_dir]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
    try:
        done = subprocess.run(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=MODULE_TIMEOUT)
        code, output = done.returncode, done.stdout.decode('utf-8', 'replace')
    except subprocess.TimeoutExpired as error:
        code, output = None, (error.output or b'').decode('utf-8', 'replace') + '\nMODULE TIMEOUT\n'
    try:
        with open(report, encoding='utf-8') as stream:
            value = json.load(stream)
    except (OSError, ValueError):
        value = None
    return module, code, output, value


def run_suite(tests_dir, jobs, expected_modules, expected_skips, exact_skips, only=None, out=None):
    """Return the list of problems; an empty list is the only success."""
    out = out or sys.stdout
    began = time.monotonic()
    cases = list(walk(unittest.TestLoader().discover(tests_dir)))
    if not cases:
        return ['No tests discovered']
    ids = collections.defaultdict(list)
    for case in cases:
        ids[case.id().split('.')[0]].append(case.id())
    missing = sorted(set(expected_modules) - set(ids))
    if missing:
        return ['Expected test modules contributing no tests: ' + ', '.join(missing)]
    silent = sorted({p.stem for p in pathlib.Path(tests_dir).glob('test_*.py')} - set(ids))
    if silent:
        return ['Test modules on disk contributing no tests: ' + ', '.join(silent)]
    broken = sorted(set(ids) - {p.stem for p in pathlib.Path(tests_dir).glob('test*.py')})
    if broken:
        return ['Discovery failed: ' + ', '.join(case for name in broken for case in ids[name])]
    extra = sorted(set(ids) - set(expected_modules))
    if extra and only is None:
        print('NOTICE: modules not in expected_modules (consider adding): ' + ', '.join(extra), file=out)
    if only is None:
        selected = set(ids)
    else:
        unknown = sorted(set(only) - set(ids))
        if unknown:
            return ['Unknown test modules: ' + ', '.join(unknown)]
        selected = set(only)
    order = sorted(selected, key=lambda name: (SLOW_FIRST.index(name) if name in SLOW_FIRST else len(SLOW_FIRST), name))
    problems, reports = [], {}
    with tempfile.TemporaryDirectory(prefix='kuwaken-run-') as folder:
        with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
            futures = [pool.submit(_run_module, tests_dir, name, folder) for name in order]
            for future in concurrent.futures.as_completed(futures):
                name, code, output, value = future.result()
                out.write(output)
                out.flush()
                if value is None:
                    problems.append('worker produced no report: %s exit=%s' % (name, code))
                    continue
                reports[name] = value
                if code != 0 or not value['successful']:
                    problems.append('failures, errors or unexpected successes: %s exit=%s' % (name, code))
                if sorted(value['started']) != sorted(ids[name]) or value['run'] != len(ids[name]):
                    # A class-level skip reports without starting its tests; anything else is lost coverage.
                    absent = set(ids[name]) - set(value['started'])
                    problems.append('ran %d of %d discovered tests in %s (%d never started)'
                                    % (value['run'], len(ids[name]), name, len(absent)))
                if value['expected_failures']:
                    problems.append('expected failures are not allowed: ' + name)
    skipped = {test for value in reports.values() for test in value['skipped']}
    wanted = {test for test in expected_skips if test.split('.')[0] in selected}
    unexpected = (skipped ^ wanted) if exact_skips else (skipped - wanted)
    if unexpected:
        problems.append('unexpected skip set: %s' % sorted(unexpected))
    discovered = sum(len(ids[name]) for name in selected)
    ran = sum(value['run'] for value in reports.values())
    if ran != discovered:
        problems.append('ran %d of %d discovered tests' % (ran, discovered))
    print('Discovered=%d Run=%d Skipped=%d Modules=%d' % (discovered, ran, len(skipped), len(selected)), file=out)
    print('Native runtime qualification: NOT_RUN', file=out)
    print('MODULE_PROFILE_BEGIN', file=out)
    for name in sorted(reports):
        print('MODULE_SECONDS %s %.6f' % (name, reports[name]['seconds']), file=out)
    print('MODULE_PROFILE_END', file=out)
    slowest = sorted(reports, key=lambda name: (-reports[name]['seconds'], name))[:10]
    print('SLOWEST ' + ', '.join('%s=%.3fs' % (name, reports[name]['seconds']) for name in slowest), file=out)
    usage = [value['usage'] for value in reports.values() if value['usage']]
    print('RESOURCE jobs=%d wall_seconds=%.1f worker_cpu_seconds=%s max_process_rss_kib=%s'
          % (jobs, time.monotonic() - began,
             '%.1f' % sum(u['cpu'] for u in usage) if usage else 'UNKNOWN',
             max(u['max_rss'] for u in usage) if usage else 'UNKNOWN'), file=out)
    return problems


def _bytes(command, **kwargs):
    return subprocess.run(command, check=True, stdout=subprocess.PIPE, **kwargs).stdout


PROVIDER_PROGRAMS = ('agy', 'claude', 'codewhale', 'codex', 'copilot')


def install_stand_ins(folder):
    """Put stand-in provider programs first on PATH, so no test reaches an installed one by inheriting PATH.
    A stand-in answers a version probe and records every other call; a recorded call fails the run."""
    record = os.path.join(folder, 'calls')
    for name in PROVIDER_PROGRAMS:
        path = pathlib.Path(folder, name)
        path.write_text('#!/bin/sh\n'
                        'case "$*" in *--version) echo "%s 0.0.0-stand-in"; exit 0;; esac\n'
                        'printf "%%s %%s\\n" %s "$*" >> "%s"\n'
                        'exit 97\n' % (name, name, record), encoding='utf-8')
        path.chmod(0o755)
    os.environ['PATH'] = folder + os.pathsep + os.environ.get('PATH', os.defpath)
    return record


def release(root):
    """Build wheel, sdist, rebuilt wheel and the reference wheel from this worktree and verify their lifecycle."""
    os.umask(0o022)
    env = {k: v for k, v in os.environ.items() if not k.startswith(('GIT_', 'PIP_', 'PYTHON'))}
    env.update(PYTHONDONTWRITEBYTECODE='1', PIP_CONFIG_FILE=os.devnull, PIP_NO_INDEX='1', PYTHONHASHSEED='0', TZ='UTC')
    git = ['git', '-C', str(root)]
    env['SOURCE_DATE_EPOCH'] = _bytes(git + ['show', '-s', '--format=%ct', 'HEAD'], env=env).decode().strip()
    with tempfile.TemporaryDirectory(prefix='kuwaken-l3-') as folder:
        folder = pathlib.Path(folder)
        source, reference, unpacked, out = (folder / n for n in ('source', 'reference', 'unpacked', 'dist'))
        for path in (source, reference, unpacked, out / 'wheel', out / 'sdist', out / 'rebuilt',
                     out / 'prospective-baseline'):
            path.mkdir(parents=True)
        listed = _bytes(git + ['ls-files', '-z', '--cached', '--others', '--exclude-standard'], env=env)
        for name in listed.decode().split('\0'):
            if name and (root / name).is_file():
                (source / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(str(root / name), str(source / name), follow_symlinks=False)
        archive = _bytes(git + ['archive', REFERENCE_SHA], env=env)
        subprocess.run(['tar', '-x', '-C', str(reference)], input=archive, check=True)

        def build(tree, kind, target):
            code = 'from setuptools.build_meta import build_%s as b; import sys; b(sys.argv[1])' % kind
            subprocess.run([sys.executable, '-B', '-c', code, str(target)], cwd=str(tree), env=env, check=True,
                           stdout=subprocess.DEVNULL)

        build(source, 'wheel', out / 'wheel')
        build(source, 'sdist', out / 'sdist')
        subprocess.run(['tar', '-xzf', str(next((out / 'sdist').iterdir())), '-C', str(unpacked)], check=True)
        build(next(unpacked.iterdir()), 'wheel', out / 'rebuilt')
        build(reference, 'wheel', out / 'prospective-baseline')
        code = ('import sys, pathlib; sys.path.insert(0, "tests"); import test_distribution as t; '
                'out = pathlib.Path(sys.argv[1]); w = next((out / "wheel").glob("*.whl")); '
                'print("wheel_sha256", t.sha256(w)); t.verify_release_artifacts(out, pathlib.Path(sys.argv[2]), t.sha256(w))')
        return subprocess.run([sys.executable, '-B', '-c', code, str(out), str(reference)], cwd=str(root),
                              env=env).returncode


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('modules', nargs='*', help='test modules, for --level 1')
    parser.add_argument('--level', type=int, choices=(1, 2, 3), default=2)
    parser.add_argument('--jobs', type=int, default=min(os.cpu_count() or 1, 8), help='parallel modules')
    parser.add_argument('--ci', action='store_true')
    parser.add_argument('--release', action='store_true')
    parser.add_argument('--tests-dir', default='tests', help=argparse.SUPPRESS)
    parser.add_argument('--worker', help=argparse.SUPPRESS)
    parser.add_argument('--report', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.worker:
        return worker(args.tests_dir, args.worker, args.report)
    if args.jobs < 1:
        parser.error('--jobs must be at least 1')
    if args.modules and args.level != 1:
        parser.error('naming modules selects part of the suite and requires --level 1')
    if args.ci and (args.level != 2 or args.release):
        parser.error('--ci runs the full suite only')
    if args.ci and (shutil.which('copilot') or os.environ.get('UPDATE_GOLDEN')):
        # No native-agent installation/authentication or inference in the hosted job.
        print('Copilot must be absent and UPDATE_GOLDEN unset', file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory(prefix='kuwaken-stand-ins-') as folder:
        record = os.path.join(folder, 'calls')
        if os.environ.get('KUWAKEN_NATIVE_TESTS') != '1':
            install_stand_ins(folder)
        code = _selected(args, parser)
        if os.path.exists(record):
            calls = pathlib.Path(record).read_text(encoding='utf-8').splitlines()
            print('RESULT: FAIL: a test called a provider stand-in: %s' % calls[:5], file=sys.stderr)
            return 1
    return code


def _selected(args, parser):
    root = pathlib.Path.cwd()
    if args.release:
        if args.modules:
            parser.error('--release takes no modules')
        return release(root)
    only = None
    if args.level == 1:
        only = list(dict.fromkeys(list(INVARIANTS) + [m[:-3] if m.endswith('.py') else m
                                                      for m in (pathlib.Path(n).name for n in args.modules)]))
    problems = run_suite(args.tests_dir, args.jobs, EXPECTED_MODULES, EXPECTED_SKIPS, args.ci, only)
    if args.level == 1 and subprocess.run(['git', 'diff', '--check', 'HEAD']).returncode != 0:
        problems.append('git diff --check failed')
    sys.stdout.flush()
    if problems:
        print('RESULT: FAIL level=%d: %s' % (args.level, '; '.join(problems)), file=sys.stderr)
        return 1
    print('RESULT: PASS level=%d%s' % (args.level, ' (partial suite)' if only is not None else ''))
    if args.level == 3:
        return release(root)
    return 0


if __name__ == '__main__':
    # Match `python -` from the repository root, which is how the suite has always been imported.
    sys.path[0] = os.getcwd()
    sys.exit(main(sys.argv[1:]))
