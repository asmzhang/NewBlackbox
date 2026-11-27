'use strict';
const managed = __engineManagedSpec;
let managedTerminal = false;
let managedState = 'starting';
let managedTimer = null;
let managedMonitor = null;
let managedDraining = false;

function managedDetails() { return managedSnapshot(); }
function managedEmit(reason, nonce) {
  send({ event: 'engine-task-state', engine_task: managed.task_id, state: managedState,
    reason: reason, nonce: nonce, details: managedDetails() });
}
function managedFinish(state, reason) {
  if (managedTerminal || managedDraining) return;
  if (managedTimer !== null) clearTimeout(managedTimer);
  if (managedMonitor !== null) clearInterval(managedMonitor);
  managedCleanup(reason);
  const finish = () => { managedTerminal = true; managedState = state; managedEmit(reason); };
  if (typeof managedPending === 'function' && managedPending()) {
    managedDraining = true; managedState = 'stopping'; managedEmit(reason);
    managedMonitor = setInterval(() => {
      if (!managedPending()) { clearInterval(managedMonitor); finish(); }
    }, 10);
  } else finish();
}
function managedReady() {
  if (managedTerminal) return;
  managedState = 'running';
  managedEmit('ready');
  managedTimer = setTimeout(() => managedFinish('completed', 'window'), managed.duration_ms);
}
function managedReceive() {
  recv('engine-task-control', message => {
    if (message.command === 'stop') managedFinish('stopped', 'manual');
    managedEmit('status', message.nonce);
    managedReceive();
  });
}
managedReceive();
