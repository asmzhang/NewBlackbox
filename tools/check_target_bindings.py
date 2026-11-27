"""Check selected real-app mappings and defined exports without executing business code."""
import argparse
import json
from pathlib import Path
from engine_client import EngineClient
from check_instrumentation import collect


def verify(serial, pid):
    records = []
    with EngineClient(serial, pid, timeout=20) as client:
        if client.info['package'] != 'com.twuppt.oeghtzfdih':
            raise AssertionError('Select the supplied notebook process inside BlackBox')
        for name in ['libmmkv.so', 'libn.so', 'libogre.so']:
            instances = client.call('module.instances', {'name': name})['instances']
            if not instances:
                raise AssertionError('Expected library is not loaded: ' + name)
            for instance in instances:
                binding = client.call('module.bind', {'instance_id': instance['instance_id']})
                source = """const base=ptr(%s);const module=Process.findModuleByAddress(base);
                  if(module===null||!module.base.equals(base))throw new Error('Instance mismatch');
                  send({event:'defined-exports',base:module.base,symbols:module.enumerateExports()
                    .filter(e=>e.type==='function'&&e.address.compare(base)>=0&&e.address.compare(base.add(module.size))<0)
                    .slice(0,8).map(e=>({name:e.name,address:e.address}))});""" % json.dumps(instance['base'])
                sid = client.call('script.load', {'source': source})['script_id']
                events = collect(client, ['defined-exports'])
                exported = next(e['message']['payload'] for e in events
                                if e['message'].get('payload', {}).get('event') == 'defined-exports')
                client.call('script.unload', {'script_id': sid})
                if not exported['symbols']:
                    raise AssertionError('No ordinary defined function export: ' + name)
                symbol = exported['symbols'][0]
                resolved = client.call('symbol.resolve', {'binding': binding['binding'], 'symbol': symbol['name']})
                after = client.call('module.instances', {'name': name})['instances']
                checks = {
                    'no_new_mapping': after == instances,
                    'selected_base': binding['base'] == instance['base'] == resolved['base'] == exported['base'],
                    'symbol_address_matches': resolved['address'] == symbol['address'],
                    'symbol_inside_instance': int(instance['base'], 16) <= int(resolved['address'], 16) < int(instance['base'], 16) + instance['size'],
                }
                client.call('module.release', {'binding': binding['binding']})
                records.append({'module': name, 'binding': binding, 'resolved': resolved,
                                'checks': checks, 'invoked': False})
        return {'passed': bool(records) and all(all(record['checks'].values()) for record in records),
                'serial': serial, 'pid': pid, 'bindings': records,
                'scope': 'Only mapping and export metadata was resolved. No target business function was invoked.'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--pid', type=int, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = verify(args.serial, args.pid)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=True, indent=2))
    if not result['passed']:
        raise SystemExit(1)
