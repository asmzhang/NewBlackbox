"""Accept the E1 programmable active-call kernel on the self-built fixture."""
import argparse
import json
from pathlib import Path
import traceback

from e1_call_kernel import E1CallKernel, BudgetError, UnsupportedError, join_strength, primitive
from engine_session import TargetSession
from evidence_ledger import EvidenceLedger
from fixture_control import start_fixture, PACKAGE
from baseline_reports import bootstrap

FIXTURE = 'dev.nativeengine.fixture.Fixture'
ASYNC = 'dev.nativeengine.fixture.AsyncFixture'


def verify(serial, pid):
    checks, evidence = {}, {}
    ledger = EvidenceLedger('e1-acceptance')

    def check(name, condition):
        checks[name] = bool(condition)
        if not condition:
            raise AssertionError(name)

    with TargetSession(serial, pid, timeout=15) as s:
        if s.runtime['package'] != PACKAGE:
            raise AssertionError('Only run active acceptance on our fixture')
        kernel = E1CallKernel(s, ledger)
        gate = kernel.capability_gate()
        evidence['capability_gate'] = gate
        check('capability_gate_supported', gate['supported'] is True and gate['runtime_revision'] >= 3)

        java_spec = {
            'kind': 'java',
            'target': {
                'class_name': FIXTURE, 'method': 'nativeAdd',
                'argument_types': ['int', 'int'], 'return_type': 'int',
                'static': True, 'loader_id': 'target',
            },
            'arguments': [{'type': 'int', 'value': 20}, {'type': 'int', 'value': 22}],
            'budget': {'timeout_ms': 10000, 'max_calls_per_batch': 1, 'release_after': True},
        }
        java_result = kernel.invoke(java_spec)
        evidence['java_call'] = java_result
        check('java_typed_call_succeeded', java_result['state'] == 'succeeded')
        check('java_typed_call_value', primitive(java_result['result']) == 42)

        instances = s.modules('libengine_fixture.so')['instances']
        check('native_instance_available', bool(instances))
        instance_id = instances[0]['instance_id']
        native_spec = {
            'kind': 'native',
            'target': {'instance_id': instance_id, 'symbol': 'fixture_add', 'return_type': 'i32'},
            'arguments': [{'type': 'i32', 'value': 20}, {'type': 'i32', 'value': 22}],
            'budget': {'timeout_ms': 10000, 'max_calls_per_batch': 1, 'release_after': True},
        }
        native_result = kernel.invoke(native_spec)
        evidence['native_call'] = native_result
        check('native_typed_call_succeeded', native_result['state'] == 'succeeded')
        check('native_typed_call_value', primitive(native_result.get('value', native_result['result'])) == 42)

        batch_specs = []
        for a, b in [(1, 2), (3, 4), (5, 6)]:
            spec = json.loads(json.dumps(java_spec))
            spec['arguments'] = [{'type': 'int', 'value': a}, {'type': 'int', 'value': b}]
            spec['budget']['max_calls_per_batch'] = 3
            batch_specs.append(spec)
        batch = kernel.batch(batch_specs, max_calls=3)
        evidence['batch'] = {'count': batch['count'], 'results': batch['results']}
        check('batch_three_calls', batch['count'] == 3)
        check('batch_values', [primitive(r['result']) for r in batch['results']] == [3, 7, 11])

        try:
            kernel.batch(batch_specs + [java_spec], max_calls=3)
        except BudgetError as error:
            evidence['batch_budget_rejection'] = str(error)
            check('batch_budget_enforced', True)
        else:
            check('batch_budget_enforced', False)

        bad_timeout = json.loads(json.dumps(java_spec))
        bad_timeout['budget']['timeout_ms'] = 30001
        try:
            kernel.invoke(bad_timeout)
        except BudgetError as error:
            evidence['timeout_budget_rejection'] = str(error)
            check('timeout_budget_enforced', True)
        else:
            check('timeout_budget_enforced', False)

        bad_type = json.loads(json.dumps(java_spec))
        bad_type['target']['argument_types'] = ['unsupported.type', 'int']
        bad_type['arguments'][0]['type'] = 'unsupported.type'
        try:
            kernel.invoke(bad_type)
        except UnsupportedError as error:
            evidence['unsupported_type_rejection'] = str(error)
            check('unsupported_type_rejected', True)
        else:
            check('unsupported_type_rejected', False)

        records = ledger.records
        evidence['ledger_summary'] = {
            'total': len(records),
            'event_counts': {
                name: sum(1 for r in records if r['event_type'] == name)
                for name in ['capability_gate', 'active_call_submitted', 'active_call_result', 'call_invalidation']
            },
        }
        check('capability_gate_written_observed',
              any(r['event_type'] == 'capability_gate' and r['evidence_level'] == 'observed' for r in records))
        check('call_results_written_observed',
              sum(1 for r in records if r['event_type'] == 'active_call_result' and r['evidence_level'] == 'observed') >= 5)
        check('tombstones_written',
              sum(1 for r in records if r['event_type'] == 'call_invalidation' and r['raw'].get('tombstone') is True) >= 5)

        # Cross-report join strength: RegisterNatives loader is explicitly unknown.
        bootstrap(Path(__file__).resolve().parents[1] / 'artifacts')
        join_ledger = EvidenceLedger('e1-join')
        join_ledger.import_register_natives(Path(__file__).resolve().parents[1] / 'artifacts' / 'p2-core-b-registernatives.json')
        join_ledger.import_binding(Path(__file__).resolve().parents[1] / 'artifacts' / 'p1-core-acceptance.json')
        registers = join_ledger.query(event_type='register_natives')
        bindings = join_ledger.query(event_type='native_binding_snapshot')
        native_add_register = next((r for r in registers if r['subject'].get('method') == 'nativeAdd'), None)
        native_add_binding = next((r for r in bindings if r['subject'].get('method') == 'nativeAdd'), None)
        check('join_inputs_present', native_add_register is not None and native_add_binding is not None)
        strength = join_strength(native_add_register, native_add_binding)
        evidence['join_strength'] = strength
        check('missing_loader_join_is_partial', strength == 'partial')

    return {
        'passed': all(checks.values()), 'checks': checks, 'serial': serial, 'pid': pid,
        'evidence': evidence, 'ledger': ledger.to_dict(),
        'scope': 'E1 orchestrates existing typed Java/native calls with budget, gates, and E0 observed writeback; no new hooks.',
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
