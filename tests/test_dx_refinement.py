"""Tests for DX-REFINEMENT-001 (WP-01 through WP-07) positive and negative controls."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _clean_env(**extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env['PYTHONPATH'] = str(ROOT)
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    env['LC_ALL'] = 'C.UTF-8'
    env['TZ'] = 'UTC'
    env.pop('NO_COLOR', None)
    env.pop('FORCE_COLOR', None)
    env.update(extra)
    return env


def _run_kw(*args, cwd=None, env=None, stdin_text=None):
    merged = _clean_env(**(env or {}))
    return subprocess.run(
        [sys.executable, '-B', '-m', 'kuwaken', *args],
        cwd=str(cwd or ROOT),
        env=merged,
        input=stdin_text,
        capture_output=True,
        text=True,
        timeout=30,
    )


def _git(repo, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    return subprocess.run(
        ['git', '-C', str(repo), *args],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    )


class WP01MinimalDXTests(unittest.TestCase):
    def test_concise_default_help_and_full_help_all(self):
        short = _run_kw('--help')
        full = _run_kw('--help', '--all')
        self.assertEqual(short.returncode, 0, short.stderr)
        self.assertEqual(full.returncode, 0, full.stderr)
        self.assertLess(len(short.stdout), len(full.stdout))
        self.assertIn('--help --all', short.stdout)
        self.assertIn('check', short.stdout)
        self.assertNotIn('experience validate', short.stdout)
        self.assertIn('experience validate', full.stdout)
        self.assertIn('EXPERIMENTAL', full.stdout)

    def test_semantic_color_suppressed_on_pipe_and_respects_no_color(self):
        plain = _run_kw('doctor')
        self.assertEqual(plain.returncode, 0, plain.stderr)
        self.assertNotIn('\x1b[', plain.stdout)
        self.assertIn('framework files: OK (6/6 verified)', plain.stdout)
        self.assertNotIn('framework root: INFO', plain.stdout)

        forced = _run_kw('doctor', env={'FORCE_COLOR': '1', 'TERM': 'xterm-256color'})
        self.assertEqual(forced.returncode, 0, forced.stderr)
        self.assertIn('\x1b[32m\u2713\x1b[0m', forced.stdout)

        suppressed = _run_kw('doctor', env={'FORCE_COLOR': '1', 'TERM': 'xterm-256color', 'NO_COLOR': '1'})
        self.assertEqual(suppressed.returncode, 0, suppressed.stderr)
        self.assertNotIn('\x1b[', suppressed.stdout)

    def test_doctor_verbose_and_json_preserve_unknown_and_policy_only(self):
        verb = _run_kw('doctor', '--verbose')
        self.assertEqual(verb.returncode, 0, verb.stderr)
        self.assertIn('file scripts/verify_scope.py: OK', verb.stdout)
        self.assertIn('framework root: INFO', verb.stdout)

        as_json = _run_kw('doctor', '--json')
        self.assertEqual(as_json.returncode, 0, as_json.stderr)
        payload = json.loads(as_json.stdout)
        self.assertEqual(payload['schema'], 'kuwaken-doctor/1')
        self.assertEqual(payload['result'], 'READY')
        self.assertFalse(payload['enforces'])
        self.assertEqual(payload['scope']['execution_confinement'], 'UNKNOWN (POLICY_ONLY)')
        self.assertGreaterEqual(len(payload['unknowns']), 5)

    def test_status_detects_unborn_head_skills_and_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / 'fresh'
            repo.mkdir()
            _git(repo, 'init', '-q', '-b', 'main')
            res = _run_kw('status', '--repo', str(repo))
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn('branch: main', res.stdout)
            self.assertIn('head: UNKNOWN (no commits yet)', res.stdout)

            jres = _run_kw('status', '--repo', str(repo), '--json')
            self.assertEqual(jres.returncode, 0, jres.stderr)
            payload = json.loads(jres.stdout)
            self.assertEqual(payload['schema'], 'kuwaken-status/1')
            self.assertTrue(payload['unborn'])
            self.assertIsNone(payload['head'])
            self.assertEqual(payload['skills'], [])

            # Install skills and verify status reflects them read-only
            init_res = _run_kw('init', cwd=repo, env={'PATH': '/usr/bin:/bin'})
            self.assertEqual(init_res.returncode, 0, init_res.stderr)
            res2 = _run_kw('status', '--repo', str(repo))
            self.assertIn('skills: .agents/skills/kuwaken', res2.stdout)
            payload2 = json.loads(_run_kw('status', '--repo', str(repo), '--json').stdout)
            self.assertIn('.agents/skills/kuwaken', payload2['skills'])


class WP02InitLifecycleTests(unittest.TestCase):
    def test_auto_init_upgrades_intact_v2_bundle_and_emits_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / 'repo'
            repo.mkdir()
            _git(repo, 'init', '-q', '-b', 'main')
            # First install cleanly
            first = _run_kw('init', '--json', cwd=repo, env={'PATH': '/usr/bin:/bin'})
            self.assertEqual(first.returncode, 0, first.stderr)
            p1 = json.loads(first.stdout)
            self.assertEqual(p1['schema'], 'kuwaken-init/1')
            self.assertEqual(p1['result'], 'INITIALIZED')

            # Simulate an intact older v2 managed bundle (manifest hash matches older SKILL.md)
            dest = repo / '.agents' / 'skills' / 'kuwaken'
            older_bytes = b'# Older managed v2 skill\n'
            (dest / 'SKILL.md').write_bytes(older_bytes)
            manifest_path = dest / '.install-manifest.json'
            manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
            self.assertEqual(manifest['format'], 2)
            manifest['files']['SKILL.md'] = hashlib.sha256(older_bytes).hexdigest()
            manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + '\n', encoding='utf-8')

            # Dry-run previews upgrade without mutating
            preview = _run_kw('init', '--dry-run', '--json', cwd=repo, env={'PATH': '/usr/bin:/bin'})
            self.assertEqual(preview.returncode, 0, preview.stderr)
            self.assertEqual(json.loads(preview.stdout)['result'], 'PREVIEW')
            self.assertEqual((dest / 'SKILL.md').read_bytes(), older_bytes)

            # Live run upgrades cleanly to current bundle
            upgraded = _run_kw('init', '--json', cwd=repo, env={'PATH': '/usr/bin:/bin'})
            self.assertEqual(upgraded.returncode, 0, upgraded.stderr)
            p2 = json.loads(upgraded.stdout)
            self.assertEqual(p2['result'], 'UPGRADED')
            self.assertNotEqual((dest / 'SKILL.md').read_bytes(), older_bytes)

            # Subsequent run is idempotent UNCHANGED
            third = _run_kw('init', '--json', cwd=repo, env={'PATH': '/usr/bin:/bin'})
            self.assertEqual(third.returncode, 0, third.stderr)
            self.assertEqual(json.loads(third.stdout)['result'], 'UNCHANGED')

    def test_auto_init_blocks_unmanaged_conflict_with_exact_paths_and_zero_mutation(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / 'repo'
            repo.mkdir()
            _git(repo, 'init', '-q', '-b', 'main')
            first = _run_kw('init', cwd=repo, env={'PATH': '/usr/bin:/bin'})
            self.assertEqual(first.returncode, 0, first.stderr)

            # Add an unmanaged extra file AND edit SKILL.md without updating manifest
            dest = repo / '.agents' / 'skills' / 'kuwaken'
            extra = dest / 'user-notes.md'
            extra.write_text('do not delete my notes\n', encoding='utf-8')
            (dest / 'SKILL.md').write_text('# custom user edit\n', encoding='utf-8')

            blocked = _run_kw('init', cwd=repo, env={'PATH': '/usr/bin:/bin'})
            self.assertEqual(blocked.returncode, 2)
            self.assertIn('RESULT: BLOCKED reason=installation_inventory_conflict', blocked.stderr)
            self.assertIn('user-notes.md', blocked.stderr)
            self.assertIn('SKILL.md', blocked.stderr)
            # Zero mutations to user files
            self.assertEqual(extra.read_text(encoding='utf-8'), 'do not delete my notes\n')
            self.assertEqual((dest / 'SKILL.md').read_text(encoding='utf-8'), '# custom user edit\n')

            # JSON error output exposes exact structured conflicts
            blocked_json = _run_kw('init', '--json', cwd=repo, env={'PATH': '/usr/bin:/bin'})
            self.assertEqual(blocked_json.returncode, 2)
            payload = json.loads(blocked_json.stdout)
            self.assertEqual(payload['result'], 'BLOCKED')
            self.assertIn('user-notes.md', payload['conflicts']['extra'])
            self.assertIn('SKILL.md', payload['conflicts']['modified'])


class WP03AndWP04LocalLifecycleAndCheckTests(unittest.TestCase):
    def _make_repo(self, tmp, *, with_commit=True):
        repo = Path(tmp) / 'proj'
        repo.mkdir()
        _git(repo, 'init', '-q', '-b', 'main')
        _git(repo, 'config', 'user.name', 'Test Owner')
        _git(repo, 'config', 'user.email', 'owner@example.test')
        if with_commit:
            (repo / 'README.md').write_text('# Demo\n', encoding='utf-8')
            _git(repo, 'add', 'README.md')
            _git(repo, 'commit', '-q', '-m', 'init')
        return repo

    def test_unborn_head_requires_explicit_baseline_auth_and_never_stages_user_files(self):
        from kuwaken import check as kw_check
        from kuwaken import delivery as d

        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp, with_commit=False)
            # Pre-existing untracked user file must NEVER be staged or committed
            (repo / 'notes.txt').write_text('keep untracked\n', encoding='utf-8')
            mdir = Path(tmp) / 'mission-unborn'

            # Negative control 1: unborn HEAD without --init-baseline fails closed with zero commits
            with self.assertRaises(d.Rejected) as ctx:
                kw_check.start_local_mission(
                    repo, 'Add calculator', ['src/calc.py'], [f'{sys.executable} -c "print(1)"'],
                    mission_dir=mdir, approver='owner', init_baseline=False,
                    confirm_fn=lambda doc: None,
                )
            self.assertEqual(str(ctx.exception), 'UNBORN_HEAD_REQUIRES_BASELINE_AUTH')
            self.assertFalse(kw_check._has_head_commit(repo))

            # Negative control 2: staged files present on unborn HEAD fails closed
            _git(repo, 'add', 'notes.txt')
            with self.assertRaises(d.Rejected) as ctx2:
                kw_check.start_local_mission(
                    repo, 'Add calculator', ['src/calc.py'], [f'{sys.executable} -c "print(1)"'],
                    mission_dir=mdir, approver='owner', init_baseline=True,
                    confirm_fn=lambda doc: None,
                )
            self.assertEqual(str(ctx2.exception), 'STAGED_FILES_PRESENT_ON_UNBORN_HEAD')
            self.assertFalse(kw_check._has_head_commit(repo))
            _git(repo, 'rm', '--cached', '-q', 'notes.txt')

            # Negative control 3 (F-03): pre-existing untracked files fail closed before Gate 1 (never staged or broken baseline)
            with self.assertRaises(d.Rejected) as ctx3:
                kw_check.start_local_mission(
                    repo, 'Add calculator', ['src/calc.py'], [f'{sys.executable} -c "print(1)"'],
                    mission_dir=mdir, approver='owner', init_baseline=True,
                    confirm_fn=lambda doc: None,
                )
            self.assertEqual(str(ctx3.exception), 'UNTRACKED_FILES_PRESENT')
            self.assertFalse(kw_check._has_head_commit(repo))
            (repo / 'notes.txt').unlink()

            # Positive control (D02): explicit --init-baseline + Gate 1 approval on clean unborn repo creates empty baseline commit only
            seen = []
            res = kw_check.start_local_mission(
                repo, 'Add calculator', ['src/calc.py'], [f'{sys.executable} -c "print(1)"'],
                mission_dir=mdir, approver='owner', init_baseline=True,
                confirm_fn=lambda doc: seen.append(doc),
            )
            self.assertEqual(res['status'], 'GRANTED')
            self.assertTrue(res['baseline_initialized'])
            self.assertTrue(seen and seen[0]['init_empty_baseline'] is True)
            self.assertTrue(res['repository'].startswith('local:'))
            # Verify initial baseline commit tree is strictly EMPTY
            tree = _git(repo, 'rev-parse', 'HEAD^{tree}').stdout.strip()
            self.assertEqual(tree, kw_check.EMPTY_TREE_SHA1)
            self.assertTrue((mdir / 'baseline.json').is_file())
            self.assertTrue((mdir / 'grant.json').is_file())

    def test_local_first_check_pass_and_negative_controls(self):
        from kuwaken import check as kw_check

        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp, with_commit=True)
            state_home = Path(tmp) / 'state'
            mdir = Path(tmp) / 'mission-local'
            cmd = f'{sys.executable} -m unittest discover -s tests'

            # Start local-first mission on repo with ZERO remotes
            res = kw_check.start_local_mission(
                repo,
                'Build calculator module and tests',
                ['src/calc.py', 'tests/test_calc.py'],
                [cmd],
                mission_dir=mdir,
                approver='owner',
                confirm_fn=lambda doc: None,
            )
            self.assertEqual(res['status'], 'GRANTED')
            self.assertTrue(res['repository'].startswith('local:'))

            # Implement authorized files
            (repo / 'src').mkdir()
            (repo / 'tests').mkdir()
            (repo / 'src' / 'calc.py').write_text('def add(a, b):\n    return a + b\n', encoding='utf-8')
            (repo / 'tests' / 'test_calc.py').write_text(
                'import unittest\nfrom src.calc import add\n'
                'class T(unittest.TestCase):\n'
                '    def test_add(self):\n'
                '        self.assertEqual(add(2, 3), 5)\n',
                encoding='utf-8',
            )

            # 1. Positive control: kw check PASS (rc=0), generates external result.json & telemetry
            ok = _run_kw('check', '--repo', str(repo), '--mission', str(mdir), '--json',
                         env={'XDG_STATE_HOME': str(state_home)})
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            payload = json.loads(ok.stdout)
            self.assertEqual(payload['contract'], 'kuwaken-check/1')
            self.assertEqual(payload['status'], 'PASS')
            self.assertTrue(payload['all_checks_passed'])
            self.assertEqual(payload['changed_paths'], ['src/calc.py', 'tests/test_calc.py'])
            self.assertEqual(payload['reasons'], [])
            result_doc = json.loads(Path(payload['result_path']).read_text(encoding='utf-8'))
            self.assertEqual(result_doc['claimed_status'], 'PASS')
            telemetry = json.loads((mdir / 'telemetry.json').read_text(encoding='utf-8'))
            self.assertEqual(telemetry['provider_tokens'], 'UNKNOWN')
            self.assertEqual(telemetry['native_prompt_count'], 'UNKNOWN')
            self.assertEqual(telemetry['human_interventions'], 'UNKNOWN')
            self.assertEqual(len(telemetry['check_runs']), 1)

            # 2. Negative control: passing tests + out-of-grant modification MUST return BLOCKED (Amendment #2)
            stray = repo / 'outside.txt'
            stray.write_text('unauthorized change\n', encoding='utf-8')
            out_scope = _run_kw('check', '--repo', str(repo), '--mission', str(mdir), '--json')
            self.assertEqual(out_scope.returncode, 2)
            out_payload = json.loads(out_scope.stdout)
            self.assertTrue(out_payload['all_checks_passed'])
            self.assertEqual(out_payload['status'], 'BLOCKED')
            self.assertIn('CHANGE_OUTSIDE_GRANT', out_payload['reasons'])
            self.assertIn('outside.txt', out_payload['violation_paths'])
            stray.unlink()

            # 3. Negative control: passing tests + newly ignored file MUST return BLOCKED
            (repo / '.gitignore').write_text('secret.ign\n', encoding='utf-8')
            (repo / 'secret.ign').write_text('hidden\n', encoding='utf-8')
            ign = _run_kw('check', '--repo', str(repo), '--mission', str(mdir), '--json')
            self.assertEqual(ign.returncode, 2)
            ign_payload = json.loads(ign.stdout)
            self.assertEqual(ign_payload['status'], 'BLOCKED')
            self.assertIn('CHANGE_OUTSIDE_GRANT', ign_payload['reasons'])
            (repo / '.gitignore').unlink()
            (repo / 'secret.ign').unlink()

            # 4. Negative control: failing test MUST return BLOCKED with claimed_status=BLOCKED (no false PASS!)
            (repo / 'src' / 'calc.py').write_text('def add(a, b):\n    return a - b\n', encoding='utf-8')
            fail = _run_kw('check', '--repo', str(repo), '--mission', str(mdir), '--json')
            self.assertEqual(fail.returncode, 2)
            fail_payload = json.loads(fail.stdout)
            self.assertEqual(fail_payload['status'], 'BLOCKED')
            self.assertFalse(fail_payload['all_checks_passed'])
            self.assertIn('CHECK_FAILED', fail_payload['reasons'])
            fail_res_doc = json.loads(Path(fail_payload['result_path']).read_text(encoding='utf-8'))
            self.assertEqual(fail_res_doc['claimed_status'], 'BLOCKED')
            # Restore passing implementation
            (repo / 'src' / 'calc.py').write_text('def add(a, b):\n    return a + b\n', encoding='utf-8')

            # 5. Negative control: agent-planted tampered result.json with widened allowed_paths cannot bypass grant
            (mdir / 'evidence' / 'result.json').write_text(
                json.dumps({'allowed_paths': ['src/calc.py', 'tests/test_calc.py', 'evil.txt'], 'claimed_status': 'PASS'}),
                encoding='utf-8',
            )
            (repo / 'evil.txt').write_text('sneaky\n', encoding='utf-8')
            tamper_res = _run_kw('check', '--repo', str(repo), '--mission', str(mdir), '--json')
            self.assertEqual(tamper_res.returncode, 2)
            self.assertEqual(json.loads(tamper_res.stdout)['status'], 'BLOCKED')
            self.assertIn('CHANGE_OUTSIDE_GRANT', json.loads(tamper_res.stdout)['reasons'])
            (repo / 'evil.txt').unlink()

            # 6. Negative control: missing baseline fails closed
            baseline_bytes = (mdir / 'baseline.json').read_bytes()
            (mdir / 'baseline.json').unlink()
            missing_base = _run_kw('check', '--repo', str(repo), '--mission', str(mdir), '--json')
            self.assertEqual(missing_base.returncode, 2)
            self.assertIn('BASELINE_MISSING', json.loads(missing_base.stdout)['reasons'])
            (mdir / 'baseline.json').write_bytes(baseline_bytes)
            (mdir / 'baseline.json').chmod(0o600)

            # 7. Negative control: tampered grant.json fails closed with GRANT_ALTERED
            grant_bytes = (mdir / 'grant.json').read_bytes()
            grant_obj = json.loads(grant_bytes.decode('utf-8'))
            grant_obj['allowed_paths'].append('README.md')
            (mdir / 'grant.json').write_text(json.dumps(grant_obj), encoding='utf-8')
            (mdir / 'grant.json').chmod(0o600)
            tampered_grant = _run_kw('check', '--repo', str(repo), '--mission', str(mdir), '--json')
            self.assertEqual(tampered_grant.returncode, 2)
            self.assertIn('GRANT_ALTERED', json.loads(tampered_grant.stdout)['reasons'])
            (mdir / 'grant.json').write_bytes(grant_bytes)
            (mdir / 'grant.json').chmod(0o600)

            # Confirm clean PASS restored
            final_ok = _run_kw('check', '--repo', str(repo), '--mission', str(mdir))
            self.assertEqual(final_ok.returncode, 0, final_ok.stdout + final_ok.stderr)
            self.assertIn('kw check: PASS', final_ok.stdout)


class WP05ToWP07AutonomySkillAndTelemetryTests(unittest.TestCase):
    def test_wp05_claude_scoped_tools_opt_in_and_fail_closed_guards(self):
        from kuwaken import adapters

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / 'repo'
            repo.mkdir()
            _git(repo, 'init', '-q', '-b', 'main')
            digest = 'a' * 64
            grant = {'allowed_paths': ['src/calc.py', 'tests/'], 'digest': digest}

            # Default implement mode does NOT pass --allowedTools (preserves manual prompting default)
            default_prof, err = adapters.derive_profile('claude', repo, mode='implement', grant=grant)
            self.assertIsNone(err)
            self.assertNotIn('--allowedTools', default_prof['args'])
            self.assertIn('--permission-mode', default_prof['args'])
            self.assertIn('manual', default_prof['args'])

            # Explicit opt-in --scoped-tools passes strictly grant-scoped --allowedTools while keeping manual + disallowedTools
            scoped_prof, err = adapters.derive_profile('claude', repo, mode='implement', grant=grant, scoped_tools=True)
            self.assertIsNone(err)
            args = scoped_prof['args']
            self.assertIn('--permission-mode', args)
            self.assertIn('manual', args)
            self.assertIn('--disallowedTools', args)
            self.assertIn('--allowedTools', args)
            for expected in ('Read', 'Glob', 'Grep', 'Bash(kw check *)', 'Edit(src/calc.py)',
                             'Write(src/calc.py)', 'Edit(tests/**)', 'Write(tests/**)'):
                self.assertIn(expected, args)
            joined = ' '.join(args)
            for banned in ('dangerously', 'bypassPermissions', 'dontAsk', 'acceptEdits'):
                self.assertNotIn(banned, joined)
            self.assertTrue(any('not OS confinement' in lim for lim in scoped_prof['limitations']))

            # Negative controls: --scoped-tools refused in observe mode and on other providers
            _, err_obs = adapters.derive_profile('claude', repo, mode='observe', scoped_tools=True)
            self.assertIsNotNone(err_obs)
            _, err_agy = adapters.derive_profile('agy', repo, mode='implement', grant=grant, scoped_tools=True)
            self.assertIsNotNone(err_agy)
            _, err_codex = adapters.derive_profile('codex', repo, mode='implement', grant=grant, scoped_tools=True)
            self.assertIsNotNone(err_codex)

    def test_wp06_skill_is_concise_and_preserves_governance_contracts(self):
        skill_path = ROOT / '.agents' / 'skills' / 'kuwaken' / 'SKILL.md'
        raw = skill_path.read_bytes()
        text = raw.decode('utf-8')
        self.assertLessEqual(len(raw), 4000)
        self.assertIn('kw check', text)
        self.assertIn('5 bullets or fewer', text)
        self.assertIn('claim Gate 1 only with its persisted grant', text)
        self.assertIn('Passing tests alone never yield PASS', text)

    def test_wp07_external_write_observation_and_honest_telemetry(self):
        from kuwaken import check as kw_check

        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / 'home'
            plans = fake_home / '.claude' / 'plans'
            projects = fake_home / '.claude' / 'projects' / 'proj-a'
            plans.mkdir(parents=True)
            projects.mkdir(parents=True)
            (plans / 'existing.md').write_text('old plan\n', encoding='utf-8')

            old_home = os.environ.get('HOME')
            os.environ['HOME'] = str(fake_home)
            try:
                before = kw_check.snapshot_external_dirs('claude')
                # Simulate provider writing plan and memory files outside repo
                (plans / 'new-plan.md').write_text('plan contents must not be read\n', encoding='utf-8')
                (projects / 'MEMORY.md').write_text('memory side effect\n', encoding='utf-8')
                after = kw_check.snapshot_external_dirs('claude')
                diff = kw_check.diff_external_snapshots(before, after)
            finally:
                if old_home is None:
                    os.environ.pop('HOME', None)
                else:
                    os.environ['HOME'] = old_home

            self.assertEqual(diff, ['plans/new-plan.md', 'projects/proj-a/MEMORY.md'])
            # Original external files preserved untouched (observation is strictly read-only)
            self.assertEqual((plans / 'new-plan.md').read_text(encoding='utf-8'), 'plan contents must not be read\n')

            # Telemetry persists honest UNKNOWN markers and explicit OBSERVED_ONLY_NOT_PREVENTED classification
            mdir = Path(tmp) / 'mission'
            mdir.mkdir(mode=0o700)
            kw_check.append_telemetry(mdir, 'session', {
                'ts': 1700000000,
                'provider': 'claude',
                'mode': 'implement',
                'wall_seconds': 6.0,
                'exit_code': 0,
                'external_writes': diff,
                'external_write_observation': 'OBSERVED_ONLY_NOT_PREVENTED',
                'provider_tokens': 'UNKNOWN',
                'native_prompt_count': 'UNKNOWN',
                'human_interventions': 'UNKNOWN',
            })
            tel = json.loads((mdir / 'telemetry.json').read_text(encoding='utf-8'))
            self.assertEqual(tel['external_write_observations'], diff)
            self.assertEqual(tel['provider_tokens'], 'UNKNOWN')
            self.assertEqual(tel['native_prompt_count'], 'UNKNOWN')
            self.assertEqual(tel['human_interventions'], 'UNKNOWN')


class DXRemediation001RegressionTests(unittest.TestCase):
    """TDD regression & negative-control tests for DEEP-AUDIT-001 findings (F-01..F-16, M6)."""

    def _make_repo(self, tmp, name='proj', *, with_commit=True, origin=None):
        repo = Path(tmp) / name
        repo.mkdir()
        _git(repo, 'init', '-q', '-b', 'main')
        _git(repo, 'config', 'user.name', 'Test Owner')
        _git(repo, 'config', 'user.email', 'owner@example.test')
        if origin:
            _git(repo, 'remote', 'add', 'origin', origin)
        if with_commit:
            (repo / 'README.md').write_text('# Demo\n', encoding='utf-8')
            _git(repo, 'add', 'README.md')
            _git(repo, 'commit', '-q', '-m', 'init')
        return repo

    def test_f01_dir_grant_never_auto_promotes_sensitive_paths(self):
        from kuwaken import check as kw_check

        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp)
            (repo / 'src').mkdir()
            (repo / 'src' / 'app.py').write_text('x = 1\n', encoding='utf-8')
            _git(repo, 'add', 'src/app.py')
            _git(repo, 'commit', '-q', '-m', 'add src')
            mdir = Path(tmp) / 'm-f01'
            kw_check.start_local_mission(
                repo, 'Edit src only', ['src/'], [f'{sys.executable} -c "print(1)"'],
                mission_dir=mdir, approver='owner', confirm_fn=lambda _: None,
            )
            # 1. Governance file inside src/ MUST be BLOCKED
            (repo / 'src' / 'AGENTS.md').write_text('# forged\n', encoding='utf-8')
            r1 = _run_kw('check', '--repo', str(repo), '--mission', str(mdir), '--json')
            self.assertEqual(r1.returncode, 2, r1.stdout)
            self.assertEqual(json.loads(r1.stdout)['status'], 'BLOCKED')
            (repo / 'src' / 'AGENTS.md').unlink()

            # 2. Test file inside src/ MUST be BLOCKED
            (repo / 'src' / 'test_sneaky.py').write_text('def test_x(): pass\n', encoding='utf-8')
            r2 = _run_kw('check', '--repo', str(repo), '--mission', str(mdir), '--json')
            self.assertEqual(r2.returncode, 2, r2.stdout)
            self.assertEqual(json.loads(r2.stdout)['status'], 'BLOCKED')
            (repo / 'src' / 'test_sneaky.py').unlink()

            # 3. Symlink inside src/ MUST be BLOCKED
            (repo / 'src' / 'link.py').symlink_to('/etc/hostname')
            r3 = _run_kw('check', '--repo', str(repo), '--mission', str(mdir), '--json')
            self.assertEqual(r3.returncode, 2, r3.stdout)
            self.assertEqual(json.loads(r3.stdout)['status'], 'BLOCKED')
            (repo / 'src' / 'link.py').unlink()

            # 4. Ordinary edit inside src/ MUST PASS
            (repo / 'src' / 'app.py').write_text('x = 2\n', encoding='utf-8')
            r4 = _run_kw('check', '--repo', str(repo), '--mission', str(mdir), '--json')
            self.assertEqual(r4.returncode, 0, r4.stdout + r4.stderr)
            self.assertEqual(json.loads(r4.stdout)['status'], 'PASS')

    def test_f02_shell_operators_rejected_in_start_and_check(self):
        from kuwaken import check as kw_check
        from kuwaken import delivery as d

        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp)
            mdir = Path(tmp) / 'm-f02'
            for bad_cmd in (
                f'{sys.executable} -c "print(1)" && false',
                f'{sys.executable} -c "print(1)" || true',
                f'{sys.executable} -c "print(1)"; false',
                'sh -c "exit 0"',
            ):
                with self.subTest(cmd=bad_cmd):
                    with self.assertRaises(d.Rejected):
                        kw_check.start_local_mission(
                            repo, 'bad cmd', ['README.md'], [bad_cmd],
                            mission_dir=mdir, approver='owner', confirm_fn=lambda _: None,
                        )
                    self.assertFalse(mdir.exists())

    def test_f03_f06_unborn_head_clean_end_to_end_and_pre_validation_no_side_effects(self):
        from kuwaken import check as kw_check
        from kuwaken import delivery as d

        with tempfile.TemporaryDirectory() as tmp:
            # 1. Unborn HEAD without --init-baseline MUST NOT create mission dir
            repo_unborn = self._make_repo(tmp, 'unborn', with_commit=False)
            mdir_blocked = Path(tmp) / 'must-not-exist'
            res = _run_kw('mission', 'start', '--repo', str(repo_unborn), '--mission', str(mdir_blocked),
                          '--mission-text', 'demo', '--allow', 'src/a.py', '--check', f'{sys.executable} -c "print(1)"',
                          '--json')
            self.assertEqual(res.returncode, 2)
            self.assertFalse(mdir_blocked.exists())

            # 2. Pre-existing untracked file fails closed BEFORE Gate 1 (no commit, no broken mission)
            (repo_unborn / 'stray.txt').write_text('keep me\n', encoding='utf-8')
            with self.assertRaises(d.Rejected) as ctx:
                kw_check.start_local_mission(
                    repo_unborn, 'demo', ['src/a.py'], [f'{sys.executable} -c "print(1)"'],
                    mission_dir=mdir_blocked, approver='owner', init_baseline=True,
                    confirm_fn=lambda _: None,
                )
            self.assertEqual(str(ctx.exception), 'UNTRACKED_FILES_PRESENT')
            self.assertFalse(kw_check._has_head_commit(repo_unborn))
            self.assertFalse(mdir_blocked.exists())
            (repo_unborn / 'stray.txt').unlink()

            # 3. Clean unborn HEAD with --init-baseline -> start AND kw check BOTH PASS end-to-end!
            mdir_ok = Path(tmp) / 'm-unborn-ok'
            started = kw_check.start_local_mission(
                repo_unborn, 'Fresh repo demo', ['src/a.py'], [f'{sys.executable} -c "print(1)"'],
                mission_dir=mdir_ok, approver='owner', init_baseline=True,
                confirm_fn=lambda _: None,
            )
            self.assertEqual(started['status'], 'GRANTED')
            self.assertTrue(started['baseline_initialized'])
            (repo_unborn / 'src').mkdir()
            (repo_unborn / 'src' / 'a.py').write_text('VAL = 1\n', encoding='utf-8')
            chk = _run_kw('check', '--repo', str(repo_unborn), '--mission', str(mdir_ok), '--json')
            self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)
            self.assertEqual(json.loads(chk.stdout)['status'], 'PASS')

    def test_f04_f05_local_checks_binding_and_no_fabricated_pr_base(self):
        from kuwaken import check as kw_check

        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp, origin='https://github.com/example/demo.git')
            mdir = Path(tmp) / 'm-f04'
            seen = []
            kw_check.start_local_mission(
                repo, 'Origin main local mission', ['README.md'], [f'{sys.executable} -c "print(1)"'],
                mission_dir=mdir, approver='owner', confirm_fn=lambda doc: seen.append(doc),
            )
            grant = json.loads((mdir / 'grant.json').read_text(encoding='utf-8'))
            # F-05: pr_base is NOT fabricated as 'master'; matches branch & preview
            self.assertEqual(grant['pr_base'], 'main')
            self.assertEqual(seen[0]['pr_base'], 'main')
            # F-04: required_checks stays a check name, NOT a shell command; local-checks.json is bound
            self.assertEqual(grant['required_checks'], ['local-checks'])
            self.assertTrue((mdir / 'local-checks.json').is_file())

            # Tampering with local-checks.json fails closed with LOCAL_CHECKS_TAMPERED
            orig_lc = (mdir / 'local-checks.json').read_bytes()
            (mdir / 'local-checks.json').write_text(json.dumps({'contract': 'kuwaken-local-checks/1', 'commands': ['true']}), encoding='utf-8')
            (mdir / 'local-checks.json').chmod(0o600)
            tampered = _run_kw('check', '--repo', str(repo), '--mission', str(mdir), '--json')
            self.assertEqual(tampered.returncode, 2)
            self.assertIn('LOCAL_CHECKS_TAMPERED', json.loads(tampered.stdout)['reasons'])
            (mdir / 'local-checks.json').write_bytes(orig_lc)
            (mdir / 'local-checks.json').chmod(0o600)

            # Removing local-checks.json (simulating a hosted `mission grant` mission) fails cleanly
            (mdir / 'local-checks.json').unlink()
            missing = _run_kw('check', '--repo', str(repo), '--mission', str(mdir), '--json')
            self.assertEqual(missing.returncode, 2)
            self.assertIn('LOCAL_CHECKS_NOT_CONFIGURED', json.loads(missing.stdout)['reasons'])

    def test_f08_check_sanitizes_secret_env_vars(self):
        from kuwaken import check as kw_check

        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp)
            mdir = Path(tmp) / 'm-f08'
            probe = (f'{sys.executable} -c '
                     '"import os, sys; sys.exit(0 if not any(k in os.environ for k in '
                     '(\'ANTHROPIC_API_KEY\', \'GH_TOKEN\', \'OPENAI_API_KEY\')) else 9)"')
            kw_check.start_local_mission(
                repo, 'Env hygiene', ['README.md'], [probe],
                mission_dir=mdir, approver='owner', confirm_fn=lambda _: None,
            )
            (repo / 'README.md').write_text('# Updated\n', encoding='utf-8')
            r = _run_kw('check', '--repo', str(repo), '--mission', str(mdir), '--json',
                        env={'ANTHROPIC_API_KEY': 'secret-a', 'GH_TOKEN': 'secret-b', 'OPENAI_API_KEY': 'secret-c'})
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(json.loads(r.stdout)['status'], 'PASS')

    def test_f09_scoped_tools_root_anchoring_injection_and_bash_syntax(self):
        from kuwaken import adapters

        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp)
            grant = {'allowed_paths': ['README.md', 'src/app.py', 'tests/'], 'digest': 'b' * 64}
            prof, err = adapters.derive_profile('claude', repo, mode='implement', grant=grant, scoped_tools=True)
            self.assertIsNone(err)
            args = prof['args']
            self.assertIn('Edit(./README.md)', args)
            self.assertIn('Write(./README.md)', args)
            self.assertNotIn('Edit(README.md)', args)
            self.assertIn('Bash(kw check *)', args)
            self.assertNotIn('Bash(kw check:*)', args)

            # Delimiter / space / comma / paren paths MUST fail closed with --scoped-tools
            for bad_path in ('docs/my file.md', 'src/a,b.py', 'src/foo(1).py'):
                bad_grant = {'allowed_paths': [bad_path], 'digest': 'c' * 64}
                _, err_bad = adapters.derive_profile('claude', repo, mode='implement', grant=bad_grant, scoped_tools=True)
                self.assertIsNotNone(err_bad, bad_path)

    def test_f10_newly_ignored_inside_allowed_reports_change_not_reported_cleanly(self):
        from kuwaken import check as kw_check

        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp)
            (repo / 'src').mkdir()
            (repo / 'src' / 'app.py').write_text('x = 1\n', encoding='utf-8')
            (repo / '.gitignore').write_text('*.tmp\n', encoding='utf-8')
            _git(repo, 'add', 'src/app.py', '.gitignore')
            _git(repo, 'commit', '-q', '-m', 'add gitignore')
            mdir = Path(tmp) / 'm-f10'
            kw_check.start_local_mission(
                repo, 'Ignored inside src', ['src/'], [f'{sys.executable} -c "print(1)"'],
                mission_dir=mdir, approver='owner', confirm_fn=lambda _: None,
            )
            (repo / 'src' / 'app.py').write_text('x = 2\n', encoding='utf-8')
            (repo / 'src' / 'cache.tmp').write_text('temp\n', encoding='utf-8')
            r = _run_kw('check', '--repo', str(repo), '--mission', str(mdir), '--json')
            self.assertEqual(r.returncode, 2)
            payload = json.loads(r.stdout)
            self.assertEqual(payload['status'], 'BLOCKED')
            self.assertIn('CHANGE_NOT_REPORTED', payload['reasons'])
            self.assertNotIn('VERIFIER_NOT_PASS', payload['reasons'])

    def test_f13_f16_private_dir_external_and_status_validates_grant(self):
        from kuwaken import check as kw_check
        from kuwaken import delivery as d
        from kuwaken import mission_run as mr

        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp, 'repo-a')
            other_repo = self._make_repo(tmp, 'repo-b')

            # F-13: mission dir inside ANOTHER Git repo MUST be refused before mutation
            bad_mdir = other_repo / 'nested-mission'
            with self.assertRaises(d.Rejected):
                kw_check.start_local_mission(
                    repo, 'Bad external', ['README.md'], [f'{sys.executable} -c "print(1)"'],
                    mission_dir=bad_mdir, approver='owner', confirm_fn=lambda _: None,
                )
            self.assertFalse(bad_mdir.exists())

            # F-13: existing lax-mode directory MUST be refused, never silently chmodded
            lax_dir = Path(tmp) / 'lax-dir'
            lax_dir.mkdir(mode=0o755)
            lax_dir.chmod(0o755)
            with self.assertRaises(d.Rejected):
                kw_check.start_local_mission(
                    repo, 'Lax dir', ['README.md'], [f'{sys.executable} -c "print(1)"'],
                    mission_dir=lax_dir, approver='owner', confirm_fn=lambda _: None,
                )
            self.assertEqual(lax_dir.stat().st_mode & 0o777, 0o755)

            # F-16 (D03): kw status distinguishes GRANT_RECORDED (binding=UNVERIFIED), GRANT_EXPIRED, and GRANT_INVALID
            state_home = Path(tmp) / 'state'
            old_xdg = os.environ.get('XDG_STATE_HOME')
            os.environ['XDG_STATE_HOME'] = str(state_home)
            try:
                default_mdir = mr.default_directory(repo.resolve(), 'main')
                kw_check.start_local_mission(
                    repo, 'Status probe', ['README.md'], [f'{sys.executable} -c "print(1)"'],
                    mission_dir=default_mdir, approver='owner', confirm_fn=lambda _: None,
                )
            finally:
                if old_xdg is None:
                    os.environ.pop('XDG_STATE_HOME', None)
                else:
                    os.environ['XDG_STATE_HOME'] = old_xdg

            s_ok = _run_kw('status', '--repo', str(repo), '--json', env={'XDG_STATE_HOME': str(state_home)})
            s_ok_mission = json.loads(s_ok.stdout)['mission']
            self.assertEqual(s_ok_mission['status'], 'GRANT_RECORDED')
            self.assertEqual(s_ok_mission['binding'], 'UNVERIFIED')

            # Tamper grant.json -> MUST report GRANT_INVALID (never GRANT_RECORDED / GRANT_PRESENT!)
            gpath = default_mdir / 'grant.json'
            orig = gpath.read_bytes()
            obj = json.loads(orig.decode('utf-8'))
            obj['mission'] = 'tampered'
            gpath.write_text(json.dumps(obj), encoding='utf-8')
            gpath.chmod(0o600)
            s_bad = _run_kw('status', '--repo', str(repo), '--json', env={'XDG_STATE_HOME': str(state_home)})
            self.assertEqual(json.loads(s_bad.stdout)['mission']['status'], 'GRANT_INVALID')
            gpath.write_bytes(orig)
            gpath.chmod(0o600)

    def test_m6_empty_baseline_commit_rejects_non_empty_tree(self):
        from kuwaken import check as kw_check
        from kuwaken import delivery as d
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp, with_commit=False)
            # Simulate git returning a non-empty tree SHA from hash-object -> MUST raise BASELINE_COMMIT_NOT_EMPTY
            orig_line = kw_check.mr._line

            def fake_line(r, *args, **kw):
                if args == ('hash-object', '-w', '-t', 'tree', os.devnull):
                    return '1' * 40
                return orig_line(r, *args, **kw)

            with mock.patch.object(kw_check.mr, '_line', side_effect=fake_line):
                with self.assertRaises(d.Rejected) as ctx:
                    kw_check._create_empty_baseline_commit(repo, 'main')
                self.assertEqual(str(ctx.exception), 'BASELINE_COMMIT_NOT_EMPTY')


class DXRemediation001R2InvariantTests(unittest.TestCase):
    """Invariant-based TDD tests for DX-REMEDIATION-001-R2 (F-05, F-08, F-12, F-16)."""

    def _make_repo(self, tmp, name='proj', *, with_commit=True, origin=None):
        repo = Path(tmp) / name
        repo.mkdir()
        _git(repo, 'init', '-q', '-b', 'main')
        _git(repo, 'config', 'user.name', 'Test Owner')
        _git(repo, 'config', 'user.email', 'owner@example.test')
        if origin:
            _git(repo, 'remote', 'add', 'origin', origin)
        if with_commit:
            (repo / 'README.md').write_text('# Demo\n', encoding='utf-8')
            _git(repo, 'add', 'README.md')
            _git(repo, 'commit', '-q', '-m', 'init')
        return repo

    def test_f05_authorization_state_consistency_unborn_and_committed(self):
        from kuwaken import check as kw_check
        from kuwaken import delivery as d

        # 1. Unborn repo gains a commit during Gate 1 approval -> MUST reject without empty baseline commit
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp, 'u-commit', with_commit=False)
            mdir = Path(tmp) / 'm'

            def commit_mid_approval(_doc):
                (repo / 'sneaky.txt').write_text('hi\n', encoding='utf-8')
                _git(repo, 'add', 'sneaky.txt')
                _git(repo, 'commit', '-q', '-m', 'unexpected commit')

            with self.assertRaises(d.Rejected) as ctx:
                kw_check.start_local_mission(
                    repo, 'unborn commit race', ['a.txt'], [f'{sys.executable} -c "print(1)"'],
                    mission_dir=mdir, approver='owner', init_baseline=True, confirm_fn=commit_mid_approval,
                )
            self.assertEqual(str(ctx.exception), 'HEAD_CHANGED_DURING_APPROVAL')
            self.assertFalse(mdir.exists())
            # Must NOT have created a second empty commit on top of sneaky commit
            count = int(_git(repo, 'rev-list', '--count', 'HEAD').stdout.strip())
            self.assertEqual(count, 1)

        # 2. Unborn repo switches branch during Gate 1 approval -> MUST reject
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp, 'u-branch', with_commit=False)
            mdir = Path(tmp) / 'm'
            with self.assertRaises(d.Rejected) as ctx:
                kw_check.start_local_mission(
                    repo, 'unborn branch race', ['a.txt'], [f'{sys.executable} -c "print(1)"'],
                    mission_dir=mdir, approver='owner', init_baseline=True,
                    confirm_fn=lambda _doc: _git(repo, 'symbolic-ref', 'HEAD', 'refs/heads/other'),
                )
            self.assertEqual(str(ctx.exception), 'BRANCH_CHANGED_DURING_APPROVAL')
            self.assertFalse(kw_check._has_head_commit(repo))
            self.assertFalse(mdir.exists())

        # 3. Unborn repo gains untracked file during Gate 1 approval -> MUST reject
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp, 'u-untracked', with_commit=False)
            mdir = Path(tmp) / 'm'
            with self.assertRaises(d.Rejected) as ctx:
                kw_check.start_local_mission(
                    repo, 'unborn untracked race', ['a.txt'], [f'{sys.executable} -c "print(1)"'],
                    mission_dir=mdir, approver='owner', init_baseline=True,
                    confirm_fn=lambda _doc: (repo / 'late.txt').write_text('x\n', encoding='utf-8'),
                )
            self.assertEqual(str(ctx.exception), 'UNTRACKED_FILES_PRESENT')
            self.assertFalse(kw_check._has_head_commit(repo))
            self.assertFalse(mdir.exists())

        # 4. Committed repo switches branch at SAME commit SHA during Gate 1 -> MUST reject
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp, 'c-branch', with_commit=True)
            mdir = Path(tmp) / 'm'
            with self.assertRaises(d.Rejected) as ctx:
                kw_check.start_local_mission(
                    repo, 'committed branch race', ['README.md'], [f'{sys.executable} -c "print(1)"'],
                    mission_dir=mdir, approver='owner',
                    confirm_fn=lambda _doc: _git(repo, 'checkout', '-q', '-b', 'other'),
                )
            self.assertEqual(str(ctx.exception), 'BRANCH_CHANGED_DURING_APPROVAL')
            self.assertFalse(mdir.exists())

        # 5. Committed repo changes remote.origin.url during Gate 1 -> MUST reject
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp, 'c-origin', with_commit=True)
            mdir = Path(tmp) / 'm'
            with self.assertRaises(d.Rejected) as ctx:
                kw_check.start_local_mission(
                    repo, 'origin race', ['README.md'], [f'{sys.executable} -c "print(1)"'],
                    mission_dir=mdir, approver='owner',
                    confirm_fn=lambda _doc: _git(repo, 'remote', 'add', 'origin', 'https://github.com/o/r.git'),
                )
            self.assertEqual(str(ctx.exception), 'REPOSITORY_CHANGED_DURING_APPROVAL')
            self.assertFalse(mdir.exists())

    def test_f08_deadline_integrity_grandchild_pipe_and_multi_check_budget(self):
        import time
        from kuwaken import check as kw_check

        # 1. Parent exits 0 immediately while grandchild keeps stdout pipe open for 30s -> MUST time out in ~1-2s, NOT hang or PASS!
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp, 'grandchild')
            mdir = Path(tmp) / 'm'
            cmd = (f'{sys.executable} -c '
                   '"import subprocess, sys; subprocess.Popen([sys.executable, \'-c\', \'import time; time.sleep(30)\']); sys.exit(0)"')
            kw_check.start_local_mission(
                repo, 'grandchild deadline', ['README.md'], [cmd],
                mission_dir=mdir, approver='owner', confirm_fn=lambda _: None,
            )
            (repo / 'README.md').write_text('# changed\n', encoding='utf-8')
            t0 = time.monotonic()
            res = _run_kw('check', '--repo', str(repo), '--mission', str(mdir), '--timeout', '1', '--json')
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 6.0, f'grandchild hung past deadline: {elapsed:.2f}s')
            self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
            payload = json.loads(res.stdout)
            self.assertEqual(payload['status'], 'BLOCKED')
            self.assertEqual(payload['checks'][0]['exit_code'], 124)
            self.assertEqual(payload['checks'][0]['error'], 'timeout')

        # 2. Two sequential 0.8s checks under ONE overall --timeout 1 -> second check exceeds overall budget -> BLOCKED!
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp, 'multi-budget')
            mdir = Path(tmp) / 'm'
            cmd1 = f'{sys.executable} -c "import time; time.sleep(0.8); print(1)"'
            cmd2 = f'{sys.executable} -c "import time; time.sleep(0.8); print(2)"'
            kw_check.start_local_mission(
                repo, 'overall budget', ['README.md'], [cmd1, cmd2],
                mission_dir=mdir, approver='owner', confirm_fn=lambda _: None,
            )
            (repo / 'README.md').write_text('# changed\n', encoding='utf-8')
            res = _run_kw('check', '--repo', str(repo), '--mission', str(mdir), '--timeout', '1', '--json')
            self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
            payload = json.loads(res.stdout)
            self.assertEqual(payload['status'], 'BLOCKED')
            self.assertTrue(any(c['exit_code'] == 124 and c['error'] == 'timeout' for c in payload['checks']))

    def test_f12_evidence_attempt_isolation_historical_preservation_and_interruption(self):
        from unittest import mock
        from kuwaken import check as kw_check

        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp, 'evid-consist')
            mdir = Path(tmp) / 'm'
            kw_check.start_local_mission(
                repo, 'evidence consistency', ['README.md'], [f'{sys.executable} -c "print(1)"'],
                mission_dir=mdir, approver='owner', confirm_fn=lambda _: None,
            )
            (repo / 'README.md').write_text('# v1\n', encoding='utf-8')

            # Attempt 1: PASS -> coherent attempt-0001 complete record (no latest.json per D04)
            r1 = kw_check.run_check(repo, mdir)
            self.assertEqual(r1['status'], 'PASS')
            self.assertEqual(r1['attempt'], 1)
            a1_dir = Path(r1['attempt_dir'])
            self.assertTrue((a1_dir / 'attempt-state.json').is_file())
            self.assertEqual(json.loads((a1_dir / 'attempt-state.json').read_text())['state'], 'complete')
            a1_log_before = (a1_dir / 'check-1.log').read_bytes()
            a1_result_before = (a1_dir / 'result.json').read_bytes()
            self.assertFalse((mdir / 'evidence' / 'latest.json').exists())

            # Attempt 2: interrupted mid-verification (after check-1.log written, before publication!)
            (repo / 'README.md').write_text('# v2-interrupted\n', encoding='utf-8')
            with mock.patch.object(kw_check.mr, '_grant_verification', side_effect=RuntimeError('simulated crash')):
                with self.assertRaises(RuntimeError):
                    kw_check.run_check(repo, mdir)

            # Invariant checks:
            # 1) Attempt 1 historical evidence is 100% untouched
            self.assertEqual((a1_dir / 'check-1.log').read_bytes(), a1_log_before)
            self.assertEqual((a1_dir / 'result.json').read_bytes(), a1_result_before)
            # 2) Attempt 2 is identifiable as incomplete ('in_progress') and has NO check-report.json
            a2_dir = mdir / 'evidence' / 'attempts' / 'attempt-0002'
            self.assertTrue((a2_dir / 'attempt-state.json').is_file())
            self.assertEqual(json.loads((a2_dir / 'attempt-state.json').read_text())['state'], 'in_progress')
            self.assertFalse((a2_dir / 'check-report.json').exists())
            # 3) No latest.json exists to fall back to Attempt 1 PASS (highest-numbered attempt 2 is INCOMPLETE)
            self.assertFalse((mdir / 'evidence' / 'latest.json').exists())

            # Attempt 3: succeeds cleanly as attempt-0003 while preserving attempts 1 & 2
            r3 = kw_check.run_check(repo, mdir)
            self.assertEqual(r3['status'], 'PASS')
            self.assertEqual(r3['attempt'], 3)
            a3_state = json.loads((mdir / 'evidence' / 'attempts' / 'attempt-0003' / 'attempt-state.json').read_text())
            self.assertEqual(a3_state['attempt'], 3)
            self.assertEqual(a3_state['state'], 'complete')
            self.assertFalse((mdir / 'evidence' / 'latest.json').exists())
            self.assertEqual((a1_dir / 'check-1.log').read_bytes(), a1_log_before)

    def test_f16_status_uses_canonical_mission_grant_validation(self):
        import time
        from kuwaken import check as kw_check
        from kuwaken import delivery as d
        from kuwaken import mission_run as mr

        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp, 'status-canon')
            state_home = Path(tmp) / 'state'
            old_xdg = os.environ.get('XDG_STATE_HOME')
            os.environ['XDG_STATE_HOME'] = str(state_home)
            try:
                default_mdir = mr.default_directory(repo.resolve(), 'main')
                # 1. Absent -> mission is None
                s0 = _run_kw('status', '--repo', str(repo), '--json', env={'XDG_STATE_HOME': str(state_home)})
                self.assertIsNone(json.loads(s0.stdout)['mission'])

                # 2. Valid recorded grant -> GRANT_RECORDED with binding=UNVERIFIED
                kw_check.start_local_mission(
                    repo, 'canonical status', ['README.md'], [f'{sys.executable} -c "print(1)"'],
                    mission_dir=default_mdir, approver='owner', confirm_fn=lambda _: None,
                )
            finally:
                if old_xdg is None:
                    os.environ.pop('XDG_STATE_HOME', None)
                else:
                    os.environ['XDG_STATE_HOME'] = old_xdg

            s1 = _run_kw('status', '--repo', str(repo), '--json', env={'XDG_STATE_HOME': str(state_home)})
            s1_mission = json.loads(s1.stdout)['mission']
            self.assertEqual(s1_mission['status'], 'GRANT_RECORDED')
            self.assertEqual(s1_mission['binding'], 'UNVERIFIED')

            gpath = default_mdir / 'grant.json'
            jpath = default_mdir / 'mission.jsonl'
            orig_g = gpath.read_bytes()
            orig_j = jpath.read_bytes()

            # 3. Lax grant.json permissions (0644 -> GRANT_UNSAFE in Mission) -> MUST be GRANT_INVALID!
            gpath.chmod(0o644)
            s_lax = _run_kw('status', '--repo', str(repo), '--json', env={'XDG_STATE_HOME': str(state_home)})
            self.assertEqual(json.loads(s_lax.stdout)['mission']['status'], 'GRANT_INVALID')
            gpath.chmod(0o600)

            # 4. Corrupt/truncated mission.jsonl (while grant.json is valid!) -> MUST be GRANT_INVALID!
            jpath.write_text('{"corrupt": true}\n', encoding='utf-8')
            jpath.chmod(0o600)
            s_corrupt_j = _run_kw('status', '--repo', str(repo), '--json', env={'XDG_STATE_HOME': str(state_home)})
            self.assertEqual(json.loads(s_corrupt_j.stdout)['mission']['status'], 'GRANT_INVALID')
            jpath.write_bytes(orig_j)
            jpath.chmod(0o600)

            # 5. Self-signed bogus envelope (valid digest, invalid gate='gate2') -> MUST be GRANT_INVALID!
            bad_obj = json.loads(orig_g.decode('utf-8'))
            bad_obj.pop('digest')
            bad_obj['gate'] = 'gate2'
            bad_obj['digest'] = d.digest(bad_obj)
            gpath.write_bytes(d.canonical(bad_obj) + b'\n')
            gpath.chmod(0o600)
            s_bogus = _run_kw('status', '--repo', str(repo), '--json', env={'XDG_STATE_HOME': str(state_home)})
            self.assertEqual(json.loads(s_bogus.stdout)['mission']['status'], 'GRANT_INVALID')
            gpath.write_bytes(orig_g)
            gpath.chmod(0o600)

            # 6. Orphaned mission.jsonl without grant.json -> MUST be GRANT_INVALID (NOT absent)!
            gpath.unlink()
            s_orphan = _run_kw('status', '--repo', str(repo), '--json', env={'XDG_STATE_HOME': str(state_home)})
            self.assertEqual(json.loads(s_orphan.stdout)['mission']['status'], 'GRANT_INVALID')
            gpath.write_bytes(orig_g)
            gpath.chmod(0o600)

            # 7. Valid expired grant (captured in past, journal matching exact digest) -> MUST be GRANT_EXPIRED!
            expired_mdir = Path(tmp) / 'expired-state'
            os.environ['XDG_STATE_HOME'] = str(expired_mdir)
            try:
                exp_dir = mr.default_directory(repo.resolve(), 'main')
                past = int(time.time()) - 7200
                kw_check.start_local_mission(
                    repo, 'expired grant', ['README.md'], [f'{sys.executable} -c "print(1)"'],
                    mission_dir=exp_dir, approver='owner', hours=1, clock=lambda: past, confirm_fn=lambda _: None,
                )
            finally:
                if old_xdg is None:
                    os.environ.pop('XDG_STATE_HOME', None)
                else:
                    os.environ['XDG_STATE_HOME'] = old_xdg
            s_exp = _run_kw('status', '--repo', str(repo), '--json', env={'XDG_STATE_HOME': str(expired_mdir)})
            self.assertEqual(json.loads(s_exp.stdout)['mission']['status'], 'GRANT_EXPIRED')


class DXClosure001InvariantTests(unittest.TestCase):
    """Boundary-injected invariant tests for DX-CLOSURE-001 (I1-I8 and controls C1-C12)."""

    def _make_repo(self, tmp, name='proj', *, with_commit=True, origin=None):
        repo = Path(tmp) / name
        repo.mkdir()
        _git(repo, 'init', '-q', '-b', 'main')
        _git(repo, 'config', 'user.name', 'Test Owner')
        _git(repo, 'config', 'user.email', 'owner@example.test')
        if origin:
            _git(repo, 'remote', 'add', 'origin', origin)
        if with_commit:
            (repo / 'README.md').write_text('# Demo\n', encoding='utf-8')
            _git(repo, 'add', 'README.md')
            _git(repo, 'commit', '-q', '-m', 'init')
        return repo

    def _tree_snapshot(self, root):
        snap = {}
        for dirpath, dirnames, filenames in os.walk(str(root)):
            dirnames.sort()
            filenames.sort()
            for name in filenames:
                p = Path(dirpath) / name
                st = os.lstat(str(p))
                rel = p.relative_to(root).as_posix()
                snap[rel] = (st.st_mode, st.st_mtime_ns, p.read_bytes())
        return snap

    def test_i1_unborn_ref_creation_targets_approved_branch_only(self):
        from unittest import mock
        from kuwaken import check as kw_check
        from kuwaken import delivery as d

        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp, 'i1-unborn', with_commit=False)
            mdir = Path(tmp) / 'm-i1'
            orig_git = kw_check.mr._git
            switched = [False]

            def inject_branch_switch(r, *args, **kw):
                if not switched[0] and ('update-ref' in args or 'commit' in args):
                    switched[0] = True
                    _git(repo, 'symbolic-ref', 'HEAD', 'refs/heads/other')
                return orig_git(r, *args, **kw)

            with mock.patch.object(kw_check.mr, '_git', side_effect=inject_branch_switch):
                with self.assertRaises(d.Rejected) as ctx:
                    kw_check.start_local_mission(
                        repo, 'I1 branch isolation', ['a.txt'], [f'{sys.executable} -c "print(1)"'],
                        mission_dir=mdir, approver='owner', init_baseline=True, confirm_fn=lambda _: None,
                    )
            self.assertTrue(switched[0])
            self.assertTrue(getattr(ctx.exception, '_kuwaken_partial', False))
            self.assertFalse((mdir / 'grant.json').exists())
            # Unapproved branch 'other' MUST have NO commit
            other_ref = subprocess.run(
                ['git', '-C', str(repo), 'rev-parse', '--verify', '--quiet', 'refs/heads/other'],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(other_ref.returncode, 0, f'unexpected commit on other: {other_ref.stdout}')

    def test_i2_unborn_creation_is_conditional_cas(self):
        from unittest import mock
        from kuwaken import check as kw_check
        from kuwaken import delivery as d

        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp, 'i2-cas', with_commit=False)
            mdir = Path(tmp) / 'm-i2'
            orig_git = kw_check.mr._git
            injected = {'sha': None}

            def inject_first_commit(r, *args, **kw):
                if injected['sha'] is None and ('update-ref' in args or 'commit' in args):
                    (repo / 'first.txt').write_text('first\n', encoding='utf-8')
                    _git(repo, 'add', 'first.txt')
                    _git(repo, 'commit', '-q', '-m', 'concurrent first commit')
                    injected['sha'] = _git(repo, 'rev-parse', '--verify', 'refs/heads/main').stdout.strip()
                return orig_git(r, *args, **kw)

            with mock.patch.object(kw_check.mr, '_git', side_effect=inject_first_commit):
                with self.assertRaises(d.Rejected) as ctx:
                    kw_check.start_local_mission(
                        repo, 'I2 cas unborn', ['a.txt'], [f'{sys.executable} -c "print(1)"'],
                        mission_dir=mdir, approver='owner', init_baseline=True, confirm_fn=lambda _: None,
                    )
            self.assertIsNotNone(injected['sha'])
            self.assertTrue(getattr(ctx.exception, '_kuwaken_partial', False))
            self.assertFalse((mdir / 'grant.json').exists())
            current_main = _git(repo, 'rev-parse', '--verify', 'refs/heads/main').stdout.strip()
            self.assertEqual(current_main, injected['sha'])
            count = int(_git(repo, 'rev-list', '--count', 'refs/heads/main').stdout.strip())
            self.assertEqual(count, 1)

    def test_i3_no_grant_over_dirty_baseline(self):
        from unittest import mock
        from kuwaken import check as kw_check
        from kuwaken import delivery as d

        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp, 'i3-dirty', with_commit=True)
            mdir = Path(tmp) / 'm-i3'
            orig_capture = kw_check._capture_baseline
            original_readme = (repo / 'README.md').read_text(encoding='utf-8')

            def dirty_during_capture_then_restore(r, out_path):
                (repo / 'README.md').write_text('# dirty during capture\n', encoding='utf-8')
                try:
                    return orig_capture(r, out_path)
                finally:
                    (repo / 'README.md').write_text(original_readme, encoding='utf-8')

            with mock.patch.object(kw_check, '_capture_baseline', side_effect=dirty_during_capture_then_restore):
                with self.assertRaises(d.Rejected) as ctx:
                    kw_check.start_local_mission(
                        repo, 'I3 dirty baseline', ['README.md'], [f'{sys.executable} -c "print(1)"'],
                        mission_dir=mdir, approver='owner', confirm_fn=lambda _: None,
                    )
            self.assertEqual(str(ctx.exception), 'PREPARE_BASELINE_MISMATCH')
            self.assertTrue(getattr(ctx.exception, '_kuwaken_partial', False))
            self.assertFalse((mdir / 'grant.json').exists())

    def test_i4_final_snapshot_before_grant_blocks_post_baseline_drift(self):
        from unittest import mock
        from kuwaken import check as kw_check
        from kuwaken import delivery as d

        cases = (
            ('origin', lambda r: _git(r, 'remote', 'add', 'origin', 'https://github.com/drift/repo.git'),
             'REPOSITORY_CHANGED_DURING_APPROVAL'),
            ('branch', lambda r: _git(r, 'checkout', '-q', '-b', 'other'),
             'BRANCH_CHANGED_DURING_APPROVAL'),
            ('tracked', lambda r: (r / 'README.md').write_text('# late dirt\n', encoding='utf-8'),
             'DIRTY_TRACKED_FILES'),
            ('untracked', lambda r: (r / 'late.txt').write_text('x\n', encoding='utf-8'),
             'UNTRACKED_FILES_PRESENT'),
        )
        for label, mutator, expected_code in cases:
            with self.subTest(drift=label):
                with tempfile.TemporaryDirectory() as tmp:
                    repo = self._make_repo(tmp, 'i4-' + label, with_commit=True)
                    mdir = Path(tmp) / ('m-' + label)
                    orig_capture = kw_check._capture_baseline

                    def drift_after_capture(r, out_path):
                        orig_capture(r, out_path)
                        mutator(repo)

                    with mock.patch.object(kw_check, '_capture_baseline', side_effect=drift_after_capture):
                        with self.assertRaises(d.Rejected) as ctx:
                            kw_check.start_local_mission(
                                repo, 'I4 ' + label, ['README.md'], [f'{sys.executable} -c "print(1)"'],
                                mission_dir=mdir, approver='owner', confirm_fn=lambda _: None,
                            )
                    self.assertEqual(str(ctx.exception), expected_code)
                    self.assertTrue(getattr(ctx.exception, '_kuwaken_partial', False))
                    self.assertFalse((mdir / 'grant.json').exists())

    def test_i5_deadline_decision_and_verifier_timeout_and_d02_publication_delay(self):
        import time
        from unittest import mock
        from kuwaken import check as kw_check

        # C5(a) / M10: delay during check log write -> BLOCKED with CHECK_TIMEOUT
        # C5 budgets are 2 s with a 2.3 s delay: the work alone takes about 1 s on a slow ARM64 host, so a 1 s
        # budget expired there without the delay and the control proved nothing.
        with self.subTest(case='c5a_delay_check_log_write'), tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp, 'i5-log-delay')
            mdir = Path(tmp) / 'm'
            kw_check.start_local_mission(
                repo, 'I5 log delay', ['README.md'], [f'{sys.executable} -c "print(1)"'],
                mission_dir=mdir, approver='owner', confirm_fn=lambda _: None,
            )
            (repo / 'README.md').write_text('# v1\n', encoding='utf-8')
            orig_write = kw_check.mr._write

            def slow_log_write(path, data):
                if Path(path).name == 'check-1.log':
                    time.sleep(2.3)
                return orig_write(path, data)

            with mock.patch.object(kw_check.mr, '_write', side_effect=slow_log_write):
                rep = kw_check.run_check(repo, mdir, timeout=2)
            self.assertEqual(rep['status'], 'BLOCKED')
            self.assertIn('CHECK_TIMEOUT', rep['reasons'])

        # C5(b) and C6: delay AFTER real verifier returns -> BLOCKED with CHECK_TIMEOUT
        with self.subTest(case='c5b_c6_delay_after_verifier_returns'), tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp, 'i5-post-verifier')
            mdir = Path(tmp) / 'm'
            kw_check.start_local_mission(
                repo, 'I5 post verifier', ['README.md'], [f'{sys.executable} -c "print(1)"'],
                mission_dir=mdir, approver='owner', confirm_fn=lambda _: None,
            )
            (repo / 'README.md').write_text('# v1\n', encoding='utf-8')
            orig_gv = kw_check.mr._grant_verification

            def slow_after_verifier(*args, **kw):
                res = orig_gv(*args, **kw)
                time.sleep(2.3)
                return res

            with mock.patch.object(kw_check.mr, '_grant_verification', side_effect=slow_after_verifier):
                rep = kw_check.run_check(repo, mdir, timeout=2)
            self.assertEqual(rep['status'], 'BLOCKED')
            self.assertIn('CHECK_TIMEOUT', rep['reasons'])

        # C7: verifier is handed at most the remaining budget (never constant 300).
        # A controlled clock replaces wall time, so host speed cannot change the arithmetic. The bound holds
        # where run_check hands off to _grant_verification; its own setup before the launch is not measured.
        with self.subTest(case='c7_slow_verifier_remaining_timeout'), tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp, 'i5-slow-verifier')
            mdir = Path(tmp) / 'm'
            kw_check.start_local_mission(
                repo, 'I5 verifier timeout', ['README.md'], [f'{sys.executable} -c "print(1)"'],
                mission_dir=mdir, approver='owner', confirm_fn=lambda _: None,
            )
            (repo / 'README.md').write_text('# v1\n', encoding='utf-8')
            orig_sub_run = kw_check.mr.subprocess.run
            orig_one_check = kw_check._run_one_check
            clock = [1000.0]
            observed = []

            def check_consuming_budget(*args, **kw):
                res = orig_one_check(*args, **kw)
                clock[0] += 0.25
                return res

            def verifier_consuming_its_timeout(cmd, *args, **kw):
                if isinstance(cmd, list) and any('verify_scope.py' in str(part) for part in cmd):
                    observed.append(kw.get('timeout'))
                    clock[0] += kw['timeout']
                    raise subprocess.TimeoutExpired(cmd, kw['timeout'])
                return orig_sub_run(cmd, *args, **kw)

            fake_time = mock.Mock(wraps=time)
            fake_time.monotonic.side_effect = lambda: clock[0]
            with mock.patch.object(kw_check, 'time', fake_time), \
                    mock.patch.object(kw_check, '_run_one_check', side_effect=check_consuming_budget), \
                    mock.patch.object(kw_check.mr.subprocess, 'run', side_effect=verifier_consuming_its_timeout):
                rep = kw_check.run_check(repo, mdir, timeout=1)
            self.assertEqual(len(observed), 1)
            self.assertGreater(observed[0], 0)
            self.assertLessEqual(observed[0], 0.75)  # 1s budget minus the 0.25s the check consumed
            self.assertEqual(rep['checks'][0]['exit_code'], 0)
            self.assertEqual(rep['status'], 'BLOCKED')
            self.assertIn('CHECK_TIMEOUT', rep['reasons'])

        # Positive control for D02: delaying ONLY publication writes keeps PASS verdict & records publication latency
        with self.subTest(case='d02_publication_delay_preserves_pass'), tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp, 'i5-pub-delay')
            mdir = Path(tmp) / 'm'
            kw_check.start_local_mission(
                repo, 'I5 pub delay', ['README.md'], [f'{sys.executable} -c "print(1)"'],
                mission_dir=mdir, approver='owner', confirm_fn=lambda _: None,
            )
            (repo / 'README.md').write_text('# v1\n', encoding='utf-8')
            orig_write = kw_check.mr._write

            # Budget 2 s: evaluation alone takes about 1 s on a slow ARM64 host. The delay (2.3 s) must exceed it.
            def slow_publish_write(path, data):
                name = Path(path).name
                if name == 'check-report.json' or (name == 'attempt-state.json' and b'"complete"' in data):
                    time.sleep(1.15)
                return orig_write(path, data)

            with mock.patch.object(kw_check.mr, '_write', side_effect=slow_publish_write):
                rep = kw_check.run_check(repo, mdir, timeout=2)
            self.assertEqual(rep['status'], 'PASS')
            self.assertLess(rep['duration_seconds'], 2.0)
            tel = json.loads((mdir / 'telemetry.json').read_text(encoding='utf-8'))
            self.assertGreaterEqual(tel['check_runs'][-1]['publication_seconds'], 2.2)

    def test_i6_single_commit_record_indeterminate_demotion_and_attempt_identity(self):
        import io
        from unittest import mock
        from kuwaken import check as kw_check

        # No latest.json contract or pointer
        self.assertFalse(hasattr(kw_check, 'LATEST_EVIDENCE_CONTRACT'))

        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp, 'i6-pub')
            mdir = Path(tmp) / 'm'
            kw_check.start_local_mission(
                repo, 'I6 publication', ['README.md'], [f'{sys.executable} -c "print(1)"'],
                mission_dir=mdir, approver='owner', confirm_fn=lambda _: None,
            )
            (repo / 'README.md').write_text('# v1\n', encoding='utf-8')

            # Attempt 1: PASS, single commit record attempt-state.json, NO latest.json
            r1 = kw_check.run_check(repo, mdir)
            self.assertEqual(r1['status'], 'PASS')
            self.assertEqual(r1['attempt'], 1)
            self.assertFalse((mdir / 'evidence' / 'latest.json').exists())
            a1_dir = Path(r1['attempt_dir'])
            a1_snap = self._tree_snapshot(a1_dir)
            s1 = json.loads((a1_dir / 'attempt-state.json').read_text(encoding='utf-8'))
            self.assertEqual(s1['state'], 'complete')
            self.assertEqual(s1['status'], 'PASS')
            self.assertEqual(s1['result_sha256'], hashlib.sha256((a1_dir / 'result.json').read_bytes()).hexdigest())
            self.assertEqual(s1['report_sha256'], hashlib.sha256((a1_dir / 'check-report.json').read_bytes()).hexdigest())
            self.assertNotIn('committed', json.loads((a1_dir / 'check-report.json').read_text(encoding='utf-8')))

            # C8 + C10 (JSON): fail check-report.json write -> attempt-state stays in_progress, exit non-zero, names attempt 2, uncommitted
            orig_write = kw_check.mr._write

            def fail_report_write(path, data):
                if Path(path).name == 'check-report.json':
                    raise OSError('simulated report write failure')
                return orig_write(path, data)

            out_buf, err_buf = io.StringIO(), io.StringIO()
            with mock.patch.object(kw_check.mr, '_write', side_effect=fail_report_write), \
                    mock.patch.object(sys, 'stdout', out_buf), mock.patch.object(sys, 'stderr', err_buf):
                rc2 = kw_check.main(['--repo', str(repo), '--mission', str(mdir), '--json'])
            self.assertNotEqual(rc2, 0)
            p2 = json.loads(out_buf.getvalue())
            self.assertEqual(p2['status'], 'BLOCKED')
            self.assertIs(p2['committed'], False)
            self.assertEqual(p2['attempt'], 2)
            self.assertIn('PUBLICATION_FAILED', p2['reasons'])
            self.assertNotIn('result_sha256', p2)
            a2_dir = mdir / 'evidence' / 'attempts' / 'attempt-0002'
            self.assertEqual(json.loads((a2_dir / 'attempt-state.json').read_text(encoding='utf-8'))['state'], 'in_progress')
            self.assertFalse((a2_dir / 'check-report.json').exists())
            self.assertEqual(self._tree_snapshot(a1_dir), a1_snap)

            # C10 (text): fail check-report.json write in text mode -> exit non-zero, names attempt 3 and uncommitted
            out_buf3, err_buf3 = io.StringIO(), io.StringIO()
            with mock.patch.object(kw_check.mr, '_write', side_effect=fail_report_write), \
                    mock.patch.object(sys, 'stdout', out_buf3), mock.patch.object(sys, 'stderr', err_buf3):
                rc3 = kw_check.main(['--repo', str(repo), '--mission', str(mdir)])
            self.assertNotEqual(rc3, 0)
            self.assertIn('attempt 3', err_buf3.getvalue())
            self.assertIn('NOT committed', err_buf3.getvalue())

            # C9: fail directory fsync AFTER state rename -> best-effort demotion to indeterminate, exit non-zero, names attempt 4
            orig_fsync_dir = kw_check.m._fsync_dir
            fsync_failed = [False]

            def fail_fsync_after_complete(directory):
                state_file = Path(directory) / 'attempt-state.json'
                if not fsync_failed[0] and state_file.is_file():
                    if '"state": "complete"' in state_file.read_text(encoding='utf-8'):
                        fsync_failed[0] = True
                        raise OSError('simulated dir fsync failure')
                return orig_fsync_dir(directory)

            out_buf4, err_buf4 = io.StringIO(), io.StringIO()
            with mock.patch.object(kw_check.m, '_fsync_dir', side_effect=fail_fsync_after_complete), \
                    mock.patch.object(sys, 'stdout', out_buf4), mock.patch.object(sys, 'stderr', err_buf4):
                rc4 = kw_check.main(['--repo', str(repo), '--mission', str(mdir), '--json'])
            self.assertTrue(fsync_failed[0])
            self.assertNotEqual(rc4, 0)
            p4 = json.loads(out_buf4.getvalue())
            self.assertEqual(p4['attempt'], 4)
            self.assertIs(p4['committed'], False)
            a4_dir = mdir / 'evidence' / 'attempts' / 'attempt-0004'
            s4 = json.loads((a4_dir / 'attempt-state.json').read_text(encoding='utf-8'))
            self.assertEqual(s4['state'], 'indeterminate')
            self.assertNotIn('committed', json.loads((a4_dir / 'check-report.json').read_text(encoding='utf-8')))
            self.assertEqual(self._tree_snapshot(a1_dir), a1_snap)

            # Recovery: re-running creates attempt 5 PASS, naming attempt and result_sha256 in text output
            out_buf5, err_buf5 = io.StringIO(), io.StringIO()
            with mock.patch.object(sys, 'stdout', out_buf5), mock.patch.object(sys, 'stderr', err_buf5):
                rc5 = kw_check.main(['--repo', str(repo), '--mission', str(mdir)])
            self.assertEqual(rc5, 0, out_buf5.getvalue() + err_buf5.getvalue())
            a5_dir = mdir / 'evidence' / 'attempts' / 'attempt-0005'
            s5 = json.loads((a5_dir / 'attempt-state.json').read_text(encoding='utf-8'))
            self.assertEqual(s5['state'], 'complete')
            self.assertEqual(s5['status'], 'PASS')
            self.assertIn('attempt 5', out_buf5.getvalue())
            self.assertIn(s5['result_sha256'], out_buf5.getvalue())
            self.assertFalse((mdir / 'evidence' / 'latest.json').exists())

    def test_i8_status_grant_recorded_unverified_no_git_no_writes(self):
        from kuwaken import check as kw_check
        from kuwaken import mission_run as mr

        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp, 'i8-status', origin='https://github.com/example/orig.git')
            state_home = Path(tmp) / 'state'
            old_xdg = os.environ.get('XDG_STATE_HOME')
            os.environ['XDG_STATE_HOME'] = str(state_home)
            try:
                default_mdir = mr.default_directory(repo.resolve(), 'main')
                kw_check.start_local_mission(
                    repo, 'I8 status', ['README.md'], [f'{sys.executable} -c "print(1)"'],
                    mission_dir=default_mdir, approver='owner', confirm_fn=lambda _: None,
                )
            finally:
                if old_xdg is None:
                    os.environ.pop('XDG_STATE_HOME', None)
                else:
                    os.environ['XDG_STATE_HOME'] = old_xdg

            # 1. Valid grant status (C12): GRANT_RECORDED + binding=UNVERIFIED, works with empty PATH (no Git), no writes
            with self.subTest(case='c12_valid_grant_status'):
                repo_before = self._tree_snapshot(repo)
                mdir_before = self._tree_snapshot(default_mdir)
                s_ok = _run_kw('status', '--repo', str(repo), '--json',
                               env={'XDG_STATE_HOME': str(state_home), 'PATH': ''})
                self.assertEqual(s_ok.returncode, 0, s_ok.stderr)
                m_ok = json.loads(s_ok.stdout)['mission']
                self.assertEqual(m_ok['status'], 'GRANT_RECORDED')
                self.assertEqual(m_ok['binding'], 'UNVERIFIED')
                s_txt = _run_kw('status', '--repo', str(repo),
                                env={'XDG_STATE_HOME': str(state_home), 'PATH': ''})
                self.assertEqual(s_txt.returncode, 0, s_txt.stderr)
                self.assertIn('GRANT_RECORDED', s_txt.stdout)
                self.assertIn('UNVERIFIED', s_txt.stdout)
                self.assertNotIn('GRANT_ACTIVE', s_txt.stdout)
                self.assertEqual(self._tree_snapshot(repo), repo_before)
                self.assertEqual(self._tree_snapshot(default_mdir), mdir_before)

            # 2. Origin rebind (C11): status stays GRANT_RECORDED/UNVERIFIED; execution rejects with GRANT_REPOSITORY_MISMATCH
            with self.subTest(case='c11_origin_rebind'):
                _git(repo, 'remote', 'set-url', 'origin', 'https://github.com/example/rebound.git')
                try:
                    s_rebind = _run_kw('status', '--repo', str(repo), '--json',
                                       env={'XDG_STATE_HOME': str(state_home), 'PATH': ''})
                    self.assertEqual(s_rebind.returncode, 0, s_rebind.stderr)
                    m_rebind = json.loads(s_rebind.stdout)['mission']
                    self.assertEqual(m_rebind['status'], 'GRANT_RECORDED')
                    self.assertEqual(m_rebind['binding'], 'UNVERIFIED')
                    chk_rebind = _run_kw('check', '--repo', str(repo), '--mission', str(default_mdir), '--json')
                    self.assertEqual(chk_rebind.returncode, 2)
                    self.assertIn('GRANT_REPOSITORY_MISMATCH', json.loads(chk_rebind.stdout)['reasons'])
                finally:
                    _git(repo, 'remote', 'set-url', 'origin', 'https://github.com/example/orig.git')

            # 3. Unrelated HEAD on granted branch (C11): status stays GRANT_RECORDED/UNVERIFIED; execution rejects
            with self.subTest(case='c11_unrelated_head'):
                _git(repo, 'checkout', '-q', '--orphan', 'orphan-tmp')
                _git(repo, 'rm', '-rf', '-q', '.')
                (repo / 'UNRELATED.md').write_text('unrelated\n', encoding='utf-8')
                _git(repo, 'add', 'UNRELATED.md')
                _git(repo, 'commit', '-q', '-m', 'unrelated root')
                _git(repo, 'branch', '-f', 'main', 'HEAD')
                _git(repo, 'checkout', '-q', 'main')
                _git(repo, 'branch', '-D', 'orphan-tmp')
                s_unrel = _run_kw('status', '--repo', str(repo), '--json',
                                  env={'XDG_STATE_HOME': str(state_home), 'PATH': ''})
                self.assertEqual(s_unrel.returncode, 0, s_unrel.stderr)
                m_unrel = json.loads(s_unrel.stdout)['mission']
                self.assertEqual(m_unrel['status'], 'GRANT_RECORDED')
                self.assertEqual(m_unrel['binding'], 'UNVERIFIED')
                chk_unrel = _run_kw('check', '--repo', str(repo), '--mission', str(default_mdir), '--json')
                self.assertEqual(chk_unrel.returncode, 2)
                self.assertIn('GRANT_REPOSITORY_MISMATCH', json.loads(chk_unrel.stdout)['reasons'])

    def test_f08_drain_stdout_close_and_truncation_cap(self):
        from kuwaken import check as kw_check

        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp, 'drain-cap')
            mdir = Path(tmp) / 'm'
            # Producer writes 3 MiB then closes stdout and sleeps briefly before exiting 0
            cmd = (f'{sys.executable} -c '
                   '"import sys, time; sys.stdout.write(\'A\' * (3 * 1024 * 1024)); '
                   'sys.stdout.flush(); sys.stdout.close(); time.sleep(0.1)"')
            kw_check.start_local_mission(
                repo, 'drain truncation', ['README.md'], [cmd],
                mission_dir=mdir, approver='owner', confirm_fn=lambda _: None,
            )
            (repo / 'README.md').write_text('# v1\n', encoding='utf-8')
            rep = kw_check.run_check(repo, mdir, timeout=10)
            self.assertEqual(rep['status'], 'PASS')
            self.assertTrue(rep['checks'][0]['truncated'])
            log_path = Path(rep['attempt_dir']) / rep['checks'][0]['log_name']
            log_bytes = log_path.read_bytes()
            self.assertIn(b'output truncated at 2 MiB limit', log_bytes)
            self.assertEqual(hashlib.sha256(log_bytes).hexdigest(), rep['checks'][0]['sha256'])


class Optimization001BytecodeTests(unittest.TestCase):
    """PF-KW-001: a check reads source, not bytecode left beside it. Not a claim of isolation."""

    GOOD = 'def add(a, b):\n    return a + b\n'
    BAD = 'def add(a, b):\n    return a - b\n'  # same size as GOOD, so a timestamp header can match

    def _verdict(self, source, planted, *, flags='', kind='UNCHECKED_HASH', at_baseline=True):
        import importlib.util
        import py_compile
        from kuwaken import check as kw_check

        # The planted file must land inside the repository, whatever cache prefix this process inherited (DF-1).
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(sys, 'pycache_prefix', None):
            repo = Path(tmp) / 'proj'
            repo.mkdir()
            _git(repo, 'init', '-q', '-b', 'main')
            _git(repo, 'config', 'user.name', 'Test Owner')
            _git(repo, 'config', 'user.email', 'owner@example.test')
            (repo / '.gitignore').write_text('__pycache__/\n', encoding='utf-8')
            (repo / 'add.py').write_text(source, encoding='utf-8')
            (repo / 'check_add.py').write_text(
                "import sys\nsys.path.insert(0, '.')\nimport add\nassert add.add(2, 3) == 5\n", encoding='utf-8')
            _git(repo, 'add', '-A')
            _git(repo, 'commit', '-q', '-m', 'init')
            pyc = Path(importlib.util.cache_from_source(str(repo / 'add.py')))
            if at_baseline:
                py_compile.compile(str(repo / 'add.py'), cfile=str(pyc), doraise=True)
            mdir = Path(tmp) / 'mission'
            command = '%s %s check_add.py' % (sys.executable, flags)
            kw_check.start_local_mission(
                repo, 'bytecode', ['add.py'], [command], mission_dir=mdir, approver='owner',
                confirm_fn=lambda _: None)
            other = Path(tmp) / 'other.py'
            other.write_text(planted, encoding='utf-8')
            stamp = os.stat(repo / 'add.py')
            os.utime(other, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            py_compile.compile(str(other), cfile=str(pyc), dfile=str(repo / 'add.py'), doraise=True,
                               invalidation_mode=getattr(py_compile.PycInvalidationMode, kind))
            before = pyc.read_bytes()
            report = kw_check.run_check(str(repo), str(mdir))
            self.assertEqual(pyc.read_bytes(), before)  # user artifacts are left as they were
            return report['status'], report['all_checks_passed']

    def test_planted_bytecode_cannot_make_wrong_source_pass(self):
        for flags in ('', '-I', '-E'):
            for kind in ('UNCHECKED_HASH', 'TIMESTAMP'):
                with self.subTest(flags=flags, kind=kind):
                    self.assertEqual(self._verdict(self.BAD, self.GOOD, flags=flags, kind=kind), ('BLOCKED', False))

    def test_stale_bytecode_does_not_fail_correct_source(self):
        for flags in ('', '-I', '-E'):
            with self.subTest(flags=flags):
                self.assertEqual(self._verdict(self.GOOD, self.BAD, flags=flags), ('PASS', True))

    def test_bytecode_new_since_the_baseline_is_still_reported(self):
        self.assertEqual(self._verdict(self.GOOD, self.GOOD, at_baseline=False), ('BLOCKED', True))


if __name__ == '__main__':
    unittest.main()
