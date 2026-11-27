'use strict';
// Self-built paper-notes fixture only. Replace classes/exports for your target.
Java.perform(function () {
  const Fixture = Java.use('dev.nativeengine.fixture.Fixture');
  const method = Fixture.javaValue.overload('int');
  let hits = 0;
  method.implementation = function (value) {
    const result = method.call(this, value);
    if (++hits <= 16 || hits % 16 === 0) send({ event: 'java-hit', hit: hits, input: value, result: result });
    return result;
  };
  const modules = Process.enumerateModules().filter(m => m.name === 'libengine_fixture.so');
  if (modules.length !== 1) throw new Error('Select the exact SO mapping explicitly');
  const module = modules[0];
  const address = module.enumerateExports().find(e => e.type === 'function' && e.name === 'fixture_add').address;
  let nativeHits = 0;
  Interceptor.attach(address, {
    onEnter(args) { this.left = args[0].toInt32(); this.right = args[1].toInt32(); },
    onLeave(result) {
      if (++nativeHits <= 16 || nativeHits % 16 === 0) send({ event: 'native-hit', hit: nativeHits, left: this.left, right: this.right, result: result.toInt32() });
    }
  });
  const add = new NativeFunction(address, 'int', ['int', 'int']);
  console.log('Java + Native hooks installed in pid=' + Process.id);
  send({ event: 'direct-result', java: Fixture.javaValue(41), jni: Fixture.nativeAdd(20, 22), native: add(20, 22) });
});
