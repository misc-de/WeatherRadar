# What Weather Radar does without its window: geo.py (fetching, the place search, the location
# through GeoClue, the saved files, notifications), dwd.py (radar, pollen, weather warnings) and
# the pollen alert (pollen_watch.py).
#
# Nothing reaches the network or the buses of the host: fetch() is tried against an HTTP server
# of the test on 127.0.0.1, everything above it gets the answers of a fake fetch shaped like the
# services' real ones; the services on the bus are fakes on a private dbus-daemon; the XDG
# folders lie in tmp_path. The window is in test_ui.py.

import http.server
import json
import struct
import threading
import warnings
import zlib
from datetime import date, datetime, timedelta, timezone

import pytest
from dbus_helper import PrivateBus

import dwd  # noqa: E402
import geo  # noqa: E402
import pollen_watch  # noqa: E402

UTC = timezone.utc
NOW = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def xdg(tmp_path, monkeypatch):
    for var in ("XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(var, str(tmp_path / var.lower()))
    for var in ("LANGUAGE", "LC_ALL", "LC_MESSAGES"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    return tmp_path


class Web:
    """The services as a fake fetch: url prefix -> answer (bytes, a JSON-able value, an
    exception, or a function of the params); records the calls."""

    def __init__(self, monkeypatch):
        self.routes = {}
        self.calls = []
        monkeypatch.setattr(geo, "fetch", self.fetch)

    def fetch(self, url, params=None, timeout=geo.TIMEOUT):
        self.calls.append((url, dict(params or {})))
        for prefix in sorted(self.routes, key=len, reverse=True):
            if url.startswith(prefix):
                answer = self.routes[prefix]
                if callable(answer):
                    answer = answer(params or {})
                if isinstance(answer, Exception):
                    raise answer
                return answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        raise geo.FetchError(f"{url}: no route", 404)


@pytest.fixture
def web(monkeypatch):
    return Web(monkeypatch)


# ----- geo: fetching ---------------------------------------------------------------------------

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/missing"):
            self.send_error(404)
            return
        body = (b"not json" if self.path.startswith("/text") else
                json.dumps({"path": self.path, "agent": self.headers["User-Agent"]}).encode())
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def test_fetch_sends_params_and_its_agent(server):
    data = geo.fetch_json(server + "/x", {"lat": 48.14, "name": "a b"})
    assert data["path"] == "/x?lat=48.14&name=a+b"
    assert data["agent"] == geo.USER_AGENT
    assert geo.fetch(server + "/y").startswith(b"{")


def test_fetch_errors_carry_the_status(server):
    with pytest.raises(geo.FetchError) as e:
        geo.fetch(server + "/missing")
    assert e.value.status == 404
    with pytest.raises(geo.FetchError) as e:
        geo.fetch_json(server + "/text")
    assert e.value.status is None
    with pytest.raises(geo.FetchError) as e:
        geo.fetch("http://127.0.0.1:9/refused", timeout=5)
    assert e.value.status is None
    with pytest.raises(geo.FetchError):
        geo.fetch("no-scheme")


def test_ui_lang_from_the_locale(monkeypatch):
    assert geo.ui_lang() == "en"
    monkeypatch.setenv("LANG", "de_DE.UTF-8")
    assert geo.ui_lang() == "de"
    monkeypatch.setenv("LANGUAGE", "fr:de")
    assert geo.ui_lang() == "fr"
    monkeypatch.setenv("LANGUAGE", "")
    monkeypatch.setenv("LC_ALL", "C.UTF-8")
    assert geo.ui_lang() == "de"  # C says nothing, LANG does
    for var in ("LC_ALL", "LANG"):
        monkeypatch.setenv(var, "POSIX")
    assert geo.ui_lang() == "en"


def test_parse_time_and_rounding():
    assert geo.parse_time("2026-12-11T08:24:00Z") == datetime(2026, 12, 11, 8, 24, tzinfo=UTC)
    t = geo.parse_time("2026-12-11T09:24:00+01:00")
    assert t == datetime(2026, 12, 11, 8, 24, tzinfo=UTC)
    assert geo.parse_time("2026-12-11T08:24:00").tzinfo == UTC
    assert geo.parse_time("") is None and geo.parse_time("soon") is None
    assert geo.rounded(48.13743, 11.57549) == (48.14, 11.58)


# ----- geo: places and warn cells ---------------------------------------------------------------

def test_search_places(web):
    web.routes[geo.GEOCODING] = {"results": [
        {"name": "Saarlouis", "latitude": 49.31366, "longitude": 6.75154,
         "admin1": "Saarland", "admin3": "Landkreis Saarlouis", "admin4": "Saarlouis"},
        {"name": "Berlin", "latitude": 52.52, "longitude": 13.41, "admin1": "Berlin"},
        {"name": "Broken", "latitude": "north"},
        {"name": "No position"}]}
    places = geo.search_places(" Saar ", "de")
    assert places == [
        {"name": "Saarlouis", "detail": "Landkreis Saarlouis, Saarland", "lat": 49.31366,
         "lon": 6.75154},
        {"name": "Berlin", "detail": "", "lat": 52.52, "lon": 13.41}]
    assert web.calls[0][1] == {"name": "Saar", "count": 10, "language": "de", "format": "json",
                               "countryCode": "DE"}
    assert geo.search_places("S") == [] and len(web.calls) == 1
    web.routes[geo.GEOCODING] = {"generationtime_ms": 0.1}  # nothing found: no "results"
    assert geo.search_places("Xyzzy") == []


# ----- geo: services on a private bus -------------------------------------------------------

class Services:
    """Objects of fake services on the private bus, all on one connection in a thread of its own:
    serve(name, path, xml, handler) where handler(method, args) returns a GLib.Variant, None, or
    raises GLib.Error (sent back as a D-Bus error)."""

    def __init__(self, bus):
        from gi.repository import GLib
        self.bus = bus
        self.calls = []
        self.ctx = GLib.MainContext.new()
        self.loop = GLib.MainLoop.new(self.ctx, False)
        ready = threading.Event()

        def run():
            self.ctx.push_thread_default()
            self.conn = bus.connect()
            ready.set()
            self.loop.run()
            self.ctx.pop_thread_default()

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        assert ready.wait(10)

    def invoke(self, func):
        done = threading.Event()
        result = []

        def call():
            result.append(func())
            done.set()
            return False

        self.ctx.invoke_full(0, call)
        assert done.wait(10)
        return result[0]

    def register(self, path, xml, handler):
        """Every interface of xml at path, answered by handler(path, method, args)."""
        from gi.repository import Gio, GLib

        def on_call(conn, sender, obj, iface, method, params, invocation):
            self.calls.append((obj, method, params.unpack()))
            try:
                reply = handler(obj, method, params.unpack())
            except GLib.Error as e:
                invocation.return_gerror(e)
                return
            invocation.return_value(reply)

        def register():
            with warnings.catch_warnings():
                # PyGObject prefers register_object_with_closures2, which older ones lack
                warnings.simplefilter("ignore", DeprecationWarning)
                for info in Gio.DBusNodeInfo.new_for_xml(xml).interfaces:
                    self.conn.register_object(path, info, on_call, None, None)

        self.invoke(register)

    def serve(self, name, path, xml, handler):
        """register(), and the bus name."""
        from gi.repository import Gio, GLib
        self.register(path, xml, handler)
        self.invoke(lambda: self.conn.call_sync(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
            "RequestName", GLib.Variant("(su)", (name, 0)), GLib.VariantType("(u)"),
            Gio.DBusCallFlags.NONE, 5000, None))

    def close(self):
        self.invoke(lambda: self.conn.close_sync(None))
        self.loop.quit()
        self.thread.join(10)


@pytest.fixture
def bus(tmp_path):
    b = PrivateBus(tmp_path)
    s = Services(b)
    s.client = b.connect()
    yield s
    s.client.close_sync(None)
    s.close()
    b.close()


PROPS = """<interface name='org.freedesktop.DBus.Properties'>
  <method name='Get'><arg direction='in' type='s'/><arg direction='in' type='s'/>
    <arg direction='out' type='v'/></method>
  <method name='Set'><arg direction='in' type='s'/><arg direction='in' type='s'/>
    <arg direction='in' type='v'/></method></interface>"""


def node(*ifaces):
    return "<node>" + "".join(ifaces) + "</node>"


def dbus_error(text):
    from gi.repository import Gio, GLib
    return GLib.Error.new_literal(Gio.dbus_error_quark(), text, Gio.DBusError.ACCESS_DENIED)


class FakeGeoclue:
    """GeoClue's manager, one client and its location: the location comes after `polls` reads
    of the client's Location; `refuse` makes Start fail (Don't Allow)."""

    def __init__(self, services, polls=2, refuse=False, stop_fails=False):
        from gi.repository import GLib
        self.reads = 0
        self.props = {}
        self.started = self.stopped = False
        G = "org.freedesktop.GeoClue2"
        client = "/org/freedesktop/GeoClue2/Client/1"
        loc = "/org/freedesktop/GeoClue2/Location/1"

        def manager(obj, method, args):
            return GLib.Variant("(o)", (client,))

        def on_client(obj, method, args):
            if method == "Set":
                self.props[args[1]] = args[2]
                return None
            if method == "Start":
                if refuse:
                    raise dbus_error("refused")
                self.started = True
                return None
            if method == "Stop":
                self.stopped = True
                if stop_fails:
                    raise dbus_error("gone")
                return None
            self.reads += 1  # Get Location
            path = loc if self.reads > polls else "/"
            return GLib.Variant("(v)", (GLib.Variant("o", path),))

        def on_location(obj, method, args):
            value = {"Latitude": 48.137, "Longitude": 11.575}[args[1]]
            return GLib.Variant("(v)", (GLib.Variant("d", value),))

        services.serve(G, "/org/freedesktop/GeoClue2/Manager", node(
            f"<interface name='{G}.Manager'><method name='GetClient'>"
            "<arg direction='out' type='o'/></method></interface>"), manager)
        services.register(client, node(PROPS, f"<interface name='{G}.Client'>"
                                              "<method name='Start'/><method name='Stop'/>"
                                              "</interface>"), on_client)
        services.register(loc, node(PROPS), on_location)


def test_locate_waits_for_the_fix(bus):
    fake = FakeGeoclue(bus, polls=2)
    assert geo.locate("de.cais.Test", timeout=5, bus=bus.client, poll=0.01) == (48.137, 11.575)
    assert fake.props["DesktopId"] == "de.cais.Test"
    assert fake.props["RequestedAccuracyLevel"] == geo.CITY
    assert fake.started and fake.stopped and fake.reads == 3


def test_locate_gives_up(bus):
    fake = FakeGeoclue(bus, polls=10 ** 6, stop_fails=True)
    assert geo.locate("de.cais.Test", timeout=0.1, bus=bus.client, poll=0.01) is None
    assert fake.stopped  # also when Stop itself fails


def test_locate_refused_or_without_geoclue(bus):
    assert geo.locate("de.cais.Test", timeout=1, bus=bus.client) is None  # no GeoClue
    fake = FakeGeoclue(bus, refuse=True)
    assert geo.locate("de.cais.Test", timeout=1, bus=bus.client) is None
    assert not fake.started and fake.stopped


def test_locate_without_a_system_bus():
    # conftest points the system bus nowhere
    assert geo.locate("de.cais.Test", timeout=1) is None


def test_notify(bus):
    from gi.repository import GLib
    assert not geo.notify("de.cais.Test", "Test", "T", "B", bus=bus.client)
    bus.serve("org.freedesktop.Notifications", "/org/freedesktop/Notifications", node(
        "<interface name='org.freedesktop.Notifications'><method name='Notify'>"
        + "".join(f"<arg direction='in' type='{t}'/>" for t in
                  ("s", "u", "s", "s", "s", "as", "a{sv}", "i"))
        + "<arg direction='out' type='u'/></method></interface>"),
        lambda obj, method, args: GLib.Variant("(u)", (7,)))
    assert geo.notify("de.cais.Test", "Test", "Title", "Body", 2, bus=bus.client)
    _obj, method, args = bus.calls[-1]
    assert method == "Notify"
    assert args[:6] == ("Test", 0, "de.cais.Test", "Title", "Body", ["default", ""])
    assert args[6] == {"desktop-entry": "de.cais.Test", "urgency": 2}
    assert not geo.notify("de.cais.Test", "Test", "T", "B")  # session bus nowhere


# ----- geo: files -----------------------------------------------------------------------------

def test_files(tmp_path, monkeypatch):
    assert geo.config_dir("app") == tmp_path / "xdg_config_home/app"
    assert geo.state_dir("app") == tmp_path / "xdg_state_home/app"
    monkeypatch.delenv("XDG_CONFIG_HOME")
    monkeypatch.delenv("XDG_STATE_HOME")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert geo.config_dir("app") == tmp_path / "home/.config/app"
    assert geo.state_dir("app") == tmp_path / "home/.local/state/app"

    f = tmp_path / "deep/er/file.json"
    assert geo.load(f, {"a": 1}) == {"a": 1}
    geo.save(f, {"ö": [1, 2]})
    assert geo.load(f, {}) == {"ö": [1, 2]}
    assert "ö" in f.read_text()  # readable, not escaped
    assert geo.load(f, []) == []  # of another type than wanted
    f.write_text("{broken")
    assert geo.load(f, {}) == {}
    with pytest.raises(TypeError):
        geo.save(f, {"x": object()})
    assert [p.name for p in f.parent.iterdir()] == ["file.json"]  # no temporary file left


# ----- DWD: radar -------------------------------------------------------------------------------

def test_radar_frames_and_request():
    frames = dwd.radar_frames(datetime(2026, 12, 11, 10, 17, 42, tzinfo=timezone(timedelta(hours=1))))
    assert len(frames) == dwd.PAST + dwd.AHEAD + 1
    assert frames[dwd.PAST] == datetime(2026, 12, 11, 9, 15, tzinfo=UTC)
    assert frames[0] == datetime(2026, 12, 11, 8, 15, tzinfo=UTC)
    assert frames[-1] == datetime(2026, 12, 11, 11, 5, tzinfo=UTC)
    assert all(b - a == dwd.STEP for a, b in zip(frames, frames[1:]))
    assert len(dwd.radar_frames()) == len(frames)
    w, h = dwd.radar_size()
    assert w == dwd.RADAR_WIDTH and 700 < h < 900
    p = dwd.radar_params(frames[dwd.PAST])
    assert p["time"] == "2026-12-11T09:15:00.000Z"
    assert p["layers"] == dwd.RADAR_LAYER and p["format"] == "image/png8"
    x0, y0, x1, y1 = map(float, p["bbox"].split(","))
    assert (x0, y0) == pytest.approx(dwd.mercator(dwd.SOUTH, dwd.WEST), abs=1)
    assert (x1, y1) == pytest.approx(dwd.mercator(dwd.NORTH, dwd.EAST), abs=1)
    assert dwd.mercator(0, 0) == pytest.approx((0, 0), abs=1e-6)


def png_chunk(kind, body):
    return struct.pack(">I", len(body)) + kind + body + struct.pack(
        ">I", zlib.crc32(kind + body) & 0xFFFFFFFF)


def palette_png(colors, alphas):
    """A 4x1 palette PNG, one pixel per color."""
    ihdr = struct.pack(">IIBBBBB", len(colors), 1, 8, 3, 0, 0, 0)
    plte = b"".join(bytes.fromhex(c) for c in colors)
    idat = zlib.compress(b"\x00" + bytes(range(len(colors))))
    return (b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", ihdr) + png_chunk(b"PLTE", plte)
            + png_chunk(b"tRNS", bytes(alphas)) + png_chunk(b"IDAT", idat)
            + png_chunk(b"IEND", b""))


def test_rain_only_keeps_the_rain_colors():
    src = palette_png(["ffffff", "fb00ff", "7e7e7e", "1acc9a", "fe0000"], [0, 70, 77, 255, 255])
    out = dwd.rain_only(src)
    parts = dict(dwd.chunks(out))
    assert parts[b"tRNS"] == bytes([0, 0, 0, 255, 255])
    assert [k for k, _b in dwd.chunks(out)] == [b"IHDR", b"PLTE", b"tRNS", b"IDAT", b"IEND"]
    pos = 8  # every chunk's CRC is right
    while pos < len(out):
        (n,) = struct.unpack(">I", out[pos:pos + 4])
        kind, body = out[pos + 4:pos + 8], out[pos + 8:pos + 8 + n]
        assert struct.unpack(">I", out[pos + 8 + n:pos + 12 + n])[0] == zlib.crc32(kind + body)
        pos += 12 + n
    # A picture GdkPixbuf reads, with the gray and the purple gone
    import gi
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf
    loader = GdkPixbuf.PixbufLoader.new_with_type("png")
    loader.write(out)
    loader.close()
    pixels = loader.get_pixbuf().get_pixels()
    assert [pixels[i * 4 + 3] for i in range(5)] == [0, 0, 0, 255, 255]
    # Without a tRNS before: one is added after PLTE
    plain = src.replace(png_chunk(b"tRNS", bytes([0, 70, 77, 255, 255])), b"")
    assert dict(dwd.chunks(dwd.rain_only(plain)))[b"tRNS"] == bytes([0, 0, 0, 255, 255])


def test_rain_only_refuses_other_pictures():
    with pytest.raises(geo.FetchError):
        dwd.rain_only(b"<?xml version='1.0'?><ServiceExceptionReport/>")
    rgba = b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0))
    with pytest.raises(geo.FetchError):
        dwd.rain_only(rgba)


def test_radar_frame(web):
    web.routes[dwd.WMS] = palette_png(["fb00ff", "33ffff"], [255, 255])
    t = datetime(2026, 12, 11, 9, 15, tzinfo=UTC)
    data = dwd.radar_frame(t)
    assert dict(dwd.chunks(data))[b"tRNS"] == b"\x00\xff"
    assert web.calls[0][1]["time"] == "2026-12-11T09:15:00.000Z"


# ----- DWD: pollen ------------------------------------------------------------------------------

def pollen_region(rid, pid, rname, pname, values):
    pollen = {t: {"today": "0", "tomorrow": "0", "dayafter_to": "-1"} for t in dwd.POLLEN_TYPES}
    for t, (a, b, c) in values.items():
        pollen[t] = {"today": a, "tomorrow": b, "dayafter_to": c}
    return {"region_id": rid, "partregion_id": pid, "region_name": rname,
            "partregion_name": pname, "Pollen": pollen}


POLLEN = {
    "last_update": "2026-12-10 11:00 Uhr", "next_update": "2026-12-11 11:00 Uhr",
    "content": [
        pollen_region(50, -1, "Brandenburg und Berlin", "", {"Hasel": ("1", "2-3", "-1")}),
        pollen_region(120, 121, "Bayern", "Allgäu/Oberbayern/Bay. Wald",
                      {"Hasel": ("0-1", "2", "3"), "Erle": ("1-2", "3", "-1"),
                       "Birke": ("0", "1", "x")}),
        pollen_region(10, 12, "Schleswig-Holstein und Hamburg",
                      "Geest,Schleswig-Holstein und Hamburg", {}),
    ]}


def test_pollen_data(web):
    web.routes[dwd.POLLEN] = POLLEN
    assert dwd.pollen_data() == POLLEN
    for bad in ({"content": "x"}, [1]):
        web.routes[dwd.POLLEN] = bad
        with pytest.raises(geo.FetchError):
            dwd.pollen_data()


def test_pollen_regions():
    assert dwd.regions(POLLEN) == [
        ("50/-1", "Brandenburg und Berlin", ""),
        ("120/121", "Allgäu/Oberbayern/Bay. Wald", "Bayern"),
        ("10/12", "Geest,Schleswig-Holstein und Hamburg", "Schleswig-Holstein und Hamburg")]
    # The names of the DWD's map differ in spaces and case
    assert dwd.region_for_name(POLLEN, "Geest, Schleswig-Holstein und Hamburg") == "10/12"
    assert dwd.region_for_name(POLLEN, "Allgäu/Oberbayern/Bay. Wald") == "120/121"
    assert dwd.region_for_name(POLLEN, "brandenburg und berlin") == "50/-1"
    assert dwd.region_for_name(POLLEN, "Mainfranken") is None


def test_pollen_area(web):
    web.routes[dwd.WFS] = {"features": [{"properties": {"ID": 48, "GEN": "Mainfranken"}}]}
    assert dwd.pollen_area(49.79123, 9.95321) == "Mainfranken"
    params = web.calls[0][1]
    assert params["typeNames"] == dwd.POLLEN_AREAS
    assert params["CQL_FILTER"] == "INTERSECTS(THE_GEOM,POINT(49.79 9.95))"  # rounded, lat first
    for answer in ({"features": []}, {"features": [{"properties": {}}]}, [1], {}):
        web.routes[dwd.WFS] = answer
        assert dwd.pollen_area(54.5, 8.6) is None


def test_pollen_days_follow_the_issue():
    issued = date(2026, 12, 10)
    days, values = dwd.pollen(POLLEN, "120/121", today=issued)
    assert days == [issued, issued + timedelta(days=1), issued + timedelta(days=2)]
    assert values["Hasel"] == [0.5, 2.0, 3.0]
    assert values["Erle"] == [1.5, 3.0, None]
    assert values["Birke"] == [0.0, 1.0, None]  # an unknown value counts as none given
    # The next morning, before the new file: its "tomorrow" is today
    days, values = dwd.pollen(POLLEN, "120/121", today=issued + timedelta(days=1))
    assert days == [issued + timedelta(days=1), issued + timedelta(days=2)]
    assert values["Hasel"] == [2.0, 3.0]
    # Without a day after tomorrow anywhere, that day is left out
    days, values = dwd.pollen(POLLEN, "50/-1", today=issued)
    assert days == [issued, issued + timedelta(days=1)] and values["Hasel"] == [1.0, 2.5]
    assert dwd.pollen(POLLEN, "1/1", today=issued) == ([], {})
    assert dwd.pollen(POLLEN, "120/121", today=issued + timedelta(days=5))[0] == []
    assert dwd.pollen(POLLEN, "120/121")[0] is not None  # today by default
    with pytest.raises(geo.FetchError):
        dwd.pollen({"content": POLLEN["content"], "last_update": "gestern"}, "120/121")


def test_pollen_class():
    assert [dwd.pollen_class(v) for v in (None, 0, 0.5, 1, 1.5, 2, 2.5, 3)] == [
        "none", "none", "none", "low", "low", "medium", "high", "high"]


# ----- DWD: weather warnings --------------------------------------------------------------------

ALERTS = {"location": {"warn_cell_id": 809172132, "name": "Gemeinde Schönau a. Königssee"},
          "alerts": [
              {"severity": "moderate", "onset": "2026-12-11T08:24:00+00:00",
               "expires": "2026-12-12T09:00:00+00:00", "headline_de": "WARNUNG vor STURMBÖEN",
               "headline_en": "WARNING of GALE-FORCE GUSTS", "event_de": "STURMBÖEN",
               "event_en": "gale-force gusts", "description_de": "Böen", "description_en": "Gusts",
               "instruction_de": "Aufpassen", "instruction_en": "Take care"},
              {"severity": "severe", "effective": "2026-12-09T11:00:00+00:00",
               "expires": "2026-12-11T17:00:00+00:00", "headline_de": "UNWETTER Schnee",
               "description_de": "Viel Schnee"},
              {"severity": "extreme", "onset": "2026-12-01T00:00:00+00:00",
               "expires": "2026-12-02T00:00:00+00:00", "headline_de": "Vorbei"},
              {"onset": None, "headline_de": "Ohne Stufe"}]}


def test_alerts(web):
    web.routes[geo.BRIGHTSKY_ALERTS] = ALERTS
    name, alerts = dwd.alerts(47.6012, 12.9811, "en", now=NOW)
    assert web.calls[0][1] == {"lat": 47.6, "lon": 12.98}
    assert name == "Gemeinde Schönau a. Königssee"
    assert [a["headline"] for a in alerts] == ["UNWETTER Schnee", "WARNING of GALE-FORCE GUSTS",
                                               "Ohne Stufe"]
    assert alerts[1] == {"headline": "WARNING of GALE-FORCE GUSTS", "event": "gale-force gusts",
                         "severity": "moderate",
                         "onset": datetime(2026, 12, 11, 8, 24, tzinfo=UTC),
                         "expires": datetime(2026, 12, 12, 9, tzinfo=UTC),
                         "description": "Gusts", "instruction": "Take care"}
    assert alerts[0]["onset"] == datetime(2026, 12, 9, 11, tzinfo=UTC)  # effective, no onset
    assert alerts[0]["description"] == "Viel Schnee"  # German where English is missing
    assert alerts[2]["severity"] == "minor" and alerts[2]["onset"] is None
    _name, alerts = dwd.alerts(47.6, 12.98, "de", now=NOW)
    assert alerts[1]["headline"] == "WARNUNG vor STURMBÖEN" and alerts[1]["event"] == "STURMBÖEN"
    web.routes[geo.BRIGHTSKY_ALERTS] = {"alerts": []}
    assert dwd.alerts(47.6, 12.98) == ("", [])


class Notes:
    def __init__(self, ok=True):
        self.sent = []
        self.ok = ok

    def __call__(self, app_id, app_name, title, body, urgency=1):
        self.sent.append((app_id, app_name, title, body, urgency))
        return self.ok


# ----- Weather Radar: the pollen alert ----------------------------------------------------------

ISSUED = date(2026, 12, 10)


def pollen_config(**alert):
    cfg = {"place": None, "region": "120/121",
           "pollen_alert": {"on": True, "types": ["Hasel", "Erle"], "level": "medium"}}
    cfg["pollen_alert"].update(alert)
    pollen_watch.save_config(cfg)
    return cfg


def test_pollen_config_defaults_and_repair():
    assert pollen_watch.load_config() == pollen_watch.DEFAULTS
    geo.save(pollen_watch.config_path(), {
        "place": {"name": "x"}, "region": 5,
        "pollen_alert": {"on": True, "types": ["Birke", "Palme"], "level": "loud"}})
    cfg = pollen_watch.load_config()
    assert cfg["place"] is None and cfg["region"] == "auto"
    assert cfg["pollen_alert"] == {"on": True, "types": ["Birke"], "level": "medium"}
    geo.save(pollen_watch.config_path(), {"place": {"name": "M", "lat": 48.1, "lon": 11.6},
                                          "pollen_alert": "x"})
    cfg = pollen_watch.load_config()
    assert cfg["place"]["name"] == "M" and cfg["pollen_alert"] == pollen_watch.DEFAULTS[
        "pollen_alert"]
    assert pollen_watch.load_state() == {}
    pollen_watch.save_state({"a": 1})
    assert pollen_watch.load_state() == {"a": 1}


def test_pollen_alert_rules():
    cfg = pollen_config()
    assert pollen_watch.region(cfg, {"auto_region": "50/-1"}) == "120/121"
    assert pollen_watch.region(dict(cfg, region="auto"), {"auto_region": "50/-1"}) == "50/-1"
    assert pollen_watch.region(dict(cfg, region="auto"), {}) is None
    assert pollen_watch.due(cfg, {}, ISSUED)
    assert not pollen_watch.due(cfg, {"alerted": ISSUED.isoformat()}, ISSUED)
    assert not pollen_watch.due(pollen_config(on=False), {}, ISSUED)
    assert not pollen_watch.due(pollen_config(types=[]), {}, ISSUED)
    days, values = dwd.pollen(POLLEN, "120/121", ISSUED + timedelta(days=1))
    assert pollen_watch.hits(cfg, days, values, ISSUED + timedelta(days=1)) == [
        ("Hasel", 2.0), ("Erle", 3.0)]
    assert pollen_watch.hits(dict(cfg, pollen_alert=dict(cfg["pollen_alert"], level="high")),
                             days, values, ISSUED + timedelta(days=1)) == [("Erle", 3.0)]
    assert pollen_watch.hits(cfg, days, values, ISSUED) == []  # not today's forecast
    assert pollen_watch.hits(cfg, [], {}, ISSUED) == []


def test_pollen_names():
    assert [pollen_watch.pollen_name(t) for t in dwd.POLLEN_TYPES] == [
        "Hazel", "Alder", "Ash", "Birch", "Grass", "Rye", "Mugwort", "Ragweed"]
    assert pollen_watch.pollen_name("Palme") == "Palme"
    assert [pollen_watch.level_name(c) for c in ("none", "low", "medium", "high", "x")] == [
        "None", "Low", "Medium", "High", "x"]


def test_pollen_check(web):
    web.routes[dwd.POLLEN] = POLLEN
    notes = Notes()
    tomorrow = ISSUED + timedelta(days=1)
    pollen_config()
    assert pollen_watch.check(today=tomorrow, notify=notes)
    assert notes.sent == [("de.cais.WeatherRadar", "Weather Radar", "Pollen Today",
                           "Hazel: Medium, Alder: High", 1)]
    assert pollen_watch.load_state()["alerted"] == tomorrow.isoformat()
    assert not pollen_watch.check(today=tomorrow, notify=notes)  # once a day
    assert len(web.calls) == 1
    # Nothing at the level: no notification, but looked at for the day
    pollen_watch.save_state({})
    pollen_config(types=["Birke"])
    assert not pollen_watch.check(today=tomorrow, notify=notes)
    assert pollen_watch.load_state()["alerted"] == tomorrow.isoformat()
    # The file has nothing for the day yet: the next hour again
    pollen_watch.save_state({})
    assert not pollen_watch.check(today=ISSUED + timedelta(days=4), notify=notes)
    assert "alerted" not in pollen_watch.load_state()
    # Offline: the next hour again
    web.routes[dwd.POLLEN] = geo.FetchError("offline")
    assert not pollen_watch.check(today=tomorrow, notify=notes)
    assert "alerted" not in pollen_watch.load_state()
    # No region yet (automatic, and the app never found one): nothing fetched
    calls = len(web.calls)
    geo.save(pollen_watch.config_path(), {"region": "auto", "pollen_alert": {
        "on": True, "types": ["Hasel"]}})
    assert not pollen_watch.check(today=tomorrow, notify=notes)
    assert len(web.calls) == calls
    assert len(notes.sent) == 1


def test_pollen_check_today_by_default(web, monkeypatch):
    class Day(date):
        @classmethod
        def today(cls):
            return ISSUED + timedelta(days=1)

    monkeypatch.setattr(pollen_watch, "date", Day)
    web.routes[dwd.POLLEN] = POLLEN
    pollen_config()
    assert pollen_watch.check(notify=Notes())
    assert pollen_watch.load_state()["alerted"] == "2026-12-11"


def test_pollen_main(monkeypatch):
    sent = []
    monkeypatch.setattr(pollen_watch, "check", lambda: sent.append(1))
    assert pollen_watch.main() == 0 and sent == [1]
