'use strict';
const javaSpec = __engineJavaSpec;
let javaMethod = null;
let javaCalls = 0;
let javaSampled = 0;
let javaLoader = null;
function managedSnapshot() {
  return { calls: javaCalls, sampled: javaSampled, class_name: javaSpec.class_name,
    method: javaSpec.method, argument_types: javaSpec.argument_types, loader: javaLoader };
}
function managedCleanup() {
  if (javaMethod !== null) { javaMethod.implementation = null; javaMethod = null; }
}
Java.perform(() => {
  try {
    const type = Java.use(javaSpec.class_name);
    javaLoader = String(Java.classFactory.loader);
    const method = type[javaSpec.method].overload.apply(type[javaSpec.method], javaSpec.argument_types);
    javaMethod = method;
    method.implementation = function () {
      const count = ++javaCalls;
      const capture = !managedTerminal && count <= javaSpec.max_samples;
      const tid = Process.getCurrentThreadId();
      if (capture) {
        javaSampled++;
        send({ event: 'java-enter', call_id: count, tid: tid, class_name: javaSpec.class_name,
          method: javaSpec.method, argument_types: javaSpec.argument_types });
      }
      try {
        const result = method.call.apply(method, [this].concat(Array.from(arguments)));
        if (capture && !managedTerminal) send({ event: 'java-leave', call_id: count, tid: tid });
        return result;
      } catch (error) {
        if (capture && !managedTerminal) send({ event: 'java-throw', call_id: count, tid: tid,
          exception_type: error.$className || error.name || typeof error });
        throw error;
      } finally {
        if (count >= javaSpec.max_calls) managedFinish('completed', 'call_limit');
      }
    };
    managedReady();
  } catch (error) {
    managedFinish('failed', String(error));
  }
});
