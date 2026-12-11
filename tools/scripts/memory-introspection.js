'use strict';
// F2 read-only memory introspection (docs/F2_MEMORY_INTROSPECTION.md).
//
// Read-only by construction: this script only ever calls
// Process.enumerateModules / Process.findModuleByName / Module.findExportByName
// / Memory.readByteArray. It has no mutation surface: no byte writes, no page
// protection changes, no allocation, no hooking, no tracing, no Java surface.
// check_f2_memory_introspection.py greps the assembled source for every known
// mutation token and fails the acceptance when one appears, so the zero-write
// declaration is mechanically enforced rather than promised in a comment.
//
// Commands arrive as {'type': 'f2-memory-command', 'request_id', 'command', ...}
// posted through the managed script channel; every reply is a single
// 'f2-memory-response' event carrying the same request_id. Replies contain
// metadata (addresses, sizes) plus at most MAX_READ bytes of hex for a
// caller-specified read; the PC kernel reduces each read to sha256 + length so
// no dump bytes ever reach a report, ledger, or export.

const MAX_READ = 4096;
const MAX_MODULES = 512;
// One response event must stay under the bridge's 32768-byte message cap
// (native-instrumentation/src/bridge.c MAX_MESSAGE_BYTES); module pages are
// therefore bounded and the PC kernel walks pages until 'truncated' clears.
const MODULE_PAGE = 128;

function moduleInfo(module) {
  return {
    name: module.name,
    path: module.path || null,
    base: module.base.toString(),
    size: module.size,
  };
}

function hexOf(buffer) {
  const bytes = new Uint8Array(buffer);
  let hex = '';
  for (let i = 0; i < bytes.length; i += 1) {
    hex += bytes[i].toString(16).padStart(2, '0');
  }
  return hex;
}

function readChecked(address, length) {
  // Memory.readByteArray throws on unmapped memory; handleCommand converts any
  // throw into a structured MEMORY_ACCESS_ERROR reply.
  const buffer = Memory.readByteArray(address, length);
  if (buffer === null) return null;
  return hexOf(buffer);
}

function handleCommand(message) {
  const request_id = message.request_id;
  function respond(ok, payload) {
    send(Object.assign({ event: 'f2-memory-response', request_id: request_id, ok: ok }, payload));
  }
  try {
    const command = message.command;
    if (command === 'modules') {
      const modules = Process.enumerateModules().map(moduleInfo);
      const offset = Number(message.offset) || 0;
      const limit = Math.min(Number(message.limit) || MODULE_PAGE, MODULE_PAGE);
      const slice = modules.slice(offset, offset + limit);
      respond(true, {
        command: command,
        count: modules.length,
        offset: offset,
        returned: slice.length,
        truncated: offset + slice.length < modules.length,
        modules: slice,
      });
    } else if (command === 'module_ranges') {
      const wanted = String(message.module);
      const ranges = Process.enumerateModules()
        .filter(function (module) { return module.name === wanted; })
        .map(moduleInfo);
      respond(true, { command: command, module: wanted, count: ranges.length, ranges: ranges });
    } else if (command === 'read' || command === 'symbol') {
      const length = message.length;
      if (typeof length !== 'number' || !(length >= 1 && length <= MAX_READ)) {
        respond(false, { command: command, error: 'LENGTH_OUT_OF_BOUNDS' });
        return;
      }
      let address = null;
      let anchor = { command: command };
      if (command === 'read') {
        address = ptr(message.address);
        anchor.address = address.toString();
      } else {
        const module = Process.findModuleByName(String(message.module));
        if (module === null) {
          respond(false, { command: command, module: message.module, error: 'MODULE_NOT_FOUND' });
          return;
        }
        const symbolAddress = module.findExportByName(String(message.symbol));
        if (symbolAddress === null) {
          respond(false, { command: command, module: message.module, symbol: message.symbol,
                           error: 'SYMBOL_NOT_FOUND' });
          return;
        }
        address = symbolAddress;
        anchor = {
          command: command,
          module: module.name,
          module_base: module.base.toString(),
          symbol: String(message.symbol),
          address: address.toString(),
        };
      }
      const hex = readChecked(address, length);
      if (hex === null) {
        respond(false, Object.assign({ error: 'MEMORY_ACCESS_ERROR' }, anchor));
        return;
      }
      respond(true, Object.assign({ length: length, bytes_hex: hex }, anchor));
    } else {
      respond(false, { command: command, error: 'UNKNOWN_COMMAND' });
    }
  } catch (error) {
    respond(false, { request_id: request_id, error: 'MEMORY_ACCESS_ERROR', detail: String(error) });
  }
}

function receive() {
  recv('f2-memory-command', function (message) {
    // Re-arm before dispatch: a failing command must not consume the listener
    // (same contract as java-service.js / managed-task.js).
    receive();
    handleCommand(message);
  });
}
receive();

send({ event: 'f2-memory-ready', version: 'f2-memory-script-1.0', max_read: MAX_READ });