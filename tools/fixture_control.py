"""Start the existing imported self-built fixture using its observed BlackBox UI entry."""
import json
import re
import subprocess
import time
import xml.etree.ElementTree as ET
# audit ③: shared identity constants (constants.py); PACKAGE/HOST names kept
# for all existing import sites (check scripts import PACKAGE from here).
from constants import FIXTURE_PACKAGE as PACKAGE, HOST_APP as HOST  # noqa: E402
LABELS = {'纸页笔记', 'Native Engine Fixture'}


def start_fixture(serial):
    def adb(*args):
        result = subprocess.run(['adb', '-s', serial, *args], capture_output=True, check=True)
        return result.stdout.decode('utf-8', 'replace')
    report = '/data/user/0/' + HOST + '/blackbox/data/user/0/' + PACKAGE + '/files/nativeengine-runtime-probe.json'
    previous = None
    try: previous = json.loads(adb('exec-out', 'run-as', HOST, 'cat', report))['events'][-1]['pid']
    except (ValueError, KeyError, subprocess.CalledProcessError): pass
    # Wake the screen: a sleeping display makes uiautomator report only keyguard,
    # so the fixture icon never appears and start_fixture fails spuriously.
    adb('shell', 'input', 'keyevent', '224')
    time.sleep(.3)
    # A wake alone can leave MIUI on keyguard; dismiss it before uiautomator.
    try:
        if 'mDreamingLockscreen=true' in adb('shell', 'dumpsys', 'window'):
            adb('shell', 'input', 'swipe', '540', '2000', '540', '600', '300')
            time.sleep(.5)
    except subprocess.CalledProcessError:
        pass
    # A stray system file picker (documentsui) can cover the BlackBox home after
    # an interrupted import/check; dismiss both picker variants first.
    adb('shell', 'am', 'force-stop', 'com.android.documentsui')
    adb('shell', 'am', 'force-stop', 'com.google.android.documentsui')
    adb('shell', 'am', 'force-stop', HOST)
    adb('shell', 'am', 'start', '-W', '-n', HOST + '/top.niunaijun.blackboxa.view.main.MainActivity')
    icon = None
    for attempt in range(20):
        try:
            adb('shell', 'uiautomator', 'dump', '/data/local/tmp/nativeengine-fixture-ui.xml')
            tree = ET.fromstring(adb('exec-out', 'cat', '/data/local/tmp/nativeengine-fixture-ui.xml'))
            icon = next((node for node in tree.iter('node') if node.get('resource-id') == HOST + ':id/name'
                         and node.get('text') in LABELS), None)
        except (ET.ParseError, subprocess.CalledProcessError):
            # MIUI theme/uiautomator can transiently fail while the app window settles.
            icon = None
        if icon is not None:
            break
        # The virtual app list may be scrolled away from the fixture entry after a
        # previous UI check. Scroll back to the top before giving up.
        if attempt in (6, 13):
            adb('shell', 'input', 'swipe', '540', '600', '540', '1800', '300')
        time.sleep(.3)
    if icon is None:
        raise AssertionError('Fixture icon did not appear after launch')
    bounds = [int(n) for n in re.findall(r'\d+', icon.get('bounds', ''))]
    if len(bounds) != 4: raise AssertionError('Invalid fixture icon bounds')
    left, top, right, bottom = bounds
    # The first launch right after an APK install pays dexopt/JIT warm-up and can
    # take well over 15s before the fixture reports after_application_on_create.
    # Tap, wait, and tap again once instead of failing the whole stage.
    for attempt in range(2):
        adb('shell', 'input', 'tap', str((left + right) // 2), str((top + bottom) // 2))
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            try:
                runtime = json.loads(adb('exec-out', 'run-as', HOST, 'cat', report))
                latest = runtime['events'][-1]
                if latest['pid'] != previous and latest['phase'] == 'after_application_on_create':
                    return latest['pid'], runtime
            except (ValueError, KeyError, subprocess.CalledProcessError): pass
            time.sleep(.05)
    raise AssertionError('Fresh fixture did not initialize')
