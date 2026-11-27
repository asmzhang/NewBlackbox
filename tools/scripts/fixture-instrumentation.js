'use strict';
send({ event: 'runtime', pid: Process.id, version: Frida.version, runtime: Script.runtime });
let listeners = [];
let traceThreads = new Set();

Java.perform(function () {
  const Fixture = Java.use('dev.nativeengine.fixture.Fixture');
  send({ event: 'baseline', java: Fixture.javaValue(41), native: Fixture.nativeAdd(20, 22),
         loader: String(Fixture.class.getClassLoader()) });
  Fixture.javaValue.implementation = function (input) {
    const original = this.javaValue(input);
    send({ event: 'java-hook', original: original, replaced: 1337 });
    return 1337;
  };
  const module = Process.getModuleByName('libengine_fixture.so');
  // Bound instrumentation itself, not only the emitted event list. Container
  // framework/linker/JNI paths must not become part of this fixture trace.
  Process.enumerateModules().forEach(function (other) {
    if (!other.base.equals(module.base)) Stalker.exclude({ base: other.base, size: other.size });
  });
  listeners.push(Interceptor.attach(module.getExportByName('fixture_add'), {
    onLeave(result) { result.replace(142); send({ event: 'native-hook', replaced: 142 }); }
  }));
  listeners.push(Interceptor.attach(module.getExportByName('fixture_trace'), {
    onEnter() {
      this.tid = Process.getCurrentThreadId();
      send({ event: 'trace-enter', tid: this.tid });
      traceThreads.add(this.tid);
      Stalker.follow(this.tid, {
        events: { block: true },
        onReceive(raw) {
          const blocks = Stalker.parse(raw, { annotate: true, stringify: true }).filter(function (e) {
            return e[0] === 'block' && ptr(e[1]).compare(module.base) >= 0 &&
                   ptr(e[1]).compare(module.base.add(module.size)) < 0;
          });
          if (blocks.length) send({ event: 'trace', target_blocks: blocks.length,
                                    sample: blocks.slice(0, 8) });
        }
      });
    },
    onLeave(result) {
      Stalker.unfollow(this.tid);
      traceThreads.delete(this.tid);
      Stalker.flush();
      send({ event: 'trace-return', tid: this.tid, result: result.toInt32() });
      setTimeout(function () { Stalker.garbageCollect(); }, 100);
    }
  }));
  send({ event: 'hooked', java: Fixture.javaValue(41), native: Fixture.nativeAdd(20, 22),
         module_path: module.path });
});

recv('verify-ping', function (message, data) {
  send({ event: 'pong', nonce: message.nonce, text: '\u771f\u673a\ud83d\udcf1' }, data);
});
