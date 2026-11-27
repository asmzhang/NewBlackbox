"""Exercise instrumentation errors and queue pressure on an explicit debug target."""
import argparse
import json
from pathlib import Path
import time
from engine_client import EngineClient, RpcError


def verify(serial, pid):
    checks = {}
    with EngineClient(serial, pid) as client:
        def rejects(method, params, kind):
            try:
                client.call(method, params)
            except RpcError as error:
                return error.kind == kind
            return False
        checks['compile_error'] = rejects('script.load', {'source': 'function {'}, 'SCRIPT_COMPILE')
        checks['bad_poll_limit'] = rejects('events.poll', {'max_events': 17}, 'INVALID_PARAMS')
        checks['source_limit'] = rejects('script.load', {'source': 'x' * 49153}, 'INVALID_PARAMS')
        checks['embedded_nul'] = rejects('script.load', {'source': 'send(1);\0send(2);'}, 'INVALID_PARAMS')
        checks['stale_script'] = rejects('script.unload', {'script_id': 9999}, 'STALE_SCRIPT')
        sid = client.call('script.load', {'source': "for(let i=0;i<1200;i++)send({event:'burst',i:i});send({event:'burst-end'});"})['script_id']
        time.sleep(.5)
        events = []
        dropped = 0
        for _ in range(100):
            batch = client.call('events.poll', {'max_events': 16})
            events.extend(batch['events'])
            dropped = batch['dropped_total']
            if any(e['message'].get('payload', {}).get('event') == 'burst-end' for e in events):
                break
            time.sleep(.02)
        sequences = [e['sequence'] for e in events]
        checks['bounded_queue'] = 0 < len(events) <= 1024 and dropped > 0
        checks['monotonic_events'] = sequences == sorted(set(sequences))
        checks['tail_preserved'] = any(e['message'].get('payload', {}).get('event') == 'burst-end' for e in events)
        checks['drop_accounting'] = len(events) + dropped == 1201
        checks['wrong_script_type'] = rejects('script.unload', {'script_id': str(sid)}, 'INVALID_PARAMS')
        client.call('script.unload', {'script_id': sid})
        client.call('session.reset')
        reset = client.call('events.poll')
        checks['reset_clears_queue'] = reset['events'] == [] and reset['dropped_total'] == 0
    report = {'passed': all(checks.values()), 'serial': serial, 'pid': pid,
              'checks': checks, 'events_received': len(events), 'events_dropped': dropped}
    if not report['passed']:
        raise AssertionError(report)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--pid', type=int, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = verify(args.serial, args.pid)
    args.output.write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result, indent=2))
