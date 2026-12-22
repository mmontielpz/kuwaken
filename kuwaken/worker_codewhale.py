"""CodeWhale exec-stream v1 parser and CLI argv builder for headless workers (stdlib only).

Adapted from SHIKI's CodeWhale exec-stream schema v1 accounting contract with zero
external or cross-repository dependencies. Totals come only from unique
`provider_request_receipt` events and are reconciled against terminal `metadata`.
"""

import json
import os

CODEWHALE_SCHEMA = 'codewhale.exec-stream'
CODEWHALE_SCHEMA_VERSION = 1


class CodeWhaleAccountingError(ValueError):
    """Raised when CodeWhale stream accounting is missing, ambiguous, duplicated, or truncated."""


def _nonneg_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _rate(value):
    if isinstance(value, bool):
        return None
    try:
        rate = float(value)
    except (TypeError, ValueError):
        return None
    if not (rate >= 0 and rate == rate and abs(rate) != float('inf')):
        return None
    return rate


def _receipt_pricing(route, expected_provider, expected_model):
    """Validate receipt route identity and USD pricing schedule; return per-million rates."""
    if route.get('provider') != expected_provider or route.get('provider_identity') != expected_provider:
        raise CodeWhaleAccountingError('receipt provider identity mismatch')
    if route.get('model') != expected_model:
        raise CodeWhaleAccountingError('receipt model mismatch')
    if route.get('billing_mode') != 'metered':
        raise CodeWhaleAccountingError('receipt billing mode is not metered; cost unknown')
    plp = route.get('provider_live_pricing')
    if not isinstance(plp, dict):
        raise CodeWhaleAccountingError('missing receipt pricing')
    if (plp.get('provider') != expected_provider or plp.get('provider_identity') != expected_provider
            or plp.get('wire_model') != expected_model):
        raise CodeWhaleAccountingError('receipt pricing identity mismatch')
    if plp.get('currency') != 'usd':
        raise CodeWhaleAccountingError('receipt pricing currency is not usd')
    rates = {}
    for key in ('input_per_million', 'output_per_million', 'cache_read_per_million', 'cache_write_per_million'):
        rate = _rate(plp.get(key))
        if rate is None:
            raise CodeWhaleAccountingError(f'invalid receipt pricing {key}')
        rates[key] = rate
    try:
        schedule = json.loads(plp.get('pricing_schedule', ''))
    except (TypeError, json.JSONDecodeError) as exc:
        raise CodeWhaleAccountingError('invalid pricing schedule') from exc
    matches = [
        entry for entry in schedule if isinstance(entry, dict)
        and entry.get('provider') == expected_provider
        and entry.get('wire_model_id') == expected_model
        and entry.get('currency') == 'usd'
    ] if isinstance(schedule, list) else []
    if len(matches) != 1:
        raise CodeWhaleAccountingError('pricing schedule lacks a unique usd entry for provider/model')
    entry = matches[0]
    for key in rates:
        if _rate(entry.get(key)) != rates[key]:
            raise CodeWhaleAccountingError(f'pricing schedule disagrees with receipt {key}')
    return {
        'input_per_million_usd': rates['input_per_million'],
        'output_per_million_usd': rates['output_per_million'],
        'cache_read_per_million_usd': rates['cache_read_per_million'],
        'cache_write_per_million_usd': rates['cache_write_per_million'],
    }


def parse_codewhale_stream(stdout, expected_provider, expected_model):
    """Parse CodeWhale exec-stream schema v1 receipts into validated accounting.

    Totals come only from unique `provider_request_receipt` events; `turn_usage` and
    terminal metadata aggregates are never summed. Terminal metadata is used only to
    reconcile receipts and confirm completion.
    """
    tokens = {
        'input_tokens': 0,
        'output_tokens': 0,
        'cache_hit_tokens': 0,
        'cache_miss_tokens': 0,
        'reasoning_tokens': 0,
    }
    request_ids = set()
    source_ids = set()
    request_indexes = set()
    receipts = 0
    transport_retries = 0
    transmission_outcomes = []
    pricing = None
    terminal = None
    done = False
    events = 0
    for line in stdout.splitlines():
        if not line.strip():
            continue
        if done:
            raise CodeWhaleAccountingError('event after terminal done')
        try:
            ev = json.loads(line)
        except json.JSONDecodeError as exc:
            raise CodeWhaleAccountingError('non-JSON or truncated stream line') from exc
        if (not isinstance(ev, dict) or ev.get('schema') != CODEWHALE_SCHEMA
                or ev.get('schema_version') != CODEWHALE_SCHEMA_VERSION):
            raise CodeWhaleAccountingError('unexpected stream schema or schema version')
        events += 1
        kind = ev.get('type')
        if kind == 'provider_request_receipt':
            r = ev.get('receipt')
            if not isinstance(r, dict):
                raise CodeWhaleAccountingError('malformed provider_request_receipt')
            rid = r.get('request_id')
            sid = r.get('source_id')
            idx = r.get('request_index')
            if not all(isinstance(x, str) and x for x in (rid, sid)) or not isinstance(idx, int) or isinstance(idx, bool):
                raise CodeWhaleAccountingError('ambiguous receipt identifiers')
            if rid in request_ids or sid in source_ids or idx in request_indexes:
                raise CodeWhaleAccountingError('duplicated provider request receipt')
            request_ids.add(rid)
            source_ids.add(sid)
            request_indexes.add(idx)
            if idx != receipts + 1:
                raise CodeWhaleAccountingError('non-contiguous request_index')
            if (r.get('primary') is not True or r.get('source_accounting') is not True
                    or r.get('accounting_error') is not None
                    or r.get('usage_reported') is not True
                    or r.get('coverage') != 'reported' or r.get('outcome') != 'completed'):
                raise CodeWhaleAccountingError('incomplete or ambiguous receipt accounting')
            if r.get('physical_requests_dropped') != 0 or r.get('wire_observations_dropped') != 0:
                raise CodeWhaleAccountingError('dropped receipt accounting records')
            physical = r.get('physical_requests')
            if not isinstance(physical, list) or not physical:
                raise CodeWhaleAccountingError('receipt has no physical request record')
            route = r.get('route')
            if not isinstance(route, dict):
                raise CodeWhaleAccountingError('receipt missing route')
            receipt_pricing = _receipt_pricing(route, expected_provider, expected_model)
            if pricing is None:
                pricing = receipt_pricing
            elif pricing != receipt_pricing:
                raise CodeWhaleAccountingError('receipt pricing changed within one run')
            observations = r.get('wire_observations')
            if not isinstance(observations, list) or not observations or any(
                not isinstance(w, dict) or w.get('provider_id') != expected_provider
                or w.get('wire_model') != expected_model for w in observations
            ):
                raise CodeWhaleAccountingError('wire observations missing or identity mismatch')
            usage = r.get('usage')
            if not isinstance(usage, dict):
                raise CodeWhaleAccountingError('receipt missing usage')
            values = {}
            for key, out_key in (
                ('input_tokens', 'input_tokens'),
                ('output_tokens', 'output_tokens'),
                ('prompt_cache_hit_tokens', 'cache_hit_tokens'),
                ('prompt_cache_miss_tokens', 'cache_miss_tokens'),
                ('reasoning_tokens', 'reasoning_tokens'),
            ):
                value = usage.get(key)
                if not _nonneg_int(value):
                    raise CodeWhaleAccountingError(f'invalid receipt usage {key}')
                values[out_key] = value
            if values['input_tokens'] != values['cache_hit_tokens'] + values['cache_miss_tokens']:
                raise CodeWhaleAccountingError('receipt cache accounting does not sum to input tokens')
            if values['reasoning_tokens'] > values['output_tokens']:
                raise CodeWhaleAccountingError('receipt reasoning tokens exceed output tokens')
            retries = r.get('transport_retries')
            if not _nonneg_int(retries):
                raise CodeWhaleAccountingError('invalid receipt transport_retries')
            transmission = r.get('transmission')
            if not isinstance(transmission, str) or not transmission:
                raise CodeWhaleAccountingError('receipt missing transmission outcome')
            transmission_outcomes.append(transmission)
            transport_retries += retries
            for key, value in values.items():
                tokens[key] += value
            receipts += 1
        elif kind == 'metadata':
            if terminal is not None:
                raise CodeWhaleAccountingError('duplicated terminal metadata')
            meta = ev.get('meta')
            if not isinstance(meta, dict) or meta.get('receipt_kind') != 'terminal':
                raise CodeWhaleAccountingError('malformed terminal metadata')
            terminal = meta
        elif kind == 'done':
            done = True
    if events == 0:
        raise CodeWhaleAccountingError('empty native stream')
    if receipts == 0:
        raise CodeWhaleAccountingError('no provider request receipts')
    if terminal is None:
        raise CodeWhaleAccountingError('missing terminal metadata')
    if not done:
        raise CodeWhaleAccountingError('stream lacks terminal done event (truncated)')
    if terminal.get('status') != 'completed' or terminal.get('usage_status') != 'complete':
        raise CodeWhaleAccountingError('terminal metadata does not report completion')
    if terminal.get('provider') != expected_provider or terminal.get('model') != expected_model:
        raise CodeWhaleAccountingError('terminal metadata provider/model mismatch')
    expected_totals = {
        'input_tokens': tokens['input_tokens'],
        'output_tokens': tokens['output_tokens'],
        'prompt_cache_hit_tokens': tokens['cache_hit_tokens'],
        'prompt_cache_miss_tokens': tokens['cache_miss_tokens'],
        'reasoning_tokens': tokens['reasoning_tokens'],
    }
    for key, value in expected_totals.items():
        if terminal.get(key) != value:
            raise CodeWhaleAccountingError(f'terminal metadata disagrees with receipts on {key}')
    if terminal.get('retry_count') != transport_retries:
        raise CodeWhaleAccountingError('terminal retry_count disagrees with receipt retries')
    max_out = terminal.get('codewhale_max_output_tokens')
    if max_out is not None and not _nonneg_int(max_out):
        raise CodeWhaleAccountingError('invalid reported max output tokens')
    return {
        'requests': receipts,
        'usage': tokens,
        'usage_scope': 'request',
        'pricing': pricing,
        'currency': 'usd',
        'transport_retries': transport_retries,
        'transmission_outcomes': transmission_outcomes,
        'reported_max_output_tokens': max_out,
        'reported_max_output_tokens_source': terminal.get('codewhale_max_output_tokens_source'),
        'terminal_status': terminal.get('status'),
        'stop_reason': terminal.get('stop_reason'),
    }


def parse_codewhale_partial_stream(stdout, expected_provider, expected_model):
    """Best-effort extraction of completed provider_request_receipts from an interrupted stream.

    Does NOT establish final/complete billing; used strictly to preserve already-completed
    turn usage for forensic accounting alongside fail-closed uncertain_usage handling.
    """
    if not isinstance(stdout, str) or not stdout.strip():
        return None
    tokens = {
        'input_tokens': 0,
        'output_tokens': 0,
        'cache_hit_tokens': 0,
        'cache_miss_tokens': 0,
        'reasoning_tokens': 0,
    }
    request_ids = set()
    source_ids = set()
    request_indexes = set()
    receipts = 0
    transport_retries = 0
    transmission_outcomes = []
    pricing = None
    for line in stdout.splitlines():
        if not line.strip():
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            break
        if (not isinstance(ev, dict) or ev.get('schema') != CODEWHALE_SCHEMA
                or ev.get('schema_version') != CODEWHALE_SCHEMA_VERSION):
            break
        if ev.get('type') != 'provider_request_receipt':
            continue
        r = ev.get('receipt')
        if not isinstance(r, dict):
            break
        rid, sid, idx = r.get('request_id'), r.get('source_id'), r.get('request_index')
        if (not all(isinstance(x, str) and x for x in (rid, sid))
                or not isinstance(idx, int) or isinstance(idx, bool)
                or rid in request_ids or sid in source_ids or idx in request_indexes
                or idx != receipts + 1):
            break
        if (r.get('primary') is not True or r.get('source_accounting') is not True
                or r.get('accounting_error') is not None or r.get('usage_reported') is not True
                or r.get('coverage') != 'reported' or r.get('outcome') != 'completed'):
            break
        route = r.get('route')
        if not isinstance(route, dict):
            break
        try:
            receipt_pricing = _receipt_pricing(route, expected_provider, expected_model)
        except CodeWhaleAccountingError:
            break
        if pricing is None:
            pricing = receipt_pricing
        elif pricing != receipt_pricing:
            break
        usage = r.get('usage')
        if not isinstance(usage, dict):
            break
        values = {}
        ok = True
        for key, out_key in (
            ('input_tokens', 'input_tokens'),
            ('output_tokens', 'output_tokens'),
            ('prompt_cache_hit_tokens', 'cache_hit_tokens'),
            ('prompt_cache_miss_tokens', 'cache_miss_tokens'),
            ('reasoning_tokens', 'reasoning_tokens'),
        ):
            value = usage.get(key)
            if not _nonneg_int(value):
                ok = False
                break
            values[out_key] = value
        if (not ok or values['input_tokens'] != values['cache_hit_tokens'] + values['cache_miss_tokens']
                or values['reasoning_tokens'] > values['output_tokens']):
            break
        retries = r.get('transport_retries')
        if not _nonneg_int(retries):
            break
        transmission = r.get('transmission')
        request_ids.add(rid)
        source_ids.add(sid)
        request_indexes.add(idx)
        for key, value in values.items():
            tokens[key] += value
        transport_retries += retries
        if isinstance(transmission, str) and transmission:
            transmission_outcomes.append(transmission)
        receipts += 1
    if receipts == 0:
        return None
    return {
        'complete': False,
        'requests': receipts,
        'usage': tokens,
        'pricing': pricing,
        'currency': 'usd',
        'transport_retries': transport_retries,
        'transmission_outcomes': transmission_outcomes,
        'unsettled_in_flight_turn': True,
    }


def compute_codewhale_cost_usd(usage, pricing):
    """Compute metered USD cost from validated CodeWhale usage and pricing, or None if unavailable."""
    if not isinstance(usage, dict) or not isinstance(pricing, dict):
        return None
    try:
        cache_miss = usage['cache_miss_tokens']
        cache_hit = usage['cache_hit_tokens']
        output_tokens = usage['output_tokens']
        input_rate = pricing['input_per_million_usd']
        cache_read_rate = pricing['cache_read_per_million_usd']
        output_rate = pricing['output_per_million_usd']
    except KeyError:
        return None
    if not all(_nonneg_int(v) for v in (cache_miss, cache_hit, output_tokens)):
        return None
    if any(_rate(r) is None for r in (input_rate, cache_read_rate, output_rate)):
        return None
    cost = (
        cache_miss * input_rate
        + cache_hit * cache_read_rate
        + output_tokens * output_rate
    ) / 1_000_000.0
    return round(cost, 10)


def build_codewhale_argv(model, prompt, provider='deepseek', executable=None):
    """Build deterministic CodeWhale headless CLI argv."""
    exe = executable or os.environ.get('KUWAKEN_CODEWHALE_BIN') or 'codewhale'
    return [
        exe,
        '--provider',
        provider,
        '--model',
        model,
        '--output-format',
        'stream-json',
        '--file-tools-only',
        '--auto-approve',
        '-p',
        prompt,
    ]
