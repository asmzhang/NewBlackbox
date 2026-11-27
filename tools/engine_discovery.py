"""Read-only discovery for the single NewBlackbox host, without connecting to every target."""
import re
import subprocess

HOST = 'top.niunaijun.blackbox'


def adb_text(serial, *arguments):
    return subprocess.check_output(['adb', '-s', serial, *arguments], stderr=subprocess.PIPE).decode('utf-8', 'replace')


def devices():
    lines = subprocess.check_output(['adb', 'devices', '-l'], text=True, encoding='utf-8').splitlines()
    result = []
    for line in lines[1:]:
        fields = line.split()
        if len(fields) < 2: continue
        properties = dict(item.split(':', 1) for item in fields[2:] if ':' in item)
        result.append(dict(serial=fields[0], state=fields[1], **properties))
    return result


def targets(serial):
    package = adb_text(serial, 'shell', 'cmd', 'package', 'list', 'packages', '-U', HOST)
    match = re.search(r'^package:' + re.escape(HOST) + r' uid:(\d+)\s*$', package, re.MULTILINE)
    if not match: raise RuntimeError('HOST_NOT_INSTALLED: ' + HOST)
    uid = int(match.group(1))
    processes = {}
    for line in adb_text(serial, 'shell', 'ps', '-A', '-o', 'UID,PID,NAME').splitlines():
        fields = line.split(None, 2)
        if len(fields) == 3 and fields[0].isdigit() and int(fields[0]) == uid:
            processes[int(fields[1])] = fields[2]
    sockets = adb_text(serial, 'exec-out', 'cat', '/proc/net/unix')
    pids = sorted({int(item) for item in re.findall(r'@nativeengine\.(\d+)\s*$', sockets, re.MULTILINE)})
    result = []
    for pid in pids:
        if pid not in processes: continue
        wchan = adb_text(serial, 'exec-out', 'run-as', HOST, 'cat', f'/proc/{pid}/task/{pid}/wchan').strip()
        result.append({'serial': serial, 'pid': pid, 'process_name': processes[pid], 'host_uid': uid,
                       'state': 'frozen' if wchan == 'do_freezer_trap' else 'listening',
                       'socket': f'nativeengine.{pid}', 'verified_by_rpc': False})
    return result
