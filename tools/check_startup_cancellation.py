"""Exercise pending-startup disposal using a deliberately slow script in our own fixture."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from check_target_compatibility import HOST
from engine_client import EngineClient


PACKAGE = 'dev.nativeengine.fixture'


def verify(serial):
    def adb(*args, check=True):
        result = subprocess.run(['adb', '-s', serial, *args], capture_output=True, check=check)
        return result.stdout.decode('utf-8', 'replace')

    directory = '/data/user/0/' + HOST + '/blackbox/data/user/0/' + PACKAGE + '/files/'
    profile_path = directory + 'nativeengine-startup.json'
    report_path = directory + 'nativeengine-runtime-probe.json'
    present = subprocess.run(['adb', '-s', serial, 'shell', 'run-as', HOST, 'test', '-e', profile_path],
                             capture_output=True)
    if present.returncode == 0:
        raise RuntimeError('Fixture already has a startup profile; preserve it')
    previous = None
    try: previous = json.loads(adb('exec-out', 'run-as', HOST, 'cat', report_path))['events'][-1]['pid']
    except (ValueError, KeyError): pass
    # Only the fixture is used for this six-second JavaScript preparation delay.
    source = "const until=Date.now()+6000;while(Date.now()<until){}send({event:'late-preparation-finished'});"
    profile = json.dumps({'package': PACKAGE, 'window_ms': 10000, 'source': source}).encode('utf-8')
    client = None
    installed = False
    try:
        adb('shell', 'run-as', HOST, 'mkdir', '-p', directory)
        installed = True
        subprocess.run(['adb', '-s', serial, 'shell', 'run-as', HOST, 'sh', '-c',
                        '"cat > ' + profile_path + '"'], input=profile, capture_output=True, check=True)
        if adb('exec-out', 'run-as', HOST, 'cat', profile_path).encode('utf-8') != profile:
            raise AssertionError('Fixture profile byte mismatch')
        adb('shell', 'am', 'force-stop', HOST)
        adb('shell', 'am', 'start', '-W', '-n', HOST + '/top.niunaijun.blackboxa.view.main.MainActivity')
        adb('shell', 'uiautomator', 'dump', '/data/local/tmp/nativeengine-fixture-launch.xml')
        tree = ET.fromstring(adb('exec-out', 'cat', '/data/local/tmp/nativeengine-fixture-launch.xml'))
        icon = next(node for node in tree.iter('node') if node.get('resource-id') == HOST + ':id/name'
                    and node.get('text') in {'Native Engine Fixture', '纸页笔记'})
        left, top, right, bottom = [int(n) for n in re.findall(r'\d+', icon.get('bounds', ''))]
        adb('shell', 'input', 'tap', str((left + right) // 2), str((top + bottom) // 2))
        deadline = time.monotonic() + 20
        runtime = None
        while time.monotonic() < deadline:
            try:
                runtime = json.loads(adb('exec-out', 'run-as', HOST, 'cat', report_path))
                last = runtime['events'][-1]
                if last['pid'] != previous and last['phase'] == 'after_application_on_create':
                    break
            except (ValueError, KeyError): pass
            time.sleep(.05)
        else: raise AssertionError('Fresh fixture did not finish Application.onCreate')
        pid = runtime['events'][-1]['pid']
        client = EngineClient(serial, pid, timeout=20)
        initial = client.call('startup.describe')
        pending_dispose = client.call('startup.dispose')
        states = []
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            state = client.call('startup.describe')
            states.append(state)
            if not state.get('preparation_pending', True): break
            time.sleep(.05)
        final = client.call('startup.describe')
        empty = client.call('startup.events.poll')
        script = client.call('script.load', {'source': "send({event:'after-cancel-ready',pid:Process.id});"})
        events = []
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            events.extend(client.call('events.poll', {'max_events': 16})['events'])
            if events: break
            time.sleep(.05)
        client.call('script.unload', {'script_id': script['script_id']})
        checks = {
            'fixture_selected': client.info['package'] == PACKAGE,
            'gate_timeout_observed': initial['status'] == 'timed_out' and initial.get('gate_timed_out', False),
            'disposed_while_preparation_pending': pending_dispose.get('disposed') and pending_dispose.get('preparation_pending'),
            'late_worker_finished_cleanup': not final.get('preparation_pending', True) and 'cleanup_error' not in final,
            'late_result_never_published': all(state['status'] == 'disposed' and 'script_id' not in state for state in states),
            'late_queue_discarded': not empty['events'],
            'ordinary_runtime_still_works': any(event['message'].get('payload', {}).get('event') == 'after-cancel-ready'
                                               for event in events),
        }
        return {'passed': all(checks.values()), 'serial': serial, 'pid': pid, 'checks': checks,
                'initial': initial, 'pending_dispose': pending_dispose, 'final': final,
                'runtime': runtime, 'events': events,
                'scope': 'A six-second busy script in our own fixture tests bounded main-thread waiting, '
                         'disposal during preparation, and eventual cleanup. It does not demonstrate hard native cancellation.'}
    finally:
        if client is not None:
            try: client.call('startup.dispose')
            finally: client.close()
        if installed: adb('shell', 'run-as', HOST, 'rm', '-f', profile_path)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try: result = verify(args.serial)
    except Exception as error: result = {'passed': False, 'error': str(error)}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=True, indent=2))
    if not result['passed']: raise SystemExit(1)
