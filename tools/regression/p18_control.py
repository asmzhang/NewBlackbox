"""P18 regression driver: four multi-script Java-hook variants against the
engine's standard Gadget endpoint (committed copy of the historical
work/p18_control.py so fresh clones can run tools/regression/run_regression.py).

Variants:
  plain_unload   unload a no-Java script -> other script's hook must survive
                 (after == before == {52, 'hello, test-B'})
  native_unload  native-only script (Interceptor.attach malloc + detach) is harmless
                 (after == {52, 'hello, test'})
  same_method    two hooks on javaValue (then unload the first); the second chain
                 must survive (after.value == 142 = 42 + 100; 42 means reverted)
  reload_after   two scripts, unload both, reload a third (after_reload == {52, 'hello, test'})

Usage: python tools/regression/p18_control.py <variant> [--serial <id>]
Reports: artifacts/p18-ctl-<variant>.json
"""
from pathlib import Path
import json
import subprocess
import sys
import time
import traceback
import frida

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / 'tools'))
from fixture_control import start_fixture, PACKAGE  # noqa: E402
from constants import HOST_APP as host  # noqa: E402

# Default device is the primary regression phone; --serial overrides.
serial = '3e6f1443'
directory = '/data/user/0/' + host + '/blackbox/data/user/0/' + PACKAGE + '/files/'
profile = directory + 'nativeengine-resident.json'
state_path = directory + 'nativeengine-resident-state.json'

VALUE_HOOK = "const valueMethod=target.javaValue.overload('int');valueMethod.implementation=function(i){return valueMethod.call(this,i)+10;};"
GREET_HOOK = "const greetMethod=target.javaGreeting.overload('java.lang.String');greetMethod.implementation=function(s){return String(greetMethod.call(this,s))+'-B';};"
BOTH_HOOK = VALUE_HOOK + GREET_HOOK
VALUE_HOOK_100 = "const valueMethod100=target.javaValue.overload('int');valueMethod100.implementation=function(i){return valueMethod100.call(this,i)+100;};"

# Stock frida reproduces both defects on its own 16.7.19 server (the artifact
# behind work/official_fixture_two.py and work/official_fixture_unload.py), so
# these two variants record evidence instead of gating the build. A crash is
# still a crash: the JSON keeps the error and the crash buffer for triage.
UPSTREAM_LIMITATION = (
    'frida does not support replacing methods from more than one script; '
    'stock 16.7.19 fails the same way (SIGSEGV in HandleFault for same_method, '
    'hook reverting on first unload for reload_after)')
XFAIL_VARIANTS = {'same_method', 'reload_after'}


def adb(*args):
    return subprocess.run(['adb', '-s', serial, *args], capture_output=True, check=True).stdout


source = r"""
let target = null;
function ready() { return new Promise((resolve, reject) => Java.perform(() => {
  try {
    Java.enumerateClassLoaders({ onMatch(loader) {
      if (target !== null) return;
      try { target = Java.ClassFactory.get(loader).use('dev.nativeengine.fixture.Fixture'); } catch (_) {}
    }, onComplete() {} });
    if (target === null) throw new Error('fixture loader missing');
    INSTALL
    resolve(true);
  } catch (e) { reject(e); }
})); }
rpc.exports = {
  ready,
  values() { return new Promise((resolve, reject) => Java.perform(() => {
    try { resolve({ value: target.javaValue(41), greeting: String(target.javaGreeting('test')) }); }
    catch (e) { reject(e); }
  })); }
};
"""

# No Java API at all: must not create a Java Bridge in this script instance.
plain = r"""
rpc.exports = { ping() { return 1; } };
"""

native_only = r"""
let count = 0;
const probe = Interceptor.attach(Module.findExportByName('libc.so', 'malloc'), { onEnter() { count++; } });
rpc.exports = { ping() { return count; }, detach() { probe.detach(); } };
"""

diagnostic = r"""
const art=Process.getModuleByName('libart.so');
const names=['art_quick_generic_jni_trampoline','art_quick_to_interpreter_bridge','art_quick_resolution_trampoline'];
const pool=[...art.enumerateSymbols(),...art.enumerateExports()];
const entries=names.map(name=>{const s=pool.find(x=>x.name===name);return {name,address:s!==undefined?s.address:null};});
rpc.exports={snapshot(){return entries.map(e=>({name:e.name,address:e.address!==null?String(e.address):null,bytes:e.address!==null?Array.from(new Uint8Array(e.address.readByteArray(32))):[]}));}};
"""

variant = sys.argv[1] if len(sys.argv) > 1 else 'plain_unload'
# cross-device runs: accept --serial <id> (runner passes it; module default is the primary device)
if '--serial' in sys.argv:
    serial = sys.argv[sys.argv.index('--serial') + 1]
report = {'variant': variant, 'passed': False, 'stages': []}
scripts = []
session = port = None
previous = subprocess.run(['adb', '-s', serial, 'shell', 'run-as', host, 'cat', profile], capture_output=True)


def write(data):
    subprocess.run(['adb', '-s', serial, 'shell', 'run-as', host, 'sh', '-c', '"cat > ' + profile + '"'], input=data, capture_output=True, check=True)


def hook_script(text, name, install):
    script = session.create_script(source.replace('INSTALL', install), name=name, runtime='qjs')
    scripts.append(script)
    script.load()
    script.exports_sync.ready()
    return script


def drop(script):
    script.unload()
    scripts.remove(script)


try:
    write(json.dumps({'package': PACKAGE, 'enabled': True}).encode())
    pid, _ = start_fixture(serial)
    report['pid'] = pid
    # drop state left behind by a dead/crashed resident pid so nothing latches onto it
    adb('shell', 'run-as', host, 'rm', '-f', state_path)
    state = None
    for _ in range(200):
        raw = adb('exec-out', 'run-as', host, 'cat', state_path)
        try:
            state = json.loads(raw)
        except Exception:
            state = None
        if state is not None and state.get('pid') == pid and state.get('status') == 'active':
            break
        time.sleep(.05)
    if state is None:
        raise RuntimeError('resident state never matched pid ' + str(pid))
    report['resident'] = {'pid': state.get('pid'), 'endpoint': state.get('endpoint'), 'runtime': state.get('runtime_id')}
    port = int(adb('forward', 'tcp:0', 'tcp:' + str(state['endpoint']['port'])).strip())
    remote = frida.get_device_manager().add_remote_device('127.0.0.1:' + str(port), token=state['endpoint']['token'])
    session = remote.attach(pid)

    def load(text, name):
        script = session.create_script(text, name=name, runtime='qjs')
        scripts.append(script)
        script.load()
        return script

    diag = load(diagnostic, 'diagnostic')

    def stage(name):
        report['stages'].append({'stage': name, 'entries': diag.exports_sync.snapshot()})
        print(name, flush=True)

    stage('baseline')

    if variant == 'plain_unload':
        first = hook_script(source, 'hooked', BOTH_HOOK)
        stage('hooked')
        report['before'] = first.exports_sync.values()
        other = load(plain, 'plain')
        report['plain_ping'] = other.exports_sync.ping()
        drop(other)
        stage('plain_unloaded')
        report['after'] = first.exports_sync.values()
        report['expectation'] = 'after == before == {52, hello test-B}'
        report['passed'] = report['after'] == {'value': 52, 'greeting': 'hello, test-B'}

    elif variant == 'same_method':
        first = hook_script(source, 'value_10', VALUE_HOOK)
        stage('first_hook')
        second = hook_script(source, 'value_100', VALUE_HOOK_100)
        stage('second_hook')
        report['before'] = second.exports_sync.values()
        drop(first)
        stage('first_unloaded')
        report['after'] = second.exports_sync.values()
        # Fixture.javaValue(41) returns 42 (input + 1), so the surviving +100 hook yields 142.
        # 42 would mean the second hook was reverted; 152 would mean both hooks chained.
        report['expectation'] = '142 keeps the second chain (42 + 100); 42 means the second hook was reverted'
        report['passed'] = report['after'] == {'value': 142, 'greeting': 'hello, test'}
        report['upstream_limitation'] = UPSTREAM_LIMITATION
        report['xfail'] = True

    elif variant == 'native_unload':
        first = hook_script(source, 'hooked', VALUE_HOOK)
        stage('first_hook')
        other = load(native_only, 'native')
        report['native_ping'] = other.exports_sync.ping()
        other.exports_sync.detach()
        drop(other)
        stage('native_unloaded')
        report['after'] = first.exports_sync.values()
        report['expectation'] = 'after.value == 52 means a native-only script unload is harmless'
        report['passed'] = report['after'] == {'value': 52, 'greeting': 'hello, test'}

    elif variant == 'reload_after':
        first = hook_script(source, 'value_hook', VALUE_HOOK)
        stage('first_hook')
        second = hook_script(source, 'greeting_hook', GREET_HOOK)
        stage('second_hook')
        report['before'] = second.exports_sync.values()
        drop(first)
        stage('first_unloaded')
        report['after_first'] = second.exports_sync.values()
        drop(second)
        stage('second_unloaded')
        third = hook_script(source, 'third', VALUE_HOOK)
        stage('third_hook')
        report['after_reload'] = third.exports_sync.values()
        report['expectation'] = 'after_reload.value == 52 means the half-restored entry points still accept a fresh hook'
        report['passed'] = report['after_reload'] == {'value': 52, 'greeting': 'hello, test'}
        report['upstream_limitation'] = UPSTREAM_LIMITATION
        report['xfail'] = True

    else:
        raise RuntimeError('unknown variant ' + variant)
except Exception as error:
    report.update(error=str(error), traceback=traceback.format_exc())
    if variant in XFAIL_VARIANTS:
        report['upstream_limitation'] = UPSTREAM_LIMITATION
        report['xfail'] = True
finally:
    for script in reversed(scripts):
        try:
            script.unload()
        except Exception:
            pass
    if session is not None:
        try:
            session.detach()
        except Exception:
            pass
    if port is not None:
        try:
            adb('forward', '--remove', 'tcp:' + str(port))
        except Exception:
            pass
    if previous.returncode == 0:
        write(previous.stdout)
    else:
        try:
            adb('shell', 'run-as', host, 'rm', '-f', profile)
        except Exception as cleanup_error:
            report['cleanup_error'] = str(cleanup_error)
    try:
        report['crash_log'] = adb('logcat', '-b', 'crash', '-d', '-v', 'threadtime').decode('utf-8', 'replace')
    except Exception as log_error:
        report['crash_log_error'] = str(log_error)
    (root / 'artifacts' / ('p18-ctl-' + variant + '.json')).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
print(json.dumps({k: v for k, v in report.items() if k not in {'stages', 'crash_log'}}, ensure_ascii=True, indent=2))
