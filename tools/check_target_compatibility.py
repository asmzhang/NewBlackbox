"""Verify instrumentation in the supplied APK using lifecycle observation and our own SO.

The optional --exercise-ui action brings BlackBox's app list forward and reopens
the supplied notebook by its visible label. No note is created or edited.
"""
import argparse
import base64
import json
from pathlib import Path
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from engine_client import EngineClient


# audit ③: names kept as aliases of the shared constants (constants.py).
from constants import HOST_APP as _HOST_APP, TARGET_PACKAGE as PACKAGE  # noqa: E402
HOST = _HOST_APP  # historical export; other modules may import HOST from here


def resume_target(adb):
    adb('shell', 'am', 'start', '-W', '-n',
                HOST + '/top.niunaijun.blackboxa.view.main.MainActivity')
    adb('shell', 'uiautomator', 'dump', '/data/local/tmp/nativeengine-target-ui.xml')
    raw = adb('exec-out', 'cat', '/data/local/tmp/nativeengine-target-ui.xml')
    tree = ET.fromstring(raw)
    for node in tree.iter('node'):
        if node.get('resource-id') == HOST + ':id/name' and node.get('text') == '\u7075\u611f\u8bb0\u4e8b\u672c':
            coordinates = [int(n) for n in re.findall(r'\d+', node.get('bounds', ''))]
            if len(coordinates) != 4:
                raise AssertionError('Invalid notebook icon bounds')
            left, top, right, bottom = coordinates
            adb('shell', 'input', 'tap', str((left + right) // 2), str((top + bottom) // 2))
            # Wait for the target UI to become idle before checking that a
            # removed onResume observer no longer emits lifecycle events.
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                adb('shell', 'uiautomator', 'dump', '/data/local/tmp/nativeengine-target-return.xml')
                target_ui = ET.fromstring(adb('exec-out', 'cat', '/data/local/tmp/nativeengine-target-return.xml'))
                target_ids = sorted({n.get('resource-id') for n in target_ui.iter('node')
                                     if n.get('resource-id', '').startswith(PACKAGE + ':id/')})
                if target_ids:
                    return {'target_resource_ids': target_ids}
                time.sleep(.2)
            raise AssertionError('Notebook resource IDs not visible after reopening')
    raise AssertionError('Notebook entry not visible in BlackBox; no coordinates guessed')


def start_fresh(serial):
    def adb(*arguments):
        result = subprocess.run(['adb', '-s', serial, *arguments], capture_output=True, check=True)
        return result.stdout.decode('utf-8', 'replace')
    report_path = '/data/user/0/' + HOST + '/blackbox/data/user/0/' + PACKAGE + '/files/nativeengine-runtime-probe.json'
    previous_pid = None
    try:
        previous_pid = json.loads(adb('exec-out', 'run-as', HOST, 'cat', report_path))['events'][-1]['pid']
    except (json.JSONDecodeError, subprocess.CalledProcessError):
        pass
    adb('shell', 'am', 'force-stop', HOST)
    ui = resume_target(adb)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            runtime = json.loads(adb('exec-out', 'run-as', HOST, 'cat', report_path))
            latest = runtime['events'][-1]
            if latest['pid'] != previous_pid and latest['phase'] == 'after_application_on_create':
                return latest['pid'], {'previous_pid': previous_pid, 'lifecycle': runtime, 'ui': ui}
        except (json.JSONDecodeError, subprocess.CalledProcessError):
            pass
        time.sleep(.2)
    raise AssertionError('No fresh initialized notebook process after cold start')


def verify(serial, pid, exercise_ui):
    events = []
    batches = []
    with EngineClient(serial, pid, timeout=20) as client:
        if client.info['package'] != PACKAGE:
            raise AssertionError('Selected PID does not belong to the supplied APK in BlackBox')

        def poll_until(expected, start=0, timeout=12):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                batch = client.call('events.poll', {'max_events': 16})
                batches.append({'dropped_total': batch['dropped_total'], 'remaining': batch['remaining']})
                if batch['dropped_total']:
                    raise AssertionError('Events lost during compatibility verification')
                events.extend(batch['events'])
                selected = events[start:]
                for event in selected:
                    message = event['message']
                    if message['type'] == 'error' or message.get('payload', {}).get('event') == 'test-error':
                        raise AssertionError(message)
                names = {e['message'].get('payload', {}).get('event') for e in selected}
                if set(expected) <= names:
                    return selected
                time.sleep(.1)
            raise AssertionError({'missing': sorted(set(expected) - names), 'events': events})

        def payload(name, selected=None):
            return next(e['message']['payload'] for e in (events if selected is None else selected)
                        if e['message'].get('payload', {}).get('event') == name)

        source = (Path(__file__).parent / 'scripts/target-compatibility.js').read_text(encoding='utf-8')
        sid = client.call('script.load', {'name': 'supplied-apk-compatibility', 'source': source})['script_id']

        def command(name, **values):
            params = {'script_id': sid, 'message': {'type': 'target-control', 'command': name}}
            params['message'].update(values)
            if name == 'ping':
                params['data_base64'] = base64.b64encode(bytes([1, 2, 3, 4])).decode('ascii')
            client.call('script.post', params)

        poll_until(['runtime', 'java-ready', 'java-hook-installed'])
        java = payload('java-ready')
        checks = {
            'target_pid': payload('runtime')['pid'] == pid,
            'target_package': java['package'] == PACKAGE,
            'target_class_loader': java['loader'] == client.info['class_loader'] == java['agent_loader'],
            'protected_dex_visible': 'code_cache' in java['loader'],
            'application_resolved': java['application'].startswith(PACKAGE + '.'),
        }
        existing = [e['message']['payload']['module'] for e in events
                    if e['message'].get('payload', {}).get('event') == 'module-added'
                    and e['message']['payload']['existing']]
        if exercise_ui:
            start = len(events)
            resume_target(client._adb)
            selected = poll_until(['java-resume'], start=start)
            activity = payload('java-resume', selected)
            checks['java_lifecycle_hook'] = activity['loader'] == java['loader']

        start = len(events)
        module = client.call('module.load', {'path': client.info['probe_library']})['module']
        selected = poll_until(['module-added'], start=start)
        added = next(e['message']['payload'] for e in selected
                     if e['message'].get('payload', {}).get('event') == 'module-added'
                     and e['message']['payload']['module']['name'] == 'libengine_probe.so')
        checks['late_module_observed'] = not added['existing']
        command('install-probe')
        poll_until(['probe-installed'], start=start)

        def native(symbol, result, arguments):
            return client.call('call.native', {'module': module, 'symbol': symbol,
                               'return': result, 'arguments': arguments})['value']

        start = len(events)
        sum_result = native('engine_probe_add', 'i32', [{'type': 'i32', 'value': 20}, {'type': 'i32', 'value': 22}])
        mixed_result = native('engine_probe_mix', 'f64', [
            {'type': 'i32', 'value': 2}, {'type': 'f64', 'value': 2.5},
            {'type': 'f32', 'value': 3.0}, {'type': 'i64', 'value': 7}])
        selected = poll_until(['native-hook', 'trace', 'trace-return'], start=start)
        checks['native_probe_hook'] = sum_result == 142 and payload('native-hook', selected)['original'] == 42
        checks['scoped_probe_trace'] = mixed_result == 16.5 and payload('trace', selected)['target_blocks'] > 0
        command('ping', nonce='supplied-apk-roundtrip')
        selected = poll_until(['pong'], start=start)
        pong = next(e for e in selected if e['message'].get('payload', {}).get('event') == 'pong')
        checks['binary_roundtrip'] = base64.b64decode(pong['data_base64']) == bytes([1, 2, 3, 4])
        checks['unicode_roundtrip'] = pong['message']['payload']['text'] == '\u771f\u673a\U0001f4f1'

        start = len(events)
        command('stop-probe')
        command('stop-java')
        poll_until(['probe-stopped', 'java-stopped'], start=start)
        restored = native('engine_probe_add', 'i32', [{'type': 'i32', 'value': 20}, {'type': 'i32', 'value': 22}])
        checks['native_hook_restored'] = restored == 42
        client.call('module.unload', {'module': module})
        if exercise_ui:
            start = len(events)
            ui = resume_target(client._adb)
            command('snapshot')
            selected = poll_until(['snapshot'], start=start)
            checks['java_hook_removed'] = not any(e['message'].get('payload', {}).get('event') == 'java-resume' for e in selected)
            checks['target_ui_restored'] = bool(ui['target_resource_ids'])
        client.call('script.unload', {'script_id': sid})
        state = client.call('runtime.describe')
        checks['target_survived'] = state['pid'] == pid and state['status'] == 'attached'
        observed = {}
        late = []
        for event in events:
            item = event['message'].get('payload', {})
            if item.get('event') == 'module-added' and PACKAGE in item['module']['path']:
                module_info = item['module']
                observed[(module_info['name'], module_info['base'])] = module_info
                if not item['existing']:
                    late.append(module_info)
        checks['target_modules_visible'] = {'libmmkv.so', 'libn.so'} <= {m['name'] for m in observed.values()}
        result = {'passed': all(checks.values()), 'serial': serial, 'pid': pid, 'runtime': client.info,
                  'checks': checks, 'initial_target_modules': existing,
                  'observed_target_modules': list(observed.values()), 'late_target_modules': late, 'events': events,
                  'native_result': sum_result, 'mixed_result': mixed_result, 'restored_result': restored,
                  'scope': 'Java lifecycle observed transparently. Native Hook/Trace calls only our own probe; target business SO exports were not invoked.'}
        return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--pid', type=int)
    mode.add_argument('--restart-host', action='store_true', help='Restart only BlackBox and reopen the imported notebook')
    parser.add_argument('--exercise-ui', action='store_true')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    startup = None
    if args.restart_host:
        args.pid, startup = start_fresh(args.serial)
    result = verify(args.serial, args.pid, args.exercise_ui)
    result['cold_start'] = startup
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=True, indent=2))
    if not result['passed']:
        raise SystemExit(1)
