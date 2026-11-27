"""Read-only Java declaration indexing of the supplied APK. No business method invocation."""
import argparse
import json
from pathlib import Path
import traceback

from check_target_compatibility import PACKAGE, start_fresh
from engine_session import TargetSession, JavaServiceError


def verify(serial, pid, max_classes=24):
    if not 3 <= max_classes <= 64: raise ValueError('max_classes must be in 3..64')
    checks, classes, indexes = {}, [], []
    with TargetSession(serial, pid, timeout=15) as s:
        if s.runtime['package'] != PACKAGE: raise AssertionError('Select the supplied APK in BlackBox')
        info = s.java('describe')
        checks['target_loader_matches_runtime'] = info['target_loader'] == s.runtime['class_loader']
        checks['protected_loader_visible'] = 'code_cache' in info['target_loader']
        part = s.java('classes', {'prefix': PACKAGE + '.', 'limit': 32})
        snapshot = part['snapshot']
        while True:
            classes.extend(part['items'])
            if part['next_offset'] is None: break
            part = s.java('classes', {'snapshot': snapshot, 'offset': part['next_offset'], 'limit': 32})
        checks['loaded_business_names_visible'] = bool(classes)
        # This installed target has libmmkv; use only runtime-observed dependency class names.
        dependency = s.java('classes', {'prefix': 'com.tencent.mmkv.', 'limit': 32})['items']
        native_wrappers = [name for name in dependency if name == 'com.tencent.mmkv.MMKV']
        selected = list(dict.fromkeys([PACKAGE + '.init.App', 'com.x.AgentActivity'] + native_wrappers + classes))[:max_classes]
        for name in selected:
            methods, offset = [], 0
            try:
                while True:
                    page = s.java_methods(name, offset=offset, limit=8)
                    methods.extend(page['items'])
                    if page['next_offset'] is None: break
                    offset = page['next_offset']
                indexes.append({'class_name': name, 'loader_id': page['loader_id'], 'loader': page['loader'],
                                'total': page['total'], 'methods': methods, 'invoked': False})
            except JavaServiceError as error:
                indexes.append({'class_name': name, 'error': error.error, 'invoked': False})
        checks['application_declarations_resolved'] = any(row['class_name'] == PACKAGE + '.init.App' and 'error' not in row for row in indexes)
        checks['agent_declarations_resolved'] = any(row['class_name'] == 'com.x.AgentActivity' and 'error' not in row for row in indexes)
        successful = [row for row in indexes if 'error' not in row]
        checks['indexed_pages_complete'] = all(len(row['methods']) == row['total'] for row in successful)
        checks['native_declarations_found'] = any(method['native'] for row in successful for method in row['methods'])
        checks['index_has_no_active_calls'] = all(row['invoked'] is False for row in indexes)
        checks['index_retains_no_business_objects'] = s.java('describe')['handles'] == 0
        checks['same_target_pid_after_index'] = s.status()['runtime']['pid'] == pid
        checks['no_event_loss'] = s.local_dropped == 0 and not any(s.remote_dropped.values())
        state = s.status()
    checks['service_disposed_on_disconnect'] = all(task.script_id is None for task in s.tasks.values())
    with TargetSession(serial, pid) as again:
        checks['target_alive_after_disconnect'] = again.status()['runtime']['pid'] == pid
    return {'passed': all(checks.values()), 'checks': checks, 'serial': serial, 'pid': pid,
            'loaded_names': classes, 'loaded_names_total': len(classes), 'dependency_names': dependency,
            'selected_classes': indexes,
            'state': state, 'scope': f'Only {len(selected)} selected loaded classes plus application/agent declarations; '
            'not all DEX definitions. No supplied-APK business method invoked. RegisterNatives/address association remains pending.'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--pid', type=int)
    parser.add_argument('--max-classes', type=int, default=24)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try: result = verify(args.serial, args.pid or start_fresh(args.serial)[0], args.max_classes)
    except Exception as error: result = {'passed': False, 'error': str(error), 'traceback': traceback.format_exc()}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({k: v for k, v in result.items() if k not in {'selected_classes', 'loaded_names', 'state'}}, ensure_ascii=True, indent=2))
    if not result['passed']: raise SystemExit(1)
