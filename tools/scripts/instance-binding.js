'use strict';
// __engineBindingSpec is prepended by the PC from checked symbol.resolve results.
const spec = __engineBindingSpec;
const base = ptr(spec.base);
const selected = Process.findModuleByAddress(base);
if (selected === null || !selected.base.equals(base)) throw new Error('Selected instance disappeared');
Process.enumerateModules().forEach(function (module) {
  if (!module.base.equals(base)) Stalker.exclude({ base: module.base, size: module.size });
});
Interceptor.attach(ptr(spec.add), {
  onLeave(result) {
    const original = result.toInt32();
    result.replace(142);
    send({ event: 'instance-hook', instance_id: spec.instance_id,
           address: spec.add, original: original, replaced: 142 });
  }
});
Interceptor.attach(ptr(spec.trace), {
  onEnter() {
    this.tid = Process.getCurrentThreadId();
    send({ event: 'instance-trace-enter', instance_id: spec.instance_id });
    Stalker.follow(this.tid, {
      events: { block: true },
      onReceive(raw) {
        const blocks = Stalker.parse(raw, { annotate: true, stringify: true }).filter(function (event) {
          return event[0] === 'block' && ptr(event[1]).compare(base) >= 0 &&
                 ptr(event[1]).compare(base.add(spec.size)) < 0;
        });
        if (blocks.length) send({ event: 'instance-trace', instance_id: spec.instance_id,
                                  target_blocks: blocks.length, sample: blocks.slice(0, 12) });
      }
    });
  },
  onLeave(result) {
    Stalker.unfollow(this.tid);
    Stalker.flush();
    send({ event: 'instance-trace-return', instance_id: spec.instance_id, value: result.toInt32() });
    setTimeout(function () { Stalker.garbageCollect(); }, 100);
  }
});
Java.perform(function () {
  const Fixture = Java.use('dev.nativeengine.fixture.Fixture');
  const Long = Java.use('java.lang.Long');
  send({ event: 'jni-instance', cookie: '0x' + Long.toHexString(Fixture.nativeInstanceCookie()),
         native_value: Fixture.nativeAdd(20, 22) });
});
send({ event: 'instance-hooks-ready' });
