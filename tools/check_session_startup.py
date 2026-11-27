"""Verify owner/generation routing with colliding startup and connection script IDs."""
import argparse
import json
from pathlib import Path
import subprocess
import time

from engine_session import TargetSession
from fixture_control import PACKAGE, start_fixture
from engine_discovery import HOST


def verify(serial):
    profile_path = '/data/user/0/' + HOST + '/blackbox/data/user/0/' + PACKAGE + '/files/nativeengine-startup.json'
    def adb(*arguments):
        return subprocess.run(['adb', '-s', serial, *arguments], capture_output=True, check=True)
    existing = subprocess.run(['adb', '-s', serial, 'shell', 'run-as', HOST, 'test', '-e', profile_path], capture_output=True)
    if existing.returncode == 0: raise RuntimeError('Existing startup profile preserved')
    profile = {'package': PACKAGE, 'window_ms': 8000, 'source':
               "send({event:'startup-early'});setTimeout(()=>send({event:'startup-middle'}),1500);"
               "setTimeout(()=>send({event:'startup-late'}),3000);"}
    installed = False
    events = []
    checks = {}
    try:
        adb('shell', 'run-as', HOST, 'mkdir', '-p', profile_path.rsplit('/', 1)[0])
        installed = True
        subprocess.run(['adb', '-s', serial, 'shell', 'run-as', HOST, 'sh', '-c',
                        '"cat > ' + profile_path + '"'], input=json.dumps(profile).encode('utf-8'),
                       capture_output=True, check=True)
        pid, _ = start_fixture(serial)
        with TargetSession(serial, pid) as first:
            startup = first.attach_startup()
            raw = first.start_task({'kind': 'script', 'source': "send({event:'connection-early'});"})
            first.wait_for(raw['task_id'], 'connection-early')
            first.wait_for(startup['task_id'], 'startup-early')
            checks['script_ids_deliberately_collide'] = startup['script_id'] == raw['script_id'] == 1
            selected = first.events()
            checks['owners_disambiguate_script_id'] = {item['owner'] for item in selected if item['script_id'] == 1} == {'connection', 'startup'}
            checks['task_ids_disambiguate_owners'] = all(
                item['task_id'] == (startup['task_id'] if item['owner'] == 'startup' else raw['task_id']) for item in selected)
            first.reset()
            checks['reset_preserves_process_owner'] = first.tasks[startup['task_id']].script_id == 1 and first.tasks[startup['task_id']].state == 'active'
            reset_task = first.start_task({'kind': 'script', 'source': "send({event:'connection-reset'});"})
            first.wait_for(reset_task['task_id'], 'connection-reset')
            first.wait_for(startup['task_id'], 'startup-middle')
            fresh = first.events()
            middle = next(item for item in fresh if item['message'].get('payload', {}).get('event') == 'startup-middle')
            connection = next(item for item in fresh if item['message'].get('payload', {}).get('event') == 'connection-reset')
            checks['owner_generation_not_relabelled_after_reset'] = middle['generation'] == 0 and connection['generation'] == 1
            checks['reused_native_script_id_keeps_distinct_owner'] = middle['script_id'] == connection['script_id'] == 1 and middle['task_id'] != connection['task_id']
            events.extend(selected)
        with TargetSession(serial, pid) as second:
            borrowed = second.attach_startup()
            checks['disconnect_did_not_stop_startup'] = borrowed['state'] == 'active'
            selected = second.wait_for(borrowed['task_id'], 'startup-late', timeout=6)
            events.extend(selected)
            early = next(item for item in events if item['message'].get('payload', {}).get('event') == 'startup-early')
            late = next(item for item in events if item['message'].get('payload', {}).get('event') == 'startup-late')
            checks['startup_identity_survives_pc_reconnect'] = early['source_owner_id'] == late['source_owner_id'] and early['control_session_id'] != late['control_session_id']
            disposed = second.dispose_startup()
            checks['explicit_dispose_releases_startup'] = disposed['disposed']
        return {'passed': all(checks.values()), 'checks': checks, 'serial': serial, 'pid': pid, 'events': events}
    finally:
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
    print(json.dumps({key: value for key, value in result.items() if key != 'events'}, indent=2))
    if not result['passed']: raise SystemExit(1)
