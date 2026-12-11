# The window of Weather Radar with real GTK 4 and libadwaita: runs ui_cases.py (the cases, next
# to this file) in a pytest of its own on a private broadway display.
#
# GTK can only be initialized once per process, and the test run's process must not open a
# window on the user's display. The inner pytest gets an environment that reaches nothing
# outside: no X11/Wayland display, no session or system bus, HOME and the XDG folders in
# tmp_path; the services are the fake fetch of the cases, the map's tiles a closed port.

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
from conftest import ROOT

CASES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui_cases.py")


def test_window_under_broadway(tmp_path):
    if shutil.which("gtk4-broadwayd") is None:
        pytest.skip("no gtk4-broadwayd on the host")
    runtime = tmp_path / "run"
    cleanup = None
    if len(str(runtime / "broadway2.socket")) > 100:  # a socket path has at most 107 bytes
        runtime = cleanup = Path(tempfile.mkdtemp(prefix="ui-test-", dir="/tmp"))
    else:
        runtime.mkdir(mode=0o700)
    home = tmp_path / "home"
    home.mkdir()
    system_data = tmp_path / "system-share"
    system_data.mkdir()
    env = dict(os.environ)
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "WAYLAND_SOCKET", "XDG_CONFIG_DIRS",
                 "XDG_SESSION_TYPE", "GTK_MODULES", "GTK_THEME", "GDK_SCALE", "GDK_DPI_SCALE",
                 "LANGUAGE", "PYTEST_ADDOPTS"):
        env.pop(name, None)
    env.update({
        "GDK_BACKEND": "broadway", "BROADWAY_DISPLAY": ":1", "XDG_RUNTIME_DIR": str(runtime),
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path={tmp_path}/no-session-bus",
        "DBUS_SYSTEM_BUS_ADDRESS": f"unix:path={tmp_path}/no-system-bus",
        "HOME": str(home), "XDG_DATA_HOME": str(home / "share"),
        "XDG_CONFIG_HOME": str(home / "config"), "XDG_STATE_HOME": str(home / "state"),
        "XDG_CACHE_HOME": str(home / "cache"), "XDG_DATA_DIRS": str(system_data),
        "GSETTINGS_BACKEND": "memory", "GIO_USE_VFS": "local", "GTK_A11Y": "none",
        # GIO's GNOME proxy module reads GSettings schemas over the session bus and aborts
        # without one when libshumate's tile loader opens its first connection
        "GIO_USE_PROXY_RESOLVER": "dummy", "NO_AT_BRIDGE": "1", "LC_ALL": "C.UTF-8", "LANG": "en_US.UTF-8",
        "WEATHER_RADAR_UI": "1", "TEST_OWN_DISPLAY": "1",
        "no_proxy": "*", "NO_PROXY": "*",
    })
    daemon = subprocess.Popen(["gtk4-broadwayd", "--unixsocket", str(runtime / "http"), ":1"],
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        end = time.monotonic() + 10
        while not (runtime / "broadway2.socket").exists():
            assert daemon.poll() is None, daemon.stdout.read().decode()
            assert time.monotonic() < end, "gtk4-broadwayd did not start"
            time.sleep(0.02)
        r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                            "-rfEX", "-W", "ignore::DeprecationWarning", CASES],
                           cwd=ROOT, env=env, capture_output=True, text=True, timeout=600)
    finally:
        daemon.terminate()
        daemon.wait(10)
        if cleanup:
            shutil.rmtree(cleanup, ignore_errors=True)
    summary = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ""
    assert r.returncode == 0, r.stdout[-20000:] + r.stderr[-5000:]
    assert " passed" in summary and "skipped" not in summary, r.stdout[-5000:]
