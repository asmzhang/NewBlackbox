"""Single source for the Python↔JS string-assembly protocol names (audit ③).

The `__engine*` JS globals are injected by engine_session.py (:359-399) and
consumed by tools/scripts/*.js; the event-name sets below are emitted by JS
tasks and matched by the e-kernels. Before this module the same sets were
copy-pasted across scoped_trace/e2/e3/e5/engine_session, so a rename on the JS
side could silently desynchronize four Python files.

docs/ARCHITECTURE.md §Python↔JS protocol table documents the full contract.
"""

# JS globals injected by PC-side source assembly (engine_session.py / scoped_trace.py).
JS_GLOBALS = (
    "__engineJavaServiceSpec",
    "__engineManagedSpec",
    "__engineJavaSpec",
    "__engineObserverTrace",
    "__engineObserverSpec",
    "__engineTraceSinkSource",
)

# Events emitted by scoped-native-trace.js (bounded trace pipeline).
TRACE_EVENTS = frozenset({
    "scoped-trace-armed",
    "scoped-trace-enter",
    "scoped-trace-stopped",
    "scoped-trace-return",
    "scoped-trace-cleaned",
    "scoped-trace-attributed",
})

# Task terminal states (managed task lifecycle, engine_session poll routing).
TERMINAL_TASK_STATES = frozenset({
    "completed", "stopped", "failed", "invalidated", "detached",
})

# Observer task events (java-service.js / managed-java-observer.js).
JAVA_EVENTS = frozenset({"java-enter", "java-leave", "java-throw"})

# Observer task events (native-observer.js / managed-native-observer.js).
NATIVE_EVENTS = frozenset({
    "native-enter", "native-leave", "observer-ready", "observer-status",
})

__all__ = [
    "JS_GLOBALS", "TRACE_EVENTS", "TERMINAL_TASK_STATES",
    "JAVA_EVENTS", "NATIVE_EVENTS",
]
