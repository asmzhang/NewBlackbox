"""Read-only native observation using exact instance bindings and the existing event channel."""
import argparse
import json
from pathlib import Path
import time
from engine_client import EngineClient
from check_target_compatibility import resume_target


class NativeObserver:
    def __init__(self, client, instance_id, symbols, max_samples=16):
        if not 1 <= max_samples <= 256 or not 1 <= len(symbols) <= 32:
            raise ValueError('Use 1..32 symbols and 1..256 samples per symbol')
        self.client = client
        self.script_id = None
        self.binding = client.call('module.bind', {'instance_id': instance_id})
        self.events = []
        self.dropped = 0
        self.resolved = []
        try:
            addresses = set()
            for name in symbols:
                symbol = client.call('symbol.resolve', {'binding': self.binding['binding'], 'symbol': name})
                if symbol['address'] not in addresses:
                    addresses.add(symbol['address'])
                    self.resolved.append(symbol)
            spec = {'instance_id': instance_id, 'symbols': self.resolved, 'maxSamples': max_samples}
            source = 'const __engineObserverSpec=' + json.dumps(spec) + ';\n' + (Path(__file__).parent / 'scripts/native-observer.js').read_text(encoding='utf-8')
            self.script_id = client.call('script.load', {'name': 'native-readonly-observer', 'source': source})['script_id']
            self.wait_for('observer-ready')
        except BaseException:
            self.close()
            raise

    def poll(self):
        batch = self.client.call('events.poll', {'max_events': 16})
        self.dropped = batch['dropped_total']
        self.events.extend(batch['events'])
        for event in batch['events']:
            if event['message']['type'] == 'error':
                raise RuntimeError(event['message'])
        return batch['events']

    def wait_for(self, name, nonce=None, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.poll()
            for event in reversed(self.events):
                payload = event['message'].get('payload', {})
                if payload.get('event') == name and (nonce is None or payload.get('nonce') == nonce):
                    return payload
            time.sleep(.05)
        raise TimeoutError('Observer event missing: ' + name)

    def status(self, stop=False):
        nonce = str(time.monotonic_ns())
        self.client.call('script.post', {'script_id': self.script_id,
            'message': {'type': 'observer-control', 'command': 'stop' if stop else 'status', 'nonce': nonce}})
        return self.wait_for('observer-status', nonce)

    def close(self):
        if self.script_id is not None:
            self.client.call('script.unload', {'script_id': self.script_id})
            self.script_id = None
        if self.binding is not None:
            self.client.call('module.release', {'binding': self.binding['binding']})
            self.binding = None

    def __enter__(self): return self
    def __exit__(self, *_): self.close()


def observe(serial, pid, module_name, symbols, exercise_ui, seconds, max_samples):
    with EngineClient(serial, pid, timeout=20) as client:
        matches = client.call('module.instances', {'name': module_name})['instances']
        if len(matches) != 1:
            raise ValueError('Use the SDK with an explicit instance_id when a name is absent or ambiguous')
        with NativeObserver(client, matches[0]['instance_id'], symbols, max_samples) as observer:
            if exercise_ui:
                if client.info['package'] != 'com.twuppt.oeghtzfdih':
                    raise ValueError('--exercise-ui applies only to the supplied notebook')
                resume_target(client._adb)
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                observer.poll()
                time.sleep(.1)
            active = observer.status()
            stopped = observer.status(stop=True)
            start = len(observer.events)
            if exercise_ui:
                resume_target(client._adb)
            after = observer.status()
            after_events = observer.events[start:]
            entries = [e['message']['payload'] for e in observer.events
                       if e['message'].get('payload', {}).get('event') == 'native-enter']
            exits = [e['message']['payload'] for e in observer.events
                     if e['message'].get('payload', {}).get('event') == 'native-leave']
            checks = {
                'observer_stopped': stopped['stopped'] and after['stopped'],
                'no_events_after_stop': not any(e['message'].get('payload', {}).get('event') in {'native-enter', 'native-leave'} for e in after_events),
                'counts_stable_after_stop': stopped['counts'] == after['counts'],
                'no_dropped_events': observer.dropped == 0,
                'target_alive': client.call('runtime.describe')['pid'] == pid,
            }
            return {'passed': all(checks.values()), 'serial': serial, 'pid': pid,
                    'module': observer.binding, 'resolved': observer.resolved, 'checks': checks,
                    'natural_calls_observed': bool(entries), 'active_status': active,
                    'entry_events': entries, 'leave_events': exits,
                    'scope': 'Original calls preserved; no arguments, return values or pointed-to data were read or changed. No business function was actively invoked.'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--pid', type=int, required=True)
    parser.add_argument('--module', required=True)
    parser.add_argument('--symbol', action='append', required=True)
    parser.add_argument('--exercise-ui', action='store_true')
    parser.add_argument('--seconds', type=float, default=5)
    parser.add_argument('--max-samples', type=int, default=16)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if not 0 <= args.seconds <= 60:
        parser.error('--seconds must be 0..60')
    result = observe(args.serial, args.pid, args.module, args.symbol, args.exercise_ui,
                     args.seconds, args.max_samples)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=True, indent=2))
    if not result['passed']:
        raise SystemExit(1)
