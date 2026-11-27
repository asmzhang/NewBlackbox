"""Exercise the real unified CLI's Java command, including recovery from Java exceptions."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from engine_client import EngineClient


def verify(serial, pid, log_path):
    with EngineClient(serial, pid) as client:
        if client.info['package'] != 'dev.nativeengine.fixture': raise AssertionError('Select our fixture')
    commands = [
        'java ' + json.dumps({'operation': 'describe'}),
        'java ' + json.dumps({'operation': 'methods', 'params': {'class_name': 'dev.nativeengine.fixture.Fixture', 'native_only': True}}),
        'java ' + json.dumps({'operation': 'invoke', 'params': {'class_name': 'dev.nativeengine.fixture.Fixture',
            'method': 'nativeRoundTrip', 'argument_types': ['java.lang.String'], 'return_type': 'java.lang.String',
            'static': True, 'arguments': [{'type': 'java.lang.String', 'value': '统一入口📱'}]}}),
        'java ' + json.dumps({'operation': 'invoke', 'params': {'class_name': 'java.lang.Integer', 'method': 'parseInt',
            'argument_types': ['java.lang.String'], 'return_type': 'int', 'static': True,
            'arguments': [{'type': 'java.lang.String', 'value': 'invalid'}]}}),
        'java ' + json.dumps({'operation': 'invoke', 'params': {'class_name': 'dev.nativeengine.fixture.Fixture',
            'method': 'javaValue', 'argument_types': ['int'], 'return_type': 'int', 'static': True,
            'arguments': [{'type': 'int', 'value': 41}]}}),
        'tasks', 'reset', 'java ' + json.dumps({'operation': 'describe'}), 'disconnect'
    ]
    with tempfile.TemporaryDirectory(prefix='java-console-') as directory:
        path = Path(directory) / 'commands.json'
        path.write_text(json.dumps(commands), encoding='utf-8')
        result = subprocess.run([sys.executable, str(Path(__file__).parent / 'engine_console.py'), '--serial', serial,
            '--pid', str(pid), '--commands-file', str(path)], capture_output=True, encoding='utf-8', timeout=30)
    log_path.write_text(result.stdout + result.stderr, encoding='utf-8')
    values, pos, decoder = [], 0, json.JSONDecoder()
    while pos < len(result.stdout):
        while pos < len(result.stdout) and result.stdout[pos].isspace(): pos += 1
        if pos == len(result.stdout): break
        value, pos = decoder.raw_decode(result.stdout, pos)
        values.append(value)
    final = values[-1]
    descriptions = [v for v in values if isinstance(v, dict) and 'namespace' in v]
    checks = {
        'native_declarations_shown': any(isinstance(v, dict) and v.get('total') == 4 for v in values),
        'unicode_jni_result_shown': any(isinstance(v, dict) and v.get('value', {}).get('value') == 'hello, 统一入口📱' for v in values),
        'exception_kind_shown': any(isinstance(v, dict) and v.get('kind') == 'JAVA_EXCEPTION' for v in values),
        'exception_type_stack_shown': any(isinstance(v, dict) and v.get('details', {}).get('class_name') ==
            'java.lang.NumberFormatException' and 'NumberFormatException' in v['details'].get('stack', '') for v in values),
        'continued_after_exception': any(isinstance(v, dict) and v.get('value', {}).get('value') == 42 for v in values),
        'batch_failure_exit_is_nonzero': result.returncode == 1,
        'reset_creates_new_java_namespace': len(descriptions) == 2 and descriptions[0]['namespace'] != descriptions[1]['namespace'],
        'one_connection_for_all_commands': len({v['control_session_id'] for v in values if isinstance(v, dict) and 'control_session_id' in v}) == 1,
        'final_cleanup': final['state'] == 'closed' and not final['connected'] and all(t['script_id'] is None for t in final['tasks']),
        'no_event_loss': final['events']['local_dropped'] == 0 and not any(final['events']['remote_dropped'].values()),
    }
    return {'passed': all(checks.values()), 'checks': checks, 'serial': serial, 'pid': pid, 'log': str(log_path), 'commands': commands}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--pid', type=int, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    result = verify(args.serial, args.pid, args.output.with_suffix('.log'))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({k: v for k, v in result.items() if k != 'commands'}, indent=2))
    if not result['passed']: raise SystemExit(1)
