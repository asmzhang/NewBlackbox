"""Verify native-sink Trace budgets and preserved results on natural calls in our own fixture."""
import argparse
import json
from pathlib import Path
import time
from engine_client import EngineClient
from fixture_control import PACKAGE, start_fixture
from scoped_trace import runtime_source, verify_trace


def verify(serial, pid, modes=('return', 'blocks', 'time', 'manual', 'cancel', 'max_samples')):
    cases = []
    all_events = []
    with EngineClient(serial, pid, timeout=20) as client:
        if client.info['package'] != PACKAGE:
            raise AssertionError('Use the imported self-built fixture')
        sid = client.call('script.load', {'source':
            "Java.perform(function(){const F=Java.use('dev.nativeengine.fixture.Fixture');"
            "send({event:'fixture-identity',cookie:'0x'+Java.use('java.lang.Long').toHexString(F.nativeInstanceCookie())});});"})['script_id']

        def collect(events, names, timeout=6):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                batch = client.call('events.poll', {'max_events': 16})
                if batch['dropped_total']: raise AssertionError('Scoped Trace events dropped')
                events.extend(batch['events'])
                for item in batch['events']:
                    if item['message']['type'] == 'error':
                        raise AssertionError({'script_error': item, 'events': events})
                seen = {item['message'].get('payload', {}).get('event') for item in events}
                if set(names) <= seen: return
                time.sleep(.02)
            raise AssertionError({'missing': sorted(set(names) - seen), 'events': events})

        identity = []
        collect(identity, ['fixture-identity'])
        cookie = int(next(item['message']['payload']['cookie'] for item in identity
                          if item['message'].get('payload', {}).get('event') == 'fixture-identity'), 16)
        client.call('script.unload', {'script_id': sid})
        instances = client.call('module.instances', {'name': 'libengine_fixture.so'})['instances']
        module = next(item for item in instances if int(item['base'], 16) <= cookie < int(item['base'], 16) + item['size'])
        binding = client.call('module.bind', {'instance_id': module['instance_id']})
        address = client.call('symbol.resolve', {'binding': binding['binding'], 'symbol': 'fixture_trace'})['address']
        step = client.call('symbol.resolve', {'binding': binding['binding'], 'symbol': 'fixture_step'})['address']
        copy_handle = client.call('module.load', {'path': module['path']})['module']
        copies = client.call('module.instances', {'name': 'libengine_fixture.so'})['instances']
        decoy = next(item for item in copies if item['instance_id'] != module['instance_id'] and item['path'] == module['path'])
        for mode in modes:
            print('Scoped Trace case: ' + mode, flush=True)
            trace = {'module': module['name'], 'symbol': 'fixture_trace', 'path_fragment': module['path'],
                     'max_blocks': 3 if mode == 'blocks' else 8192,
                     'max_samples': 128 if mode == 'max_samples' else 2 if mode == 'blocks' else 8,
                     'max_ms': 5 if mode == 'time' else 200}
            spec = {'module': module, 'decoy': decoy, 'address': address, 'step': step, 'mode': mode, 'trace': trace}
            source = (runtime_source() + 'const __engineFixtureTraceSpec=' + json.dumps(spec) + ';\n' +
                      (Path(__file__).parent / 'scripts/fixture-scoped-trace.js').read_text(encoding='utf-8'))
            sid = client.call('script.load', {'name': 'scoped-trace-' + mode, 'source': source})['script_id']
            events = []
            try:
                if mode == 'cancel':
                    collect(events, ['fixture-scoped-ready'])
                    client.call('script.post', {'script_id': sid,
                        'message': {'type': 'fixture-trace-control', 'command': 'verify'}})
                    collect(events, ['fixture-main-state'])
                    payloads = [item['message'].get('payload', {}) for item in events]
                    main = next(item for item in payloads if item.get('event') == 'fixture-main-state')
                    checks = {
                        'cancelled_before_entry': main['trace']['disarmed'] and not main['trace']['claimed'],
                        'no_trace_enter_or_sink_events': not any(item.get('event') == 'scoped-trace-enter' for item in payloads)
                            and main['delivered_before'] == main['delivered_after'] == 0,
                        'cancelled_fixture_result': main['value'] == 45 and main['native_value'] == 42,
                    }
                    cases.append({'mode': mode, 'passed': all(checks.values()), 'checks': checks,
                                  'trace': trace, 'main': main, 'events': events})
                    print(json.dumps({'mode': mode, 'passed': all(checks.values()), 'checks': checks}), flush=True)
                    continue
                if mode == 'manual':
                    collect(events, ['fixture-delay-enter'])
                    client.call('script.post', {'script_id': sid,
                        'message': {'type': 'fixture-trace-control', 'command': 'stop'}})
                if mode == 'max_samples':
                    collect(events, ['fixture-scoped-ready'])
                    driven = client.call('call.bound', {'binding': binding['binding'],
                        'symbol': 'fixture_trace', 'return': 'i32',
                        'arguments': [{'type': 'i32', 'value': 100}]})['value']
                collect(events, ['scoped-trace-stopped', 'scoped-trace-cleaned',
                                 'scoped-trace-return', 'fixture-trace-value'])
                client.call('script.post', {'script_id': sid,
                    'message': {'type': 'fixture-trace-control', 'command': 'verify'}})
                collect(events, ['fixture-main-state'])
                payloads = [item['message'].get('payload', {}) for item in events]
                stop = next(item for item in payloads if item.get('event') == 'scoped-trace-stopped')
                main = next(item for item in payloads if item.get('event') == 'fixture-main-state')
                value = next(item for item in payloads if item.get('event') == 'fixture-trace-value')
                checks = verify_trace(events, trace)
                checks.update({
                    'fixture_original_result': value['value'] == (4950 if mode == 'max_samples' else 45)
                        and main['value'] == 45 and main['native_value'] == 42,
                    'fixture_expected_thread': main['tid'] == pid and (
                        value['tid'] != pid if mode == 'max_samples' else value['tid'] == pid),
                    'sink_quiet_after_cleanup': main['delivered_before'] == main['delivered_after'] ==
                        main['trace']['delivered_at_cleanup'] and not main['trace']['active'],
                    'trace_not_rearmed': sum(item.get('event') == 'scoped-trace-enter' for item in payloads) == 1,
                    'first_seen_copy_not_selected': stop['module']['base'] == module['base'] != decoy['base'],
                    'expected_stop_reason': stop['reason'] == {
                        'return': 'return', 'blocks': 'block_budget', 'time': 'time_budget',
                        'manual': 'manual', 'max_samples': 'return'}[mode],
                })
                if mode == 'blocks': checks['exact_native_block_limit'] = stop['target_blocks'] == trace['max_blocks']
                if mode == 'return':
                    checks['internal_plt_call_preserved'] = stop['target_blocks'] == 73
                    checks['no_external_body_blocks'] = stop['outside_diagnostics']['phases']['between_target'] == 0
                if mode == 'max_samples':
                    checks['maximum_sample_capacity'] = len(stop['samples']) == 128 and stop['target_blocks'] > 128
                    checks['rpc_driven_result_preserved'] = driven == value['value'] == 4950
                if mode in ('time', 'manual'):
                    sequence = {item['message'].get('payload', {}).get('event'): item['sequence'] for item in events}
                    checks['stopped_during_external_wait'] = sequence['fixture-delay-enter'] < sequence['scoped-trace-stopped'] < sequence['fixture-delay-leave']
                cases.append({'mode': mode, 'passed': all(checks.values()), 'checks': checks,
                              'trace': trace, 'summary': stop, 'main': main, 'events': events})
                all_events.extend(events)
                print(json.dumps({'mode': mode, 'passed': all(checks.values()), 'checks': checks,
                                  'summary': stop}, ensure_ascii=True), flush=True)
            finally:
                client.call('script.unload', {'script_id': sid})
        client.call('module.release', {'binding': binding['binding']})
        client.call('module.unload', {'module': copy_handle})
        return {'passed': all(case['passed'] for case in cases), 'serial': serial, 'pid': pid,
                'checks_passed': sum(sum(case['checks'].values()) for case in cases),
                'cases': cases, 'module': module, 'decoy': decoy,
                'scope': 'Only our own fixture functions were observed. Known fixture results remain 45/42, '
                         'and the explicit 100-round sample-capacity case returns 4950. '
                         'The time limit stops tracing, without cancelling the target function.'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--pid', type=int)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--modes', nargs='+', choices=('return', 'blocks', 'time', 'manual', 'cancel', 'max_samples'),
                        default=['return', 'blocks', 'time', 'manual', 'cancel', 'max_samples'])
    args = parser.parse_args()
    try:
        pid = args.pid or start_fixture(args.serial)[0]
        result = verify(args.serial, pid, args.modes)
    except Exception as error:
        result = {'passed': False, 'error': str(error)}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({key: value for key, value in result.items() if key != 'cases'}, indent=2))
    if 'cases' in result:
        print(json.dumps([{key: value for key, value in case.items() if key != 'events'} for case in result['cases']], indent=2))
    if not result['passed']: raise SystemExit(1)
