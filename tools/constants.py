"""Single source for shared device/app identity constants (audit simplification ③).

Before this module the same three package names were copy-pasted across 15+
files, and `fixture_control.py` even imported `HOST` out of a check script
(check-script-as-library smell). These three names are the canonical spelling:

- HOST_APP          the container host application (NewBlackbox/Bcore UI shell)
- FIXTURE_PACKAGE   the on-device instrumentation fixture (dev build target)
- TARGET_PACKAGE    the real third-party target app used by compatibility checks

Historical local copies in check_*/engine_* scripts remain working aliases;
when touching one of them, prefer re-pointing it here.
"""

HOST_APP = "top.niunaijun.blackbox"
FIXTURE_PACKAGE = "dev.nativeengine.fixture"
TARGET_PACKAGE = "com.twuppt.oeghtzfdih"

__all__ = ["HOST_APP", "FIXTURE_PACKAGE", "TARGET_PACKAGE"]
