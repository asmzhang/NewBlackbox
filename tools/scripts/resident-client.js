'use strict';
// Thin standard-Frida adapter. The product task and objects remain owned by Android.
let residentCore = null, residentActor = null, residentGeneration = -1, residentHeartbeat = null;
function coreReady() {
  return new Promise((resolve, reject) => Java.perform(() => {
    try {
      if (residentCore === null) {
        Java.enumerateClassLoaders({ onMatch(loader) {
          if (residentCore !== null) return;
          try {
            const candidate = Java.ClassFactory.get(loader).use('dev.nativeengine.ResidentRuntime');
            if (JSON.parse(String(candidate.snapshot())).status === 'active') residentCore = candidate;
          } catch (_) {}
        }, onComplete() {} });
      }
      if (residentCore === null) throw new Error('RESIDENT_NOT_READY: enable the phone-owned runtime first');
      resolve(residentCore);
    } catch (error) { reject(error); }
  }));
}
rpc.exports = {
  async identity() {
    await coreReady();
    return { pid: Process.id, tid: Process.getCurrentThreadId(),
      thread: String(Java.use('java.lang.Thread').currentThread().getName()), version: Frida.version, runtime: Script.runtime };
  },
  async status() { const core = await coreReady(); return JSON.parse(String(core.snapshot())); },
  async takeover() {
    const core = await coreReady();
    if (residentActor === null) residentActor = 'pc-' + String(Java.use('java.util.UUID').randomUUID());
    const current = JSON.parse(String(core.snapshot()));
    const state = JSON.parse(String(core.takeover(residentActor, current.control_generation)));
    residentGeneration = state.control_generation;
    if (residentHeartbeat !== null) clearInterval(residentHeartbeat);
    residentHeartbeat = setInterval(() => core.heartbeat(residentActor, residentGeneration), 1000);
    return state;
  },
  async relinquish() {
    const core = await coreReady();
    if (residentHeartbeat !== null) { clearInterval(residentHeartbeat); residentHeartbeat = null; }
    return JSON.parse(String(core.relinquish(residentActor || '', residentGeneration)));
  },
  async request(method, params) {
    const core = await coreReady();
    const id = String(core.submit(residentActor || '', residentGeneration, method, JSON.stringify(params || {})));
    return new Promise((resolve, reject) => {
      const timer = setInterval(() => {
        try {
          const reply = JSON.parse(String(core.response(id)));
          if (reply.state === 'pending') return;
          clearInterval(timer); core.forget(id);
          if (reply.state === 'failed') reject(new Error(reply.error)); else resolve(reply.result);
        } catch (error) { clearInterval(timer); reject(error); }
      }, 20);
    });
  }
};
