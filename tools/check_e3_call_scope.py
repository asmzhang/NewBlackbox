"""Accept the E3 multi-source call-scope kernel on the local fixture."""
import argparse
import json
from pathlib import Path
import traceback

from e1_call_kernel import UnsupportedError, primitive
from e3_call_scope import (
    E3CallScope,
    JAVA_EVENTS,
    NATIVE_EVENTS,
    ScopeBudgetError,
    TERMINAL,
    TRACE_EVENTS,
    validate_scope_spec,
)
from engine_session import TargetSession
from evidence_ledger import EvidenceLedger
from fixture_control import start_fixture, PACKAGE

FIXTURE = 'dev.nativeengine.fixture.Fixture'


def verify(serial, pid):
    checks, evidence = {}, {}
    ledger = EvidenceLedger('e3-acceptance')

    def check(name, condition):
        checks[name] = bool(condition)
        if not condition:
            raise AssertionError(name)

    with TargetSession(serial, pid, timeout=15) as session:
        if session.runtime['package'] != PACKAGE:
            raise AssertionError('Only run E3 acceptance on our fixture')
        instances = session.modules('libengine_fixture.so')['instances']
        check('fixture_instance_available', bool(instances))
        instance = instances[0]
        kernel = E3CallScope(session, ledger)

        gate = kernel.capability_gate()
        evidence['capability_gate'] = gate
        check('capability_gate_supported', gate['supported'] is True)

        spec = {
            'instance_id': instance['instance_id'],
            'class_name': FIXTURE,
            'method': 'nativeAdd',
            'argument_types': ['int', 'int'],
            'symbol': 'fixture_add',
            'module': 'libengine_fixture.so',
            'path_fragment': '/dev.nativeengine.fixture/lib/',
            'loader_id': 'unknown',
            'duration_ms': 10000,
            'max_samples': 32,
            'max_blocks': 2048,
            'max_ms': 200,
            'max_calls': 32,
            'max_events': 256,
            'budget': {'timeout_ms': 10000},
            'arguments': [{'type': 'int', 'value': 20}, {'type': 'int', 'value': 22}],
            'return_type': 'int',
            'static': True,
        }
        result = kernel.run_scope(spec)
        # Java calls surface their payload in `result`; a Java call has no
        # top-level `value`, so do not prefer a present-but-null `value`.
        value = primitive(result['call_result'].get('result'))
        evidence['scope'] = {
            'scope_id': result['scope_id'],
            'call_id': result['call_id'],
            'call_state': result['call_result']['state'],
            'call_value': value,
            'tasks': result['tasks'],
            'event_count': result['event_count'],
            'observed_event_count': result['observed_event_count'],
            'sources': result['sources'],
            'completeness': result['completeness'],
        }
        check('scoped_call_succeeded', result['call_result']['state'] == 'succeeded')
        check('scoped_call_value', value == 42)
        check('scope_partial_with_unknown_loader', result['completeness'] == 'partial')
        check('three_sources_present', set(result['sources']) == {'java', 'native', 'trace'})
        check('scope_events_observed', result['event_count'] > 0)

        sources = {event['source'] for event in result['events']}
        names_by_source = {
            source: {event['event'] for event in result['events'] if event['source'] == source}
            for source in sources
        }
        check('java_observer_events', bool(names_by_source.get('java', set()) & JAVA_EVENTS))
        check('native_observer_events', bool(names_by_source.get('native', set()) & NATIVE_EVENTS))
        check('trace_observer_events', bool(names_by_source.get('trace', set()) & TRACE_EVENTS))
        check('tasks_terminal', all(session.tasks[task_id].state in TERMINAL
                                    for task_id in result['tasks'].values()))

        records = ledger.records
        check('call_scope_armed_written',
              any(r['event_type'] == 'call_scope_armed' and r['evidence_level'] == 'observed' for r in records))
        check('call_scope_events_written',
              any(r['event_type'] == 'call_scope_event' and r['evidence_level'] == 'observed' for r in records))
        check('call_scope_link_written',
              any(r['event_type'] == 'call_scope_link' and r['evidence_level'] == 'observed' for r in records))
        link_records = ledger.query(event_type='call_scope_link')
        check('call_id_linked',
              bool(link_records) and all(r['subject'].get('call_id') == result['call_id']
                                         for r in link_records))
        check('source_call_id_kept_task_local',
              all('task-local' in r['raw'].get('link_rule', '') for r in link_records))
        check('no_fabricated_register_natives',
              not any(r['event_type'] == 'register_natives' for r in records))

        truncated_spec = json.loads(json.dumps(spec))
        truncated_spec['max_events'] = 1
        truncated_result = kernel.run_scope(truncated_spec)
        evidence['truncated_case'] = {
            'truncated': truncated_result['truncated'],
            'event_count': truncated_result['event_count'],
            'observed_event_count': truncated_result['observed_event_count'],
        }
        check('event_ceiling_truncated', truncated_result['truncated'] is True)
        check('event_ceiling_retained', truncated_result['event_count'] == 1)
        check('scope_event_truncated_written',
              any(r['event_type'] == 'scope_event_truncated' and r['evidence_level'] == 'observed'
                  for r in ledger.records))

        bad_events = json.loads(json.dumps(spec))
        bad_events['max_events'] = 513
        try:
            validate_scope_spec(bad_events)
        except ScopeBudgetError as error:
            evidence['reject_events'] = str(error)
            check('reject_events_budget', True)
        else:
            check('reject_events_budget', False)

        bad_blocks = json.loads(json.dumps(spec))
        bad_blocks['max_blocks'] = 8193
        try:
            validate_scope_spec(bad_blocks)
        except ScopeBudgetError as error:
            evidence['reject_blocks'] = str(error)
            check('reject_blocks_budget', True)
        else:
            check('reject_blocks_budget', False)

        bad_call = json.loads(json.dumps(spec))
        bad_call['return_type'] = 'i128'
        try:
            validate_scope_spec(bad_call)
        except UnsupportedError as error:
            evidence['invalid_call_rejection'] = str(error)
            check('invalid_call_rejected_before_arm', True)
        else:
            check('invalid_call_rejected_before_arm', False)

        ledger_summary = {
            'total': len(ledger.records),
            'event_counts': {
                name: sum(1 for r in ledger.records if r['event_type'] == name)
                for name in ['e3_capability_gate', 'call_scope_armed', 'call_scope_event',
                             'call_scope_link', 'scope_event_truncated', 'call_scope_failed']
            },
        }
        evidence['ledger_summary'] = ledger_summary
        check('all_ledger_events_are_observed',
              all(r['evidence_level'] == 'observed' for r in ledger.records))

    return {
        'passed': all(checks.values()),
        'checks': checks,
        'serial': serial,
        'pid': pid,
        'evidence': evidence,
        'ledger': ledger.to_dict(),
        'scope': 'E3 orchestrates existing Java/native observers plus bounded native trace around one typed call; unknown loader stays partial, all evidence is observed, no full causal claim.',
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--pid', type=int)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        result = verify(args.serial, args.pid or start_fixture(args.serial)[0])
    except Exception as error:
        result = {'passed': False, 'error': str(error), 'traceback': traceback.format_exc()}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({k: v for k, v in result.items() if k not in ('evidence', 'ledger')}, ensure_ascii=True, indent=2))
    if not result['passed']:
        raise SystemExit(1)
