'use strict';

const targetPackage = 'com.twuppt.oeghtzfdih';
let existing = true;
let probe = null;
let listeners = [];
let resumeMethod = null;
let callbacks = 0;

function moduleInfo(module) {
  return { name: module.name, base: module.base, size: module.size, path: module.path };
}

send({ event: 'runtime', pid: Process.id, version: Frida.version, runtime: Script.runtime });
const observer = Process.attachModuleObserver({
  onAdded(module) {
    if (module.path.indexOf(targetPackage) >= 0 || module.name === 'libengine_probe.so') {
      send({ event: 'module-added', existing: existing, module: moduleInfo(module) });
      if (module.name === 'libengine_probe.so') probe = module;
    }
  },
  onRemoved(module) {
    if (module.name === 'libengine_probe.so') {
      send({ event: 'module-removed', module: moduleInfo(module) });
      probe = null;
    }
  }
});
existing = false;

Java.perform(function () {
  const Agent = Java.use('com.x.AgentActivity');
  const application = Java.use('android.app.ActivityThread').currentApplication();
  send({ event: 'java-ready', loader: String(Java.classFactory.loader),
         agent_loader: String(Agent.class.getClassLoader()),
         application: String(application.getClass().getName()),
         package: String(application.getPackageName()) });
  resumeMethod = Java.use('android.app.Activity').onResume.overload();
  resumeMethod.implementation = function () {
    const result = resumeMethod.call(this);
    if (String(this.getPackageName()) === targetPackage && callbacks++ < 32) {
      send({ event: 'java-resume', activity: String(this.getClass().getName()),
             loader: String(this.getClass().getClassLoader()) });
    }
    return result;
  };
  send({ event: 'java-hook-installed' });
});

function installProbe() {
  if (probe === null) throw new Error('Probe has not been observed');
  const selected = probe;
  Process.enumerateModules().forEach(function (other) {
    if (!other.base.equals(selected.base)) Stalker.exclude({ base: other.base, size: other.size });
  });
  listeners.push(Interceptor.attach(selected.getExportByName('engine_probe_add'), {
    onLeave(result) {
      const original = result.toInt32();
      result.replace(142);
      send({ event: 'native-hook', original: original, replaced: 142 });
    }
  }));
  listeners.push(Interceptor.attach(selected.getExportByName('engine_probe_mix'), {
    onEnter() {
      this.tid = Process.getCurrentThreadId();
      send({ event: 'trace-enter', tid: this.tid });
      Stalker.follow(this.tid, {
        events: { block: true },
        onReceive(raw) {
          const blocks = Stalker.parse(raw, { annotate: true, stringify: true }).filter(function (e) {
            return e[0] === 'block' && ptr(e[1]).compare(selected.base) >= 0 &&
                   ptr(e[1]).compare(selected.base.add(selected.size)) < 0;
          });
          if (blocks.length) send({ event: 'trace', target_blocks: blocks.length, sample: blocks.slice(0, 8) });
        }
      });
    },
    onLeave() {
      Stalker.unfollow(this.tid);
      Stalker.flush();
      send({ event: 'trace-return', tid: this.tid });
      setTimeout(function () { Stalker.garbageCollect(); }, 100);
    }
  }));
  send({ event: 'probe-installed', module: moduleInfo(selected) });
}

function receive() {
  recv('target-control', function (message, data) {
    try {
      switch (message.command) {
        case 'install-probe': installProbe(); break;
        case 'stop-probe':
          listeners.forEach(function (listener) { listener.detach(); });
          listeners = [];
          Stalker.flush();
          send({ event: 'probe-stopped' });
          break;
        case 'stop-java':
          Java.perform(function () {
            resumeMethod.implementation = null;
            send({ event: 'java-stopped' });
          });
          break;
        case 'ping':
          send({ event: 'pong', nonce: message.nonce, text: '\u771f\u673a\ud83d\udcf1' }, data);
          break;
        case 'snapshot':
          send({ event: 'snapshot', modules: Process.enumerateModules()
            .filter(function (m) { return m.path.indexOf(targetPackage) >= 0; })
            .map(moduleInfo) });
          break;
        default: throw new Error('Unknown test command');
      }
    } catch (error) { send({ event: 'test-error', error: String(error) }); }
    receive();
  });
}
receive();
