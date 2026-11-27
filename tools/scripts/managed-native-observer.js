'use strict';
function managedSnapshot() {
  return { counts: counters, sampled: nextCall, in_flight: observerInFlight,
    trace: observerTrace === null ? null : observerTrace.describe() };
}
function managedPending() { return observerInFlight > 0 || (observerTrace !== null && observerTrace.claimed && !observerTrace.cleanup); }
function managedCleanup(reason) {
  stopped = true;
  listeners.forEach(listener => listener.detach());
  if (observerTrace !== null) observerTrace.stop(reason);
}
managedReady();
managedMonitor = setInterval(() => {
  if (observerTrace !== null && observerTrace.summary !== null && observerTrace.cleanup) {
    managedFinish('completed', observerTrace.summary.reason === 'return' ? 'trace_return' : observerTrace.summary.reason);
  } else if (Object.values(counters).some(count => count >= __engineObserverSpec.maxCalls)) {
    managedFinish('completed', 'call_limit');
  }
}, 10);
