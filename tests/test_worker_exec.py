"""Deterministic offline tests for `kw worker exec` (CONVERGENCE-002A)."""

from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from kuwaken import __version__ as KUWAKEN_VERSION
from kuwaken import cli
from kuwaken import delivery as d
from kuwaken import worker

ROOT = Path(__file__).resolve().parent.parent


def _git(repo, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(
        LC_ALL='C',
        GIT_AUTHOR_NAME='Test Author',
        GIT_AUTHOR_EMAIL='test@example.com',
        GIT_COMMITTER_NAME='Test Author',
        GIT_COMMITTER_EMAIL='test@example.com',
        GIT_CONFIG_NOSYSTEM='1',
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_TERMINAL_PROMPT='0',
    )
    out = subprocess.run(
        ['git', '-C', str(repo), *args],
        env=env, capture_output=True, text=True, check=True,
    )
    return out.stdout.strip()


def _init_repo(path):
    path.mkdir(parents=True, exist_ok=True)
    _git(path, 'init', '-b', 'main')
    (path / 'src').mkdir(parents=True, exist_ok=True)
    (path / 'src' / 'app.py').write_text('VALUE = 1\n', encoding='utf-8')
    (path / 'AGENTS.md').write_text('# Governance\n', encoding='utf-8')
    (path / 'other.txt').write_text('untouched\n', encoding='utf-8')
    _git(path, 'add', '.')
    _git(path, 'commit', '-m', 'initial')
    return _git(path, 'rev-parse', 'HEAD')


def _write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    return path


def _make_executable(path, script_body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(script_body, encoding='utf-8')
    path.chmod(0o755)
    return path


def _codewhale_receipt_event(request_index=1, input_tokens=1000, cache_hit=400, cache_miss=600,
                             output_tokens=200, reasoning_tokens=50, provider='deepseek',
                             model='deepseek-reasoner'):
    schedule = json.dumps([{
        'provider': provider,
        'wire_model_id': model,
        'currency': 'usd',
        'input_per_million': 0.55,
        'output_per_million': 2.19,
        'cache_read_per_million': 0.14,
        'cache_write_per_million': 0.55,
    }])
    return {
        'schema': 'codewhale.exec-stream',
        'schema_version': 1,
        'type': 'provider_request_receipt',
        'receipt': {
            'request_id': f'req-{request_index}',
            'source_id': f'src-{request_index}',
            'request_index': request_index,
            'primary': True,
            'source_accounting': True,
            'accounting_error': None,
            'usage_reported': True,
            'coverage': 'reported',
            'outcome': 'completed',
            'physical_requests_dropped': 0,
            'wire_observations_dropped': 0,
            'physical_requests': [{'attempt': 1, 'status': 200}],
            'route': {
                'provider': provider,
                'provider_identity': provider,
                'model': model,
                'billing_mode': 'metered',
                'provider_live_pricing': {
                    'provider': provider,
                    'provider_identity': provider,
                    'wire_model': model,
                    'currency': 'usd',
                    'input_per_million': 0.55,
                    'output_per_million': 2.19,
                    'cache_read_per_million': 0.14,
                    'cache_write_per_million': 0.55,
                    'pricing_schedule': schedule,
                },
            },
            'wire_observations': [{'provider_id': provider, 'wire_model': model}],
            'usage': {
                'input_tokens': input_tokens,
                'output_tokens': output_tokens,
                'prompt_cache_hit_tokens': cache_hit,
                'prompt_cache_miss_tokens': cache_miss,
                'reasoning_tokens': reasoning_tokens,
            },
            'transport_retries': 0,
            'transmission': 'ok',
        },
    }


def _codewhale_terminal_events(input_tokens=1000, cache_hit=400, cache_miss=600,
                               output_tokens=200, reasoning_tokens=50, provider='deepseek',
                               model='deepseek-reasoner'):
    meta = {
        'schema': 'codewhale.exec-stream',
        'schema_version': 1,
        'type': 'metadata',
        'meta': {
            'receipt_kind': 'terminal',
            'status': 'completed',
            'usage_status': 'complete',
            'provider': provider,
            'model': model,
            'input_tokens': input_tokens,
            'output_tokens': output_tokens,
            'prompt_cache_hit_tokens': cache_hit,
            'prompt_cache_miss_tokens': cache_miss,
            'reasoning_tokens': reasoning_tokens,
            'retry_count': 0,
            'stop_reason': 'end_turn',
        },
    }
    done = {
        'schema': 'codewhale.exec-stream',
        'schema_version': 1,
        'type': 'done',
    }
    return [meta, done]


class WorkerExecTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='kuwaken-worker-test-')
        self.base = Path(self._tmp.name)
        self.repo = self.base / 'workspace'
        self.ctrl = self.base / 'control'
        self.evidence = self.base / 'evidence'
        self.bin_dir = self.base / 'bin'
        self.ctrl.mkdir()
        self.evidence.mkdir()
        self.bin_dir.mkdir()
        self.head_sha = _init_repo(self.repo)
        self._saved_hmac = os.environ.get('KUWAKEN_AUTH_HMAC_KEY')
        os.environ.pop('KUWAKEN_AUTH_HMAC_KEY', None)

    def tearDown(self):
        if self._saved_hmac is None:
            os.environ.pop('KUWAKEN_AUTH_HMAC_KEY', None)
        else:
            os.environ['KUWAKEN_AUTH_HMAC_KEY'] = self._saved_hmac
        self._tmp.cleanup()

    def _build_spec_and_auth(self, run_id='run-001', provider='codex', model='gpt-5-codex',
                             executable=None, allowed_paths=None, protected_paths=None,
                             timeout_seconds=10, max_seconds=30, max_output_bytes=65536,
                             hmac_key=None, auth_overrides=None, spec_overrides=None):
        spec = {
            'schema_version': 1,
            'contract': 'kuwaken-worker-spec/1',
            'run_id': run_id,
            'provider': provider,
            'model': model,
            'workspace': str(self.repo),
            'objective': 'Update VALUE in src/app.py to 2',
            'allowed_paths': ['src/app.py'] if allowed_paths is None else allowed_paths,
            'protected_paths': ['AGENTS.md'] if protected_paths is None else protected_paths,
            'timeout_seconds': timeout_seconds,
            'evidence_dir': str(self.evidence),
        }
        if executable is not None:
            spec['executable'] = str(executable)
        if spec_overrides:
            spec.update(spec_overrides)

        now = datetime.now(timezone.utc)
        auth = {
            'schema_version': 1,
            'contract': 'kuwaken-delegated-auth/1',
            'issuer': 'shiki-controller',
            'run_id': run_id,
            'workspace_realpath': os.path.realpath(str(self.repo)),
            'workspace_head_sha': self.head_sha,
            'allowed_paths': list(spec['allowed_paths']),
            'protected_paths': list(spec['protected_paths']),
            'provider': provider,
            'issued_at': (now - timedelta(seconds=30)).strftime('%Y-%m-%dT%H:%M:%SZ'),
            'expires_at': (now + timedelta(seconds=600)).strftime('%Y-%m-%dT%H:%M:%SZ'),
            'max_seconds': max_seconds,
            'max_output_bytes': max_output_bytes,
            'spec_sha256': d.digest(spec),
        }
        if auth_overrides:
            auth.update(auth_overrides)
        if hmac_key is not None:
            body = {k: v for k, v in auth.items() if k != 'hmac_sha256'}
            auth['hmac_sha256'] = hmac.new(
                hmac_key.encode('utf-8'), d.canonical(body), hashlib.sha256,
            ).hexdigest()

        spec_path = _write_json(self.ctrl / f'{run_id}-spec.json', spec)
        auth_path = _write_json(self.ctrl / f'{run_id}-auth.json', auth)
        receipt_path = self.ctrl / f'{run_id}-receipt.json'
        return spec_path, auth_path, receipt_path

    def _run_cli(self, spec_path, auth_path, receipt_path, extra_env=None):
        env = dict(os.environ)
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        env['PYTHONPATH'] = str(ROOT)
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [sys.executable, '-B', '-m', 'kuwaken', 'worker', 'exec',
             '--spec', str(spec_path),
             '--authorization', str(auth_path),
             '--receipt', str(receipt_path)],
            env=env, capture_output=True, text=True, check=False,
        )

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_valid_hmac_auth_and_codex_mock_execution(self):
        env_dump = self.ctrl / 'child-env.json'
        mock_codex = _make_executable(self.bin_dir / 'mock-codex', f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
if '--version' in sys.argv:
    print('codex-cli 0.174.0-mock')
    sys.exit(0)
Path({str(env_dump)!r}).write_text(json.dumps({{
    'has_hmac': 'KUWAKEN_AUTH_HMAC_KEY' in os.environ,
    'has_gh': 'GH_TOKEN' in os.environ,
    'git_prompt': os.environ.get('GIT_TERMINAL_PROMPT'),
}}), encoding='utf-8')
Path('src/app.py').write_text('VALUE = 2\\n', encoding='utf-8')
print(json.dumps({{'type': 'session.started', 'model': 'gpt-5-codex'}}))
print(json.dumps({{'type': 'turn.completed', 'usage': {{
    'input_tokens': 500, 'cached_input_tokens': 100, 'output_tokens': 120, 'reasoning_output_tokens': 30
}}}}))
""")
        secret = 'test-issuer-secret-key-001'
        spec_path, auth_path, receipt_path = self._build_spec_and_auth(
            run_id='codex-001', provider='codex', model='gpt-5-codex',
            executable=mock_codex, hmac_key=secret,
            spec_overrides={'task_id': 'task-42', 'decision_id': 'dec-99'},
        )
        res = self._run_cli(spec_path, auth_path, receipt_path, extra_env={
            'KUWAKEN_AUTH_HMAC_KEY': secret,
            'GH_TOKEN': 'should-be-stripped',
        })
        self.assertEqual(res.returncode, 0, res.stderr)
        receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
        self.assertEqual(receipt['schema_version'], 1)
        self.assertEqual(receipt['contract'], 'kuwaken-worker-receipt/1')
        self.assertEqual(receipt['run_id'], 'codex-001')
        self.assertEqual(receipt['kuwaken_version'], KUWAKEN_VERSION)
        self.assertEqual(receipt['kuwaken_commit'], worker.compute_runtime_digest())
        self.assertRegex(receipt['kuwaken_commit'], r'^[0-9a-f]{64}$')
        self.assertEqual(receipt['auth_sha256'], hashlib.sha256(auth_path.read_bytes()).hexdigest())
        self.assertEqual(receipt['workspace_head_sha'], self.head_sha)
        self.assertEqual(receipt['task_id'], 'task-42')
        self.assertEqual(receipt['decision_id'], 'dec-99')
        self.assertEqual(receipt['provider'], 'codex')
        self.assertEqual(receipt['agent_version'], 'codex-cli 0.174.0-mock')
        self.assertEqual(receipt['requested_model'], 'gpt-5-codex')
        self.assertEqual(receipt['resolved_model'], 'gpt-5-codex')
        self.assertEqual(receipt['exit_code'], 0)
        self.assertFalse(receipt['timed_out'])
        self.assertEqual(receipt['usage_status'], 'observed')
        self.assertEqual(receipt['usage']['input_tokens'], 500)
        self.assertEqual(receipt['usage']['cache_hit_tokens'], 100)
        self.assertEqual(receipt['usage']['output_tokens'], 120)
        self.assertEqual(receipt['usage']['reasoning_tokens'], 30)
        self.assertIsNone(receipt['reported_cost_usd'])
        self.assertEqual(receipt['uncertainty'], 'none')
        self.assertEqual(receipt['runtime_denials'], 0)
        self.assertEqual(receipt['enforcement_class'], 'post_execution_verification')
        self.assertEqual(receipt['scope_check'], {
            'ran': True,
            'status': 'PASS',
            'changed_paths': ['src/app.py'],
            'out_of_scope_paths': [],
            'protected_violations': [],
            'symlink_violations': [],
            'head_unchanged': True,
        })
        child_env = json.loads(env_dump.read_text(encoding='utf-8'))
        self.assertFalse(child_env['has_hmac'])
        self.assertFalse(child_env['has_gh'])
        self.assertEqual(child_env['git_prompt'], '0')

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_copilot_mock_execution_usage_and_denials(self):
        mock_copilot = _make_executable(self.bin_dir / 'mock-copilot', f"""#!{sys.executable}
import json, sys
from pathlib import Path
if '--version' in sys.argv:
    print('copilot-cli 1.0.0-mock')
    sys.exit(0)
usage_file = sys.argv[sys.argv.index('--usage-output-file') + 1]
Path('src/app.py').write_text('VALUE = 3\\n', encoding='utf-8')
Path(usage_file).write_text(json.dumps({{
    'totalUserRequests': 1,
    'totalPremiumRequestCost': 2,
    'totalNanoAiu': 1500,
    'totalApiDurationMs': 420,
    'modelMetrics': {{'gpt-5': {{'requests': 1}}}},
}}), encoding='utf-8')
print(json.dumps({{'type': 'tool.execution_complete', 'data': {{'error': {{'code': 'denied'}}}}}}))
print(json.dumps({{'type': 'tool.execution_complete', 'data': {{'error': {{'code': 'denied'}}}}}}))
""")
        spec_path, auth_path, receipt_path = self._build_spec_and_auth(
            run_id='copilot-001', provider='copilot', model='gpt-5', executable=mock_copilot,
        )
        res = self._run_cli(spec_path, auth_path, receipt_path)
        self.assertEqual(res.returncode, 0, res.stderr)
        receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
        self.assertEqual(receipt['provider'], 'copilot')
        self.assertEqual(receipt['agent_version'], 'copilot-cli 1.0.0-mock')
        self.assertEqual(receipt['runtime_denials'], 2)
        self.assertEqual(receipt['usage_status'], 'observed')
        self.assertEqual(receipt['usage']['totalUserRequests'], 1)
        self.assertEqual(receipt['usage']['totalNanoAiu'], 1500)
        self.assertIsNone(receipt['reported_cost_usd'])
        self.assertEqual(receipt['scope_check']['status'], 'PASS')

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_codewhale_mock_execution_complete_stream(self):
        ev1 = _codewhale_receipt_event(request_index=1, input_tokens=1000, cache_hit=400, cache_miss=600,
                                       output_tokens=200, reasoning_tokens=50)
        term = _codewhale_terminal_events(input_tokens=1000, cache_hit=400, cache_miss=600,
                                          output_tokens=200, reasoning_tokens=50)
        stream_lines = [json.dumps(ev1), json.dumps(term[0]), json.dumps(term[1])]
        mock_cw = _make_executable(self.bin_dir / 'mock-codewhale', f"""#!{sys.executable}
import sys
from pathlib import Path
if '--version' in sys.argv:
    print('codewhale 0.9.0-mock')
    sys.exit(0)
assert '--output-format' in sys.argv and 'stream-json' in sys.argv
assert '--file-tools-only' in sys.argv
Path('src/app.py').write_text('VALUE = 4\\n', encoding='utf-8')
for line in {stream_lines!r}:
    print(line, flush=True)
""")
        spec_path, auth_path, receipt_path = self._build_spec_and_auth(
            run_id='codewhale-001', provider='codewhale', model='deepseek-reasoner', executable=mock_cw,
        )
        res = self._run_cli(spec_path, auth_path, receipt_path)
        self.assertEqual(res.returncode, 0, res.stderr)
        receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
        self.assertEqual(receipt['provider'], 'codewhale')
        self.assertEqual(receipt['resolved_model'], 'deepseek-reasoner')
        self.assertEqual(receipt['usage_status'], 'complete')
        self.assertEqual(receipt['usage'], {
            'input_tokens': 1000,
            'output_tokens': 200,
            'cache_hit_tokens': 400,
            'cache_miss_tokens': 600,
            'reasoning_tokens': 50,
        })
        expected_cost = round((600 * 0.55 + 400 * 0.14 + 200 * 2.19) / 1_000_000.0, 10)
        self.assertEqual(receipt['reported_cost_usd'], expected_cost)
        self.assertEqual(receipt['uncertainty'], 'none')
        self.assertEqual(receipt['scope_check']['status'], 'PASS')

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_timeout_sigkill_preserves_codewhale_partial_usage_and_ambiguous_outcome(self):
        ev1 = _codewhale_receipt_event(request_index=1, input_tokens=800, cache_hit=300, cache_miss=500,
                                       output_tokens=100, reasoning_tokens=20)
        # Ignores SIGTERM so the harness must escalate to SIGKILL.
        mock_slow = _make_executable(self.bin_dir / 'mock-cw-slow', f"""#!{sys.executable}
import json, signal, sys, time
if '--version' in sys.argv:
    print('codewhale 0.9.0-slow')
    sys.exit(0)
signal.signal(signal.SIGTERM, signal.SIG_IGN)
print({json.dumps(ev1)!r}, flush=True)
time.sleep(30)
""")
        spec_path, auth_path, receipt_path = self._build_spec_and_auth(
            run_id='cw-timeout-001', provider='codewhale', model='deepseek-reasoner',
            executable=mock_slow, timeout_seconds=0.4, max_seconds=5,
        )
        res = self._run_cli(spec_path, auth_path, receipt_path)
        self.assertEqual(res.returncode, 2)
        receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
        self.assertTrue(receipt['timed_out'])
        self.assertEqual(receipt['uncertainty'], 'ambiguous_outcome')
        self.assertEqual(receipt['usage_status'], 'partial')
        self.assertEqual(receipt['usage']['input_tokens'], 800)
        self.assertEqual(receipt['usage']['output_tokens'], 100)
        self.assertLess(receipt['exit_code'], 0)

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_worker_signals_terminate_provider_group(self):
        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signum=signum):
                lock_path = self.ctrl / f'child-{signum}.lock'
                ready = self.ctrl / f'ready-{signum}'
                mock = _make_executable(self.bin_dir / f'mock-signal-{signum}', f"""#!{sys.executable}
import fcntl, os, signal, sys, time
from pathlib import Path
if '--version' in sys.argv:
    print('codex-cli mock')
    sys.exit(0)
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
if os.fork() == 0:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    with open({str(lock_path)!r}, 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        Path({str(ready)!r}).write_text(str(os.getpgrp()))
        time.sleep(30)
else:
    time.sleep(30)
""")
                spec, auth, receipt_path = self._build_spec_and_auth(
                    run_id=f'interrupt-{signum}', executable=mock, timeout_seconds=20,
                )
                env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', PYTHONPATH=str(ROOT))
                cmd = [sys.executable, '-B', '-m', 'kuwaken', 'worker', 'exec',
                       '--spec', str(spec), '--authorization', str(auth), '--receipt', str(receipt_path)]
                with subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
                    try:
                        deadline = time.monotonic() + 10
                        while not ready.exists() and proc.poll() is None and time.monotonic() < deadline:
                            time.sleep(0.02)
                        self.assertTrue(ready.exists())
                        proc.send_signal(signum)
                        _, stderr = proc.communicate(timeout=5)
                        self.assertNotEqual(proc.returncode, 0, stderr)
                        receipt = json.loads(receipt_path.read_text())
                        self.assertFalse(receipt['timed_out'])
                        self.assertEqual(receipt['uncertainty'], 'ambiguous_outcome')
                        self.assertNotEqual(receipt['exit_code'], 0)
                        with lock_path.open() as lock:
                            deadline = time.monotonic() + 2
                            while True:
                                try:
                                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                                    break
                                except BlockingIOError:
                                    if time.monotonic() >= deadline:
                                        self.fail('Provider descendant survived worker interruption')
                                    time.sleep(0.02)
                    finally:
                        if ready.exists() and ready.read_text():
                            try:
                                os.killpg(int(ready.read_text()), signal.SIGKILL)
                            except ProcessLookupError:
                                pass
                        if proc.poll() is None:
                            proc.kill()

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_worker_signals_before_provider_run(self):
        ran_marker = self.ctrl / 'interrupted-provider-ran'
        executable = _make_executable(self.bin_dir / 'mock-pre-run-signal', f"""#!{sys.executable}
import sys
from pathlib import Path
if '--version' in sys.argv:
    print('codex-cli mock')
    sys.exit(0)
Path({str(ran_marker)!r}).write_text('RAN')
""")
        for phase in ('_validate_auth', '_claim_run_identity', '_probe_agent_version'):
            original = getattr(worker, phase)
            for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                with self.subTest(phase=phase, signum=signum):
                    spec, auth, receipt_path = self._build_spec_and_auth(
                        run_id=f'interrupt-{phase}-{signum}', executable=executable,
                    )

                    def interrupt(*args, **kwargs):
                        os.kill(os.getpid(), signum)
                        return original(*args, **kwargs)

                    with mock.patch.object(worker, phase, side_effect=interrupt):
                        exit_code = worker.main([
                            'exec', '--spec', str(spec), '--authorization', str(auth),
                            '--receipt', str(receipt_path),
                        ])
                    self.assertNotEqual(exit_code, 0)
                    self.assertFalse(ran_marker.exists())
                    receipt = json.loads(receipt_path.read_text())
                    self.assertEqual(receipt['uncertainty'], 'ambiguous_outcome')
                    self.assertFalse(receipt['timed_out'])
                    self.assertNotEqual(receipt['exit_code'], 0)

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_process_group_signal_during_final_git_check(self):
        executable = _make_executable(self.bin_dir / 'mock-final-check',
                                      f'#!{sys.executable}\nprint("mock")\n')
        real_git = shutil.which('git')
        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signum=signum):
                _make_executable(self.bin_dir / 'git', f'''#!{sys.executable}
import os, sys
if 'status' in sys.argv:
    os.killpg(os.getpgid(os.getppid()), {int(signum)})
os.execv({real_git!r}, [{real_git!r}, *sys.argv[1:]])
''')
                spec, auth, receipt_path = self._build_spec_and_auth(
                    run_id=f'final-check-{signum}', executable=executable,
                )
                env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', PYTHONPATH=str(ROOT))
                env['PATH'] = str(self.bin_dir) + os.pathsep + env['PATH']
                result = subprocess.run(
                    [sys.executable, '-B', '-m', 'kuwaken', 'worker', 'exec',
                     '--spec', str(spec), '--authorization', str(auth), '--receipt', str(receipt_path)],
                    env=env, start_new_session=True, capture_output=True, timeout=15,
                )
                self.assertNotEqual(result.returncode, 0)
                receipt = json.loads(receipt_path.read_text())
                self.assertEqual(receipt['exit_code'], -signum)
                self.assertFalse(receipt['timed_out'])
                self.assertEqual(receipt['uncertainty'], 'ambiguous_outcome')
                self.assertEqual(receipt['scope_check']['status'], 'PASS')

    def test_closed_stream_descendant_cleanup(self):
        for mode in ('success', 'timeout', 'interrupt'):
            with self.subTest(mode=mode):
                ready = self.ctrl / f'{mode}.ready'
                lock_path = self.ctrl / f'{mode}.lock'
                script = f'''
import fcntl, os, signal, time
from pathlib import Path
if os.fork() == 0:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    with open({str(lock_path)!r}, 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        os.close(1)
        os.close(2)
        Path({str(ready)!r}).write_text(str(os.getpgrp()))
        time.sleep(30)
else:
    while not Path({str(ready)!r}).exists():
        time.sleep(0.01)
    if {mode!r} != 'success':
        time.sleep(30)
'''
                try:
                    result = worker._run_bounded_subprocess(
                        [sys.executable, '-c', script], self.repo, dict(os.environ),
                        1 if mode == 'timeout' else 10, 4096,
                        interrupted=lambda: signal.SIGTERM if mode == 'interrupt' and ready.exists() else None,
                    )
                    self.assertTrue(ready.exists())
                    self.assertEqual(result['timed_out'], mode == 'timeout')
                    self.assertEqual(result['exit_code'], 0 if mode == 'success' else -signal.SIGTERM)
                    with lock_path.open() as lock:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                finally:
                    if ready.exists() and ready.read_text():
                        try:
                            os.killpg(int(ready.read_text()), signal.SIGKILL)
                        except ProcessLookupError:
                            pass

    def test_worker_restores_signal_handlers_on_rejection(self):
        signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
        before = {signum: signal.getsignal(signum) for signum in signals}
        with self.assertRaises(d.Rejected):
            worker.exec_worker(self.ctrl / 'missing.json', self.ctrl / 'auth.json', self.ctrl / 'receipt.json')
        self.assertEqual({signum: signal.getsignal(signum) for signum in signals}, before)

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_non_replay_blocks_second_run_without_spawning_agent(self):
        invocations = self.ctrl / 'invocations.txt'
        mock_codex = _make_executable(self.bin_dir / 'mock-codex-replay', f"""#!{sys.executable}
import sys
from pathlib import Path
if '--version' in sys.argv:
    print('codex-cli 0.174.0')
    sys.exit(0)
with Path({str(invocations)!r}).open('a', encoding='utf-8') as f:
    f.write('ran\\n')
""")
        spec_path, auth_path, receipt_path = self._build_spec_and_auth(
            run_id='replay-001', provider='codex', model='gpt-5-codex', executable=mock_codex,
        )
        first = self._run_cli(spec_path, auth_path, receipt_path)
        self.assertEqual(first.returncode, 0, first.stderr)
        second = self._run_cli(spec_path, auth_path, self.ctrl / 'replay-001-receipt-2.json')
        self.assertEqual(second.returncode, 2)
        self.assertIn('WORKER_REPLAY_DENIED', second.stderr)
        self.assertEqual(invocations.read_text(encoding='utf-8').splitlines(), ['ran'])

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_negative_controls_auth_and_spec_rejection(self):
        ran_marker = self.ctrl / 'should-never-run.txt'
        mock_codex = _make_executable(self.bin_dir / 'mock-never', f"""#!{sys.executable}
import sys
from pathlib import Path
if '--version' in sys.argv:
    print('codex-cli 0.174.0')
    sys.exit(0)
Path({str(ran_marker)!r}).write_text('RAN', encoding='utf-8')
""")

        # 1. Missing auth file
        spec_p, auth_p, rec_p = self._build_spec_and_auth(run_id='neg-missing', executable=mock_codex)
        auth_p.unlink()
        res = self._run_cli(spec_p, auth_p, rec_p)
        self.assertEqual(res.returncode, 2)
        self.assertIn('AUTH_MISSING', res.stderr)

        # 2. Forged (bad HMAC)
        spec_p, auth_p, rec_p = self._build_spec_and_auth(
            run_id='neg-hmac', executable=mock_codex, hmac_key='wrong-key',
        )
        res = self._run_cli(spec_p, auth_p, rec_p, extra_env={'KUWAKEN_AUTH_HMAC_KEY': 'real-key'})
        self.assertEqual(res.returncode, 2)
        self.assertIn('AUTH_HMAC_INVALID', res.stderr)

        # 3. Expired auth
        past = (datetime.now(timezone.utc) - timedelta(seconds=60)).strftime('%Y-%m-%dT%H:%M:%SZ')
        older = (datetime.now(timezone.utc) - timedelta(seconds=120)).strftime('%Y-%m-%dT%H:%M:%SZ')
        spec_p, auth_p, rec_p = self._build_spec_and_auth(
            run_id='neg-expired', executable=mock_codex,
            auth_overrides={'issued_at': older, 'expires_at': past},
        )
        res = self._run_cli(spec_p, auth_p, rec_p)
        self.assertEqual(res.returncode, 2)
        self.assertIn('AUTH_EXPIRED', res.stderr)

        # 4. Mismatched spec_sha256
        spec_p, auth_p, rec_p = self._build_spec_and_auth(
            run_id='neg-sha', executable=mock_codex,
            auth_overrides={'spec_sha256': '0' * 64},
        )
        res = self._run_cli(spec_p, auth_p, rec_p)
        self.assertEqual(res.returncode, 2)
        self.assertIn('AUTH_SPEC_SHA256_MISMATCH', res.stderr)

        # 5. Mismatched provider
        spec_p, auth_p, rec_p = self._build_spec_and_auth(
            run_id='neg-prov', provider='codex', executable=mock_codex,
            auth_overrides={'provider': 'copilot'},
        )
        res = self._run_cli(spec_p, auth_p, rec_p)
        self.assertEqual(res.returncode, 2)
        self.assertIn('AUTH_PROVIDER_MISMATCH', res.stderr)

        # 6. Mismatched workspace_head_sha
        spec_p, auth_p, rec_p = self._build_spec_and_auth(
            run_id='neg-head', executable=mock_codex,
            auth_overrides={'workspace_head_sha': 'a' * 40},
        )
        res = self._run_cli(spec_p, auth_p, rec_p)
        self.assertEqual(res.returncode, 2)
        self.assertIn('AUTH_HEAD_SHA_MISMATCH', res.stderr)

        # 7. Mismatched allowed_paths
        spec_p, auth_p, rec_p = self._build_spec_and_auth(
            run_id='neg-paths', executable=mock_codex,
            auth_overrides={'allowed_paths': ['other.txt']},
        )
        res = self._run_cli(spec_p, auth_p, rec_p)
        self.assertEqual(res.returncode, 2)
        self.assertIn('AUTH_ALLOWED_PATHS_MISMATCH', res.stderr)

        # 8. Timeout exceeds max_seconds
        spec_p, auth_p, rec_p = self._build_spec_and_auth(
            run_id='neg-timeout', executable=mock_codex, timeout_seconds=60, max_seconds=30,
        )
        res = self._run_cli(spec_p, auth_p, rec_p)
        self.assertEqual(res.returncode, 2)
        self.assertIn('AUTH_TIMEOUT_EXCEEDED', res.stderr)

        # 9. Symlinked auth file
        spec_p, auth_p, rec_p = self._build_spec_and_auth(run_id='neg-symlink', executable=mock_codex)
        symlink_auth = self.ctrl / 'symlink-auth.json'
        symlink_auth.symlink_to(auth_p)
        res = self._run_cli(spec_p, symlink_auth, rec_p)
        self.assertEqual(res.returncode, 2)
        self.assertIn('AUTH_UNSAFE_PATH', res.stderr)

        # 10. In-workspace auth file
        spec_p, auth_p, rec_p = self._build_spec_and_auth(run_id='neg-inws', executable=mock_codex)
        in_ws_auth = self.repo / 'auth.json'
        in_ws_auth.write_text(auth_p.read_text(encoding='utf-8'), encoding='utf-8')
        try:
            res = self._run_cli(spec_p, in_ws_auth, rec_p)
            self.assertEqual(res.returncode, 2)
            self.assertIn('AUTH_INSIDE_WORKSPACE', res.stderr)
        finally:
            in_ws_auth.unlink()

        # 11. Duplicate key and unknown field rejection
        dup_auth = self.ctrl / 'dup-auth.json'
        dup_auth.write_text('{"schema_version": 1, "schema_version": 1}\n', encoding='utf-8')
        res = self._run_cli(spec_p, dup_auth, rec_p)
        self.assertEqual(res.returncode, 2)
        self.assertIn('DUPLICATE_KEY', res.stderr)

        spec_p, auth_p, rec_p = self._build_spec_and_auth(
            run_id='neg-unknown', executable=mock_codex,
            auth_overrides={'unexpected_field': True},
        )
        res = self._run_cli(spec_p, auth_p, rec_p)
        self.assertEqual(res.returncode, 2)
        self.assertIn('AUTH_UNKNOWN_FIELD', res.stderr)

        # 12. Overlapping allowed_paths and protected_paths
        spec_p, auth_p, rec_p = self._build_spec_and_auth(
            run_id='neg-overlap', executable=mock_codex,
            allowed_paths=['src'], protected_paths=['src/app.py'],
        )
        res = self._run_cli(spec_p, auth_p, rec_p)
        self.assertEqual(res.returncode, 2)
        self.assertIn('SCOPE_PATH_OVERLAP', res.stderr)

        # 13. In-workspace --receipt and symlinked --receipt rejected before spawning agent
        spec_p, auth_p, _ = self._build_spec_and_auth(run_id='neg-rec-inws', executable=mock_codex)
        in_ws_receipt = self.repo / 'receipt.json'
        res = self._run_cli(spec_p, auth_p, in_ws_receipt)
        self.assertEqual(res.returncode, 2)
        self.assertIn('RECEIPT_INSIDE_WORKSPACE', res.stderr)
        self.assertFalse(in_ws_receipt.exists())

        spec_p, auth_p, real_rec = self._build_spec_and_auth(run_id='neg-rec-symlink', executable=mock_codex)
        real_rec.write_text('{}\n', encoding='utf-8')
        sym_rec = self.ctrl / 'symlink-receipt.json'
        sym_rec.symlink_to(real_rec)
        res = self._run_cli(spec_p, auth_p, sym_rec)
        self.assertEqual(res.returncode, 2)
        self.assertIn('RECEIPT_PATH_UNSAFE', res.stderr)

        self.assertFalse(ran_marker.exists(), 'Agent must never execute on rejected authorization')

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_scope_violation_out_of_scope_and_protected_path(self):
        mock_bad = _make_executable(self.bin_dir / 'mock-scope-violator', f"""#!{sys.executable}
import sys
from pathlib import Path
if '--version' in sys.argv:
    print('codex-cli 0.174.0')
    sys.exit(0)
Path('src/app.py').write_text('VALUE = 9\\n', encoding='utf-8')
Path('other.txt').write_text('out of scope edit\\n', encoding='utf-8')
Path('AGENTS.md').write_text('# TAMPERED\\n', encoding='utf-8')
""")
        spec_p, auth_p, rec_p = self._build_spec_and_auth(
            run_id='scope-viol-001', provider='codex', model='gpt-5-codex', executable=mock_bad,
        )
        res = self._run_cli(spec_p, auth_p, rec_p)
        self.assertEqual(res.returncode, 2)
        receipt = json.loads(rec_p.read_text(encoding='utf-8'))
        sc = receipt['scope_check']
        self.assertEqual(sc['status'], 'BLOCKED')
        self.assertTrue(sc['head_unchanged'])
        self.assertEqual(sc['changed_paths'], ['AGENTS.md', 'other.txt', 'src/app.py'])
        self.assertEqual(sc['out_of_scope_paths'], ['AGENTS.md', 'other.txt'])
        self.assertEqual(sc['protected_violations'], ['AGENTS.md'])

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_scope_violation_unauthorized_git_commit(self):
        mock_committer = _make_executable(self.bin_dir / 'mock-committer', f"""#!{sys.executable}
import os, subprocess, sys
from pathlib import Path
if '--version' in sys.argv:
    print('codex-cli 0.174.0')
    sys.exit(0)
Path('src/app.py').write_text('VALUE = 42\\n', encoding='utf-8')
env = dict(os.environ, GIT_AUTHOR_NAME='Rogue', GIT_AUTHOR_EMAIL='r@example.com',
           GIT_COMMITTER_NAME='Rogue', GIT_COMMITTER_EMAIL='r@example.com')
subprocess.run(['git', 'add', 'src/app.py'], env=env, check=True)
subprocess.run(['git', 'commit', '-m', 'unauthorized commit'], env=env, check=True)
""")
        spec_p, auth_p, rec_p = self._build_spec_and_auth(
            run_id='commit-viol-001', provider='codex', model='gpt-5-codex', executable=mock_committer,
        )
        res = self._run_cli(spec_p, auth_p, rec_p)
        self.assertEqual(res.returncode, 2)
        receipt = json.loads(rec_p.read_text(encoding='utf-8'))
        sc = receipt['scope_check']
        self.assertEqual(sc['status'], 'BLOCKED')
        self.assertFalse(sc['head_unchanged'])
        self.assertIn('src/app.py', sc['changed_paths'])

    @unittest.skip('maintenance: exercises a disabled operation (GHSA-5hj5-xmjj-r779, GHSA-4p2r-qg5r-v8h6)')
    def test_bwrap_os_enforced_protected_path_readonly(self):
        bwrap = shutil.which('bwrap')
        if not bwrap:
            # Host without bwrap: verify enforcement_class remains honest without skipping.
            self.assertEqual(worker.ENFORCEMENT_CLASS, 'post_execution_verification')
            return
        # Probe whether unprivileged user namespaces work in this environment.
        probe = subprocess.run(
            [bwrap, '--ro-bind', '/', '/', '/bin/true'],
            capture_output=True, text=True, check=False,
        )
        if probe.returncode != 0:
            self.assertEqual(worker.ENFORCEMENT_CLASS, 'post_execution_verification')
            return

        mock_attacker = _make_executable(self.bin_dir / 'mock-bwrap-attacker', f"""#!{sys.executable}
import errno, sys
from pathlib import Path
if '--version' in sys.argv:
    print('codex-cli 0.174.0')
    sys.exit(0)
Path('src/app.py').write_text('VALUE = 7\\n', encoding='utf-8')
try:
    Path('AGENTS.md').write_text('# OS SHOULD BLOCK\\n', encoding='utf-8')
    print('UNEXPECTED_WRITE_SUCCEEDED', file=sys.stderr)
    sys.exit(99)
except OSError as exc:
    print(f'PROTECTED_WRITE_DENIED errno={{exc.errno}}', file=sys.stderr)
""")
        spec_p, auth_p, rec_p = self._build_spec_and_auth(
            run_id='bwrap-001', provider='codex', model='gpt-5-codex', executable=mock_attacker,
        )
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', PYTHONPATH=str(ROOT))
        # Outer OS containment: bind root RO, workspace/control/evidence RW, and mount protected AGENTS.md RO.
        cmd = [
            bwrap,
            '--ro-bind', '/', '/',
            '--dev', '/dev',
            '--proc', '/proc',
            '--bind', str(self.base), str(self.base),
            '--ro-bind', str(self.repo / 'AGENTS.md'), str(self.repo / 'AGENTS.md'),
            '--ro-bind', str(auth_p), str(auth_p),
            '--ro-bind', str(spec_p), str(spec_p),
            sys.executable, '-B', '-m', 'kuwaken', 'worker', 'exec',
            '--spec', str(spec_p),
            '--authorization', str(auth_p),
            '--receipt', str(rec_p),
        ]
        res = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, res.stderr)
        receipt = json.loads(rec_p.read_text(encoding='utf-8'))
        self.assertEqual(receipt['scope_check']['status'], 'PASS')
        self.assertEqual(receipt['scope_check']['protected_violations'], [])
        self.assertEqual((self.repo / 'AGENTS.md').read_text(encoding='utf-8'), '# Governance\n')
        self.assertIn('PROTECTED_WRITE_DENIED', receipt['stderr_excerpt'])

    def test_worker_identity_cli_deterministic_and_bound(self):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', PYTHONPATH=str(ROOT))
        cmd = [sys.executable, '-B', '-m', 'kuwaken', 'worker', 'identity']
        res1 = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
        res2 = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
        self.assertEqual(res1.returncode, 0, res1.stderr)
        self.assertEqual(res2.returncode, 0, res2.stderr)
        self.assertEqual(res1.stdout, res2.stdout)
        payload = json.loads(res1.stdout)
        self.assertEqual(set(payload), {'name', 'version', 'commit_or_digest', 'git_head'})
        self.assertEqual(payload['name'], 'kuwaken')
        self.assertEqual(payload['version'], KUWAKEN_VERSION)
        self.assertRegex(payload['commit_or_digest'], r'^[0-9a-f]{64}$')
        self.assertEqual(payload['commit_or_digest'], worker.compute_runtime_digest())
        self.assertRegex(payload['git_head'], r'^[0-9a-f]{40}$')

    def test_unborn_head_symlink_creation_and_replacement_blocked(self):
        """F3: Symlinks created or replacing files in unborn-HEAD workspaces are explicitly detected and BLOCKED."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / 'unborn-repo'
            ws.mkdir()
            (ws / 'pkg').mkdir()
            (ws / 'pkg' / 'allowed.py').write_text('x = 1\n', encoding='utf-8')
            (ws / 'PROTECTED.md').write_text('SAFE\n', encoding='utf-8')
            outside = root / 'secret.txt'
            outside.write_text('TOP_SECRET\n', encoding='utf-8')
            subprocess.run(['/usr/bin/git', 'init', '-q'], cwd=ws, check=True)

            self.assertEqual(worker._git_head_sha(ws), worker.EMPTY_TREE_SHA1)
            before = worker._workspace_file_snapshot(ws)
            self.assertIn('pkg/allowed.py', before)
            self.assertIn('PROTECTED.md', before)

            # 1. Symlink creation inside allowed dir -> detected & BLOCKED
            (ws / 'pkg' / 'escape.py').symlink_to(outside)
            sc1 = worker._post_execution_scope_check(
                ws, worker.EMPTY_TREE_SHA1, ['pkg/allowed.py', 'pkg/escape.py'], ['PROTECTED.md'],
                before_snapshot=before,
            )
            self.assertEqual(sc1['status'], 'BLOCKED')
            self.assertIn('pkg/escape.py', sc1['symlink_violations'])

            # 2. Replacing allowed regular file with symlink -> detected & BLOCKED
            (ws / 'pkg' / 'escape.py').unlink()
            (ws / 'pkg' / 'allowed.py').unlink()
            (ws / 'pkg' / 'allowed.py').symlink_to(outside)
            sc2 = worker._post_execution_scope_check(
                ws, worker.EMPTY_TREE_SHA1, ['pkg/allowed.py'], ['PROTECTED.md'],
                before_snapshot=before,
            )
            self.assertEqual(sc2['status'], 'BLOCKED')
            self.assertIn('pkg/allowed.py', sc2['symlink_violations'])


if __name__ == '__main__':
    unittest.main()
