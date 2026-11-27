"""Phone-owned runtime + standard Frida attach, control handover and disconnect acceptance."""
import argparse
import json
from pathlib import Path
import subprocess
import time
import traceback

from fixture_control import start_fixture, PACKAGE

HOST = 'top.niunaijun.blackbox'
DIRECTORY = '/data/user/0/' + HOST + '/blackbox/data/user/0/' + PACKAGE + '/files/'


def verify(serial):
    import frida
    if frida.__version__ != '16.7.19': raise RuntimeError('Use the isolated frida==16.7.19 client')
    checks, evidence = {}, {}
    port = None
    remote = session = script = None
    def check(name, result):
        checks[name] = bool(result)
        if not result: raise AssertionError(name)
    def adb(*args): return subprocess.check_output(['adb', '-s', serial, *args]).decode('utf-8', 'replace')
    def read(name): return json.loads(adb('exec-out', 'run-as', HOST, 'cat', DIRECTORY + name))
    def until(action, predicate, timeout=10):
        end = time.monotonic() + timeout; last = None
        while time.monotonic() < end:
            try: last = action()
            except (json.JSONDecodeError, subprocess.CalledProcessError): time.sleep(.1); continue
            if predicate(last): return last
            time.sleep(.1)
        raise AssertionError('Wait timed out: ' + str(last)[:500])
    config = {'package': PACKAGE, 'enabled': True, 'autostart': {'kind': 'java.observe',
        'class_name': PACKAGE + '.Fixture', 'method': 'javaValue', 'argument_types': ['int'], 'duration_ms': 60000}}
    subprocess.run(['adb', '-s', serial, 'shell', 'run-as', HOST, 'sh', '-c',
                    '"cat > ' + DIRECTORY + 'nativeengine-resident.json"'],
                   input=json.dumps(config).encode('utf-8'), capture_output=True, check=True)
    try:
        pid, runtime = start_fixture(serial)
        state = until(lambda: read('nativeengine-resident-state.json'), lambda x: x.get('pid') == pid and x['status'] in {'active', 'failed'})
        check('resident_started_without_pc_connection', state['status'] == 'active')
        state = until(lambda: read('nativeengine-resident-state.json'), lambda x: x.get('pid') == pid and x['tasks'] and x['tasks'][0]['received'] >= 4)
        task_id, initial_count = state['tasks'][0]['task_id'], state['tasks'][0]['received']
        check('phone_owned_task_naturally_hit', initial_count >= 4 and state['controller'] == 'phone')
        evidence['initial'] = {k: v for k, v in state.items() if k != 'endpoint'}
        endpoint = state['endpoint']
        port = int(adb('forward', 'tcp:0', 'tcp:' + str(endpoint['port'])).strip())
        remote = frida.get_device_manager().add_remote_device('127.0.0.1:' + str(port), token=endpoint['token'])
        processes = remote.enumerate_processes()
        check('standard_client_sees_target_pid', any(p.pid == pid for p in processes))
        session = remote.attach(pid)
        script = session.create_script((Path(__file__).parent / 'scripts/resident-client.js').read_text(encoding='utf-8'), runtime='qjs')
        errors = []; script.on('message', lambda m, d: errors.append(m) if m['type'] == 'error' else None)
        script.load(); api = script.exports_sync
        initial = api.status()
        check('pc_sees_same_runtime_and_task', initial['runtime_id'] == state['runtime_id'] and initial['tasks'][0]['task_id'] == task_id)
        check('readonly_connect_does_not_takeover', initial['controller'] == 'phone')
        try: api.request('java', {'operation': 'describe'})
        except Exception as error: check('readonly_mutation_rejected', 'CONTROL_REQUIRED' in str(error))
        else: check('readonly_mutation_rejected', False)
        taken = api.takeover()
        check('explicit_pc_takeover', taken['controller'].startswith('pc-') and taken['control_generation'] > initial['control_generation'])
        description = api.request('java', {'operation': 'describe'})
        identity = api.identity()
        check('resident_and_standard_scripts_share_scheduler', identity['tid'] == description['execution_tid'])
        check('resident_java_uses_target_loader', description['target_loader'] == runtime['events'][-1]['class_loader'])
        constructed = api.request('java', {'operation': 'construct', 'params': {'class_name': 'java.lang.StringBuilder',
            'argument_types': ['java.lang.String'], 'return_type': 'void',
            'arguments': [{'type': 'java.lang.String', 'value': 'handover'}]}})
        handle = constructed['value']['handle']
        modules = api.request('modules', {'name': 'libengine_fixture.so'})
        selected = modules['instances']
        check('target_so_visible', bool(selected))
        mid = api.status()
        check('takeover_does_not_reinstall_hook', mid['tasks'][0]['task_id'] == task_id and len(mid['tasks']) == 1)
        script.unload(); session.detach(); session = script = None
        state = until(lambda: read('nativeengine-resident-state.json'), lambda x: x['controller'] == 'phone', timeout=10)
        check('disconnect_returns_control_to_phone', state['controller'] == 'phone')
        check('task_survives_pc_script_unload_and_detach', state['tasks'][0]['task_id'] == task_id and state['tasks'][0]['state'] == 'running')
        count = state['tasks'][0]['received']
        state = until(lambda: read('nativeengine-resident-state.json'), lambda x: x['tasks'][0]['received'] > count)
        check('natural_observation_continues_without_pc', state['tasks'][0]['received'] > count)
        session = remote.attach(pid)
        script = session.create_script((Path(__file__).parent / 'scripts/resident-client.js').read_text(encoding='utf-8'), runtime='qjs')
        script.load(); api = script.exports_sync
        check('reconnect_same_runtime_and_task', api.status()['runtime_id'] == initial['runtime_id'] and api.status()['tasks'][0]['task_id'] == task_id)
        api.takeover()
        string = api.request('java', {'operation': 'invoke', 'params': {'class_name': 'java.lang.StringBuilder',
            'method': 'toString', 'static': False, 'receiver': handle, 'argument_types': [], 'return_type': 'java.lang.String', 'arguments': []}})
        check('object_handle_survives_pc_reconnect', string['value']['value'] == 'handover')
        after_modules = api.request('modules', {'name': 'libengine_fixture.so'})['instances']
        check('same_so_instances_after_reconnect', selected == after_modules)
        api.request('task.stop', {'task_id': task_id})
        stopped = until(api.status, lambda x: x['tasks'][0]['state'] == 'stopped' and x['tasks'][0]['script_id'] == 0)
        check('stop_releases_original_hook', stopped['tasks'][0]['task_id'] == task_id)
        baseline = api.request('java', {'operation': 'invoke', 'params': {'class_name': PACKAGE + '.Fixture', 'method': 'javaValue',
            'static': True, 'argument_types': ['int'], 'return_type': 'int', 'arguments': [{'type': 'int', 'value': 41}]}})
        check('original_java_result_preserved', baseline['value']['value'] == 42)
        released = api.request('java', {'operation': 'release', 'params': {'handles': [handle]}})
        check('explicit_object_release', released['remaining'] == 0)
        released_control = api.relinquish()
        check('explicit_handoff_to_phone', released_control['controller'] == 'phone')
        check('no_adapter_script_errors', not errors)
        evidence['final'] = released_control
        return {'passed': all(checks.values()), 'checks': checks, 'serial': serial, 'pid': pid, 'evidence': evidence,
                'scope': 'Existing self-built fixture; standard frida-python; no user APK business calls; phone UI acceptance is separate.'}
    finally:
        if script is not None:
            try: script.exports_sync.relinquish(); script.unload()
            except Exception: pass
        if session is not None:
            try: session.detach()
            except Exception: pass
        if port is not None: adb('forward', '--remove', 'tcp:' + str(port))
        adb('shell', 'run-as', HOST, 'rm', '-f', DIRECTORY + 'nativeengine-resident.json')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try: result = verify(args.serial)
    except Exception as error: result = {'passed': False, 'error': str(error), 'traceback': traceback.format_exc()}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({k: v for k, v in result.items() if k != 'evidence'}, ensure_ascii=True, indent=2))
    if not result['passed']: raise SystemExit(1)
