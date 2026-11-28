"""Accept P1-core ArtMethod -> SO instance bindings through the managed Java service."""
import argparse
import json
from pathlib import Path, PurePosixPath
import traceback

from engine_session import TargetSession, JavaServiceError, JavaWaitTimeout
from fixture_control import start_fixture, PACKAGE

FIXTURE = 'dev.nativeengine.fixture.Fixture'
ASYNC = 'dev.nativeengine.fixture.AsyncFixture'


def verify(serial, pid):
    checks, evidence = {}, {}

    def check(name, condition):
        checks[name] = bool(condition)
        if not condition:
            raise AssertionError(name)

    with TargetSession(serial, pid, timeout=15) as s:
        if s.runtime['package'] != PACKAGE:
            raise AssertionError('Only run active acceptance on our fixture')
        description = s.java('describe')
        check('existing_describe_contract_unchanged',
              description['native_addresses'] is False and description['hard_cancellation'] is False)

        # RegisterNatives in JNI_OnLoad: jniCode already points into libengine_fixture.so.
        registered = s.java_native_binding(FIXTURE, 'nativeAdd', ['int', 'int'], 'int')
        evidence['registered'] = registered
        check('registered_resolved', registered['native_address_state'] == 'resolved')
        check('registered_so_instance', registered['so_instance'] is not None and
              registered['so_instance']['name'].find('engine_fixture') != -1)
        check('registered_path_offset',
              PurePosixPath(registered['so_instance']['path']).name == 'libengine_fixture.so' and
              0 <= registered['so_instance']['offset'] < registered['so_instance']['size'])
        check('registered_symbol_distance_gt_zero_ignored', registered['symbol_name'] is None)
        check('registered_source_heuristic', registered['source'] in {'RegisterNatives', 'unknown'})
        check('registered_quickcode_is_trampoline', registered['quick_code']['is_art_trampoline'] is True)
        check('registered_no_initialization', registered['initialization_requested'] is False)

        # Static JNIEXPORT declared but not yet called: jniCode still in libart trampoline.
        unresolved = s.java_native_binding(ASYNC, 'nativeGate', ['int', 'int'], 'int')
        evidence['unresolved_before_call'] = unresolved
        check('unresolved_state', unresolved['native_address_state'] == 'trampoline')
        check('unresolved_source', unresolved['source'] == 'unresolved')
        check('unresolved_so_is_art', unresolved['so_instance'] is not None and
              unresolved['so_instance']['path'].find('libart.so') != -1)

        # Trigger a nonblocking call, then resolve again: exact JNIEXPORT symbol is now known.
        try:
            s.call_java(ASYNC, 'nativeState', ['int'], 'int', [{'type': 'int', 'value': 0}],
                        static=True, timeout=5)
        except (JavaServiceError, JavaWaitTimeout) as error:
            evidence['native_state_call_error'] = str(error)
        state = s.java_native_binding(ASYNC, 'nativeState', ['int'], 'int')
        evidence['jnimedia_after_call'] = state
        check('jnimedia_resolved', state['native_address_state'] == 'resolved')
        check('jnimedia_symbol_exact', state['symbol_name'] == 'Java_dev_nativeengine_fixture_AsyncFixture_nativeState')
        check('jnimedia_source_highexport', state['source'] == 'JNIEXPORT' and state['source_confidence'] == 'high')
        check('jnimedia_so_instance', state['so_instance'] is not None and
              state['so_instance']['name'].find('engine_fixture') != -1)

        # Loader identity is preserved in the declaration evidence.
        check('loader_identity_present', state['declaration']['loader_id'] == description['target_loader_id'])

        # Exact signature is mandatory.
        try:
            s.java_native_binding(FIXTURE, 'nativeAdd', ['int'], 'int')
        except JavaServiceError as error:
            evidence['signature_rejection'] = error.error
            check('exact_signature_required', error.kind == 'SIGNATURE_NOT_FOUND')
        else:
            raise AssertionError('exact_signature_required')

    return {'passed': all(checks.values()), 'checks': checks, 'serial': serial, 'pid': pid, 'evidence': evidence,
            'scope': 'P1-core post-attach ArtMethod jniCode to SO-instance mapping on our own fixture.'}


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
    print(json.dumps({k: v for k, v in result.items() if k != 'evidence'}, ensure_ascii=True, indent=2))
    if not result['passed']:
        raise SystemExit(1)
