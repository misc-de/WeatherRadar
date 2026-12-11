"""A dbus-daemon of the test alone: socket in tmp, nothing activatable, never the host's buses."""

import shutil
import signal
import subprocess
import time
import uuid
from pathlib import Path

import pytest

BUS_CONFIG = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>system</type>
  <listen>{listen}</listen>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""


class PrivateBus:
    """A dbus-daemon of the test alone"""

    def __init__(self, tmp):
        if shutil.which("dbus-daemon") is None:
            pytest.skip("no dbus-daemon")
        tmp = Path(tmp)
        sock = tmp / "bus"
        # A socket path has at most 107 bytes; a long tmp path gets an abstract socket instead
        listen = (f"unix:path={sock}" if len(str(sock)) < 100
                  else f"unix:abstract=test-bus-{uuid.uuid4().hex}")
        conf = tmp / "bus.conf"
        conf.write_text(BUS_CONFIG.format(listen=listen))
        self.proc = subprocess.Popen(["dbus-daemon", f"--config-file={conf}", "--nofork", "--print-address"],
                                     stdout=subprocess.PIPE, text=True,
                                     env={"PATH": "/usr/bin:/bin", "HOME": str(tmp)})
        self.address = self.proc.stdout.readline().strip()
        assert self.address.startswith("unix:"), "dbus-daemon gave no address"

    def connect(self):
        from gi.repository import Gio
        flags = (Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
                 | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION)
        return Gio.DBusConnection.new_for_address_sync(self.address, flags, None, None)

    def call(self, dest, path, iface, method, params=None, reply="()", timeout=5000):
        """A method call from a client of the test; returns the unpacked reply"""
        from gi.repository import Gio, GLib
        c = self.connect()
        try:
            r = c.call_sync(dest, path, iface, method, params, GLib.VariantType(reply),
                            Gio.DBusCallFlags.NO_AUTO_START, timeout, None)
            return r.unpack()
        finally:
            c.close_sync(None)

    def wait_name(self, name, timeout=20):
        from gi.repository import GLib
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            owned = self.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                              "NameHasOwner", GLib.Variant("(s)", (name,)), "(b)")[0]
            if owned:
                return
            time.sleep(0.02)
        raise AssertionError(f"{name} never appeared on the bus")

    def close(self):
        self.proc.send_signal(signal.SIGTERM)
        self.proc.wait(timeout=10)
