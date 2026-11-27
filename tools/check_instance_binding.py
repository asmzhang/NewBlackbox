"""Verify that bindings, typed calls and hooks select the same loaded SO instance."""
import argparse
import json
from pathlib import Path
import time
from engine_client import EngineClient, RpcError
from check_instrumentation import collect


def verify(serial, pid):
    checks = {}
    with EngineClient(serial, pid, timeout=20) as client:
        if client.info['package'] != 'dev.nativeengine.fixture':
            raise AssertionError('Run the updated self-built fixture inside BlackBox first')
        identity = "Java.perform(function(){const F=Java.use('dev.nativeengine.fixture.Fixture');const L=Java.use('java.lang.Long');send({event:'identity',cookie:'0x'+L.toHexString(F.nativeInstanceCookie()),native:F.nativeAdd(20,22)});});"
        sid = client.call('script.load', {'source': identity})['script_id']
        initial_events = collect(client, ['identity'])
        payload = next(e['message']['payload'] for e in initial_events if e['message'].get('payload', {}).get('event') == 'identity')
        cookie = int(payload['cookie'], 16)
        client.call('script.unload', {'script_id': sid})

        def instances():
            return client.call('module.instances', {'name': 'libengine_fixture.so'})['instances']

        before = instances()
        original = next(m for m in before if int(m['base'], 16) <= cookie < int(m['base'], 16) + m['size'])
        first = client.call('module.bind', {'instance_id': original['instance_id']})
        checks['bind_does_not_load_copy'] = instances() == before
        legacy = client.call('module.load', {'path': original['path']})['module']
        two = instances()
        copies = [m for m in two if m['path'] == original['path'] and m['instance_id'] != original['instance_id']]
        if not copies:
            raise AssertionError('This fixture did not produce the expected second namespace mapping')
        other = copies[0]
        second = client.call('module.bind', {'instance_id': other['instance_id']})
        checks['same_path_distinct_instances'] = original['base'] != other['base'] and original['instance_id'] != other['instance_id']
        checks['second_bind_does_not_load_copy'] = instances() == two
        page1 = client.call('module.instances', {'name': 'libengine_fixture.so', 'limit': 1})
        page2 = client.call('module.instances', {'name': 'libengine_fixture.so', 'limit': 1, 'offset': page1['next_offset']})
        checks['pagination_preserves_instance_ids'] = {m['instance_id'] for m in page1['instances'] + page2['instances']} == {m['instance_id'] for m in two}

        def bound(binding, symbol, result='i32', values=()):
            return client.call('call.bound', {'binding': binding['binding'], 'symbol': symbol,
                    'return': result, 'arguments': [{'type': 'i32', 'value': n} for n in values]})

        def rejects(method, params, kind):
            try:
                client.call(method, params)
            except RpcError as error:
                return error.kind == kind
            return False

        first_cookie = bound(first, 'fixture_instance_cookie', 'ptr')['value']
        second_cookie = bound(second, 'fixture_instance_cookie', 'ptr')['value']
        checks['jni_and_binding_same_instance'] = first_cookie == cookie
        checks['copy_cookie_is_distinct'] = first_cookie != second_cookie
        bound(first, 'fixture_set_value', values=[111])
        bound(second, 'fixture_set_value', values=[222])
        checks['instance_state_isolated'] = bound(first, 'fixture_get_value')['value'] == 111 and bound(second, 'fixture_get_value')['value'] == 222
        mixed = client.call('call.bound', {'binding': first['binding'], 'symbol': 'fixture_mix', 'return': 'f64',
                'arguments': [{'type': 'i32', 'value': 2}, {'type': 'f64', 'value': 2.5},
                              {'type': 'f32', 'value': 3.0}, {'type': 'i64', 'value': 7}]})['value']
        text_length = client.call('call.bound', {'binding': first['binding'], 'symbol': 'fixture_string_length',
                'return': 'i32', 'arguments': [{'type': 'cstr', 'value': '\u771f\u673a'}]})['value']
        checks['bound_mixed_abi'] = mixed == 16.5
        checks['bound_utf8_string'] = text_length == 6
        checks['bound_stack_arguments'] = bound(first, 'fixture_stack', values=list(range(1, 11)))['value'] == 55
        bound(first, 'fixture_set_value', values=[0])
        bound(second, 'fixture_set_value', values=[0])
        first_add = client.call('symbol.resolve', {'binding': first['binding'], 'symbol': 'fixture_add'})
        second_add = client.call('symbol.resolve', {'binding': second['binding'], 'symbol': 'fixture_add'})
        trace = client.call('symbol.resolve', {'binding': first['binding'], 'symbol': 'fixture_trace'})
        checks['symbols_belong_to_selected_mappings'] = all(int(m['base'], 16) <= int(m['address'], 16) < int(m['base'], 16) + m['size'] for m in [first_add, second_add, trace])
        checks['same_symbol_distinct_addresses'] = first_add['address'] != second_add['address'] and first_add['offset'] == second_add['offset']
        checks['unknown_instance_rejected'] = rejects('module.bind', {'instance_id': 'does-not-exist'}, 'STALE_INSTANCE')
        checks['dependency_symbol_rejected'] = rejects('symbol.resolve', {'binding': first['binding'], 'symbol': 'malloc'}, 'SYMBOL_NOT_FOUND')
        checks['bad_binding_type_rejected'] = rejects('symbol.resolve', {'binding': str(first['binding']), 'symbol': 'fixture_add'}, 'INVALID_PARAMS')
        checks['bad_page_size_rejected'] = rejects('module.instances', {'limit': 129}, 'INVALID_PARAMS')
        spec = {'base': original['base'], 'size': original['size'], 'instance_id': original['instance_id'],
                'add': first_add['address'], 'trace': trace['address']}
        source = 'const __engineBindingSpec=' + json.dumps(spec) + ';\n' + (Path(__file__).parent / 'scripts/instance-binding.js').read_text(encoding='utf-8')
        sid = client.call('script.load', {'source': source})['script_id']
        hook_events = collect(client, ['jni-instance', 'instance-hooks-ready'])
        jni = next(e['message']['payload'] for e in hook_events if e['message'].get('payload', {}).get('event') == 'jni-instance')
        first_value = bound(first, 'fixture_add', values=[20, 22])
        other_value = bound(second, 'fixture_add', values=[20, 22])
        checks['hook_matches_jni_and_bound_call'] = jni['native_value'] == 142 and first_value['value'] == 142 and first_value['resolved']['address'] == first_add['address']
        checks['hook_does_not_affect_other_mapping'] = other_value['value'] == 42
        checks['pin_release_blocked_while_scripts_live'] = rejects('module.release', {'binding': first['binding']}, 'RESOURCE_BUSY')
        trace_value = bound(first, 'fixture_trace', values=[10])
        trace_events = collect(client, ['instance-trace', 'instance-trace-return'])
        checks['trace_matches_bound_instance'] = trace_value['value'] == 45 and any(e['message'].get('payload', {}).get('instance_id') == original['instance_id'] and e['message'].get('payload', {}).get('target_blocks', 0) > 0 for e in trace_events)
        client.call('script.unload', {'script_id': sid})
        checks['hook_restored'] = bound(first, 'fixture_add', values=[20, 22])['value'] == 42
        client.call('module.unload', {'module': legacy})
        checks['pin_keeps_selected_copy_alive'] = bound(second, 'fixture_add', values=[20, 22])['value'] == 42 and any(m['instance_id'] == other['instance_id'] for m in instances())
        client.call('module.release', {'binding': second['binding']})
        checks['released_binding_rejected'] = rejects('symbol.resolve', {'binding': second['binding'], 'symbol': 'fixture_add'}, 'STALE_BINDING')
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and any(m['instance_id'] == other['instance_id'] for m in instances()):
            time.sleep(.05)
        checks['unloaded_instance_rejected'] = rejects('module.bind', {'instance_id': other['instance_id']}, 'STALE_INSTANCE')
        replacement_handle = client.call('module.load', {'path': original['path']})['module']
        replacements = [m for m in instances() if m['instance_id'] != original['instance_id']]
        checks['reload_gets_new_instance_id'] = bool(replacements) and all(m['instance_id'] != other['instance_id'] for m in replacements)
        client.call('module.unload', {'module': replacement_handle})
        client.call('session.reset')
        checks['reset_invalidates_binding'] = rejects('symbol.resolve', {'binding': first['binding'], 'symbol': 'fixture_add'}, 'STALE_BINDING')
        result = {'passed': all(checks.values()), 'serial': serial, 'pid': pid, 'runtime': client.info,
                  'checks': checks, 'original': first, 'copy': second,
                  'cookie': payload['cookie'], 'copy_cookie': hex(second_cookie),
                  'original_symbol': first_add, 'copy_symbol': second_add,
                  'hook_events': hook_events, 'trace_events': trace_events, 'reloaded': replacements}
        return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--pid', type=int, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = verify(args.serial, args.pid)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=True, indent=2))
    if not result['passed']:
        raise SystemExit(1)
