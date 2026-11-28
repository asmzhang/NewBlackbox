"""One target connection, managed Hook/Trace tasks, event routing and shared instance pins."""
from __future__ import annotations

from collections import deque
from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import socket
import threading
import time
import uuid

from engine_client import EngineClient, RpcError, TargetUnavailable
from scoped_trace import runtime_source

SCRIPTS = Path(__file__).parent / 'scripts'
# audit ③: single source in protocol.py (was copy-pasted).
from protocol import TERMINAL_TASK_STATES as TERMINAL  # noqa: E402
CALL_TERMINAL = {'succeeded', 'failed', 'cancelled', 'invalidated', 'detached'}


@dataclass
class EngineTask:
    task_id: str
    kind: str
    generation: int
    owner: str = 'connection'
    state: str = 'starting'
    script_id: int | None = None
    instance_id: str | None = None
    pin_held: bool = False
    target_key: str | None = None
    ready: bool = False
    details: dict = field(default_factory=dict)
    error: str | None = None
    received: int = 0

    def describe(self):
        return deepcopy(self.__dict__)


class TaskStartError(RuntimeError):
    def __init__(self, task):
        self.task_id = task.task_id
        super().__init__(f'{task.task_id}: {task.error or task.state}')


class JavaServiceError(RuntimeError):
    def __init__(self, error):
        self.kind = error.get('kind', 'JAVA_SERVICE_ERROR')
        self.error = error
        super().__init__(f"{self.kind}: {error.get('message', '')}")


class JavaWaitTimeout(TimeoutError):
    kind = 'JAVA_WAIT_TIMEOUT'

    def __init__(self, request_id):
        self.request_id = request_id
        super().__init__(f'{self.kind}: {request_id}; call may still complete; do not automatically retry')


class TargetSession:
    def __init__(self, serial, pid, timeout=10, event_limit=2048, byte_limit=4 * 1024 * 1024):
        self.lock = threading.RLock()
        self.serial, self.pid = serial, pid
        self.client = EngineClient(serial, pid, timeout=timeout)
        self.runtime = dict(self.client.info)
        self.runtime_revision = self.runtime.get('runtime_revision', 0)
        self.capabilities = deepcopy(self.runtime.get('capabilities', {}))
        if self.runtime_revision < 2:
            self.client.close()
            # "P9" = the engine era that introduced managed tasks (runtime
            # reports its own revision). Historical stage codes (P9, P11, …)
            # index docs/P*.md; the current managed surface supersedes them.
            raise RuntimeError('UNSUPPORTED_RUNTIME: managed tasks require the P9 host (runtime_revision >= 2)')
        if self.runtime['pid'] != pid:
            self.client.close()
            raise RuntimeError('TARGET_MISMATCH: selected PID differs from runtime')
        self.control_session_id = self.client.session_id
        self.workspace_id = uuid.uuid4().hex
        self.epoch = self.runtime['context_epoch']
        self.state = 'ready' if self.runtime['phase'] == 'after_application_on_create' else 'initializing'
        self.connected = True
        self.generation = 0
        self.tasks = {}
        self._owners = {}
        self._pins = {}
        self._events = deque()
        self._event_bytes = 0
        self.event_limit, self.byte_limit = event_limit, byte_limit
        self.local_dropped = 0
        self.remote_dropped = {'connection': 0, 'startup': 0}
        self._next_task = 0
        self._next_event = 0
        self._last_probe = 0.0
        self._startup_task = None
        self._java_task = None
        self._java_sequence = 0
        self._java_responses = {}
        self.calls = {}

    @staticmethod
    def _integer(config, name, default, minimum, maximum):
        value = config.get(name, default)
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(f'{name} must be an integer in {minimum}..{maximum}')
        return value

    def _check(self):
        if not self.connected: raise RuntimeError('SESSION_CLOSED: reconnect to create new tasks')
        now = time.monotonic()
        if now - self._last_probe >= .5:
            self._last_probe = now
            if self.client._is_frozen():
                self.state = 'frozen'
                raise TargetUnavailable('TARGET_FROZEN', self.pid)
            if self.state == 'frozen': self.state = 'ready'

    def _invalidate(self, reason):
        for task in self.tasks.values():
            if task.owner == 'connection' and task.script_id is not None:
                task.state, task.error = 'invalidated', reason
                task.script_id = None
                task.pin_held = False
        self._owners.clear()
        self._pins.clear()
        self._java_task = None
        for call in self.calls.values():
            if call['state'] not in CALL_TERMINAL: call['state'] = 'invalidated'
        self.connected = False
        self.client.close()

    def _rpc(self, method, params=None):
        self._check()
        try:
            return self.client.call(method, params)
        except RpcError as error:
            if error.kind in {'STALE_CONTEXT', 'STALE_SESSION'}:
                self.state = 'context_changed'
                self._invalidate(error.kind)
            raise
        except (socket.timeout, OSError, ConnectionError) as error:
            self.state = 'frozen' if self.client._is_frozen() else 'disconnected'
            self._invalidate(str(error))
            raise

    def _new_task(self, kind, owner='connection'):
        if len(self.tasks) >= 128:
            retired = next((key for key, task in self.tasks.items()
                            if task.state in TERMINAL and task.script_id is None), None)
            if retired is None: raise RuntimeError('TASK_LIMIT: too many retained tasks')
            del self.tasks[retired]
        self._next_task += 1
        task = EngineTask(f'{self.workspace_id[:8]}-{self._next_task}', kind, self.generation, owner)
        self.tasks[task.task_id] = task
        return task

    def _binding(self, instance_id):
        if instance_id not in self._pins:
            bound = self._rpc('module.bind', {'instance_id': instance_id})
            self._pins[instance_id] = {'bound': bound, 'users': 0}
        return self._pins[instance_id]

    def _live_scripts(self):
        return [task for task in self.tasks.values() if task.owner == 'connection' and task.script_id is not None]

    def _release_idle_pins(self):
        # The backend blocks any explicit release while any script in this connection is live.
        if self._live_scripts(): return
        for instance, pin in list(self._pins.items()):
            if pin['users'] == 0:
                self._rpc('module.release', {'binding': pin['bound']['binding']})
                del self._pins[instance]

    def modules(self, name=None, offset=0, limit=64):
        with self.lock:
            params = {'offset': offset, 'limit': limit}
            if name is not None: params['name'] = name
            return self._rpc('module.instances', params)

    def resolve(self, instance_id, symbol):
        with self.lock:
            pin = self._binding(instance_id)
            try: return self._rpc('symbol.resolve', {'binding': pin['bound']['binding'], 'symbol': symbol})
            finally: self._release_idle_pins()

    def call_native(self, instance_id, symbol, result, arguments):
        with self.lock:
            pin = self._binding(instance_id)
            pin['users'] += 1
            try:
                return self._rpc('call.bound', {'binding': pin['bound']['binding'], 'symbol': symbol,
                                 'return': result, 'arguments': arguments})
            finally:
                pin['users'] -= 1
                if self.connected: self._release_idle_pins()

    def java(self, operation, params=None, timeout=10):
        """Use one retained Java Bridge service; exact signatures and typed values are required.

        Timeout stops waiting only. A call may still complete and is never retried automatically.
        Java/JNI calls use the host Java workers; native crashes still affect the target process.
        """
        with self.lock:
            self._check()
            if not isinstance(operation, str) or not operation or (params is not None and not isinstance(params, dict)):
                raise ValueError('Java operation must be a string and params must be an object')
            if not 0 < timeout <= 60: raise ValueError('Java wait timeout must be in (0, 60] seconds')
            if self._java_task is None or self.tasks[self._java_task].script_id is None:
                task = self.start_task({'kind': 'java.service'})
                self._java_task = task['task_id']
            service_task = self._java_task
            self._java_sequence += 1
            request_id = f'{self.workspace_id}:{self.generation}:{self._java_sequence}'
            message = {'type': 'engine-java-request', 'request_id': request_id,
                       'operation': operation, 'params': params or {}}
            if len(json.dumps(message, ensure_ascii=False, allow_nan=False).encode('utf-8')) > 24576:
                raise ValueError('JAVA_REQUEST_LIMIT: request exceeds 24 KiB')
            self._java_responses[request_id] = None
            self.post_task(service_task, message)
        try:
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                with self.lock:
                    self.poll()
                    response = self._java_responses[request_id]
                    if response is not None:
                        if 'error' in response: raise JavaServiceError(response['error'])
                        return response['result']
                    task = self.tasks[service_task]
                    if task.state in TERMINAL: raise RuntimeError('JAVA_SERVICE_STOPPED: ' + str(task.error or task.state))
                time.sleep(.01)
            raise JavaWaitTimeout(request_id)
        finally:
            with self.lock:
                self._java_responses.pop(request_id, None)

    def submit_call(self, config):
        """Submit a java or native call; no PC lock or GumJS thread is held for its body."""
        with self.lock:
            if self.runtime_revision < 3: raise RuntimeError('UNSUPPORTED_RUNTIME: asynchronous calls require P11 runtime_revision >= 3')
            if len(self.calls) >= 64: raise RuntimeError('CALL_LIMIT: release retained calls before submitting more')
            kind = config.get('kind')
            if kind == 'java':
                result = self.java('submit', {'operation': config.get('operation', 'invoke'), 'params': config['params']})
                owner_task = self._java_task
            elif kind == 'native':
                pin = self._binding(config['instance_id'])
                try:
                    result = self._rpc('call.submit', {'binding': pin['bound']['binding'], 'symbol': config['symbol'],
                                       'return': config['return'], 'arguments': config.get('arguments', [])})
                finally: self._release_idle_pins()
                owner_task = None
            else: raise ValueError('call kind must be java or native')
            item = {'kind': kind, 'generation': self.generation, 'task_id': owner_task, 'reported': False, **result}
            self.calls[item['call_id']] = item
            return deepcopy(item)

    def _call_result_event(self, item, result):
        item.update(result)
        has_result = item['kind'] == 'native' or 'result' in result or 'error' in result
        if item['state'] in CALL_TERMINAL and has_result and not item['reported']:
            item['reported'] = True
            self._append_event('connection', {'script_id': 0, 'source': 'call.status', 'sequence': None,
                'kind': item['kind'] + '.call', 'call_id': item['call_id'],
                'message': {'type': 'send', 'payload': {'event': 'engine-call-result', **deepcopy(result)}}})

    def call_status(self, call_id):
        with self.lock:
            item = self.calls[call_id]
            if item['state'] in {'detached', 'invalidated'}: return deepcopy(item)
            if item['kind'] == 'java':
                if item['task_id'] != self._java_task:
                    item['state'] = 'detached'
                    return deepcopy(item)
                result = self.java('call.status', {'call_id': call_id})
            else: result = self._rpc('call.status', {'call_id': call_id})
            self._call_result_event(item, result)
            return deepcopy(item)

    def cancel_call(self, call_id):
        with self.lock:
            item = self.calls[call_id]
            if item['state'] in {'detached', 'invalidated'}: return deepcopy(item)
            result = self.java('call.cancel', {'call_id': call_id}) if item['kind'] == 'java' else self._rpc('call.cancel', {'call_id': call_id})
            item.update(result)
            return deepcopy(item)

    def wait_call(self, call_id, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = self.call_status(call_id)
            if result['state'] in {'detached', 'invalidated'}: return result
            if result['state'] in CALL_TERMINAL and (result['kind'] == 'native' or 'result' in result or 'error' in result): return result
            time.sleep(.02)
        raise JavaWaitTimeout(call_id)

    def release_call(self, call_id):
        with self.lock:
            item = self.calls[call_id]
            if item['state'] not in {'detached', 'invalidated'}:
                if item['kind'] == 'java': self.java('call.release', {'call_id': call_id})
                else: self._rpc('call.release', {'call_id': call_id})
            del self.calls[call_id]
            return {'released': True, 'result_handles_released': False}

    def java_methods(self, class_name, **options):
        return self.java('methods', {'class_name': class_name, **options})

    def java_native_binding(self, class_name, method, argument_types, return_type, **options):
        """Resolve a native declaration to the SO instance that currently owns its ArtMethod jniCode."""
        params = dict(class_name=class_name, method=method, argument_types=argument_types,
                      return_type=return_type, **options)
        return self.java('native_bindings', params)

    def call_java(self, class_name, method, argument_types, return_type, arguments, *, static,
                  receiver=None, loader_id='target', result_mode='value', allow_nonpublic=False,
                  scope='declared', timeout=10):
        params = dict(class_name=class_name, method=method, argument_types=argument_types,
                      return_type=return_type, arguments=arguments, static=static, loader_id=loader_id,
                      result_mode=result_mode, allow_nonpublic=allow_nonpublic, scope=scope)
        if receiver is not None: params['receiver'] = receiver
        return self.java('invoke', params, timeout)

    def construct_java(self, class_name, argument_types, arguments, *, timeout=10, **options):
        return self.java('construct', dict(class_name=class_name, argument_types=argument_types,
                         return_type='void', arguments=arguments, **options), timeout)

    def release_java(self, *handles):
        return self.java('release', {'handles': list(handles)})

    def start_task(self, config):
        with self.lock:
            self._check()
            if self.state != 'ready': raise RuntimeError('TARGET_INITIALIZING: wait for Application.onCreate')
            kind = config.get('kind')
            if kind not in {'java.observe', 'native.observe', 'native.trace', 'script', 'java.service'}:
                raise ValueError('kind must be java.observe, native.observe, native.trace, script or java.service')
            if kind == 'java.service' and any(task.kind == kind for task in self._live_scripts()):
                raise RuntimeError('TASK_CONFLICT: one retained Java service per session')
            if kind == 'java.service' and self.runtime_revision < 3:
                # "P11" = the engine era that added the retained Java worker
                # service (java-service.js). See docs/P11*.md for the stage that
                # introduced runtime_revision 3 on the device.
                raise RuntimeError('UNSUPPORTED_RUNTIME: Java worker service requires P11 runtime_revision >= 3')
            if len(self._live_scripts()) >= 16: raise RuntimeError('TASK_LIMIT: at most 16 live scripts')
            if kind == 'native.trace' and any(task.kind == kind for task in self._live_scripts()):
                raise RuntimeError('TASK_CONFLICT: only one managed Trace may be live in this session')
            target_key = json.dumps([config.get('class_name'), config.get('method'), config.get('argument_types', [])])
            if kind == 'java.observe' and any(task.target_key == target_key for task in self._live_scripts()):
                raise RuntimeError('TASK_CONFLICT: this Java overload is already managed')
            task = self._new_task(kind)
            if kind == 'java.observe': task.target_key = target_key
            pin = None
            try:
                if kind == 'script':
                    source = config['source']
                    if not isinstance(source, str): raise ValueError('source must be a string')
                    task.details = {'source_sha256': hashlib.sha256(source.encode('utf-8')).hexdigest(),
                                    'readiness': 'unmanaged'}
                elif kind == 'java.service':
                    spec = {'task_id': task.task_id, 'namespace': f'{self.workspace_id}:{task.task_id}:{self.generation}'}
                    source = 'const __engineJavaServiceSpec=' + json.dumps(spec) + ';\n'
                    source += (SCRIPTS / 'java-service.js').read_text(encoding='utf-8')
                else:
                    managed = {'task_id': task.task_id, 'duration_ms': self._integer(config, 'duration_ms', 15000, 100, 60000)}
                    maximum = self._integer(config, 'max_samples', 16, 1, 256)
                    calls = self._integer(config, 'max_calls', 4096, 1, 100000)
                    source = 'const __engineManagedSpec=' + json.dumps(managed) + ';\n'
                    source += (SCRIPTS / 'managed-task.js').read_text(encoding='utf-8') + '\n'
                    if kind == 'java.observe':
                        spec = {'class_name': config['class_name'], 'method': config['method'],
                                'argument_types': config.get('argument_types', []),
                                'max_samples': maximum, 'max_calls': calls}
                        if not isinstance(spec['argument_types'], list) or not all(isinstance(x, str) for x in spec['argument_types']):
                            raise ValueError('argument_types must be an explicit list of Java type names')
                        source += 'const __engineJavaSpec=' + json.dumps(spec) + ';\n'
                        source += (SCRIPTS / 'managed-java-observer.js').read_text(encoding='utf-8')
                    else:
                        task.instance_id = config['instance_id']
                        pin = self._binding(task.instance_id)
                        pin['users'] += 1
                        task.pin_held = True
                        names = [config['symbol']] if kind == 'native.trace' else config['symbols']
                        if not isinstance(names, list) or not 1 <= len(names) <= 32 or not all(isinstance(x, str) for x in names):
                            raise ValueError('symbols must contain 1..32 explicit names')
                        resolved, addresses = [], set()
                        for name in names:
                            item = self._rpc('symbol.resolve', {'binding': pin['bound']['binding'], 'symbol': name})
                            if item['address'] not in addresses:
                                addresses.add(item['address'])
                                resolved.append(item)
                        if kind == 'native.trace':
                            trace = {'module': pin['bound']['name'], 'symbol': names[0],
                                     'path_fragment': pin['bound']['path'],
                                     'max_blocks': self._integer(config, 'max_blocks', 2048, 1, 8192),
                                     'max_samples': min(maximum, 128),
                                     'max_ms': self._integer(config, 'max_ms', 100, 1, 500)}
                            source = runtime_source() + source
                            source += 'const __engineObserverTrace=new EngineScopedNativeTrace(' + json.dumps(trace) + ');\n'
                        observer = {'instance_id': task.instance_id, 'symbols': resolved,
                                    'maxSamples': maximum, 'maxCalls': calls}
                        source += 'const __engineObserverSpec=' + json.dumps(observer) + ';\n'
                        source += (SCRIPTS / 'native-observer.js').read_text(encoding='utf-8') + '\n'
                        source += (SCRIPTS / 'managed-native-observer.js').read_text(encoding='utf-8')
                        task.details = {'module': pin['bound'], 'resolved': resolved}
                task.script_id = self._rpc('script.load', {'name': 'task-' + task.task_id, 'source': source})['script_id']
                self._owners[('connection', task.script_id)] = task.task_id
                if kind == 'script':
                    task.state, task.ready = 'running', True
                    self.poll()
                else:
                    deadline = time.monotonic() + 5
                    while not task.ready and task.state not in TERMINAL and time.monotonic() < deadline:
                        self.poll()
                        if not task.ready: time.sleep(.02)
                    if not task.ready and task.state not in TERMINAL: raise TimeoutError('Task did not become ready')
                if task.state == 'failed': raise RuntimeError(task.error)
                if kind == 'java.service': self._java_task = task.task_id
                return task.describe()
            except Exception as error:
                task.state, task.error = 'failed', str(error)
                if task.script_id is not None and self.connected:
                    self._unload(task)
                elif pin is not None and task.pin_held:
                    pin['users'] -= 1
                    task.pin_held = False
                    if self.connected: self._release_idle_pins()
                raise TaskStartError(task) from error

    def _append_event(self, owner, raw):
        task_id = self._owners.get((owner, raw['script_id']))
        task = self.tasks.get(task_id)
        self._next_event += 1
        event = {'event_id': self._next_event, 'workspace_id': self.workspace_id,
                 'control_session_id': self.control_session_id, 'context_epoch': self.epoch,
                 'generation': task.generation if task else self.generation,
                 'source_owner_id': f'{self.control_session_id}:{self.generation}' if owner == 'connection'
                    else f"startup:{self.pid}:{task.details.get('started_elapsed_nanos', 'unknown') if task else 'unknown'}",
                 'serial': self.serial, 'pid': self.pid,
                 'package': self.runtime['package'], 'owner': owner, 'task_id': task_id,
                 'kind': task.kind if task else 'unclaimed', **raw}
        if task:
            task.received += 1
            message = raw['message']
            if message['type'] == 'error':
                task.state, task.error = 'failed', message.get('description', 'Script error')
            payload = message.get('payload', {})
            if isinstance(payload, dict) and payload.get('event') == 'engine-call-result' and payload.get('call_id') in self.calls:
                item = self.calls[payload['call_id']]
                item.update({key: value for key, value in payload.items() if key != 'event'})
                item['reported'] = True
            if task.kind == 'java.service' and isinstance(payload, dict) and payload.get('event') == 'engine-java-response':
                request_id = payload.get('request_id')
                if request_id in self._java_responses: self._java_responses[request_id] = payload
            if task.kind != 'script' and isinstance(payload, dict) and payload.get('event') == 'engine-task-state' and payload.get('engine_task') == task_id:
                task.state = payload['state']
                task.ready = task.ready or payload.get('reason') == 'ready'
                task.details.update(payload.get('details', {}))
                if task.state == 'failed': task.error = payload.get('reason')
        size = len(json.dumps(event, ensure_ascii=False).encode('utf-8'))
        while self._events and (len(self._events) >= self.event_limit or self._event_bytes + size > self.byte_limit):
            _, old_size = self._events.popleft()
            self._event_bytes -= old_size
            self.local_dropped += 1
        if size <= self.byte_limit:
            self._events.append((event, size))
            self._event_bytes += size
        else: self.local_dropped += 1
        return event

    def poll(self):
        with self.lock:
            new = []
            for owner, method in [('connection', 'events.poll')] + (
                    [('startup', 'startup.events.poll')] if self._startup_task else []):
                batch = self._rpc(method, {'max_events': 16})
                self.remote_dropped[owner] = batch['dropped_total']
                new.extend(self._append_event(owner, event) for event in batch['events'])
            if self._startup_task:
                task = self.tasks[self._startup_task]
                snapshot = self._rpc('startup.describe')
                task.details.update(snapshot)
                if task.state != 'failed': task.state = snapshot['status']
            for task in list(self.tasks.values()):
                if task.owner == 'connection' and task.state in TERMINAL and task.script_id is not None:
                    self._unload(task)
            for call in list(self.calls.values()):
                if call['kind'] == 'native' and call['state'] not in CALL_TERMINAL:
                    self._call_result_event(call, self._rpc('call.status', {'call_id': call['call_id']}))
            return new

    def events(self, task_id=None, clear=False):
        with self.lock:
            selected = [event for event, _ in self._events if task_id is None or event['task_id'] == task_id]
            if clear:
                self._events = deque((event, size) for event, size in self._events
                                     if task_id is not None and event['task_id'] != task_id)
                self._event_bytes = sum(size for _, size in self._events)
            return selected

    def wait_for(self, task_id, event_name=None, terminal=False, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.poll()
            task = self.tasks[task_id]
            if task.state == 'failed': raise RuntimeError(task.error)
            selected = self.events(task_id)
            if event_name and any(item['message'].get('payload', {}).get('event') == event_name for item in selected):
                return selected
            if terminal and task.state in TERMINAL: return selected
            time.sleep(.03)
        raise TimeoutError(f'Waiting for {task_id}: {event_name or "completion"}')

    def _unload(self, task):
        script_id = task.script_id
        if script_id is None: return
        self._rpc('script.unload', {'script_id': script_id})
        task.script_id = None
        if task.task_id == self._java_task:
            self._java_task = None
            for call in self.calls.values():
                if call['task_id'] == task.task_id: call['state'] = 'detached'
        if task.pin_held and task.instance_id in self._pins:
            self._pins[task.instance_id]['users'] -= 1
        task.pin_held = False
        self._release_idle_pins()

    def stop_task(self, task_id):
        with self.lock:
            task = self.tasks[task_id]
            if task.owner == 'startup':
                task.details = self._rpc('startup.stop')
                task.state = 'stopped'
                self.poll()
            elif task.script_id is not None:
                if task.kind != 'script' and task.state not in TERMINAL:
                    self._rpc('script.post', {'script_id': task.script_id,
                        'message': {'type': 'engine-task-control', 'command': 'stop'}})
                    self.wait_for(task_id, terminal=True, timeout=5)
                if task.script_id is not None: self._unload(task)
                if task.state not in {'failed', 'completed'}: task.state = 'stopped'
            return task.describe()

    def post_task(self, task_id, message, data_base64=None):
        with self.lock:
            task = self.tasks[task_id]
            if task.owner != 'connection' or task.script_id is None:
                raise RuntimeError('TASK_NOT_LIVE: task has no connection-owned script')
            params = {'script_id': task.script_id, 'message': message}
            if data_base64 is not None: params['data_base64'] = data_base64
            return self._rpc('script.post', params)

    def attach_startup(self):
        with self.lock:
            state = self._rpc('startup.describe')
            if state.get('status') in {'not_configured', 'disposed', 'failed'} or not state.get('script_id'):
                raise RuntimeError('STARTUP_NOT_AVAILABLE: no retained startup capture')
            if self._startup_task is None:
                task = self._new_task('startup.observe', 'startup')
                task.script_id, task.ready = state['script_id'], True
                self._startup_task = task.task_id
                self._owners[('startup', task.script_id)] = task.task_id
            task = self.tasks[self._startup_task]
            task.details, task.state = state, state['status']
            return task.describe()

    def dispose_startup(self):
        with self.lock:
            if self._startup_task:
                self.poll()
                result = self._rpc('startup.dispose')
                task = self.tasks[self._startup_task]
                task.state, task.script_id, task.details = 'stopped', None, result
                self._startup_task = None
                return result
            return self._rpc('startup.describe')

    def status(self, refresh=True):
        with self.lock:
            if refresh and self.connected:
                try:
                    runtime = self._rpc('runtime.describe')
                    if runtime['context_epoch'] != self.epoch:
                        self.state = 'context_changed'
                        self._invalidate('STALE_CONTEXT')
                    else:
                        self.runtime = runtime
                        self.state = 'ready' if runtime['phase'] == 'after_application_on_create' else 'initializing'
                except TargetUnavailable: pass
            return {'workspace_id': self.workspace_id, 'control_session_id': self.control_session_id,
                    'runtime_revision': self.runtime_revision, 'capabilities': deepcopy(self.capabilities),
                    'generation': self.generation, 'state': self.state, 'connected': self.connected,
                    'runtime': deepcopy(self.runtime), 'tasks': [task.describe() for task in self.tasks.values()],
                    'calls': deepcopy(list(self.calls.values())),
                    'pins': [{'instance_id': key, 'binding': item['bound']['binding'], 'users': item['users'],
                              'release_pending': item['users'] == 0} for key, item in self._pins.items()],
                    'events': {'retained': len(self._events), 'bytes': self._event_bytes,
                               'local_dropped': self.local_dropped, 'remote_dropped': dict(self.remote_dropped)}}

    def reset(self):
        with self.lock:
            for task in list(self._live_scripts()): self.stop_task(task.task_id)
            self._rpc('session.reset')
            self._pins.clear()
            self._owners = {key: value for key, value in self._owners.items() if key[0] == 'startup'}
            self.generation += 1
            self._java_task = None
            for call in self.calls.values():
                if call['state'] not in {'detached', 'invalidated'}: call['state'] = 'detached'
            return self.status()

    def close(self):
        with self.lock:
            if not self.connected: return
            try:
                for task in list(self._live_scripts()): self.stop_task(task.task_id)
            except Exception as error:
                self._invalidate(str(error))
            finally:
                for task in self.tasks.values():
                    if task.owner == 'startup': task.state = 'detached'
                for call in self.calls.values():
                    if call['state'] not in CALL_TERMINAL: call['state'] = 'detached'
                self.client.close()
                self.connected = False
                if self.state not in {'frozen', 'context_changed', 'disconnected'}: self.state = 'closed'

    def __enter__(self): return self
    def __exit__(self, *_): self.close()
