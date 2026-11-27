"""Open the official frida-tools console against a selected resident target."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

HOST = 'top.niunaijun.blackbox'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--package', required=True)
    parser.add_argument('--user', type=int, default=0)
    args, extra = parser.parse_known_args()
    if args.user != 0: raise SystemExit('The current phone milestone supports User 0 only')
    if not args.package or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.' for c in args.package):
        raise SystemExit('Invalid package name')
    adb = ['adb', '-s', args.serial]
    def read(*values): return subprocess.check_output(adb + list(values)).decode('utf-8', 'replace')
    base = f'/data/user/0/{HOST}/blackbox/data/user/{args.user}/{args.package}/files/'
    report = json.loads(read('exec-out', 'run-as', HOST, 'cat', base + 'nativeengine-resident-state.json'))
    pid = report['pid']
    stage = json.loads(read('exec-out', 'run-as', HOST, 'cat', base + 'nativeengine-runtime-probe.json'))['events'][-1]
    if stage['pid'] != pid or report['status'] != 'active': raise SystemExit('Stale endpoint: open/enable the target on the phone first')
    wchan = read('exec-out', 'run-as', HOST, 'cat', f'/proc/{pid}/task/{pid}/wchan').strip()
    if wchan == 'do_freezer_trap': raise SystemExit('Target is frozen; bring it to the foreground')
    endpoint = report['endpoint']
    port = read('forward', 'tcp:0', 'tcp:' + str(endpoint['port'])).strip()
    try:
        # frida-tools already implements the terminal. Only endpoint discovery is project-specific.
        command = [sys.executable, '-m', 'frida_tools.repl', '-H', '127.0.0.1:' + port,
                   '--token', endpoint['token'], '-p', str(pid), '--runtime', 'qjs',
                   '-l', str(Path(__file__).parent / 'scripts/resident-client.js'), *extra]
        return subprocess.call(command)
    finally:
        subprocess.run(adb + ['forward', '--remove', 'tcp:' + port], capture_output=True)


if __name__ == '__main__': raise SystemExit(main())
