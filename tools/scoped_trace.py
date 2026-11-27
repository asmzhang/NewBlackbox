"""Shared source assembly for the same Gum scoped Trace in fixtures and startup profiles."""
import json
from pathlib import Path


def runtime_source():
    scripts = Path(__file__).parent / 'scripts'
    sink = (scripts / 'scoped-trace-sink.c').read_text(encoding='utf-8')
    return ('const __engineTraceSinkSource=' + json.dumps(sink) + ';\n' +
            (scripts / 'scoped-native-trace.js').read_text(encoding='utf-8') + '\n')


def verify_trace(events, spec):
    payloads = [event['message'].get('payload', {}) for event in events]
    groups = {name: [item for item in payloads if item.get('event') == name] for name in
              ('scoped-trace-armed', 'scoped-trace-enter', 'scoped-trace-stopped',
               'scoped-trace-return', 'scoped-trace-cleaned', 'scoped-trace-attributed')}
    stops = groups['scoped-trace-stopped']
    enters = groups['scoped-trace-enter']
    result = {
        'trace_one_invocation': len(enters) == 1 and len(stops) == 1,
        'trace_function_returned': len(groups['scoped-trace-return']) == 1,
        'trace_cleanup_completed': len(groups['scoped-trace-cleaned']) == 1,
    }
    if len(enters) != 1 or len(stops) != 1:
        return result
    enter, stop = enters[0], stops[0]
    module = enter['module']
    base, size = int(module['base'], 16), module['size']
    same_thread = [item for name, values in groups.items() if name != 'scoped-trace-armed' for item in values]
    result.update({
        'trace_exact_module_and_symbol': module['name'] == spec['module'] and
            spec['path_fragment'] in module['path'] and enter['symbol'] == spec['symbol'] and
            stop['module'] == module and stop['symbol'] == spec['symbol'],
        'trace_single_thread': all(item['tid'] == enter['tid'] for item in same_thread),
        'trace_entry_in_selected_mapping': base <= int(enter['address'], 16) < base + size and
            int(enter['offset'], 16) == int(enter['address'], 16) - base,
        'trace_target_blocks_observed': stop['target_blocks'] > 0,
        'trace_block_budget': 0 < stop['target_blocks'] <= spec['max_blocks'] and
            stop['observed_blocks'] == stop['target_blocks'] + stop['outside_blocks'],
        'trace_outside_transition_budget': stop['max_outside_blocks'] == 128 and stop['outside_blocks'] <= 128,
        'trace_sample_budget': 0 < len(stop['samples']) <= spec['max_samples'],
        'trace_samples_in_selected_mapping': all(base <= int(item['start'], 16) < base + size and
            int(item['start'], 16) <= int(item['end'], 16) <= base + size and
            int(item['start_offset'], 16) == int(item['start'], 16) - base and
            int(item['end_offset'], 16) == int(item['end'], 16) - base for item in stop['samples']),
        'trace_native_sink_stopped': not stop['active'] and stop['native_reason'] in (1, 2, 3, 4, 5),
        'trace_stop_timing_order': 0 < stop['started_monotonic_us'] <= stop['stopped_monotonic_us'] <=
            stop['after_unfollow_request_monotonic_us'] and
            stop['deadline_monotonic_us'] - stop['started_monotonic_us'] == spec['max_ms'] * 1000,
    })
    diagnostics = stop.get('outside_diagnostics', {})
    samples = diagnostics.get('samples', [])
    phases = diagnostics.get('phases', {})
    attributed = groups['scoped-trace-attributed']
    result.update({
        'trace_outside_samples_bounded': len(samples) <= 32,
        'trace_outside_counts_accounted': sum(item['hits'] for item in samples) +
            diagnostics.get('overflow_events', -1) == stop['outside_blocks'],
        'trace_outside_phases_accounted': len(phases) == 3 and min(phases.values()) >= 0 and
            sum(phases.values()) == stop['outside_blocks'],
        'trace_outside_attribution_completed': len(attributed) == 1 and
            not attributed[0]['outside_diagnostics'].get('attribution_pending', True) and
            attributed[0]['outside_diagnostics']['maps_error'] is None,
        'trace_plt_plan_valid': not stop.get('plt_exclusions', {}).get('errors', ['missing plan']),
    })
    return result
