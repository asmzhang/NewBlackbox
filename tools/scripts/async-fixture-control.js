'use strict';
// Only our own bounded test barriers. Never loaded into a user-supplied APK.
let testClass = null, testedFixture = null, testHook = null, ticks = 0, hits = 0, copy = null;
setInterval(() => ticks++, 20);
Java.perform(() => {
  Java.enumerateClassLoaders({ onMatch(loader) {
    if (testClass !== null) return;
    try {
      const factory = Java.ClassFactory.get(loader);
      const type = factory.use('dev.nativeengine.fixture.AsyncFixture');
      // Loader string shape varies per device: container path
      // `/data/user/0/HOST/blackbox/.../dev.nativeengine.fixture/` or installed
      // APK path `/data/app/~~…/dev.nativeengine.fixture-<hash>==/base.apk`.
      // Anchor the package directory without a trailing slash.
      if (String(type.class.getClassLoader()).indexOf('/dev.nativeengine.fixture') < 0) return;
      testClass = type; testedFixture = factory.use('dev.nativeengine.fixture.Fixture');
    } catch (_) {}
  }, onComplete() {} });
  if (testClass === null) throw new Error('Updated self-built fixture is required');
  testHook = testedFixture.javaValue.overload('int');
  testHook.implementation = function (value) { hits++; return testHook.call(this, value); };
});
function ready() { if (testClass === null) throw new Error('fixture control not ready'); }
rpc.exports = {
  ping() { ready(); return { ticks: ticks, hits: hits, pid: Process.id, tid: Process.getCurrentThreadId() }; },
  gate(kind, operation, id) {
    ready();
    const method = kind === 'native' ? 'native' + operation[0].toUpperCase() + operation.slice(1) : operation;
    return testClass[method](id);
  },
  gc() { Java.use('java.lang.System').gc(); return true; },
  copyconfigure(spec) {
    const module = Process.findModuleByAddress(ptr(spec.base));
    if (module === null || !module.base.equals(ptr(spec.base)) || module.path !== spec.path) throw new Error('copy mapping mismatch');
    copy = { base: module.base, instance_id: spec.instance_id, methods: {} };
    // Name lookup acquires Gum's cached dlopen handle. Enumerate definitions so
    // this observer does not itself keep the mapping alive during the lease test.
    const exports = module.enumerateExports();
    for (const operation of ['reset', 'state', 'release']) {
      const entry = exports.find(item => item.type === 'function' && item.name === 'fixture_gate_' + operation);
      if (entry === undefined) throw new Error('missing fixture gate export');
      const address = entry.address;
      if (address.compare(module.base) < 0 || address.compare(module.base.add(module.size)) >= 0) throw new Error('export outside copy');
      copy.methods[operation] = new NativeFunction(address, 'int', ['int']);
    }
    return { base: copy.base, instance_id: copy.instance_id };
  },
  copygate(operation, id) {
    if (copy === null || Process.findModuleByAddress(copy.base) === null) throw new Error('copy no longer mapped');
    return copy.methods[operation](id);
  },
  stop() {
    if (testHook !== null) { testHook.implementation = null; testHook = null; }
    return true;
  }
};
