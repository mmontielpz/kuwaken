"""A stdio MCP adapter for Claude Code. Fixture use only in this increment: nothing installs or starts it.

The two recording tools carry the metadata Claude Code documents as requiring a user interaction. This adapter cannot
verify that a prompt was shown or what it displayed: a process that speaks JSON-RPC to this server directly is not
stopped, and client identity is forgeable. Nothing here proves a human approved; the backend is POLICY_ONLY and
distinct from the trusted terminal. The handlers record only a proposal that is byte-identical to what they derive
again themselves, shortly after it was made. They never merge, push or deliver."""
import contextlib
import json
import sys

from . import delivery as d
from . import mission_run as run
from . import safety

FIXTURE = run.FIXTURE
NOTE = ('claude-native, POLICY_ONLY: intended to be mediated by a Claude Code permission prompt, which this tool '
        'cannot verify; not proof of human approval, and not the trusted terminal.')


def _facts(a):
    for key, kind in (('repo', str), ('mission_dir', str), ('mission_text', str), ('allow', list), ('check', list)):
        d.require(isinstance(a.get(key), kind), 'USAGE')
    d.require(all(type(a.get(k, 1)) is int for k in ('hours', 'attempts')), 'USAGE')
    return a['repo'], a['mission_dir'], a['mission_text'], a['allow'], a['check']


def _gate1(a, proposed):
    repo, directory, text, allowed, checks = _facts(a)
    return run.grant_native(repo, directory, text, allowed, checks, base=a.get('base'), hours=a.get('hours', 72),
                            attempts=a.get('attempts', 1), proposed=proposed)


def _gate2(a, proposed):
    d.require(isinstance(a.get('repo'), str) and isinstance(a.get('mission_dir'), str)
              and type(a.get('retire', False)) is bool and type(a.get('hours', 24)) is int
              and all(isinstance(a.get(k, []), list) for k in ('security_check', 'trunk_security_check')), 'USAGE')
    return run.accept_native(a['repo'], a['mission_dir'], retire=a.get('retire', False), hours=a.get('hours', 24),
                             proposed=proposed, security_checks=a.get('security_check', []),
                             trunk_security_checks=a.get('trunk_security_check', []))


FACTS = {'repo': {'type': 'string'}, 'mission_dir': {'type': 'string'}, 'mission_text': {'type': 'string'},
         'allow': {'type': 'array', 'items': {'type': 'string'}}, 'check': {'type': 'array', 'items': {'type': 'string'}},
         'base': {'type': 'string'}, 'hours': {'type': 'integer'}, 'attempts': {'type': 'integer'}}
CLOSE = {'repo': {'type': 'string'}, 'mission_dir': {'type': 'string'}, 'retire': {'type': 'boolean'},
         'hours': {'type': 'integer'}, 'security_check': {'type': 'array', 'items': {'type': 'string'}},
         'trunk_security_check': {'type': 'array', 'items': {'type': 'string'}}}
# name -> (function, parameters, needs the permission prompt). Only the two prompted tools can record anything.
TOOLS = {
    'kuwaken_gate1_propose': (_gate1, FACTS, False, 'Derive the Gate 1 grant and show it. Writes nothing.'),
    'kuwaken_gate1_grant': (_gate1, dict(FACTS, proposal={'type': 'object'}), True,
                            'Record Gate 1 for delivery only (not acceptance) if the proposal is exactly what derives now.'),
    'kuwaken_gate2_propose': (_gate2, CLOSE, False, 'Derive the Gate 2 acceptance for the delivered candidate. Writes nothing.'),
    'kuwaken_gate2_accept': (_gate2, dict(CLOSE, proposal={'type': 'object'}), True,
                             'Record Gate 2 for the exact candidate if the proposal is exactly what derives now.'),
}


def listing():
    return [dict(name=name, description=text + ' ' + NOTE,
                 inputSchema=dict(type='object', properties=props,
                                  required=['repo', 'mission_dir'] + (['proposal'] if asking else [])),
                 **({'_meta': {'anthropic/requiresUserInteraction': True}} if asking else {}))
            for name, (_, props, asking, text) in TOOLS.items()]


def call(name, arguments):
    """One tool call: (text, is_error). Failures carry only a stable reason code."""
    try:
        d.require(name in TOOLS and isinstance(arguments, dict), 'USAGE')
        function, _, asking, _ = TOOLS[name]
        proposed = arguments.get('proposal') if asking else None
        d.require(not asking or isinstance(proposed, dict), 'USAGE')
        if asking and proposed.get('note') == NOTE:
            # Every reply carries NOTE beside the proposal, and a caller echoes the reply as it received it. Only that
            # exact text is set aside here; any other extra key or edited note still differs from the re-derivation.
            proposed = {key: value for key, value in proposed.items() if key != 'note'}
        with contextlib.redirect_stdout(sys.stderr):
            record = function(arguments, proposed)
        return json.dumps(dict(record, note=NOTE), sort_keys=True), False
    except d.Rejected as error:
        return json.dumps(dict(reasons=[str(error)])), True
    except Exception:  # noqa: BLE001  (a handler never leaks a traceback or half-written state into the reply)
        return json.dumps(dict(reasons=['INTERNAL_ERROR'])), True


def serve(lines, out):
    for line in lines:
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if not isinstance(m, dict) or m.get('id') is None:
            continue
        method, mid, params = m.get('method'), m['id'], m.get('params')
        if not isinstance(params, dict):
            params = {}
        if method == 'initialize':
            result = dict(protocolVersion=params.get('protocolVersion', '2025-06-18'), capabilities=dict(tools={}),
                          serverInfo=dict(name='kuwaken', version='0'))
        elif method == 'tools/list':
            result = dict(tools=listing())
        elif method == 'tools/call':
            text, failed = call(params.get('name'), params.get('arguments'))
            result = dict(content=[dict(type='text', text=text)], isError=failed)
        else:
            out.write(json.dumps(dict(jsonrpc='2.0', id=mid, error=dict(code=-32601, message='unsupported'))) + '\n')
            out.flush()
            continue
        out.write(json.dumps(dict(jsonrpc='2.0', id=mid, result=result)) + '\n')
        out.flush()


if __name__ == '__main__':
    safety.restrict_path(sys.argv[1:])
    serve(sys.stdin, sys.stdout)
