"""Accept the generic session/task layer on the existing self-built fixture."""
import argparse
import base64
import json
from pathlib import Path
import time

from engine_discovery import targets
from engine_session import TargetSession, TaskStartError
from fixture_control import PACKAGE, start_fixture


def verify(serial, pid):
    checks = {}
    evidence = {}
    with TargetSession(serial, pid, timeout=15) as session:
        if session.runtime['package'] != PACKAGE:
            raise AssertionError('Use the existing self-built fixture for this acceptance')
        checks['generic_discovery'] = any(item['pid'] == pid for item in targets(serial))
        identity = session.start_task({'kind': 'script', 'source':
            "Java.perform(function(){const F=Java.use('dev.nativeengine.fixture.Fixture');"
            "send({event:'identity',cookie:'0x'+Java.use('java.lang.Long').toHexString(F.nativeInstanceCookie()),"
            "thread:String(Java.use('java.lang.Thread').currentThread().getName())});});"})
        selected = session.wait_for(identity['task_id'], 'identity')
        cookie = int(next(event['message']['payload']['cookie'] for event in selected
                          if event['message'].get('payload', {}).get('event') == 'identity'), 16)
        checks['process_runtime_owns_jni_thread'] = any(event['message'].get('payload', {}).get('thread') == 'engine-gum-js' for event in selected)
        session.stop_task(identity['task_id'])
        module = next(item for item in session.modules('libengine_fixture.so')['instances']
                      if int(item['base'], 16) <= cookie < int(item['base'], 16) + item['size'])
        evidence['module'] = module
        java_config = {'kind': 'java.observe', 'class_name': 'dev.nativeengine.fixture.Fixture',
                       'method': 'javaValue', 'argument_types': ['int'], 'duration_ms': 15000}
        java = session.start_task(java_config)
        native = session.start_task({'kind': 'native.observe', 'instance_id': module['instance_id'],
                                     'symbols': ['fixture_add'], 'duration_ms': 15000})
        trace = session.start_task({'kind': 'native.trace', 'instance_id': module['instance_id'],
                                    'symbol': 'fixture_trace', 'max_samples': 8,
                                    'max_ms': 200, 'duration_ms': 5000})
        session.wait_for(java['task_id'], 'java-leave')
        session.wait_for(native['task_id'], 'native-leave')
        session.wait_for(trace['task_id'], terminal=True)
        java_events = session.events(java['task_id'])
        native_events = session.events(native['task_id'])
        trace_events = session.events(trace['task_id'])
        checks['three_kinds_share_control_session'] = len({
            event['control_session_id'] for event in java_events + native_events + trace_events}) == 1
        checks['task_events_demultiplexed'] = all(event['kind'] == 'java.observe' for event in java_events) and all(
            event['kind'] == 'native.observe' for event in native_events) and all(
            event['kind'] == 'native.trace' for event in trace_events)
        checks['java_natural_call'] = any(event['message'].get('payload', {}).get('event') == 'java-leave' for event in java_events)
        checks['native_natural_call'] = any(event['message'].get('payload', {}).get('event') == 'native-leave' for event in native_events)
        trace_summary = next(event['message']['payload'] for event in trace_events
                             if event['message'].get('payload', {}).get('event') == 'scoped-trace-stopped')
        checks['trace_same_instance'] = trace_summary['module']['base'] == module['base'] and trace_summary['target_blocks'] == 73
        checks['trace_auto_completed_and_unloaded'] = session.tasks[trace['task_id']].state == 'completed' and session.tasks[trace['task_id']].script_id is None
        checks['java_target_loader'] = session.tasks[java['task_id']].details['loader'] == session.runtime['class_loader']
        try:
            session.start_task(java_config)
            checks['duplicate_java_overload_rejected'] = False
        except RuntimeError as error:
            checks['duplicate_java_overload_rejected'] = 'TASK_CONFLICT' in str(error)
        try:
            session.start_task({'kind': 'script', 'source': 'const = invalid;'})
            checks['bad_script_isolated'] = False
        except TaskStartError:
            checks['bad_script_isolated'] = session.tasks[java['task_id']].state == 'running'
        try:
            session.start_task({'kind': 'native.observe', 'instance_id': module['instance_id'],
                                'symbols': ['fixture_missing_symbol']})
            checks['failed_native_task_preserves_shared_pin'] = False
        except TaskStartError:
            checks['failed_native_task_preserves_shared_pin'] = session.status()['pins'][0]['users'] == 1
        try:
            session.start_task({'kind': 'java.observe', 'class_name': 'dev.nativeengine.fixture.DoesNotExist',
                                'method': 'missing', 'argument_types': []})
            checks['failed_java_task_isolated'] = False
        except TaskStartError:
            checks['failed_java_task_isolated'] = session.tasks[java['task_id']].state == 'running'
        call = session.call_native(module['instance_id'], 'fixture_add', 'i32',
                                   [{'type': 'i32', 'value': 20}, {'type': 'i32', 'value': 22}])
        checks['typed_call_in_same_session'] = call['value'] == 42 and call['resolved']['base'] == module['base']
        session.stop_task(native['task_id'])
        state = session.status()
        checks['pin_deferred_while_java_script_live'] = len(state['pins']) == 1 and state['pins'][0]['users'] == 0 and state['pins'][0]['release_pending']
        session.stop_task(java['task_id'])
        checks['pins_released_after_last_script'] = not session.status()['pins']
        raw = session.start_task({'kind': 'script', 'source':
            "send({event:'unicode',text:'真机📱'},new Uint8Array([1,2,3]).buffer);"
            "recv('ping',m=>send({event:'pong',nonce:m.nonce}));"})
        session.wait_for(raw['task_id'], 'unicode')
        session.post_task(raw['task_id'], {'type': 'ping', 'nonce': 'unified-session'})
        raw_events = session.wait_for(raw['task_id'], 'pong')
        unicode = next(event for event in raw_events if event['message'].get('payload', {}).get('event') == 'unicode')
        checks['unicode_and_binary_preserved'] = unicode['message']['payload']['text'] == '真机📱' and base64.b64decode(unicode['data_base64']) == bytes([1, 2, 3])
        checks['task_post_roundtrip'] = any(event['message'].get('payload', {}).get('nonce') == 'unified-session' for event in raw_events)
        session.stop_task(raw['task_id'])
        short = session.start_task({'kind': 'java.observe', 'class_name': 'dev.nativeengine.fixture.Fixture',
                                   'method': 'javaGreeting', 'argument_types': ['java.lang.String'], 'duration_ms': 150})
        session.wait_for(short['task_id'], terminal=True)
        checks['zero_hit_window_not_reported_as_hit'] = session.tasks[short['task_id']].state == 'completed' and session.tasks[short['task_id']].details['calls'] == 0
        before_generation = session.generation
        before_ids = set(session.tasks)
        session.reset()
        after = session.start_task({'kind': 'script', 'source': "send({event:'after-reset'});"})
        after_events = session.wait_for(after['task_id'], 'after-reset')
        checks['reset_advances_generation'] = session.generation == before_generation + 1 and all(event['generation'] == session.generation for event in after_events)
        checks['reset_does_not_reuse_task_ids'] = after['task_id'] not in before_ids
        session.stop_task(after['task_id'])
        state = session.status()
        checks['no_local_or_remote_event_drops'] = state['events']['local_dropped'] == 0 and not any(state['events']['remote_dropped'].values())
        checks['no_live_script_or_pins'] = not state['pins'] and all(task.script_id is None for task in session.tasks.values())
        evidence.update({'java': java_events, 'native': native_events, 'trace': trace_events,
                         'raw': raw_events, 'state': state})
    checks['session_closed'] = session.state == 'closed' and not session.connected
    with TargetSession(serial, pid, timeout=15) as resumed:
        checks['reconnect_new_control_session'] = resumed.control_session_id != session.control_session_id
        baseline = resumed.start_task({'kind': 'script', 'source':
            "Java.perform(function(){Java.scheduleOnMainThread(function(){const F=Java.use('dev.nativeengine.fixture.Fixture');"
            "send({event:'baseline',java:F.javaValue(41),native:F.nativeAdd(20,22),trace:F.nativeTrace(10)});});});"})
        baseline_events = resumed.wait_for(baseline['task_id'], 'baseline')
        payload = next(event['message']['payload'] for event in baseline_events
                       if event['message'].get('payload', {}).get('event') == 'baseline')
        checks['original_results_preserved'] = (payload['java'], payload['native'], payload['trace']) == (42, 42, 45)
    return {'passed': all(checks.values()), 'checks': checks, 'serial': serial, 'pid': pid,
            'evidence': evidence, 'scope': 'Same generic session API for Java/Native/Trace/raw tasks; only known self-built fixture functions were called.'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--pid', type=int)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        result = verify(args.serial, args.pid or start_fixture(args.serial)[0])
    except Exception as error:
        result = {'passed': False, 'error': str(error)}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({key: value for key, value in result.items() if key != 'evidence'}, ensure_ascii=True, indent=2))
    if not result['passed']: raise SystemExit(1)
