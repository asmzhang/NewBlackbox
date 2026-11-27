"""Exercise the real notebook target through observed Android UI nodes; no guessed coordinates."""
import argparse
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import time
import traceback
import xml.etree.ElementTree as ET

PACKAGE = 'dev.nativeengine.fixture'
HOST = 'top.niunaijun.blackbox'


def verify(serial, mode, output):
    checks, screenshots = {}, []
    prefix = PACKAGE + ':id/'
    database_owner = PACKAGE if mode == 'standalone' else HOST
    data_directory = '/data/user/0/' + (PACKAGE if mode == 'standalone' else HOST + '/blackbox/data/user/0/' + PACKAGE)
    output.parent.mkdir(parents=True, exist_ok=True)
    title = 'NotebookCheck-' + str(int(time.time()))[-7:]
    def adb(*args, binary=False):
        result = subprocess.run(['adb', '-s', serial, *args], capture_output=True, check=True)
        return result.stdout if binary else result.stdout.decode('utf-8', 'replace')
    def check(name, condition):
        checks[name] = bool(condition)
        if not condition: raise AssertionError(name)
    def ui():
        adb('shell', 'uiautomator', 'dump', '/data/local/tmp/notebook-ui.xml')
        return ET.fromstring(adb('exec-out', 'cat', '/data/local/tmp/notebook-ui.xml'))
    def node(resource=None, text=None, description=None, timeout=12):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            tree = ui()
            for item in tree.iter('node'):
                if resource is not None and item.get('resource-id') != prefix + resource: continue
                if text is not None and item.get('text') != text: continue
                if description is not None and item.get('content-desc') != description: continue
                if item.get('enabled') == 'false': continue
                return item
        raise AssertionError('UI node missing: ' + repr((resource, text, description)))
    def tap(resource=None, text=None, description=None):
        item = node(resource, text, description)
        bounds = [int(n) for n in re.findall(r'\d+', item.get('bounds', ''))]
        if len(bounds) != 4: raise AssertionError('Invalid UI bounds')
        left, top, right, bottom = bounds
        adb('shell', 'input', 'tap', str((left + right) // 2), str((top + bottom) // 2))
    def enter(resource, text):
        tap(resource)
        adb('shell', 'input', 'text', text.replace(' ', '%s'))
    def back(): adb('shell', 'input', 'keyevent', 'KEYCODE_BACK')
    def screenshot(name):
        path = output.with_name(output.stem + '-' + name + '.png')
        path.write_bytes(adb('exec-out', 'screencap', '-p', binary=True)); screenshots.append(str(path))
    def rows():
        path = output.with_suffix('.sqlite')
        path.write_bytes(adb('exec-out', 'run-as', database_owner, 'cat', data_directory + '/databases/paper-notes.db', binary=True))
        with sqlite3.connect('file:' + path.resolve().as_posix() + '?mode=ro', uri=True) as connection:
            return connection.execute('SELECT _id,title,body,starred FROM notes ORDER BY _id').fetchall()
    def sample(): return json.loads(adb('exec-out', 'run-as', database_owner, 'cat', data_directory + '/files/instrumentation-sample.json'))
    def start():
        if mode == 'standalone':
            adb('shell', 'am', 'start', '-W', '-n', PACKAGE + '/.FixtureActivity')
        else:
            from fixture_control import start_fixture
            start_fixture(serial)
        node('new_note')

    if mode == 'standalone': adb('shell', 'am', 'force-stop', PACKAGE)
    start()
    check('home_opens', node('new_note') is not None)
    before = rows()
    check('welcome_note_exists', any(row[1] == '欢迎来到纸页' for row in before))
    screenshot('home')
    tap('new_note')
    check('editor_opens', node('editor_title') is not None and node('editor_body') is not None)
    enter('editor_title', title)
    enter('editor_body', 'Saved on device')
    back()
    screenshot('editor')
    tap('save_note')
    node('new_note')
    saved = next(row for row in rows() if row[1] == title)
    check('create_persists_title_and_body', saved[2] == 'Saved on device')
    tap(description='收藏笔记：' + title)
    check('favorite_persists', next(row for row in rows() if row[1] == title)[3] == 1)
    tap('filter_starred')
    check('favorite_filter_shows_note', node(description='打开笔记：' + title) is not None)
    tap('filter_all')
    enter('note_search', title)
    back()
    check('search_finds_saved_note', node(description='打开笔记：' + title) is not None)
    tap(description='打开笔记：' + title)
    check('editor_restores_saved_content', node('editor_body').get('text') == 'Saved on device')
    tap('editor_body')
    adb('shell', 'input', 'keyevent', 'KEYCODE_MOVE_END')
    adb('shell', 'input', 'text', '%supdated')
    back(); tap('save_note'); node('new_note')
    check('edit_persists', next(row for row in rows() if row[1] == title)[2] == 'Saved on device updated')
    if mode == 'standalone': adb('shell', 'am', 'force-stop', PACKAGE)
    start()
    check('process_restart_preserves_notes', next(row for row in rows() if row[1] == title)[2:] == ('Saved on device updated', 1))
    tap('new_note'); enter('editor_title', 'DiscardMe'); back(); tap('editor_back')
    check('unsaved_changes_prompt', node(text='还没有保存') is not None)
    tap(text='继续编辑')
    check('continue_editing_preserves_draft', node('editor_title').get('text') == 'DiscardMe')
    tap('editor_back'); tap(text='放弃'); node('new_note')
    check('discard_does_not_save', not any(row[1] == 'DiscardMe' for row in rows()))
    tap(description='打开笔记：' + title); tap('delete_note'); tap(text='取消')
    check('cancel_delete_preserves_note', any(row[1] == title for row in rows()))
    tap('delete_note'); tap(text='删除'); node('new_note')
    check('confirmed_delete_persists', not any(row[1] == title for row in rows()))
    check('existing_notes_preserved', rows() == before)
    tap('open_tools'); check('diagnostics_opens', node('check_input') is not None)
    tap('run_checks')
    result = node('check_result').get('text', '')
    check('java_native_trace_baseline', all(text in result for text in ['Java 方法：42', 'Native 加法：42', '循环计算：45']))
    check('unicode_jni_callback', 'hello, 真机📱' in result)
    screenshot('diagnostics')
    sampling_was_enabled = node('toggle_sampling').get('text') == '暂停持续采样'
    if sampling_was_enabled: tap('toggle_sampling')
    time.sleep(.7); stamp = sample()['captured_at']; time.sleep(.8)
    check('sampling_pause_stops_calls', sample()['captured_at'] == stamp)
    tap('run_checks')
    check('manual_check_works_while_paused', sample()['captured_at'] > stamp)
    if sampling_was_enabled: tap('toggle_sampling')
    tap(text='返回笔记'); node('new_note')
    check('return_to_normal_home', True)
    report = json.loads(adb('exec-out', 'run-as', database_owner, 'cat', data_directory + '/files/fixture-report.json'))
    check('startup_native_self_check', report['passed'] and report['sum'] == 42 and report['trace_result'] == 45)
    source = (Path(__file__).resolve().parents[1] / 'engine-fixture/build.gradle').read_text(encoding='utf-8')
    expected_version = re.search(r"versionName\s+['\"]([^'\"]+)['\"]", source).group(1)
    return {'passed': all(checks.values()), 'checks': checks, 'serial': serial, 'mode': mode, 'package': PACKAGE,
            'source_version': expected_version, 'screenshots': screenshots, 'startup': report,
            'scope': 'Real UI CRUD/search/favorite/restart and JNI checks on our own app; only the unique test note was created/deleted.'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--mode', choices=['standalone', 'container'], default='standalone')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try: result = verify(args.serial, args.mode, args.output)
    except Exception as error: result = {'passed': False, 'error': str(error), 'traceback': traceback.format_exc()}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({k: v for k, v in result.items() if k != 'startup'}, ensure_ascii=True, indent=2))
    if not result['passed']: raise SystemExit(1)
