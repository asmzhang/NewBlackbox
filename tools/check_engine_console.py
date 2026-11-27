"""Exercise the actual console and stagger Java/Native unload to cover shared JNI thread lifetime."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from engine_client import EngineClient


def verify(serial, pid, log_path):
    with EngineClient(serial, pid) as client:
        if client.info['package'] != 'dev.nativeengine.fixture':
            raise AssertionError('Use the existing fixture for this acceptance')
        module = client.call('module.instances', {'name': 'libengine_fixture.so'})['instances'][0]
    commands = ['targets', 'modules libengine_fixture.so',
        'start ' + json.dumps({'kind': 'java.observe', 'class_name': 'dev.nativeengine.fixture.Fixture',
                              'method': 'javaValue', 'argument_types': ['int'], 'duration_ms': 800, 'max_samples': 2}),
        'start ' + json.dumps({'kind': 'native.observe', 'instance_id': module['instance_id'],
                              'symbols': ['fixture_add'], 'duration_ms': 1800, 'max_samples': 3}),
        'watch 2.2', 'tasks', 'reset', 'status']
    with tempfile.TemporaryDirectory(prefix='engine-console-test-') as directory:
        path = Path(directory) / 'commands.json'
        path.write_text(json.dumps(commands), encoding='utf-8')
        process = subprocess.run([sys.executable, str(Path(__file__).parent / 'engine_console.py'),
            '--serial', serial, '--pid', str(pid), '--commands-file', str(path)], capture_output=True, text=True, encoding='utf-8', timeout=20)
    log_path.write_text(process.stdout + process.stderr, encoding='utf-8')
    values = []
    decoder = json.JSONDecoder()
    position = 0
    while position < len(process.stdout):
        while position < len(process.stdout) and process.stdout[position].isspace(): position += 1
        if position == len(process.stdout): break
        value, position = decoder.raw_decode(process.stdout, position)
        values.append(value)
    events = [event for value in values if isinstance(value, list) for event in value if 'event_id' in event]
    names = {event['message'].get('payload', {}).get('event') for event in events}
    final = values[-1]
    checks = {
        'console_exit_success': process.returncode == 0,
        'no_console_command_error': not any(isinstance(value, dict) and value.get('error') for value in values),
        'java_call_observed': 'java-leave' in names,
        'native_call_observed': 'native-leave' in names,
        'same_control_connection': len({event['control_session_id'] for event in events}) == 1,
        'both_jobs_auto_completed': all(task['state'] == 'completed' for task in final['tasks']),
        'connection_and_pins_closed': final['state'] == 'closed' and not final['connected'] and not final['pins'],
        'no_event_drops': final['events']['local_dropped'] == 0 and not any(final['events']['remote_dropped'].values()),
    }
    # Reconnect after disposing both bridges. A stale cached JNIEnv previously aborted here.
    with EngineClient(serial, pid) as client:
        checks['runtime_alive_after_staggered_unload'] = client.info['pid'] == pid
    return {'passed': all(checks.values()), 'checks': checks, 'serial': serial, 'pid': pid,
            'commands': commands, 'log': str(log_path)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--pid', type=int, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    try: result = verify(args.serial, args.pid, args.output.with_suffix('.log'))
    except Exception as error: result = {'passed': False, 'error': str(error)}
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({key: value for key, value in result.items() if key != 'commands'}, indent=2))
    if not result['passed']: raise SystemExit(1)
