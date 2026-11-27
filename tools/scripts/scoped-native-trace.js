'use strict';

// One instance, one natural function invocation, one thread, one bounded native sink.
class EngineScopedNativeTrace {
  constructor(spec) {
    const integer = (value, min, max) => Number.isInteger(value) && value >= min && value <= max;
    if (!integer(spec.max_blocks, 1, 8192) || !integer(spec.max_samples, 1, 128) ||
        !integer(spec.max_ms, 1, 500) || typeof spec.module !== 'string' ||
        typeof spec.symbol !== 'string' || typeof spec.path_fragment !== 'string')
      throw new Error('Invalid scoped Trace limits');
    this.spec = spec;
    this.selected = null;
    this.claimed = false;
    this.disarmed = false;
    this.active = false;
    this.returned = false;
    this.cleanup = false;
    this.summary = null;
    this.timer = null;
    this.cleanupTimer = null;
    this.state = Memory.alloc(4096);
    this.limitCallback = new NativeCallback(reason => {
      // Return from the native event callback before requesting Stalker teardown.
      setImmediate(() => this.stop(reason === 2 ? 'block_budget' : reason === 5 ? 'range_budget' : 'time_budget'));
    }, 'void', ['uint']);
    this.sink = new CModule(__engineTraceSinkSource, {
      state: this.state, notify_limit: this.limitCallback
    });
    const bind = (name, result, args) => new NativeFunction(this.sink[name], result, args);
    if (bind('state_size', 'uint', [])() > 4096) throw new Error('Trace state exceeds allocation');
    this.native = {
      configure: bind('configure', 'void', ['pointer', 'uint64', 'uint', 'uint']),
      begin: bind('begin', 'void', ['uint64']),
      finish: bind('finish', 'void', ['uint']),
      field: bind('field', 'uint', ['uint']),
      timestamp: bind('timestamp', 'int64', ['uint']),
      sample: bind('sample', 'pointer', ['uint', 'uint']),
      outsideSample: bind('outside_sample', 'pointer', ['uint', 'uint']),
      outsideField: bind('outside_field', 'uint', ['uint', 'uint'])
    };
    this.native.configure(ptr(0), 0, this.spec.max_blocks, this.spec.max_samples);
  }

  moduleAdded(module) {
    if (this.disarmed) return;
    if (this.claimed) this.exclude(module);
  }

  exclude(module) {
    if (!module.base.equals(this.selected.base)) Stalker.exclude({ base: module.base, size: module.size });
  }

  excludeExecutableMappings() {
    const low = this.selected.base;
    const high = low.add(this.selected.size);
    Process.enumerateRanges({ protection: '--x', coalesce: true }).forEach(range => {
      const end = range.base.add(range.size);
      if (end.compare(low) <= 0 || range.base.compare(high) >= 0) {
        Stalker.exclude(range);
      } else {
        if (range.base.compare(low) < 0) Stalker.exclude({ base: range.base, size: Number(low.sub(range.base).toString()) });
        if (end.compare(high) > 0) Stalker.exclude({ base: high, size: Number(end.sub(high).toString()) });
      }
    });
  }

  moduleRemoved(module) {
    if (this.selected !== null && module.base.equals(this.selected.base)) this.stop('module_removed');
  }

  excludeExternalPlt(module) {
    const result = { architecture: Process.arch, external_imports: 0, excluded_entries: 0,
      unmatched_external_slots: 0, examples: [], errors: [] };
    if (Process.arch !== 'arm64') return result;
    const low = module.base;
    const high = low.add(module.size);
    const inside = address => address.compare(low) >= 0 && address.compare(high) < 0;
    const slots = new Map();
    const matched = new Set();
    try {
      for (const item of module.enumerateImports()) {
        if (item.type !== 'function' || item.slot === undefined ||
            item.slot.compare(low) < 0 || item.slot.add(Process.pointerSize).compare(high) > 0) continue;
        const target = item.slot.readPointer().strip();
        if (target.isNull() || inside(target)) continue;
        slots.set(item.slot.toString(), { name: item.name, target: target });
      }
      result.external_imports = slots.size;
      for (const section of module.enumerateSections()) {
        if (!['.plt', '.plt.sec', '.plt.got'].includes(section.name)) continue;
        if (section.size > 65536 || !inside(section.address) ||
            section.address.add(section.size).compare(high) > 0) throw new Error('PLT section exceeds selected module');
        const instructions = [];
        const end = section.address.add(section.size);
        for (let p = section.address; p.add(4).compare(end) <= 0;) {
          const instruction = Instruction.parse(p);
          if (instruction.size !== 4) throw new Error('Unexpected ARM64 PLT instruction size');
          instructions.push(instruction);
          p = instruction.next;
        }
        for (let i = 0; i + 3 < instructions.length; i++) {
          const a = instructions[i], l = instructions[i + 1], add = instructions[i + 2], b = instructions[i + 3];
          if (a.mnemonic !== 'adrp' || l.mnemonic !== 'ldr' || add.mnemonic !== 'add' || b.mnemonic !== 'br' ||
              a.operands.length !== 2 || l.operands.length !== 2 || add.operands.length !== 3 ||
              b.operands.length !== 1) continue;
          const pageReg = a.operands[0].value;
          const targetReg = l.operands[0].value;
          const memory = l.operands[1];
          if (a.operands[1].type !== 'imm' || memory.type !== 'mem' || memory.value.base !== pageReg ||
              memory.value.index !== undefined || b.operands[0].value !== targetReg ||
              add.operands[0].value !== pageReg || add.operands[1].value !== pageReg ||
              add.operands[2].type !== 'imm' || Number(add.operands[2].value.toString()) !== memory.value.disp) continue;
          const slot = ptr(a.operands[1].value.toString()).add(memory.value.disp);
          const imported = slots.get(slot.toString());
          if (imported === undefined) continue;
          const prefix = i > 0 && instructions[i - 1].mnemonic === 'bti' ? instructions[i - 1].address : a.address;
          const size = Number(b.next.sub(prefix).toString());
          Stalker.exclude({ base: prefix, size: size });
          matched.add(slot.toString());
          result.excluded_entries++;
          if (result.examples.length < 8) result.examples.push({ name: imported.name.slice(0, 64),
            base: prefix, size: size, slot: slot, target: imported.target });
        }
      }
      result.unmatched_external_slots = slots.size - matched.size;
    } catch (error) { result.errors.push(String(error)); }
    return result;
  }

  enter(module, symbol, address) {
    if (this.disarmed || this.claimed || symbol !== this.spec.symbol ||
        module.name !== this.spec.module || module.path.indexOf(this.spec.path_fragment) < 0) return false;
    if (address.compare(module.base) < 0 || address.compare(module.base.add(module.size)) >= 0)
      throw new Error('Trace entry outside selected mapping');
    // Select the mapping that actually reaches this function, rather than the first mapping loaded.
    this.claimed = true;
    this.selected = { name: module.name, path: module.path, base: module.base, size: module.size };
    this.native.configure(module.base, module.size, this.spec.max_blocks, this.spec.max_samples);
    Process.enumerateModules().forEach(other => this.exclude(other));
    this.pltExclusions = this.excludeExternalPlt(module);
    send({ event: 'scoped-trace-armed', module: this.selected, symbol: symbol,
      limits: this.spec, backend: 'Stalker-native-event-sink' });
    this.tid = Process.getCurrentThreadId();
    this.address = address;
    // Also exclude anonymous executable mappings used by bridges and trampolines.
    this.excludeExecutableMappings();
    this.native.begin(this.spec.max_ms * 1000);
    this.active = true;
    send({ event: 'scoped-trace-enter', trace_id: 1, tid: this.tid, module: this.selected,
      symbol: symbol, address: address, offset: address.sub(module.base) });
    try {
      this.timer = setTimeout(() => this.stop('time_budget'), this.spec.max_ms);
      Stalker.follow(this.tid, { events: { block: true }, onEvent: this.sink.process });
    } catch (error) {
      this.stop('follow_error');
      throw error;
    }
    return true;
  }

  leave() {
    this.returned = true;
    this.stop('return');
    send({ event: 'scoped-trace-return', trace_id: 1, tid: this.tid });
  }

  snapshot() {
    const started = Number(this.native.timestamp(0).toString());
    const finished = Number(this.native.timestamp(2).toString());
    const samples = [];
    for (let i = 0; i < this.native.field(5); i++) {
      const start = this.native.sample(i, 0);
      const end = this.native.sample(i, 1);
      samples.push({ start: start, end: end, start_offset: start.sub(this.selected.base),
        end_offset: end.sub(this.selected.base) });
    }
    const outside = [];
    for (let i = 0; i < this.native.field(10); i++) {
      const start = this.native.outsideSample(i, 0);
      const end = this.native.outsideSample(i, 1);
      outside.push({ start: start, end: end, hits: this.native.outsideField(i, 0),
        first_order: this.native.outsideField(i, 1), last_order: this.native.outsideField(i, 2),
        mapping: -1 });
    }
    const before = this.native.field(12);
    const after = this.native.field(13);
    const outsideCount = this.native.field(4);
    return { observed_blocks: this.native.field(2), delivered_events: this.native.field(8),
      target_blocks: this.native.field(3),
      outside_blocks: this.native.field(4), native_reason: this.native.field(1),
      max_outside_blocks: this.native.field(9),
      active: this.native.field(0) !== 0, started_monotonic_us: started,
      deadline_monotonic_us: Number(this.native.timestamp(1).toString()),
      stopped_monotonic_us: finished, elapsed_us: finished - started,
      after_unfollow_request_monotonic_us: Number(this.native.timestamp(3).toString()), samples: samples,
      outside_diagnostics: { samples: outside, overflow_events: this.native.field(11),
        phases: { before_target: before, between_target: outsideCount - before - after, after_target: after },
        first_target_order: this.native.field(14), last_target_order: this.native.field(15),
        mappings: [], maps_error: null, attribution_pending: true } };
  }

  attributeOutside(diagnostics) {
    const mappings = [];
    let maps = [];
    let mapsError = null;
    try {
      // This file I/O runs on the Gum loop after teardown, rather than in the App callback.
      maps = File.readAllText('/proc/self/maps').split('\n').map(line => {
        const match = /^([0-9a-f]+)-([0-9a-f]+)\s+(\S+)\s+([0-9a-f]+)\s+\S+\s+\d+\s*(.*)$/.exec(line);
        return match === null ? null : { base: ptr('0x' + match[1]), end: ptr('0x' + match[2]),
          protection: match[3], file_offset: '0x' + match[4], file: match[5].slice(0, 128) };
      }).filter(item => item !== null);
    } catch (error) { mapsError = String(error); }
    for (const item of diagnostics.samples) {
      const mapping = maps.find(range => item.start.compare(range.base) >= 0 && item.start.compare(range.end) < 0);
      if (mapping === undefined) continue;
      let index = mappings.findIndex(range => range.base.equals(mapping.base));
      if (index === -1 && mappings.length < 8) {
        index = mappings.length;
        mappings.push(mapping);
      }
      item.mapping = index;
    }
    diagnostics.mappings = mappings;
    diagnostics.maps_error = mapsError;
    diagnostics.attribution_pending = false;
    return diagnostics;
  }

  stop(reason) {
    this.disarmed = true;
    if (!this.active) return;
    this.active = false;
    if (this.timer !== null) { clearTimeout(this.timer); this.timer = null; }
    const nativeReason = this.native.field(1);
    if (nativeReason === 2) reason = 'block_budget';
    else if (nativeReason === 3) reason = 'time_budget';
    else if (nativeReason === 5) reason = 'range_budget';
    this.native.finish(reason === 'return' ? 1 : reason === 'time_budget' ? 3 : 4);
    Stalker.unfollow(this.tid);
    Stalker.flush();
    this.summary = Object.assign({ event: 'scoped-trace-stopped', trace_id: 1,
      tid: this.tid, reason: reason, module: this.selected, symbol: this.spec.symbol,
      function_returned: this.returned }, this.snapshot());
    this.summary.plt_exclusions = this.pltExclusions;
    send(this.summary);
    const collect = () => {
      this.cleanupTimer = null;
      // GumJS 16.7.19 returns void here. Actual native flush is confirmed by
      // the host's script.unload completion, not a fabricated boolean result.
      Stalker.garbageCollect();
        this.cleanup = true;
        this.cleanupDelivered = this.native.field(8);
        const diagnostics = this.attributeOutside(this.summary.outside_diagnostics);
        send({ event: 'scoped-trace-attributed', trace_id: 1, tid: this.tid,
          module: this.selected, outside_diagnostics: diagnostics });
        send({ event: 'scoped-trace-cleaned', trace_id: 1, tid: this.tid, attempts: 1,
          stage: 'script_cleanup_requested', native_collection_confirmed: false });
    };
    this.cleanupTimer = setTimeout(collect, 10);
  }

  describe() {
    return { claimed: this.claimed, disarmed: this.disarmed, active: this.active, returned: this.returned,
      cleaned: this.cleanup, delivered_at_cleanup: this.cleanupDelivered, summary: this.summary };
  }
}
