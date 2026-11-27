"""Unified PC command entry; commands use the same TargetSession API as a future GUI."""
import argparse
import cmd
import json
from pathlib import Path
import shlex
import sys
import threading
import time

from engine_discovery import devices, targets
from engine_session import TargetSession


class EngineConsole(cmd.Cmd):
    intro = 'Native Engine console. Select a device/target, then manage tasks in one session. Type help.'
    prompt = 'engine> '

    def __init__(self, serial=None, pid=None):
        super().__init__()
        self.serial = serial
        self.session = None
        self.failed = False
        if pid is not None: self.do_connect(str(pid))

    @staticmethod
    def show(value):
        print(json.dumps(value, ensure_ascii=False, indent=2), flush=True)

    def onecmd(self, line):
        try: return super().onecmd(line)
        except Exception as error:
            self.failed = True
            result = {'error': str(error), 'kind': getattr(error, 'kind', type(error).__name__)}
            if hasattr(error, 'error'): result['details'] = error.error
            if hasattr(error, 'request_id'): result['request_id'] = error.request_id
            self.show(result)
            return False

    def emptyline(self): pass

    def cmdloop(self, intro=None):
        # Keep the existing 15-second debug connection alive while the user is typing.
        stop = threading.Event()
        def heartbeat():
            while not stop.wait(4):
                session = self.session
                if session is not None and session.connected:
                    try: session.status()
                    except Exception: pass  # State is exposed by status; no asynchronous prompt output.
        thread = threading.Thread(target=heartbeat, name='engine-console-heartbeat', daemon=True)
        thread.start()
        try: return super().cmdloop(intro)
        finally:
            stop.set()
            thread.join(timeout=.2)

    def default(self, line):
        raise ValueError('Unknown command: ' + line)

    def need_session(self):
        if self.session is None: raise ValueError('Select a target with connect PID')
        return self.session

    def do_devices(self, _):
        """devices: list connected Android devices."""
        self.show(devices())

    def do_device(self, serial):
        """device SERIAL: choose a device after disconnecting the current target."""
        if self.session is not None: raise ValueError('Disconnect before changing device')
        if not serial.strip(): raise ValueError('device SERIAL')
        self.serial = serial.strip()
        self.show({'serial': self.serial})

    def do_targets(self, _):
        """targets: list the selected host's target sockets without taking their control connection."""
        if not self.serial: raise ValueError('Choose a device first')
        self.show(targets(self.serial))

    def do_connect(self, pid):
        """connect PID: open one target session."""
        if not self.serial: raise ValueError('Choose a device first')
        if self.session is not None: raise ValueError('Disconnect the current session first')
        self.session = TargetSession(self.serial, int(pid))
        self.show(self.session.status())

    def do_status(self, _):
        """status: show target state, managed tasks, queues and instance pins."""
        self.show(self.need_session().status())

    def do_modules(self, name):
        """modules [EXACT_NAME]: list loaded SO instances."""
        self.show(self.need_session().modules(name.strip() or None))

    def do_resolve(self, arguments):
        """resolve INSTANCE_ID SYMBOL: resolve an own-function export in one exact SO instance."""
        instance, symbol = shlex.split(arguments)
        self.show(self.need_session().resolve(instance, symbol))

    def do_start(self, text):
        """start JSON: create java.observe, native.observe, native.trace or script task."""
        config = json.loads(text)
        if config.get('kind') == 'script' and 'path' in config:
            config['source'] = Path(config.pop('path')).read_text(encoding='utf-8')
        self.show(self.need_session().start_task(config))

    def do_stop(self, task_id):
        """stop TASK_ID: stop one task and release its resources when backend pin rules permit."""
        self.show(self.need_session().stop_task(task_id.strip()))

    def do_tasks(self, _):
        """tasks: show all task states in this session."""
        session = self.need_session()
        session.poll()
        self.show([{key: value for key, value in task.describe().items()
                    if key not in {'details', 'target_key'}} for task in session.tasks.values()])

    def do_events(self, task_id):
        """events [TASK_ID]: poll once and consume matching events from the shared local timeline."""
        session = self.need_session()
        session.poll()
        self.show(session.events(task_id.strip() or None, clear=True))

    def do_watch(self, seconds):
        """watch [SECONDS]: stream routed events for 0..60 seconds; defaults to 5."""
        duration = float(seconds or 5)
        if not 0 <= duration <= 60: raise ValueError('watch requires 0..60 seconds')
        session = self.need_session()
        deadline = time.monotonic() + duration
        while time.monotonic() < deadline:
            session.poll()
            events = session.events(clear=True)
            if events: self.show(events)
            time.sleep(.1)

    def do_post(self, text):
        """post JSON: send task_id/message and optional data_base64 to a live task."""
        request = json.loads(text)
        self.show(self.need_session().post_task(request['task_id'], request['message'], request.get('data_base64')))

    def do_call(self, text):
        """call JSON: explicitly typed native call using instance_id, symbol, return and arguments."""
        request = json.loads(text)
        self.show(self.need_session().call_native(request['instance_id'], request['symbol'],
                                                  request['return'], request.get('arguments', [])))

    def do_java(self, text):
        """java JSON: shared Java service; operation + params (describe/loaders/classes/methods/invoke/construct/array.read/handles/release)."""
        request = json.loads(text)
        self.show(self.need_session().java(request['operation'], request.get('params'), request.get('timeout', 10)))

    def do_submit(self, text):
        """submit JSON: asynchronous java (params/signature) or native (instance_id/symbol/ABI) call."""
        self.show(self.need_session().submit_call(json.loads(text)))

    def do_calls(self, _):
        """calls: refresh retained asynchronous call states."""
        session = self.need_session()
        self.show([session.call_status(call_id) for call_id in list(session.calls)])

    def do_call_status(self, call_id):
        """call_status CALL_ID: inspect state and repeatable completed result."""
        self.show(self.need_session().call_status(call_id.strip()))

    def do_call_cancel(self, call_id):
        """call_cancel CALL_ID: cancel queued work or request cooperative interruption of running work."""
        self.show(self.need_session().cancel_call(call_id.strip()))

    def do_call_release(self, call_id):
        """call_release CALL_ID: release completed call metadata; object result handles remain explicit."""
        self.show(self.need_session().release_call(call_id.strip()))

    def do_startup(self, _):
        """startup: explicitly attach the retained process-owned startup capture to this timeline."""
        self.show(self.need_session().attach_startup())

    def do_startup_dispose(self, _):
        """startup_dispose: explicitly stop/dispose an attached startup capture."""
        self.show(self.need_session().dispose_startup())

    def do_reset(self, _):
        """reset: stop connection-owned tasks and advance the local generation; startup owner survives."""
        self.show(self.need_session().reset())

    def do_disconnect(self, _):
        """disconnect: release connection-owned tasks; process-owned startup capture is left attached to its process."""
        if self.session is not None:
            self.session.close()
            self.show(self.session.status(refresh=False))
            self.session = None

    def do_quit(self, _):
        """quit: disconnect and exit."""
        self.do_disconnect('')
        return True

    do_EOF = do_quit


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial')
    parser.add_argument('--pid', type=int)
    parser.add_argument('--command', action='append', default=[])
    parser.add_argument('--commands-file', type=Path, help='JSON array of console command strings')
    args = parser.parse_args()
    console = EngineConsole(args.serial)
    try:
        if args.pid is not None: console.onecmd('connect ' + str(args.pid))
        commands = list(args.command)
        if args.commands_file:
            commands += json.loads(args.commands_file.read_text(encoding='utf-8'))
        if commands:
            for command in commands:
                if console.onecmd(command): break
        else: console.cmdloop()
    finally:
        if console.session is not None: console.do_disconnect('')
    if console.failed: raise SystemExit(1)
