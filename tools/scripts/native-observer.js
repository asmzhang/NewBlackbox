'use strict';
const spec = __engineObserverSpec;
const listeners = [];
const counters = Object.create(null);
let nextCall = 0;
let stopped = false;
let observerInFlight = 0;
const observerTrace = typeof __engineObserverTrace === 'undefined' ? null : __engineObserverTrace;

for (const symbol of spec.symbols) {
  const address = ptr(symbol.address);
  const base = ptr(symbol.base);
  if (address.compare(base) < 0 || address.compare(base.add(symbol.size)) >= 0) {
    throw new Error('Observer symbol outside its resolved instance');
  }
  counters[symbol.symbol] = 0;
  const selected = observerTrace === null ? null : Process.findModuleByAddress(base);
  if (observerTrace !== null && (selected === null || !selected.base.equals(base))) {
    throw new Error('Selected Trace instance disappeared');
  }
  let listener, active = 0, detachRequested = false;
  function detachWhenIdle() { detachRequested = true; if (active === 0) listener.detach(); }
  listener = Interceptor.attach(address, {
    onEnter() {
      this.traceOwner = false;
      this.observerActive = true;
      active++; observerInFlight++;
      if (stopped || detachRequested) { this.capture = false; return; }
      const count = ++counters[symbol.symbol];
      if (spec.maxCalls !== undefined && count > spec.maxCalls) {
        this.capture = false;
        detachWhenIdle();
        return;
      }
      this.capture = !stopped && count <= spec.maxSamples;
      if (!this.capture) return;
      this.callId = ++nextCall;
      this.tid = Process.getCurrentThreadId();
      const caller = Process.findModuleByAddress(this.returnAddress);
      send({ event: 'native-enter', call_id: this.callId, tid: this.tid,
             instance_id: symbol.instance_id, symbol: symbol.symbol, address: symbol.address,
             caller: caller === null ? { address: this.returnAddress } : {
               module: caller.name, base: caller.base,
               offset: this.returnAddress.sub(caller.base), address: this.returnAddress
             } });
      if (observerTrace !== null) this.traceOwner = observerTrace.enter(selected, symbol.symbol, address);
    },
    onLeave() {
      try {
        if (this.traceOwner) observerTrace.leave();
        if (this.capture && !stopped) send({ event: 'native-leave', call_id: this.callId, tid: this.tid,
                                 instance_id: symbol.instance_id, symbol: symbol.symbol });
      } finally {
        if (this.observerActive) { active--; observerInFlight--; }
        if (detachRequested && active === 0) listener.detach();
      }
    }
  });
  // Detaching immediately can suppress onLeave for an in-flight invocation.
  // Stop collecting first and retain its callback until the function returns.
  listeners.push({ detach: detachWhenIdle });
}
send({ event: 'observer-ready', symbols: spec.symbols.length,
       instance_id: spec.instance_id, pid: Process.id, max_samples: spec.maxSamples });

function receive() {
  recv('observer-control', function (message) {
    if (message.command === 'stop') {
      stopped = true;
      if (observerTrace !== null) observerTrace.stop('manual');
      listeners.forEach(function (listener) { listener.detach(); });
    }
    send({ event: 'observer-status', nonce: message.nonce, stopped: stopped,
           counts: counters, sample_calls: nextCall });
    receive();
  });
}
receive();
