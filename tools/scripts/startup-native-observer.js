'use strict';
const spec = __engineStartupSpec;
const modules = new Map();
const counts = Object.create(null);
const errors = [];
let observer = null;
let existing = true;
let stopped = false;
let nextCall = 0;
let hookCount = 0;
const trace = spec.trace ? new EngineScopedNativeTrace(spec.trace) : null;

function info(module) {
  return { name: module.name, path: module.path, base: module.base, size: module.size };
}

function added(module) {
  if (stopped) return;
  if (trace !== null) trace.moduleAdded(module);
  if (stopped || module.path.indexOf(spec.path_fragment) < 0) return;
  const recipe = spec.modules.find(item => item.name === module.name);
  if (recipe === undefined) return;
  const key = module.base.toString();
  if (modules.has(key)) return;
  const record = { module: info(module), listeners: [], symbols: [] };
  modules.set(key, record);
  send({ event: 'startup-module-added', existing: existing, module: record.module });
  try {
    const seen = new Set();
    const exports = module.enumerateExports().filter(item => item.type === 'function');
    for (const name of recipe.symbols) {
      // Never fall back to a dependency or process-wide export of the same name.
      const symbol = exports.find(item => item.name === name);
      if (symbol === undefined) continue;
      const address = symbol.address;
      const range = Process.findRangeByAddress(address);
      if (address.compare(module.base) < 0 || address.compare(module.base.add(module.size)) >= 0 ||
          range === null || range.protection.indexOf('x') < 0) {
        throw new Error('Export outside selected executable module: ' + name);
      }
      if (seen.has(address.toString())) continue;
      seen.add(address.toString());
      const counter = key + ':' + name;
      counts[counter] = 0;
      let listener;
      listener = Interceptor.attach(address, {
        onEnter() {
          this.capture = false;
          this.traceOwner = false;
          if (stopped) return;
          const count = ++counts[counter];
          if (count > spec.max_calls) {
            listener.detach();
            send({ event: 'startup-hook-limit', module: record.module, symbol: name, count: count });
            return;
          }
          if (count <= spec.max_samples) {
            this.capture = true;
            this.callId = ++nextCall;
            this.tid = Process.getCurrentThreadId();
            const caller = Process.findModuleByAddress(this.returnAddress);
            send({ event: 'startup-native-enter', call_id: this.callId, tid: this.tid,
              module: record.module, symbol: name, address: address, offset: address.sub(module.base),
              caller: caller === null ? { address: this.returnAddress } : {
                module: caller.name, base: caller.base, offset: this.returnAddress.sub(caller.base)
              } });
          }
          // All metadata work precedes the request to begin following the thread.
          if (trace !== null) this.traceOwner = trace.enter(module, name, address);
        },
        onLeave() {
          if (this.traceOwner) trace.leave();
          if (this.capture && !stopped) send({ event: 'startup-native-leave', call_id: this.callId,
            tid: this.tid, module: record.module, symbol: name });
        }
      });
      record.listeners.push(listener);
      record.symbols.push({ name: name, address: address, offset: address.sub(module.base) });
      hookCount++;
    }
    Interceptor.flush();
    send({ event: 'startup-hooks-installed', module: record.module, symbols: record.symbols });
  } catch (error) {
    errors.push({ module: record.module, error: String(error) });
    send({ event: 'startup-observer-error', module: record.module, error: String(error) });
  }
}

function finish(reason) {
  if (stopped) return;
  stopped = true;
  if (trace !== null) trace.stop('window');
  if (observer !== null) observer.detach();
  for (const record of modules.values()) record.listeners.forEach(item => item.detach());
  send({ event: 'startup-observer-stopped', reason: reason, counts: counts,
    sample_calls: nextCall, installed_hooks: hookCount, errors: errors,
    trace: trace === null ? null : trace.describe() });
}

observer = Process.attachModuleObserver({
  onAdded: added,
  onRemoved(module) {
    if (trace !== null) trace.moduleRemoved(module);
    const record = modules.get(module.base.toString());
    if (record === undefined) return;
    record.listeners.forEach(item => item.detach());
    modules.delete(module.base.toString());
    send({ event: 'startup-module-removed', module: record.module });
  }
});
existing = false;
send({ event: 'startup-observer-ready', pid: Process.id, version: Frida.version,
  runtime: Script.runtime, installed_hooks: hookCount, errors: errors });
// Leave a margin before the Java owner unloads the script and retains its event queue.
setTimeout(function () { finish('window'); }, Math.max(1, spec.window_ms - 250));
