"""Verify the unified embedded runtime through EngineControl inside the container."""
import argparse
import base64
import json
from pathlib import Path
import time
from engine_client import EngineClient, RpcError


def collect(client, expected, timeout=12):
    deadline = time.monotonic() + timeout
    events = []
    while time.monotonic() < deadline:
        result = client.call('events.poll', {'max_events': 16})
        if result['dropped_total']:
            raise AssertionError('Events dropped during smoke verification')
        events.extend(result['events'])
        names = set()
        for event in events:
            message = event['message']
            if message['type'] == 'error':
                raise AssertionError(message)
            payload = message.get('payload', {})
            if isinstance(payload, dict):
                names.add(payload.get('event'))
        if set(expected) <= names:
            return events
        time.sleep(.1)
    raise AssertionError({'missing': sorted(set(expected) - names), 'events': events})


def baseline_source():
    return """Java.perform(function(){const F=Java.use('dev.nativeengine.fixture.Fixture');
      send({event:'restored',java:F.javaValue(41),native:F.nativeAdd(20,22),
            trace_result:F.nativeTrace(10),loader:String(F.class.getClassLoader())});});"""


def verify(serial, pid):
    with EngineClient(serial, pid, timeout=20) as client:
        if client.info['package'] != 'dev.nativeengine.fixture':
            raise AssertionError('Run the self-built fixture inside BlackBox first')
        source = (Path(__file__).parent / 'scripts/fixture-instrumentation.js').read_text(encoding='utf-8')
        script_id = client.call('script.load', {'name': 'fixture-unified', 'source': source})['script_id']
        client.call('script.post', {'script_id': script_id,
                    'message': {'type': 'verify-ping', 'nonce': 'container-roundtrip'},
                    'data_base64': base64.b64encode(bytes([1, 2, 3, 4])).decode('ascii')})
        events = collect(client, ['runtime', 'baseline', 'hooked', 'pong', 'trace', 'trace-return'])
        payloads = {e['message'].get('payload', {}).get('event'): e['message'].get('payload', {})
                    for e in events if e['message']['type'] == 'send'}
        baseline, hooked = payloads['baseline'], payloads['hooked']
        trace = payloads['trace']
        trace_result = payloads['trace-return']['result']
        binary = next(e for e in events if e['message'].get('payload', {}).get('event') == 'pong')
        checks = {
            'target_pid': payloads['runtime']['pid'] == pid,
            'version': payloads['runtime']['version'] == '16.7.19',
            'target_class_loader': baseline['loader'] == client.info['class_loader'],
            'baseline': baseline['java'] == 42 and baseline['native'] == 42,
            'java_hook': hooked['java'] == 1337,
            'native_hook': hooked['native'] == 142,
            'block_trace': trace['target_blocks'] > 0 and trace_result == 45,
            'binary_roundtrip': base64.b64decode(binary['data_base64']) == bytes([1, 2, 3, 4]),
            'unicode_roundtrip': payloads['pong']['text'] == '\u771f\u673a\U0001f4f1',
        }
        client.call('script.unload', {'script_id': script_id})
        stale = False
        try:
            client.call('script.post', {'script_id': script_id, 'message': {'type': 'verify-ping'}})
        except RpcError as error:
            stale = error.kind == 'STALE_SCRIPT'
        checks['stale_script_rejected'] = stale
        restored_id = client.call('script.load', {'source': baseline_source()})['script_id']
        restored_events = collect(client, ['restored'])
        restored = next(e['message']['payload'] for e in restored_events
                        if e['message'].get('payload', {}).get('event') == 'restored')
        checks['unload_restores_hooks'] = restored['java'] == 42 and restored['native'] == 42
        client.call('script.unload', {'script_id': restored_id})
        # Leave another live hook owned by this connection, then disconnect.
        client.call('script.load', {'source': "Java.perform(function(){Java.use('dev.nativeengine.fixture.Fixture').javaValue.implementation=function(){return 7331;};send({event:'disconnect-ready'});});"})
        collect(client, ['disconnect-ready'])
        info = dict(client.info)
    with EngineClient(serial, pid, timeout=20) as next_client:
        next_client.call('script.load', {'source': baseline_source()})
        after_disconnect = collect(next_client, ['restored'])
        restored = next(e['message']['payload'] for e in after_disconnect
                        if e['message'].get('payload', {}).get('event') == 'restored')
        checks['disconnect_restores_hooks'] = restored['java'] == 42 and restored['native'] == 42
        next_client.call('session.reset')
    result = {'passed': all(checks.values()), 'serial': serial, 'pid': pid, 'runtime': info,
              'checks': checks, 'events': events, 'restored_events': restored_events,
              'after_disconnect': after_disconnect}
    if not result['passed']:
        raise AssertionError(result)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--pid', type=int, required=True)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    result = verify(args.serial, args.pid)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(text, encoding='utf-8')
    print(json.dumps(result, ensure_ascii=True, indent=2))
