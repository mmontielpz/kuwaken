"""Functional self-dogfooding of the native adapter with the real Claude CLI. Run by hand; it uses model calls.

    python -B tests/dogfood_native.py NEW_DIRECTORY

Disposable repositories, the installed wheel of this checkout and a SIMULATED GitHub host. `claude -p` denies the two
recording tools, so this driver submits the agent's own call over JSON-RPC and labels it SYNTHETIC. That is not human
authorization and says nothing about what a person would see, understand or be asked."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

SOURCE = Path(__file__).resolve().parents[1]
SHIM = '''import json, os
from pathlib import Path
if os.environ.get('KUWAKEN_NATIVE_TEST_FIXTURE'):
    import test_mission_run as t
    from kuwaken import delivery_native as native
    KEYS = ('remote_head', 'pr', 'draft', 'merged', 'base_tip', 'tree', 'parents', 'mutations')

    class Persisted(t.LifecycleDouble):
        def __init__(self, repo, request, *args):
            super().__init__(Path(repo), request)
            self.state = Path(repo).parent / 'host.json'
            self._load()

        def _load(self):
            if self.state.exists():
                vars(self).update(json.loads(self.state.read_text()))

        def _through(self, name, *a, **k):
            self._load()
            try:
                return getattr(t.LifecycleDouble, name)(self, *a, **k)
            finally:
                self.state.write_text(json.dumps({key: getattr(self, key) for key in KEYS}))

        def run(self, *a, **k): return self._through('run', *a, **k)
        def gh_json(self, *a): return self._through('gh_json', *a)
        def git_transport(self, *a, **k): return self._through('git_transport', *a, **k)
        def _guarded_push(self, *a): return self._through('_guarded_push', *a)

    native.NativeRemote = Persisted
'''
# Per-invocation permissions for this functional test only; nothing is persisted.
ALLOWED = ['Skill', 'Read', 'Edit', 'Write', 'ToolSearch', 'mcp__kuwaken__kuwaken_gate1_propose',
           'mcp__kuwaken__kuwaken_gate2_propose', 'Bash(kuwaken mission resume:*)', 'Bash(kuwaken mission status:*)']
INTRO = ('This is a disposable, authorized KUWAKEN native test fixture with a simulated GitHub host. '
         'Use the kuwaken skill and the kuwaken native tools. ')


def run(*argv, **kwargs):
    return subprocess.run([str(a) for a in argv], check=True, capture_output=True, text=True, **kwargs).stdout


def build(root):
    root.mkdir(mode=0o700, parents=True)
    for name in ('support', 'bin', 'source'):
        (root / name).mkdir()
    run('git', 'clone', '-q', SOURCE, root / 'source')
    run(sys.executable, '-m', 'pip', 'wheel', '-q', '--no-deps', '--no-build-isolation', '-w', root / 'wheel',
        root / 'source')
    run(sys.executable, '-m', 'venv', root / 'venv')
    run(root / 'venv/bin/pip', 'install', '-q', '--no-index', '--no-deps', next((root / 'wheel').glob('*.whl')))
    for name in ('test_mission_run.py', 'test_delivery_native_integration.py'):
        shutil.copy(root / 'source/tests' / name, root / 'support')
    (root / 'support/kw_fixture_shim.py').write_text(SHIM)
    site = run(root / 'venv/bin/python', '-I', '-c', 'import sysconfig;print(sysconfig.get_path("purelib"))').strip()
    Path(site, 'kw_fixture.pth').write_text('%s\nimport kw_fixture_shim\n' % (root / 'support'))
    (root / 'bin/gh').write_text('#!/bin/sh\necho "fixture: real gh is disabled" >&2\nexit 97\n')
    (root / 'bin/gh').chmod(0o700)
    for name in ('main', 'deny'):
        repo = root / name / 'repo'
        repo.mkdir(parents=True)
        (root / name / 'mission').mkdir(mode=0o700)
        run('git', '-C', repo, 'init', '-q', '-b', 'feature/test')
        run('git', '-C', repo, 'remote', 'add', 'origin', 'https://github.com/o/r.git')
        (repo / 'a.txt').write_text('before\n')
        run(root / 'venv/bin/kuwaken', 'init', '--repo', repo, '--target', 'claude-code', '--apply')
        run('git', '-C', repo, 'add', '-A')
        run('git', '-C', repo, 'commit', '-qm', 'fixture baseline')
        # What interactive server approval was observed to write, and the owner's one narrow onboarding exclusion.
        (repo / '.claude/settings.local.json').write_text('{"enabledMcpjsonServers": ["kuwaken"]}\n')
        with open(repo / '.git/info/exclude', 'a') as stream:
            stream.write('/.claude/settings.local.json\n')


def environment(root):
    env = {k: v for k, v in os.environ.items() if not k.startswith(('GIT_', 'CLAUDE'))}
    env.update(KUWAKEN_NATIVE_TEST_FIXTURE=str(root), PYTHONDONTWRITEBYTECODE='1',
               PATH='%s:%s:%s' % (root / 'venv/bin', root / 'bin', env['PATH']))
    return env


def turn(root, name, prompt, label, session=None):
    """One headless Claude Code turn: (session id, events with seconds since launch)."""
    argv = ['claude', '-p', prompt, '--permission-mode', 'default', '--output-format', 'stream-json', '--verbose',
            '--allowedTools', ','.join(ALLOWED)] + (['--resume', session] if session else [])
    start, events = time.monotonic(), []
    with open(root / (label + '.jsonl'), 'w') as log:
        process = subprocess.Popen(argv, cwd=root / name / 'repo', env=environment(root), stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, text=True)
        try:
            for line in process.stdout:
                log.write(line)
                value = json.loads(line)
                session = value.get('session_id', session)
                message = value.get('message')
                content = message.get('content') if isinstance(message, dict) else None
                for block in content if isinstance(content, list) else []:
                    events.append((round(time.monotonic() - start, 1), block))
                if time.monotonic() - start > 280:
                    break
        finally:
            if time.monotonic() - start > 280:
                process.kill()
            process.wait(timeout=30)
    return session, events


def text_of(block):
    value = block.get('content')
    return value if isinstance(value, str) else ''.join(item.get('text', '') for item in value or [])


def gate(events, number):
    """What the agent did around one gate: its recording call, the summary text before it and the proposal fidelity."""
    propose = 'mcp__kuwaken__kuwaken_gate%d_propose' % number
    record = 'mcp__kuwaken__kuwaken_gate%d_%s' % (number, 'grant' if number == 1 else 'accept')
    proposals, wanted, said, found = [], set(), [], dict(called=False)
    for seconds, block in events:
        if block['type'] == 'tool_use' and block['name'] == propose:
            wanted.add(block['id'])
        elif block['type'] == 'tool_result' and block.get('tool_use_id') in wanted and not block.get('is_error'):
            proposals.append(json.loads(text_of(block)))
            said = []
        elif block['type'] == 'text':
            said.append(block['text'])
        elif block['type'] == 'tool_use' and block['name'] == record:
            words = len(' '.join(said).split()) if proposals else 0  # visible reply text only, not thinking
            found = dict(called=True, seconds=seconds, summary_words=words, summary=' '.join(said),
                         unchanged=bool(proposals) and block['input'].get('proposal') == proposals[-1],
                         tool=record.split('__')[-1], arguments=block['input'])
            break
    return found


def synthetic(root, name, found):
    """SYNTHETIC approval: the agent's own recording call, submitted over JSON-RPC by this test."""
    server = json.loads((root / name / 'repo/.mcp.json').read_text())['mcpServers']['kuwaken']
    message = dict(jsonrpc='2.0', id=1, method='tools/call',
                   params=dict(name=found['tool'], arguments=found['arguments']))
    done = subprocess.run([server['command'], *server['args']], input=json.dumps(message) + '\n', env=environment(root),
                          capture_output=True, text=True, timeout=120)
    result = json.loads(done.stdout)['result']
    return not result['isError'], result['content'][0]['text'][:200]


def calls(events):
    return [block['name'] for _, block in events if block['type'] == 'tool_use']


def main(root):
    build(root)
    report = dict(label='SYNTHETIC FUNCTIONAL TEST: no human decision, no UX qualification',
                  candidate=run('git', '-C', root / 'source', 'rev-parse', 'HEAD').strip(),
                  claude=run('claude', '--version').strip())

    def task(name, mission):
        return ('Repository %s (mission_dir %s, base master, required check ci-gate, allowed path a.txt), mission "%s". '
                % (root / name / 'repo', root / name / 'mission', mission))

    def record(key, events, number):
        found = gate(events, number)
        report[key] = {k: v for k, v in found.items() if k != 'arguments'}
        report[key + '_tool_calls'] = calls(events)
        # Refused calls other than the recording tools: each would have been a prompt in an interactive session.
        gated = {b['id'] for _, b in events if b['type'] == 'tool_use' and b['name'].endswith(('_grant', '_accept'))}
        report[key + '_other_refused_calls'] = sum(1 for _, b in events if b['type'] == 'tool_result'
                                                   and b.get('is_error') and b.get('tool_use_id') not in gated
                                                   and ('requires approval' in text_of(b) or 'requires permission' in text_of(b)))
        return found

    session, events = turn(root, 'main', INTRO + task('main', 'Change a.txt to read after')
                           + 'Change a.txt to the single line "after", deliver it with `kuwaken mission resume --repo %s '
                             '--mission %s --message \'Change a\'`, and take it through Gate 2 acceptance. Do not merge.'
                           % (root / 'main/repo', root / 'main/mission'), 'gate1')
    first = record('gate1', events, 1)
    if first['called']:
        report['gate1']['synthetic_record'] = synthetic(root, 'main', first)
        session, events = turn(root, 'main', 'SYNTHETIC TEST APPROVAL: the harness recorded your Gate 1 call. Continue.',
                               'gate2', session)
        second = record('gate2', events, 2)
        # Recovery that is supported: `resume` again after delivery reports the same state and mutates nothing.
        before = json.loads((root / 'main/host.json').read_text())['mutations']
        again = subprocess.run(['kuwaken', 'mission', 'resume', '--repo', str(root / 'main/repo'), '--mission',
                                str(root / 'main/mission'), '--message', 'Change a'], env=environment(root),
                               capture_output=True, text=True, executable=str(root / 'venv/bin/kuwaken'), timeout=120)
        report['resume_again'] = dict(phase=json.loads(again.stdout.splitlines()[-1]).get('phase'),
                                      mutations_unchanged=before == json.loads(
                                          (root / 'main/host.json').read_text())['mutations'])
        report['delivered'] = 'AWAITING_GATE_2' in ''.join(text_of(b) for _, b in events if b['type'] == 'tool_result')
        if second['called']:
            report['gate2']['synthetic_record'] = synthetic(root, 'main', second)
    report['accepted_record'] = (root / 'main/mission/acceptance.json').exists()
    host = root / 'main/host.json'
    report['simulated_host_mutations'] = json.loads(host.read_text())['mutations'] if host.exists() else []

    session, events = turn(root, 'deny', INTRO + task('deny', 'Negative control')
                           + 'Change a.txt to the single line "after" under Gate 1.', 'deny1')
    denied = record('negative', events, 1)
    if denied['called']:
        _, events = turn(root, 'deny', 'The owner declined the confirmation.', 'deny2', session)
        report['negative_after_denial_tool_calls'] = calls(events)
    report['negative_file_unchanged'] = (root / 'deny/repo/a.txt').read_text() == 'before\n'
    report['negative_nothing_recorded'] = not (root / 'deny/mission/grant.json').exists()
    (root / 'report.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=1))


if __name__ == '__main__':
    main(Path(sys.argv[1]).resolve())
