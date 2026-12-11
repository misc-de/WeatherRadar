# Nothing a test starts or imports may reach the desktop or the buses of the person running the
# tests: GTK imported in this process would otherwise open their display, and a GDBus call their
# session or system bus. Tests that need a display or a bus start their own (Broadway, a private
# dbus-daemon); a pytest run inside such a test (test_ui.py) says so with TEST_OWN_DISPLAY and
# keeps what it was given.

import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent

if not os.environ.get("TEST_OWN_DISPLAY"):
    for _name in ("DISPLAY", "WAYLAND_DISPLAY", "GDK_BACKEND", "XAUTHORITY"):
        os.environ.pop(_name, None)
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/nonexistent/tests/session-bus"
    os.environ["DBUS_SYSTEM_BUS_ADDRESS"] = "unix:path=/nonexistent/tests/system-bus"

for _path in (ROOT / "src", Path(__file__).resolve().parent):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
