'use strict';
const testSpec = __engineFixtureTraceSpec;
const tracer = new EngineScopedNativeTrace(testSpec.trace);
const selected = Process.findModuleByAddress(ptr(testSpec.module.base));
if (selected === null || !selected.base.equals(ptr(testSpec.module.base)) ||
    selected.path !== testSpec.module.path) throw new Error('Fixture instance disappeared');
if (testSpec.decoy !== undefined) {
  const decoy = Process.findModuleByAddress(ptr(testSpec.decoy.base));
  if (decoy === null || !decoy.base.equals(ptr(testSpec.decoy.base))) throw new Error('Fixture decoy disappeared');
  tracer.moduleAdded(decoy);
}
tracer.moduleAdded(selected);
if (testSpec.mode === 'cancel') tracer.stop('manual');
let delayed = false;
const delay = testSpec.mode === 'time' || testSpec.mode === 'manual';
if (delay) {
  const sleep = new NativeFunction(Process.getModuleByName('libc.so').getExportByName('usleep'), 'int', ['uint']);
  Interceptor.attach(ptr(testSpec.step), {
    onEnter() {
      if (tracer.active && !delayed) {
        delayed = true;
        send({ event: 'fixture-delay-enter', tid: Process.getCurrentThreadId() });
        sleep(testSpec.mode === 'manual' ? 100000 : 30000);
        send({ event: 'fixture-delay-leave', tid: Process.getCurrentThreadId() });
      }
    }
  });
}
Interceptor.attach(ptr(testSpec.address), {
  onEnter() {
    this.owner = false;
    // The capacity test is driven through our typed RPC worker, while the App loop stays on main.
    if (testSpec.mode === 'max_samples' && Process.getCurrentThreadId() === Process.id) return;
    this.owner = tracer.enter(selected, testSpec.trace.symbol, ptr(testSpec.address));
  },
  onLeave(value) {
    if (this.owner) {
      tracer.leave();
      send({ event: 'fixture-trace-value', value: value.toInt32(), tid: Process.getCurrentThreadId() });
    }
  }
});
Interceptor.flush();
send({ event: 'fixture-scoped-ready', mode: testSpec.mode });

function receive() {
  recv('fixture-trace-control', message => {
    if (message.command === 'stop') tracer.stop('manual');
    if (message.command === 'verify') {
      Java.perform(() => Java.scheduleOnMainThread(() => {
        const Fixture = Java.use('dev.nativeengine.fixture.Fixture');
        const deliveredBefore = tracer.native.field(8);
        const value = Fixture.nativeTrace(10);
        send({ event: 'fixture-main-state', delivered_before: deliveredBefore,
          delivered_after: tracer.native.field(8), trace: tracer.describe(), value: value,
          native_value: Fixture.nativeAdd(20, 22), tid: Process.getCurrentThreadId() });
      }));
    }
    receive();
  });
}
receive();
