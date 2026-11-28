'use strict';
// Connection-owned Java Bridge service. Reflection avoids initializing indexed classes.
//
// PROTOCOL OVERVIEW (audit ☆7 — this file is five roles in one; the PC-side
// twin lives in tools/engine_session.py, the APK-side injector in
// engine-core/.../ResidentRuntime.java; the request globals are documented in
// tools/protocol.py JS_GLOBALS):
//   Spec global        __engineJavaServiceSpec { op, token, ... } (one per script)
//   Ops (dispatch)     list_ops / query / instances / resolve / call / batch /
//                      observe_start|stop / trace_start|stop / unbind / poll / …
//   Polling beat       drainCalls every 10ms; recv re-arms on_message (fail-soft)
//   Limits             `limits` below bound every reply / enumeration (24KiB
//                      reply cap: reply_bytes).
//   nativeBinding      resolves a Java method's ArtMethod native entry points:
//                      jniCode at ArtMethod+16, quickCode at +24 — the pinned
//                      pair spelled in tools/evidence_ledger.py OFFSET_SPEC
//                      ("api33-arm64:jni16/quick24"). Distances other than 0
//                      are reported but only distance==0 is classified observed.
const jspec = __engineJavaServiceSpec;
const limits = { handles: 128, loaders: 32, page: 32, classes: 20000,
  methods: 8192, array: 256, string: 4096, depth: 8, reply_bytes: 24576 };
let jready = false, jclosed = false, jnext = 0, jloaderNext = 0, jsnapshotNext = 0;
const handles = new Map(), loaders = new Map();
let classSnapshot = null, created = [];
let JClass, JArray, JSystem, JThrowable, jexecutor, jtimer;
const jcalls = new Map();
let jrequest = null;
const primitive = { boolean: 'Z', byte: 'B', char: 'C', short: 'S', int: 'I',
  long: 'J', float: 'F', double: 'D', void: 'V' };
const boxes = { boolean: 'Boolean', byte: 'Byte', char: 'Character', short: 'Short',
  int: 'Integer', long: 'Long', float: 'Float', double: 'Double', void: 'Void' };

function fail(kind, message) { const e = new Error(message); e.kind = kind; throw e; }
function text(v, name, max = 512) {
  if (typeof v !== 'string' || v.length === 0 || v.length > max) fail('INVALID_PARAMS', name + ' must be a bounded string');
  return v;
}
function integer(v, name, min, max) {
  if (!Number.isInteger(v) || v < min || v > max) fail('INVALID_PARAMS', name + ' out of range');
  return v;
}
function descriptor(name) {
  return (Object.prototype.hasOwnProperty.call(primitive, name) ? primitive[name] : null) ||
    (name[0] === '[' ? name.replace(/\./g, '/') : 'L' + name.replace(/\./g, '/') + ';');
}
function loaderId(loader) {
  if (loader === null) return 'bootstrap';
  for (const [id, saved] of loaders) if (saved.$isSameObject(loader)) return id;
  if (loaders.size >= limits.loaders) fail('LOADER_LIMIT', 'too many retained class loaders');
  const id = jspec.namespace + ':l' + (++jloaderNext);
  loaders.set(id, Java.retain(loader));
  return id;
}
function selectLoader(id) {
  if (id === undefined || id === 'target') return Java.classFactory.loader;
  if (id === 'bootstrap') return null;
  if (!loaders.has(id)) fail('STALE_LOADER', 'loader does not belong to this Java service');
  return loaders.get(id);
}
function classFor(name, loader) {
  text(name, 'Java type');
  if (Object.prototype.hasOwnProperty.call(primitive, name)) return Java.use('java.lang.' + boxes[name]).TYPE.value;
  return JClass.forName.overload('java.lang.String', 'boolean', 'java.lang.ClassLoader').call(JClass, name, false, loader);
}
function classInfo(cls) {
  const loader = cls.getClassLoader();
  return { class_name: String(cls.getName()), loader_id: loaderId(loader),
    loader: loader === null ? null : String(loader), identity_hash: JSystem.identityHashCode(cls) };
}
function page(items, p) {
  const offset = integer(p.offset === undefined ? 0 : p.offset, 'offset', 0, 1000000);
  const count = integer(p.limit === undefined ? 16 : p.limit, 'limit', 1, limits.page);
  return { items: items.slice(offset, offset + count), offset: offset, total: items.length,
    next_offset: offset + count < items.length ? offset + count : null };
}
function methodInfo(m, constructor) {
  const args = Array.from(m.getParameterTypes()).map(c => String(c.getName()));
  const result = constructor ? 'void' : String(m.getReturnType().getName());
  const flags = m.getModifiers();
  return { name: constructor ? '$new' : String(m.getName()), argument_types: args,
    return_type: result, jni_descriptor: '(' + args.map(descriptor).join('') + ')' + descriptor(result),
    declaring_class: String(m.getDeclaringClass().getName()), modifiers: flags,
    static: !constructor && (flags & 8) !== 0, native: (flags & 256) !== 0,
    public: (flags & 1) !== 0, synthetic: !!m.isSynthetic(), constructor: constructor };
}
function moduleAt(value) {
  if (value === null || value.isNull()) return null;
  const target = parseInt(value.toString(), 16);
  for (const m of Process.enumerateModules()) {
    const base = parseInt(m.base.toString(), 16);
    if (target >= base && target < base + m.size) {
      return { name: m.name, path: m.path, base: m.base.toString(), size: m.size, offset: target - base };
    }
  }
  return null;
}
function nearestSymbolAt(moduleName, value) {
  let mod = null;
  try { mod = Process.getModuleByName(moduleName); } catch (_) { return null; }
  if (mod === null) return null;
  const target = parseInt(value.toString(), 16);
  let best = null;
  for (const e of mod.enumerateExports()) {
    const address = parseInt(e.address.toString(), 16);
    if (address <= target && (best === null || target - address < best.distance)) {
      best = { name: e.name, address: e.address.toString(), distance: target - address };
    }
  }
  return best;
}
let artMethodOffsets = null;
function resolveArtMethodOffsets(artMethod) {
  // ArtMethod gained its pointer-sized fields at different offsets across ART
  // releases: API <= 30 carries dex_code_item_offset_ + dex_method_index_
  // (ptr fields at 24/32), API >= 31 packs them into three 32-bit words
  // (ptr fields at 16/24). Probe instead of pinning one layout: the correct
  // pair is the one where both the jni code and the quick entry resolve into
  // a loaded module, while the wrong pair reads a small integer (the dex
  // method index) that belongs to no module.
  if (artMethodOffsets !== null) return artMethodOffsets;
  for (const candidate of [{ jni: 16, quick: 24 }, { jni: 24, quick: 32 }]) {
    const jniModule = moduleAt(artMethod.add(candidate.jni).readPointer());
    const quickModule = moduleAt(artMethod.add(candidate.quick).readPointer());
    if (jniModule !== null && quickModule !== null) { artMethodOffsets = candidate; return candidate; }
  }
  artMethodOffsets = { jni: 16, quick: 24 };
  return artMethodOffsets;
}
function nativeBinding(p) {
  if (!Array.isArray(p.argument_types) || p.argument_types.length > 32 ||
      !p.argument_types.every(t => typeof t === 'string')) fail('INVALID_PARAMS', 'explicit argument_types required');
  text(p.method, 'method'); text(p.return_type, 'return_type');
  const loader = selectLoader(p.loader_id);
  if (loader === null) fail('UNSUPPORTED', 'native_bindings does not support the bootstrap loader');
  const cls = classFor(p.class_name, loader);
  const scope = p.scope === undefined ? 'declared' : p.scope;
  const rows = members(cls, false, scope).filter(row => row.info.name === p.method &&
    row.info.return_type === p.return_type &&
    JSON.stringify(row.info.argument_types) === JSON.stringify(p.argument_types || []));
  if (rows.length !== 1) fail('SIGNATURE_NOT_FOUND', 'exact native method signature must identify one method');
  if (!rows[0].info.native) fail('TYPE_MISMATCH', 'method is not native');
  const wrapper = Java.ClassFactory.get(loader).use(p.class_name);
  const dispatcher = wrapper[p.method];
  if (dispatcher === undefined || dispatcher.overloads === undefined) fail('SIGNATURE_NOT_FOUND', 'no Frida overload for native method');
  let overload = null;
  try { overload = p.argument_types.length === 0 ? dispatcher.overload() : dispatcher.overload.apply(dispatcher, p.argument_types); }
  catch (_) {
    for (const item of dispatcher.overloads) {
      const names = item.argumentTypes.map(t => t.className);
      if (JSON.stringify(names) === JSON.stringify(p.argument_types)) { overload = item; break; }
    }
  }
  if (overload === null) fail('SIGNATURE_NOT_FOUND', 'Frida overload does not match the requested signature');
  const artMethod = ptr(overload.handle);
  const jniCodeOffset = resolveArtMethodOffsets(artMethod).jni;
  const quickCodeOffset = artMethodOffsets.quick;
  const jniCode = artMethod.add(jniCodeOffset).readPointer();
  const quickCode = artMethod.add(quickCodeOffset).readPointer();
  const soInstance = moduleAt(jniCode);
  const quickModule = moduleAt(quickCode);
  const inArtTrampoline = soInstance !== null && soInstance.path.indexOf('libart.so') !== -1;
  const state = inArtTrampoline ? 'trampoline' : soInstance === null ? 'outside_modules' : 'resolved';
  const nearest = soInstance !== null && !inArtTrampoline && soInstance.path.indexOf('libart.so') === -1
    ? nearestSymbolAt(soInstance.name, jniCode) : null;
  const symbolName = nearest !== null && nearest.distance === 0 ? nearest.name : null;
  let source = 'unknown', sourceConfidence = 'low';
  if (state === 'trampoline') { source = 'unresolved'; }
  else if (state === 'resolved') {
    if (symbolName !== null && symbolName.indexOf('Java_') === 0 && symbolName.indexOf('_' + p.method) !== -1) {
      source = 'JNIEXPORT'; sourceConfidence = 'high';
    } else {
      source = 'RegisterNatives'; sourceConfidence = symbolName === null ? 'medium' : 'low';
    }
  }
  return { declaration: Object.assign({ loader_id: loaderId(loader), loader: loader === null ? null : String(loader) }, rows[0].info),
    art_method: artMethod.toString(), jni_code: jniCode.toString(), jni_code_offset: jniCodeOffset,
    quick_code_offset: quickCodeOffset,
    native_address_state: state, so_instance: soInstance, source: source, source_confidence: sourceConfidence,
    symbol_name: symbolName, nearest_symbol: nearest,
    quick_code: { address: quickCode.toString(), module: quickModule,
      is_art_trampoline: quickModule !== null && quickModule.path.indexOf('libart.so') !== -1 },
    initialization_requested: false };
}
function members(cls, constructors, scope) {
  if (scope !== 'declared' && scope !== 'public') fail('INVALID_PARAMS', 'scope must be declared or public');
  const raw = constructors ? (scope === 'public' ? cls.getConstructors() : cls.getDeclaredConstructors()) :
    (scope === 'public' ? cls.getMethods() : cls.getDeclaredMethods());
  if (raw.length > limits.methods) fail('METHOD_LIMIT', 'class has too many methods');
  return Array.from(raw).map(m => ({ method: m, info: methodInfo(m, constructors) }));
}
function findMethod(p, cls, constructors) {
  if (!Array.isArray(p.argument_types) || p.argument_types.length > 32 ||
      !p.argument_types.every(t => typeof t === 'string')) fail('INVALID_PARAMS', 'explicit argument_types required');
  text(p.return_type, 'return_type');
  const found = members(cls, constructors, p.scope || 'declared').filter(item =>
    item.info.name === (constructors ? '$new' : p.method) && item.info.return_type === p.return_type &&
    JSON.stringify(item.info.argument_types) === JSON.stringify(p.argument_types));
  if (found.length !== 1) fail('SIGNATURE_NOT_FOUND', 'exact name, parameter and return signature must identify one method');
  if (!found[0].info.public && p.allow_nonpublic !== true) fail('ACCESS_DENIED', 'nonpublic invocation requires allow_nonpublic=true');
  if (p.allow_nonpublic === true) found[0].method.setAccessible(true);
  return found[0];
}
function getHandle(id) {
  text(id, 'handle', 160);
  if (!handles.has(id)) fail('STALE_HANDLE', 'handle is released or belongs to another service/generation');
  return handles.get(id);
}
function saveHandle(obj) {
  if (handles.size >= limits.handles) fail('HANDLE_LIMIT', 'release objects before retaining more');
  const id = jspec.namespace + ':h' + (++jnext);
  handles.set(id, Java.retain(obj)); created.push(id);
  return { handle: id, class_name: String(obj.getClass().getName()) };
}
function dropHandle(id) { const obj = getHandle(id); handles.delete(id); obj.$dispose(); }
function box(type, value) {
  const B = Java.use('java.lang.' + boxes[type]);
  return B.valueOf.overload(type === 'long' ? 'java.lang.String' : type).call(B, value);
}
function decode(v, expected, loader, depth = 0) {
  if (depth > limits.depth || v === null || typeof v !== 'object' || Array.isArray(v)) fail('INVALID_PARAMS', 'typed value required');
  const name = String(expected.getName()), isPrimitive = !!expected.isPrimitive();
  if (v.handle !== undefined) {
    if (isPrimitive) fail('TYPE_MISMATCH', 'primitive parameter requires a primitive value');
    const obj = getHandle(v.handle);
    if (!expected.isInstance(obj)) fail('TYPE_MISMATCH', 'object handle is not assignable to ' + name);
    return obj;
  }
  if (v.type === 'null') {
    if (isPrimitive) fail('TYPE_MISMATCH', 'null cannot be passed to ' + name);
    return null;
  }
  if (isPrimitive) {
    if (v.type !== name || name === 'void') fail('TYPE_MISMATCH', 'expected exact primitive ' + name);
    const x = v.value;
    const ranges = { byte: [-128, 127], short: [-32768, 32767], int: [-2147483648, 2147483647] };
    if (ranges[name]) integer(x, name, ranges[name][0], ranges[name][1]);
    else if (name === 'boolean') { if (typeof x !== 'boolean') fail('TYPE_MISMATCH', 'boolean required'); }
    else if (name === 'char') { if (typeof x !== 'string' || x.length !== 1) fail('TYPE_MISMATCH', 'one UTF-16 code unit required'); }
    else if (name === 'long') {
      if (typeof x !== 'string' || !/^-?(0|[1-9][0-9]*)$/.test(x)) fail('TYPE_MISMATCH', 'long requires a decimal string');
      const magnitude = x[0] === '-' ? x.slice(1) : x;
      const bound = x[0] === '-' ? '9223372036854775808' : '9223372036854775807';
      if (magnitude.length > 19 || (magnitude.length === 19 && magnitude > bound)) fail('INVALID_PARAMS', 'long out of range');
    } else if (typeof x !== 'number' || !Number.isFinite(x) || (name === 'float' && Math.abs(x) > 3.4028234663852886e38))
      fail('TYPE_MISMATCH', 'finite ' + name + ' required');
    return box(name, x);
  }
  if (v.type === 'java.lang.String') {
    if (typeof v.value !== 'string' || v.value.length > limits.string) fail('INVALID_PARAMS', 'string exceeds limit');
    const str = Java.use('java.lang.String').$new(v.value);
    if (!expected.isInstance(str)) fail('TYPE_MISMATCH', 'String is not assignable to ' + name);
    return str;
  }
  if (typeof v.type === 'string' && v.type[0] === '[') {
    const arrayClass = classFor(v.type, loader);
    if (!expected.isAssignableFrom(arrayClass)) fail('TYPE_MISMATCH', 'array type is not assignable to ' + name);
    if (!Array.isArray(v.value) || v.value.length > limits.array) fail('INVALID_PARAMS', 'array exceeds element limit');
    const component = arrayClass.getComponentType();
    const arr = JArray.newInstance.overload('java.lang.Class', 'int').call(JArray, component, v.value.length);
    v.value.forEach((entry, i) => JArray.set(arr, i, decode(entry, component, loader, depth + 1)));
    return arr;
  }
  fail('TYPE_MISMATCH', 'reference parameter requires null, String, array or managed handle');
}
function encode(obj, cls, mode) {
  if (mode !== 'value' && mode !== 'handle') fail('INVALID_PARAMS', 'result_mode must be value or handle');
  const type = String(cls.getName());
  if (type === 'void') return { type: 'void' };
  if (obj === null) return { type: 'null', declared_type: type };
  if (cls.isPrimitive()) {
    const B = Java.use('java.lang.' + boxes[type]);
    const cast = Java.cast(obj, B);
    const method = type === 'char' ? 'charValue' : type + 'Value';
    const value = cast[method]();
    if ((type === 'float' || type === 'double') && !Number.isFinite(value))
      return { type: type, value: String(value), nonfinite: true };
    return { type: type, value: type === 'long' ? value.toString() : value };
  }
  if (mode === 'handle') return Object.assign({ type: 'handle', declared_type: type }, saveHandle(obj));
  if (String(obj.getClass().getName()) === 'java.lang.String') {
    const value = String(Java.cast(obj, Java.use('java.lang.String')));
    if (value.length > limits.string) fail('RESULT_LIMIT', 'String exceeds limit; use result_mode=handle');
    return { type: 'java.lang.String', value: value };
  }
  // Arrays/other references stay retained. Explicit array.read provides bounded slices.
  return Object.assign({ type: 'handle', declared_type: type }, saveHandle(obj));
}
function exceptionInfo(error) {
  if (!error.kind && error.$h !== undefined) {
    try {
      const message = String(error.getMessage());
      const match = /^(CALL_[A-Z_]+|PROCESS_CALL_LIMIT|STALE_CALL):\s*(.*)/.exec(message);
      if (match) return { kind: match[1], message: match[2].slice(0, 2048) };
    } catch (_) {}
  }
  if (error.kind) return { kind: error.kind, message: String(error.message).slice(0, 4096) };
  if (error.$h !== undefined) {
    try {
      let cause = Java.cast(error, JThrowable);
      if (String(cause.getClass().getName()) === 'java.lang.reflect.InvocationTargetException' && cause.getCause() !== null)
        cause = cause.getCause();
      const message = cause.getMessage() === null ? null : String(cause.getMessage());
      const stack = String(Java.use('android.util.Log').getStackTraceString(cause));
      return { kind: 'JAVA_EXCEPTION', class_name: String(cause.getClass().getName()).slice(0, 512),
        message: message === null ? null : message.slice(0, 2048), stack: stack.slice(0, 2048),
        message_truncated: message !== null && message.length > 2048, stack_truncated: stack.length > 2048 };
    } catch (_) {}
  }
  return { kind: 'BRIDGE_ERROR', message: String(error).slice(0, 4096) };
}
function dispatch(op, p) {
  if (op === 'describe') return { namespace: jspec.namespace, limits: limits,
    target_loader_id: loaderId(Java.classFactory.loader), target_loader: String(Java.classFactory.loader),
    handles: handles.size, loaders: loaders.size, execution_thread: String(Java.use('java.lang.Thread').currentThread().getName()),
    execution_tid: Process.getCurrentThreadId(),
    invocation: 'reflection-on-java-worker', executor: JSON.parse(String(jexecutor.summary())),
    native_addresses: false, hard_cancellation: false };
  if (op === 'submit') {
    if (p.operation !== 'invoke' && p.operation !== 'construct') fail('INVALID_PARAMS', 'submit supports invoke or construct');
    return prepareInvocation(p.operation, p.params || {}, null);
  }
  if (op === 'call.status' || op === 'call.cancel' || op === 'call.release') {
    const item = jcalls.get(p.call_id);
    if (!item) fail('STALE_CALL', 'call belongs to another Java service or was released');
    if (op === 'call.release') {
      if (!item.response) fail('CALL_BUSY', 'wait for actual completion before releasing call metadata');
      jcalls.delete(p.call_id);
      return { released: true, result_handles_released: false };
    }
    if (!item.response) item.snapshot = JSON.parse(String(op === 'call.cancel' ?
      jexecutor.cancel(p.call_id, jspec.namespace) : jexecutor.describe(p.call_id, jspec.namespace)));
    return Object.assign({}, item.snapshot, item.response ? item.response : {});
  }
  if (op === 'call.list') return { calls: Array.from(jcalls.values()).map(item =>
    Object.assign({}, item.response ? item.snapshot : JSON.parse(String(jexecutor.describe(item.id, jspec.namespace))))),
    executor: JSON.parse(String(jexecutor.summary())) };
  if (op === 'loaders') {
    const items = [{ loader_id: 'bootstrap', loader: null }]; let truncated = false;
    Java.enumerateClassLoaders({ onMatch(loader) {
      try {
        items.push({ loader_id: loaderId(loader), loader: String(loader), identity_hash: JSystem.identityHashCode(loader) });
      } catch (error) { if (error.kind === 'LOADER_LIMIT') truncated = true; else throw error; }
    }, onComplete() {} });
    return Object.assign(page(items, p), { truncated: truncated });
  }
  if (op === 'classes') {
    if (p.snapshot === undefined) {
      const prefix = p.prefix === undefined ? '' : p.prefix;
      if (typeof prefix !== 'string' || prefix.length > 512) fail('INVALID_PARAMS', 'invalid class prefix');
      const names = new Set(); let truncated = false;
      Java.enumerateLoadedClasses({ onMatch(name) {
        if (!name.startsWith(prefix)) return;
        if (names.size < limits.classes) names.add(name); else truncated = true;
      }, onComplete() {} });
      classSnapshot = { id: jspec.namespace + ':s' + (++jsnapshotNext), names: Array.from(names).sort(),
        prefix: prefix, truncated: truncated };
    }
    if (classSnapshot === null || (p.snapshot !== undefined && p.snapshot !== classSnapshot.id))
      fail('STALE_SNAPSHOT', 'class snapshot replaced or belongs to another service');
    return Object.assign(page(classSnapshot.names, p), { snapshot: classSnapshot.id,
      prefix: classSnapshot.prefix, truncated: classSnapshot.truncated, scope: 'loaded-names-process-wide' });
  }
  if (op === 'methods') {
    const cls = classFor(p.class_name, selectLoader(p.loader_id));
    let rows = members(cls, false, p.scope || 'declared').concat(p.constructors === false ? [] : members(cls, true, p.scope || 'declared'));
    if (p.native_only === true) rows = rows.filter(row => row.info.native);
    if (p.name !== undefined) rows = rows.filter(row => row.info.name === p.name);
    const items = rows.map(row => row.info).sort((a, b) =>
      (a.name + a.jni_descriptor + a.declaring_class).localeCompare(b.name + b.jni_descriptor + b.declaring_class));
    return Object.assign(page(items, p), classInfo(cls), { native_addresses: false, initialization_requested: false });
  }
  if (op === 'native_bindings') return nativeBinding(p);
  if (op === 'invoke' || op === 'construct') {
    return { __engineDeferred: prepareInvocation(op, p, jrequest) };
  }
  if (op === 'array.read') {
    const obj = getHandle(p.handle), cls = obj.getClass();
    if (!cls.isArray()) fail('TYPE_MISMATCH', 'handle is not an array');
    const length = JArray.getLength(obj), offset = integer(p.offset === undefined ? 0 : p.offset, 'offset', 0, length);
    const count = integer(p.limit === undefined ? 16 : p.limit, 'limit', 1, limits.page);
    const component = cls.getComponentType(), values = [];
    for (let i = offset; i < Math.min(offset + count, length); i++) values.push(encode(JArray.get(obj, i), component, p.result_mode || 'value'));
    return { type: String(cls.getName()), items: values, total: length, offset: offset,
      next_offset: offset + count < length ? offset + count : null };
  }
  if (op === 'handles') return page(Array.from(handles).map(([id, obj]) =>
    ({ handle: id, class_name: String(obj.getClass().getName()) })), p);
  if (op === 'release') {
    if (!Array.isArray(p.handles) || p.handles.length > limits.handles) fail('INVALID_PARAMS', 'bounded handles array required');
    const ids = Array.from(new Set(p.handles)); ids.forEach(getHandle); ids.forEach(dropHandle);
    return { released: ids.length, remaining: handles.size };
  }
  fail('UNSUPPORTED', 'unknown Java operation: ' + op);
}
function prepareInvocation(op, p, requestId) {
    if (jcalls.size >= 32) fail('CALL_LIMIT', 'release completed asynchronous calls (32 retained maximum)');
    const loader = selectLoader(p.loader_id), cls = classFor(p.class_name, loader);
    const constructor = op === 'construct';
    const selected = findMethod(p, cls, constructor), m = selected.method, info = selected.info;
    if (!constructor && typeof p.static !== 'boolean') fail('INVALID_PARAMS', 'explicit static boolean required');
    if (!constructor && p.static !== info.static) fail('TYPE_MISMATCH', 'static/instance mode differs from declaration');
    const mode = p.result_mode === undefined ? (constructor ? 'handle' : 'value') : p.result_mode;
    if (mode !== 'value' && mode !== 'handle') fail('INVALID_PARAMS', 'result_mode must be value or handle');
    let receiver = null;
    if (!constructor && !info.static) {
      receiver = getHandle(p.receiver);
      if (!cls.isInstance(receiver)) fail('TYPE_MISMATCH', 'receiver is not an instance of requested class');
    } else if (p.receiver !== undefined) fail('INVALID_PARAMS', 'static/constructor call cannot have a receiver');
    if (!Array.isArray(p.arguments) || p.arguments.length !== p.argument_types.length)
      fail('INVALID_PARAMS', 'argument count differs from explicit signature');
    const types = m.getParameterTypes();
    const args = p.arguments.map((v, i) => decode(v, types[i], loader));
    const argArray = Java.array('java.lang.Object', args);
    const returnClass = Java.retain(constructor ? cls : m.getReturnType());
    const classDescription = classInfo(cls);
    let id;
    try { id = String(jexecutor.submitJava(jspec.namespace, m, receiver, argArray)); }
    catch (error) { returnClass.$dispose(); throw error; }
    const snapshot = JSON.parse(String(jexecutor.describe(id, jspec.namespace)));
    jcalls.set(id, { id: id, request_id: requestId, signature: info, class: classDescription,
      mode: mode, returnClass: returnClass, snapshot: snapshot, response: null });
    return snapshot;
}
function drainCalls() {
  if (jclosed) return;
  for (const item of jcalls.values()) {
    if (item.response) continue;
    const state = String(jexecutor.state(item.id, jspec.namespace));
    if (state === 'queued' || state === 'running') continue;
    const snapshot = JSON.parse(String(jexecutor.describe(item.id, jspec.namespace)));
    created = [];
    let response;
    try {
      if (state === 'cancelled') fail('CALL_CANCELLED', 'call ended after cancellation request');
      if (state === 'failed') throw jexecutor.failure(item.id, jspec.namespace);
      const result = { signature: item.signature, class: item.class,
        value: encode(jexecutor.result(item.id, jspec.namespace), item.returnClass, item.mode),
        execution: { tid: snapshot.tid, thread: snapshot.thread }, call_id: item.id };
      response = { result: result };
      if (utf8size(JSON.stringify(response)) > limits.reply_bytes - 1024) fail('RESPONSE_LIMIT', 'response exceeds limit; retain result as a handle');
    } catch (error) {
      for (const id of created) if (handles.has(id)) dropHandle(id);
      response = { error: exceptionInfo(error) };
    }
    created = [];
    jexecutor.forget(item.id, jspec.namespace);
    item.returnClass.$dispose(); item.returnClass = null;
    item.snapshot = snapshot; item.response = response;
    send(Object.assign({ event: 'engine-call-result', call_id: item.id, state: snapshot.state }, response));
    if (item.request_id !== null) {
      send(Object.assign({ event: 'engine-java-response', request_id: item.request_id }, response));
      jcalls.delete(item.id);
    }
  }
}
function utf8size(str) {
  let n = 0;
  for (let i = 0; i < str.length; i++) {
    const c = str.charCodeAt(i);
    if (c < 128) n++; else if (c < 2048) n += 2;
    else if (c >= 0xd800 && c <= 0xdbff && i + 1 < str.length && str.charCodeAt(i + 1) >= 0xdc00 && str.charCodeAt(i + 1) <= 0xdfff) { n += 4; i++; }
    else n += 3;
  }
  return n;
}
function receive() {
  recv('engine-java-request', message => {
    // Re-arm before dispatch; a Java exception must not consume the service listener.
    receive();
    const id = message.request_id; created = []; jrequest = id;
    let response;
    try {
      if (!jready || jclosed) fail('JAVA_NOT_READY', 'Java service unavailable');
      response = { event: 'engine-java-response', request_id: id, result: dispatch(message.operation, message.params || {}) };
      if (response.result.__engineDeferred !== undefined) { created = []; jrequest = null; return; }
      if (utf8size(JSON.stringify(response)) > limits.reply_bytes) fail('RESPONSE_LIMIT', 'response exceeds limit; request a smaller page');
    } catch (error) {
      for (const id of created) if (handles.has(id)) dropHandle(id);
      response = { event: 'engine-java-response', request_id: id, error: exceptionInfo(error) };
    }
    created = []; jrequest = null;
    send(response);
  });
}
function cleanup() {
  if (jclosed) return;
  jclosed = true;
  clearInterval(jtimer);
  jexecutor.detachOwner(jspec.namespace);
  for (const item of jcalls.values()) if (item.returnClass !== null) item.returnClass.$dispose();
  jcalls.clear();
  for (const obj of handles.values()) obj.$dispose(); handles.clear();
  for (const loader of loaders.values()) loader.$dispose(); loaders.clear();
  classSnapshot = null;
}
recv('engine-task-control', message => {
  if (message.command === 'stop') {
    cleanup();
    send({ event: 'engine-task-state', engine_task: jspec.task_id, state: 'stopped', reason: 'manual',
      details: { handles: 0, loaders: 0 } });
  }
});
Java.perform(() => {
  try {
    JClass = Java.use('java.lang.Class');
    JArray = Java.use('java.lang.reflect.Array'); JSystem = Java.use('java.lang.System');
    JThrowable = Java.use('java.lang.Throwable');
    const executorObject = Java.cast(__engineExecutorRef, Java.use('java.lang.Object'));
    const executorType = Java.ClassFactory.get(executorObject.getClass().getClassLoader()).use('dev.nativeengine.CallExecutor');
    jexecutor = Java.cast(__engineExecutorRef, executorType);
    loaderId(Java.classFactory.loader);
    jready = true; receive();
    jtimer = setInterval(drainCalls, 10);
    send({ event: 'engine-task-state', engine_task: jspec.task_id, state: 'running', reason: 'ready',
      details: { namespace: jspec.namespace, target_loader: String(Java.classFactory.loader), limits: limits } });
  } catch (error) {
    send({ event: 'engine-task-state', engine_task: jspec.task_id, state: 'failed', reason: String(error) });
  }
});
