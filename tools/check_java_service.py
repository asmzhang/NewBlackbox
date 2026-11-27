"""Accept managed Java/JNI calls on our existing fixture and standard-library objects."""
import argparse
import json
from pathlib import Path
import traceback
import time

from engine_session import TargetSession, JavaServiceError, JavaWaitTimeout
from fixture_control import start_fixture, PACKAGE

FIXTURE = 'dev.nativeengine.fixture.Fixture'


def value(kind, data): return {'type': kind, 'value': data}


def verify(serial, pid):
    checks, evidence = {}, {}

    def check(name, condition):
        checks[name] = bool(condition)
        if not condition: raise AssertionError(name)

    def rejected(name, kind, action):
        try: action()
        except JavaServiceError as error:
            evidence[name] = error.error
            check(name, error.kind == kind)
            return error.error
        raise AssertionError(name + ': was not rejected')

    with TargetSession(serial, pid, timeout=15) as s:
        if s.runtime['package'] != PACKAGE: raise AssertionError('Only run active acceptance on our fixture')

        def call(cls, method, types, result, args, **options):
            return s.call_java(cls, method, types, result, args, static=options.pop('static', True), **options)['value']

        description = s.java('describe')
        check('real_target_loader', description['target_loader'] == s.runtime['class_loader'])
        check('process_owned_jni_thread', description['execution_thread'] == 'engine-gum-js')
        check('limitations_explicit', not description['native_addresses'] and not description['hard_cancellation'])
        evidence['describe'] = description
        loaders = s.java('loaders', {'limit': 32})
        check('loader_identity_retained', any(row['loader_id'] == description['target_loader_id'] for row in loaders['items']))
        check('bootstrap_loader_explicit', any(row['loader_id'] == 'bootstrap' for row in loaders['items']))
        evidence['loaders'] = loaders
        first = s.java('classes', {'prefix': 'dev.nativeengine.fixture.', 'limit': 1})
        second = s.java('classes', {'snapshot': first['snapshot'], 'offset': 1, 'limit': 1})
        check('loaded_classes_snapshot_paginated', first['total'] >= 3 and first['next_offset'] == 1 and first['items'] != second['items'])
        check('class_snapshot_stable', first['snapshot'] == second['snapshot'] and first['total'] == second['total'])
        s.java('classes', {'prefix': 'java.lang.String', 'limit': 1})
        rejected('replaced_class_snapshot_rejected', 'STALE_SNAPSHOT', lambda: s.java('classes', {'snapshot': first['snapshot']}))
        methods, offset = [], 0
        while True:
            part = s.java_methods(FIXTURE, offset=offset, limit=2)
            check('method_page_loader_' + str(offset), part['loader_id'] == description['target_loader_id'])
            methods.extend(part['items'])
            if part['next_offset'] is None: break
            offset = part['next_offset']
        check('exact_method_pagination', len(methods) == part['total'] == 7 and len({(m['name'], m['jni_descriptor']) for m in methods}) == 7)
        native = s.java_methods(FIXTURE, native_only=True)
        check('jni_declarations_indexed', len(native['items']) == 4 and all(m['native'] for m in native['items']))
        check('jni_descriptor_exact', next(m for m in methods if m['name'] == 'nativeRoundTrip')['jni_descriptor'] == '(Ljava/lang/String;)Ljava/lang/String;')
        check('index_does_not_request_initialization', part['initialization_requested'] is False)
        bootstrap = s.java_methods('java.lang.String', loader_id='bootstrap', name='substring', constructors=False)
        check('bootstrap_class_resolved', bootstrap['loader_id'] != description['target_loader_id'] and
              (bootstrap['loader'] is None or bootstrap['loader'].startswith('java.lang.BootClassLoader@')) and len(bootstrap['items']) == 2)
        evidence['fixture_methods'] = methods

        check('static_java_call', call(FIXTURE, 'javaValue', ['int'], 'int', [value('int', 41)])['value'] == 42)
        check('jni_uses_real_vm', call(FIXTURE, 'nativeAdd', ['int', 'int'], 'int', [value('int', 20), value('int', 22)])['value'] == 42)
        check('jni_java_string_roundtrip', call(FIXTURE, 'nativeRoundTrip', ['java.lang.String'], 'java.lang.String', [value('java.lang.String', '真机📱')])['value'] == 'hello, 真机📱')
        check('nullable_jni_string', call(FIXTURE, 'nativeRoundTrip', ['java.lang.String'], 'java.lang.String', [{'type': 'null'}])['value'] == 'hello, null')
        cookie = call(FIXTURE, 'nativeInstanceCookie', [], 'long', [])
        check('jni_long_exact_string', cookie['type'] == 'long' and int(cookie['value']) > 0)
        cookie_int = int(cookie['value'])
        module = next(row for row in s.modules('libengine_fixture.so')['instances']
                      if int(row['base'], 16) <= cookie_int < int(row['base'], 16) + row['size'])

        primitive_cases = [
            ('boolean', 'java.lang.Boolean', 'logicalXor', ['boolean', 'boolean'], 'boolean', [True, False], True),
            ('byte', 'java.lang.Byte', 'compare', ['byte', 'byte'], 'int', [-128, 127], -255),
            ('short', 'java.lang.Short', 'compare', ['short', 'short'], 'int', [-32768, 32767], -65535),
            ('char', 'java.lang.Character', 'toUpperCase', ['char'], 'char', ['a'], 'A'),
            ('long_max', 'java.lang.Long', 'rotateLeft', ['long', 'int'], 'long', ['9223372036854775807', 0], '9223372036854775807'),
            ('long_min', 'java.lang.Long', 'rotateLeft', ['long', 'int'], 'long', ['-9223372036854775808', 0], '-9223372036854775808'),
            ('float', 'java.lang.Math', 'abs', ['float'], 'float', [-1.25], 1.25),
            ('double', 'java.lang.Math', 'abs', ['double'], 'double', [-2.5], 2.5),
        ]
        for name, cls, method, types, result, args, expected in primitive_cases:
            actual = call(cls, method, types, result, [value(t, x) for t, x in zip(types, args)])
            check('primitive_' + name, actual['value'] == expected)
        nonfinite = call('java.lang.Float', 'intBitsToFloat', ['int'], 'float', [value('int', 2139095040)])
        check('nonfinite_result_explicit', nonfinite['nonfinite'] and nonfinite['value'] == 'Infinity')
        check('null_reference_return', call('java.util.Objects', 'toString', ['java.lang.Object', 'java.lang.String'], 'java.lang.String', [{'type': 'null'}, {'type': 'null'}])['type'] == 'null')

        obj = s.construct_java('java.lang.StringBuilder', ['java.lang.String'], [value('java.lang.String', '开始')])['value']['handle']
        appended = call('java.lang.StringBuilder', 'append', ['java.lang.String'], 'java.lang.StringBuilder', [value('java.lang.String', '📱')], static=False, receiver=obj)
        check('constructor_and_instance_reference', appended['type'] == 'handle')
        check('object_survives_requests', call('java.lang.StringBuilder', 'toString', [], 'java.lang.String', [], static=False, receiver=obj)['value'] == '开始📱')
        check('object_assignable_to_superclass', call('java.lang.String', 'valueOf', ['java.lang.Object'], 'java.lang.String', [{'handle': obj}])['value'] == '开始📱')
        check('object_assignable_to_interface', call('java.lang.String', 'contentEquals', ['java.lang.CharSequence'], 'boolean',
              [{'handle': obj}], static=False, receiver=s.construct_java('java.lang.String', ['java.lang.String'],
              [value('java.lang.String', '开始📱')])['value']['handle'])['value'] is True)
        string_handle = call(FIXTURE, 'javaGreeting', ['java.lang.String'], 'java.lang.String', [value('java.lang.String', '保留')], result_mode='handle')['handle']
        check('string_retained_on_request', call('java.lang.String', 'length', [], 'int', [], static=False, receiver=string_handle)['value'] == 9)
        private_obj = s.construct_java(FIXTURE, [], [], allow_nonpublic=True)['value']['handle']
        check('explicit_nonpublic_constructor', private_obj != obj)
        rejected('nonpublic_requires_opt_in', 'ACCESS_DENIED', lambda: s.construct_java(FIXTURE, [], []))

        array = call('java.util.Arrays', 'copyOf', ['[I', 'int'], '[I',
                     [value('[I', [value('int', n) for n in [3, 1, 2]]), value('int', 5)])['handle']
        array_page = s.java('array.read', {'handle': array, 'limit': 2})
        check('primitive_array_retained_and_paginated', [x['value'] for x in array_page['items']] == [3, 1] and array_page['total'] == 5 and array_page['next_offset'] == 2)
        check('array_handle_as_argument_void_return', call('java.util.Arrays', 'fill', ['[I', 'int'], 'void', [{'handle': array}, value('int', 7)])['type'] == 'void')
        check('array_changes_visible', all(x['value'] == 7 for x in s.java('array.read', {'handle': array})['items']))
        strings = call('java.util.Arrays', 'copyOf', ['[Ljava.lang.Object;', 'int'], '[Ljava.lang.Object;',
                       [value('[Ljava.lang.String;', [value('java.lang.String', '中'), {'type': 'null'}]), value('int', 2)])['handle']
        string_page = s.java('array.read', {'handle': strings})
        check('reference_array_and_null', [x['type'] for x in string_page['items']] == ['java.lang.String', 'null'] and string_page['items'][0]['value'] == '中')
        nested = call('java.util.Arrays', 'deepToString', ['[Ljava.lang.Object;'], 'java.lang.String',
                      [value('[[I', [value('[I', [value('int', 1), value('int', 2)]), value('[I', [])])])
        check('nested_typed_arrays', nested['value'] == '[[1, 2], []]')

        error = rejected('java_exception_unwrapped', 'JAVA_EXCEPTION', lambda: call('java.lang.Integer', 'parseInt', ['java.lang.String'], 'int', [value('java.lang.String', 'not-an-int')]))
        check('java_exception_type_message_stack', error['class_name'] == 'java.lang.NumberFormatException' and 'not-an-int' in error['message'] and 'NumberFormatException' in error['stack'])
        unicode_error = rejected('unicode_exception_bounded', 'JAVA_EXCEPTION', lambda: call('java.lang.Integer', 'parseInt', ['java.lang.String'], 'int', [value('java.lang.String', '中' * 4096)]))
        check('exception_truncation_explicit', unicode_error['message_truncated'] and unicode_error['stack_truncated'] and
              len(json.dumps(unicode_error, ensure_ascii=False).encode('utf-8')) < 24576)
        rejected('wrong_signature_rejected', 'SIGNATURE_NOT_FOUND', lambda: call(FIXTURE, 'javaValue', ['long'], 'int', [value('long', '1')]))
        rejected('wrong_return_rejected', 'SIGNATURE_NOT_FOUND', lambda: call(FIXTURE, 'javaValue', ['int'], 'long', [value('int', 1)]))
        rejected('wrong_static_mode_rejected', 'TYPE_MISMATCH', lambda: call(FIXTURE, 'javaValue', ['int'], 'int', [value('int', 1)], static=False, receiver=obj))
        rejected('wrong_receiver_rejected', 'TYPE_MISMATCH', lambda: call('java.lang.String', 'length', [], 'int', [], static=False, receiver=obj))
        rejected('wrong_object_argument_rejected', 'TYPE_MISMATCH', lambda: call(FIXTURE, 'javaGreeting', ['java.lang.String'], 'java.lang.String', [{'handle': obj}]))
        rejected('null_primitive_rejected', 'TYPE_MISMATCH', lambda: call(FIXTURE, 'javaValue', ['int'], 'int', [{'type': 'null'}]))
        rejected('implicit_coercion_rejected', 'TYPE_MISMATCH', lambda: call(FIXTURE, 'javaValue', ['int'], 'int', [value('long', '1')]))
        rejected('int_overflow_rejected', 'INVALID_PARAMS', lambda: call(FIXTURE, 'javaValue', ['int'], 'int', [value('int', 2147483648)]))
        rejected('long_overflow_rejected', 'INVALID_PARAMS', lambda: call('java.lang.Long', 'rotateLeft', ['long', 'int'], 'long', [value('long', '9223372036854775808'), value('int', 0)]))
        rejected('long_number_rejected', 'TYPE_MISMATCH', lambda: call('java.lang.Long', 'rotateLeft', ['long', 'int'], 'long', [value('long', 1), value('int', 0)]))
        rejected('array_type_mismatch_rejected', 'TYPE_MISMATCH', lambda: call('java.util.Arrays', 'fill', ['[I', 'int'], 'void', [{'handle': strings}, value('int', 0)]))
        rejected('missing_class_isolated', 'JAVA_EXCEPTION', lambda: s.java_methods('dev.nativeengine.fixture.Missing'))
        rejected('foreign_loader_rejected', 'STALE_LOADER', lambda: s.java_methods(FIXTURE, loader_id='other-service:l1'))
        rejected('excessive_page_rejected', 'INVALID_PARAMS', lambda: s.java_methods(FIXTURE, limit=33))
        rejected('oversized_array_rejected', 'INVALID_PARAMS', lambda: call('java.util.Arrays', 'copyOf', ['[I', 'int'], '[I', [value('[I', [value('int', 0)] * 257), value('int', 1)]))
        rejected('oversized_string_rejected', 'INVALID_PARAMS', lambda: call(FIXTURE, 'javaGreeting', ['java.lang.String'], 'java.lang.String', [value('java.lang.String', 'a' * 4097)]))
        before = s.java('describe')['handles']
        rejected('oversized_result_isolated', 'RESULT_LIMIT', lambda: call(FIXTURE, 'javaGreeting', ['java.lang.String'], 'java.lang.String', [value('java.lang.String', 'a' * 4096)]))
        check('failed_request_no_new_handle', s.java('describe')['handles'] == before)
        rejected('release_validates_entire_batch', 'STALE_HANDLE', lambda: s.release_java(obj, 'not-this-service:h1'))
        check('failed_release_preserves_valid_handle', call('java.lang.StringBuilder', 'length', [], 'int', [], static=False, receiver=obj, scope='public')['value'] == 4)
        check('service_works_after_failures', call(FIXTURE, 'javaValue', ['int'], 'int', [value('int', 41)])['value'] == 42)

        try:
            call('java.lang.Thread', 'sleep', ['long'], 'void', [value('long', '80')], timeout=.002)
        except JavaWaitTimeout as error:
            timed_out_id = error.request_id
            check('wait_timeout_identifies_request', error.kind == 'JAVA_WAIT_TIMEOUT')
        else: raise AssertionError('bounded sleep did not exceed short PC wait')
        check('control_responds_after_wait_timeout', s.status()['runtime']['pid'] == pid)
        check('late_response_not_misrouted', call(FIXTURE, 'javaValue', ['int'], 'int', [value('int', 41)])['value'] == 42)
        deadline = time.monotonic() + 2
        late = []
        while time.monotonic() < deadline:
            s.poll()
            late = [e for e in s.events() if e['message'].get('payload', {}).get('request_id') == timed_out_id]
            if late: break
            time.sleep(.01)
        check('timed_out_call_executed_once', len(late) == 1 and late[0]['message']['payload']['result']['value']['type'] == 'void')
        evidence['late_response'] = late

        observer = s.start_task({'kind': 'java.observe', 'class_name': FIXTURE, 'method': 'javaGreeting',
                                 'argument_types': ['java.lang.String'], 'duration_ms': 10000})
        check('call_with_live_java_hook', call(FIXTURE, 'nativeRoundTrip', ['java.lang.String'], 'java.lang.String', [value('java.lang.String', 'hook')])['value'] == 'hello, hook')
        hook_events = s.wait_for(observer['task_id'], 'java-leave')
        check('jni_callback_observed_by_other_script', any(e['message'].get('payload', {}).get('event') == 'java-leave' for e in hook_events))
        s.stop_task(observer['task_id'])
        check('service_survives_other_java_script_unload', call(FIXTURE, 'nativeAdd', ['int', 'int'], 'int', [value('int', 20), value('int', 22)])['value'] == 42)
        native_observer = s.start_task({'kind': 'native.observe', 'instance_id': module['instance_id'],
                                        'symbols': ['fixture_add'], 'duration_ms': 10000})
        active = s.call_java(FIXTURE, 'nativeAdd', ['int', 'int'], 'int', [value('int', 20), value('int', 22)], static=True)
        check('jni_call_with_live_native_hook', active['value']['value'] == 42)
        native_events = s.wait_for(native_observer['task_id'], 'native-leave')
        evidence['native_hook_events'] = native_events
        evidence['active_jni_call'] = active
        check('active_jni_native_hook_same_thread', any(e['message'].get('payload', {}).get('event') == 'native-leave' and
              e['message']['payload']['tid'] == active['execution']['tid'] for e in native_events))
        check('native_observer_remains_live', s.tasks[native_observer['task_id']].state == 'running')
        s.stop_task(native_observer['task_id'])
        check('shared_pin_deferred_for_java_service', len(s.status()['pins']) == 1 and s.status()['pins'][0]['users'] == 0)

        large = s.construct_java('java.lang.String', ['java.lang.String'], [value('java.lang.String', 'a' * 4096)])['value']['handle']
        large_array = call('java.util.Arrays', 'copyOf', ['[Ljava.lang.Object;', 'int'], '[Ljava.lang.Object;',
                           [value('[Ljava.lang.Object;', [{'handle': large}] * 8), value('int', 8)])['handle']
        before = s.java('describe')['handles']
        rejected('response_byte_limit_enforced', 'RESPONSE_LIMIT', lambda: s.java('array.read', {'handle': large_array, 'limit': 8}))
        check('large_result_no_new_references', s.java('describe')['handles'] == before)
        check('smaller_result_page_recovers', len(s.java('array.read', {'handle': large_array, 'limit': 2})['items']) == 2)

        # Bounded managed references and explicit release; the fixture itself is not changed.
        current = s.java('describe')['handles']
        for _ in range(126 - current):
            call(FIXTURE, 'javaGreeting', ['java.lang.String'], 'java.lang.String', [value('java.lang.String', 'limit')], result_mode='handle')
        rejected('partial_result_handles_rolled_back', 'HANDLE_LIMIT', lambda: s.java('array.read', {'handle': large_array, 'limit': 8, 'result_mode': 'handle'}))
        check('failed_page_releases_partial_references', s.java('describe')['handles'] == 126)
        for _ in range(2):
            call(FIXTURE, 'javaGreeting', ['java.lang.String'], 'java.lang.String', [value('java.lang.String', 'limit')], result_mode='handle')
        rejected('managed_handle_limit_enforced', 'HANDLE_LIMIT', lambda: call(FIXTURE, 'javaGreeting', ['java.lang.String'], 'java.lang.String', [value('java.lang.String', 'limit')], result_mode='handle'))
        check('handle_limit_does_not_stop_scalar_calls', call(FIXTURE, 'javaValue', ['int'], 'int', [value('int', 41)])['value'] == 42)
        all_handles, offset = [], 0
        while True:
            part = s.java('handles', {'offset': offset, 'limit': 32})
            all_handles.extend(row['handle'] for row in part['items'])
            if part['next_offset'] is None: break
            offset = part['next_offset']
        check('handle_listing_paginated', len(all_handles) == len(set(all_handles)) == 128)
        check('release_all_managed_references', s.release_java(*all_handles)['remaining'] == 0)
        rejected('released_handle_rejected', 'STALE_HANDLE', lambda: call('java.lang.StringBuilder', 'toString', [], 'java.lang.String', [], static=False, receiver=obj))
        retained = s.construct_java('java.lang.StringBuilder', [], [])['value']['handle']
        old_service = s._java_task
        s.stop_task(old_service)
        check('service_stop_cleans_handles', s.tasks[old_service].details['handles'] == 0 and s.tasks[old_service].details['loaders'] == 0)
        check('service_stop_releases_deferred_pin', not s.status()['pins'])
        rejected('service_restart_rejects_old_handle', 'STALE_HANDLE', lambda: call('java.lang.StringBuilder', 'length', [], 'int', [], static=False, receiver=retained, scope='public'))
        check('service_restart_new_namespace', s._java_task != old_service)
        retained = s.construct_java('java.lang.StringBuilder', [], [])['value']['handle']
        old_generation = s.generation
        s.reset()
        rejected('reset_rejects_old_handle', 'STALE_HANDLE', lambda: call('java.lang.StringBuilder', 'length', [], 'int', [], static=False, receiver=retained, scope='public'))
        check('reset_new_generation', s.generation == old_generation + 1)
        check('reset_new_handle_table', s.java('describe')['handles'] == 0)
        reconnect_handle = s.construct_java('java.lang.StringBuilder', [], [])['value']['handle']
        state = s.status()
        check('no_event_loss', state['events']['local_dropped'] == 0 and not any(state['events']['remote_dropped'].values()))
        evidence['state_before_close'] = state
    check('disconnect_stops_java_service', all(task.script_id is None for task in s.tasks.values()))
    with TargetSession(serial, pid) as again:
        try: again.java('array.read', {'handle': reconnect_handle})
        except JavaServiceError as error: check('reconnect_rejects_old_handle', error.kind == 'STALE_HANDLE')
        else: raise AssertionError('reconnect accepted stale handle')
        check('reconnect_original_behavior', again.call_java(FIXTURE, 'javaValue', ['int'], 'int', [value('int', 41)], static=True)['value']['value'] == 42)
    return {'passed': all(checks.values()), 'checks': checks, 'serial': serial, 'pid': pid, 'evidence': evidence,
            'scope': 'Active calls only to self-built fixture and standard-library objects; target APK inspected separately without business calls.'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--pid', type=int)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try: result = verify(args.serial, args.pid or start_fixture(args.serial)[0])
    except Exception as error: result = {'passed': False, 'error': str(error), 'traceback': traceback.format_exc()}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({k: v for k, v in result.items() if k != 'evidence'}, ensure_ascii=True, indent=2))
    if not result['passed']: raise SystemExit(1)
