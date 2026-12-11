# The window of Weather Radar with real GTK 4 widgets. Not collected by the test run itself:
# test_ui.py runs this file in a pytest of its own on a private broadway
# display, with HOME and the XDG folders in its tmp_path.
#
# What is faked: the services (geo.fetch answers as in test_weather.py), the location
# (geo.locate) and the map's tiles (a closed port). Everything else is real: the pages, rows,
# dialogs and buttons, the saved files, the threads the windows hand their work to.

import os
import sys
import time
from datetime import date, datetime, timedelta, timezone

import pytest

if os.environ.get("GDK_BACKEND") != "broadway" or "WEATHER_RADAR_UI" not in os.environ:
    pytest.skip("runs inside test_ui.py's broadway display", allow_module_level=True)

from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402
from test_weather import POLLEN, Web, palette_png  # noqa: E402

import dwd  # noqa: E402
import geo  # noqa: E402
import pollen_watch  # noqa: E402
import ui  # noqa: E402
import weather_app  # noqa: E402

UTC = timezone.utc
Adw.init()


def spin(until, timeout=10):
    """Run the main context until until() is true."""
    ctx = GLib.MainContext.default()
    end = time.monotonic() + timeout
    while not until():
        assert time.monotonic() < end, "timed out"
        if not ctx.iteration(False):
            time.sleep(0.002)


def wait(seconds):
    end = time.monotonic() + seconds
    spin(lambda: time.monotonic() >= end)


def close(win):
    """Closing as the window's close button does: close-request, then gone."""
    assert win.emit("close-request") is False
    win.destroy()


def rows(widget, kind=Adw.PreferencesRow):
    """The rows below widget, in order."""
    found = []

    def walk(w):
        if isinstance(w, kind):
            found.append(w)
        child = w.get_first_child()
        while child:
            walk(child)
            child = child.get_next_sibling()

    walk(widget)
    return found


def titles(widget, kind=Adw.PreferencesRow):
    return [r.get_title() for r in rows(widget, kind)]


def find(widget, kind, test=lambda w: True):
    return next(w for w in rows(widget, kind) if test(w))


@pytest.fixture
def web(monkeypatch, tmp_path):
    for var in ("XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(var, str(tmp_path / var.lower()))
    w = Web(monkeypatch)
    w.located = []
    w.position = (49.31, 6.75)

    def locate(app_id, timeout=30):
        w.located.append(app_id)
        time.sleep(0.05)
        return w.position

    monkeypatch.setattr(geo, "locate", locate)
    monkeypatch.setattr(geo, "notify", lambda *a, **k: True)
    return w


@pytest.fixture
def app():
    application = Adw.Application(application_id="de.cais.uitest",
                                  flags=Gio.ApplicationFlags.NON_UNIQUE)
    assert application.register(None)
    yield application
    for win in application.get_windows():
        win.destroy()
    spin(lambda: not application.get_windows())


def ago(**delta):
    """A time relative to now, as the services write it."""
    return (datetime.now(UTC) - timedelta(**delta)).isoformat()


def live_alerts():
    """Bright Sky's answer for a point, in force now."""
    return {"location": {"warn_cell_id": 809172132, "name": "Gemeinde Schönau a. Königssee"},
            "alerts": [
                {"severity": "moderate", "onset": ago(hours=1), "expires": ago(days=-1),
                 "headline_de": "WARNUNG vor STURMBÖEN",
                 "headline_en": "WARNING of GALE-FORCE GUSTS", "description_de": "Böen",
                 "description_en": "Gusts", "instruction_en": "Take care"},
                {"severity": "severe", "effective": ago(days=1), "expires": ago(hours=-5),
                 "headline_de": "UNWETTER Schnee", "description_de": "Viel Schnee"},
                {"severity": "extreme", "onset": ago(days=3), "expires": ago(days=2),
                 "headline_de": "Vorbei"},
                {"severity": "minor", "onset": ago(hours=3), "headline_de": "Frost"}]}


# ===== Weather Radar =============================================================================

MUNICH = {"name": "München", "detail": "Bayern", "lat": 48.14, "lon": 11.58}
AREAS = {"features": [{"properties": {"GEN": "Allgäu/Oberbayern/Bay. Wald"}}]}


@pytest.fixture
def radar(web, monkeypatch):
    monkeypatch.setattr(weather_app, "BASEMAP", "http://127.0.0.1:9/{z}/{x}/{y}.png")
    web.routes[dwd.WMS] = palette_png(["fb00ff", "33ffff"], [255, 255])
    web.routes[dwd.POLLEN] = dict(POLLEN, last_update=date.today().isoformat() + " 11:00 Uhr")
    web.routes[dwd.WFS] = AREAS
    web.routes[geo.BRIGHTSKY_ALERTS] = live_alerts()
    return web


def radar_loaded(win):
    return len(win.textures) == len(win.frames) and not win.fetching


def test_radar_frames_and_playing(radar, app):
    pollen_watch.save_config(dict(pollen_watch.DEFAULTS, place=MUNICH))
    win = weather_app.Window(app)
    assert win.title.get_subtitle() == "München" and win.marker.get_visible()
    assert titles(win.alerts_box) == ["Loading…"]
    snap = Gtk.Snapshot()
    win.radar.do_snapshot(snap)  # nothing to draw yet
    assert snap.to_node() is None
    spin(lambda: radar_loaded(win))
    assert win.frame == dwd.PAST and win.when.get_label().endswith(" · Now")
    assert win.radar.texture is win.textures[win.frames[dwd.PAST]]
    x, y, w, h = win.radar.bounds()
    assert w > 0 and h > 0
    win.scale.set_value(dwd.PAST + 2)
    assert win.frame == dwd.PAST + 2 and win.when.get_label().endswith(" · Forecast")
    win.show_frame(0)
    assert " · " not in win.when.get_label()
    # Draw it once: the layer snapshots its picture
    snap = Gtk.Snapshot()
    win.radar.do_snapshot(snap)
    assert snap.to_node() is not None
    # Playing: on to the end, a pause there, then from the start
    win.play.emit("clicked")
    assert win.playing and win.play.get_icon_name() == "media-playback-pause-symbolic"
    win.show_frame(len(win.frames) - 1)
    for _ in range(weather_app.END_PAUSE - 1):
        assert win.step() and win.frame == len(win.frames) - 1
    assert win.step() and win.frame == 0
    assert win.step() and win.frame == 1
    win.play.emit("clicked")
    assert not win.playing and win.play.get_icon_name() == "media-playback-start-symbolic"
    # A new look keeps the frames of the past and fetches those ahead again
    win.play.emit("clicked")
    win.load_radar()
    assert len(win.textures) == dwd.PAST + 1
    spin(lambda: radar_loaded(win))
    assert win.on_timer() is True
    spin(lambda: radar_loaded(win) and win.pollen is not None)
    close(win)
    assert not win.playing


def test_radar_without_network(radar, app):
    pollen_watch.save_config(dict(pollen_watch.DEFAULTS, place=MUNICH))
    radar.routes[dwd.WMS] = geo.FetchError("offline")
    radar.routes[dwd.POLLEN] = geo.FetchError("offline")
    radar.routes[geo.BRIGHTSKY_ALERTS] = geo.FetchError("offline")
    win = weather_app.Window(app)
    spin(lambda: not win.fetching and isinstance(win.pollen, Exception))
    assert win.when.get_label() == "The radar is not available. Is the phone online?"
    assert not win.spinner.get_visible() and not win.textures
    spin(lambda: isinstance(win.alerts, Exception))
    assert "Could not load the warnings" in titles(win.alerts_box)
    assert find(win.pollen_box, Adw.StatusPage).get_title() == "Could not load the pollen " \
                                                               "forecast"
    # A frame not shown fails without a word; one fetched for frames no longer wanted is dropped
    win.fetched(win.frames[0], None, geo.FetchError("x"))
    win.fetched(datetime(2000, 1, 1, tzinfo=UTC), object(), None)
    assert datetime(2000, 1, 1, tzinfo=UTC) not in win.textures
    # Pollen that failed again later keep what is shown
    win.pollen = POLLEN
    win.pollen_loaded(None, geo.FetchError("x"))
    assert win.pollen is POLLEN
    close(win)


def test_radar_place_from_the_location(radar, app):
    radar.position = (47.601, 12.981)
    win = weather_app.Window(app)
    assert win.title.get_subtitle() == "Locating…"
    assert titles(win.alerts_box) == ["Loading…"]
    win.update_place()  # while it is looking: not a second time
    spin(lambda: win.position and isinstance(win.alerts, tuple))
    # The DWD's name of the municipality becomes the title
    assert win.title.get_subtitle() == "Gemeinde Schönau a. Königssee"
    assert pollen_watch.load_state()["here"]["name"] == "Gemeinde Schönau a. Königssee"
    assert radar.located == ["de.cais.WeatherRadar"]
    # Fresh: not looked up again
    win2 = weather_app.Window(app)
    assert radar.located == ["de.cais.WeatherRadar"] and win2.position
    close(win2)
    # Somewhere else: the map stays where the user moved it, the warnings load anew
    win.set_position(48.0, 11.0, "Elsewhere")
    assert win.centered and titles(win.alerts_box) == ["Loading…"]
    # A place chosen while it was looking wins
    before = win.position
    win.cfg["place"] = MUNICH
    win.located((1.0, 1.0), None)
    assert win.position == before
    close(win)


def test_radar_no_location(radar, app):
    radar.position = None
    radar.routes[geo.BRIGHTSKY_ALERTS] = {"alerts": [], "location": {}}
    win = weather_app.Window(app)
    spin(lambda: win.title.get_subtitle() == "Location not available")
    assert titles(win.alerts_box) == ["No place"]
    # With a last one known that one is used
    pollen_watch.save_state({"here": {"lat": 48.1, "lon": 11.6, "time": 0, "name": "Alt"}})
    win.state = pollen_watch.load_state()
    win.locating = False
    win.update_place()
    spin(lambda: not win.locating)
    assert win.title.get_subtitle() == "Alt"
    close(win)


def test_radar_choose_place(radar, app):
    radar.routes[geo.GEOCODING] = {"results": [{"name": "München", "latitude": 48.137,
                                                "longitude": 11.575, "admin1": "Bayern"}]}
    win = weather_app.Window(app)
    dialog = win.choose_place()
    assert dialog.get_title() == "Choose Place"
    dialog.entry.set_text("Münch")
    spin(lambda: dialog.results.get_visible())
    rows(dialog.results)[0].emit("activated")  # no resolving: taken as it is
    assert pollen_watch.load_config()["place"] == {"name": "München", "detail": "Bayern",
                                                   "lat": 48.137, "lon": 11.575}
    assert win.title.get_subtitle() == "München"
    # Back to the location, through the first row of the dialog
    dialog = win.choose_place()
    find(dialog, Adw.ActionRow, lambda r: r.get_title() == "Current Location").emit("activated")
    assert pollen_watch.load_config()["place"] is None
    spin(lambda: not win.locating)
    dialog.close()
    close(win)


def test_place_search_states(radar, app):
    win = weather_app.Window(app)
    dialog = win.choose_place()
    dialog.entry.set_text("M")
    dialog.search(dialog.serial)  # one letter: no search
    assert not dialog.results.get_visible() and dialog.status.get_label() == "Places in Germany"
    radar.routes[geo.GEOCODING] = {}
    dialog.entry.set_text("Mü")
    dialog.on_search_changed(dialog.entry)
    dialog.entry.set_text("Mün")  # a second change before the first search ran
    dialog.on_search_changed(dialog.entry)
    spin(lambda: dialog.status.get_label() == "No place found")
    assert [c[1]["name"] for c in radar.calls if c[0] == geo.GEOCODING] == ["Mün"]
    radar.routes[geo.GEOCODING] = geo.FetchError("offline")
    dialog.entry.set_text("Münc")
    spin(lambda: dialog.status.get_label() == "The search is not available. Is the phone "
                                              "online?")
    # An answer to a text changed since is dropped
    dialog.show_results([{"name": "Old", "detail": "", "lat": 1, "lon": 1}], None, -1)
    assert not dialog.results.get_visible()
    dialog.close()
    close(win)


def test_times():
    assert ui.format_time(None) == ""
    now = datetime.now().astimezone()
    assert ui.format_time(now) == now.strftime("%H:%M")
    # Another day: with the date, without the padding of %e
    t = ui.format_time(datetime(2026, 1, 5, 12, 3, tzinfo=UTC), now=datetime(2026, 2, 1,
                                                                              tzinfo=UTC))
    assert t.startswith("Jan 5, ")


def test_radar_alerts_page(radar, app, tmp_path, monkeypatch):
    pollen_watch.save_config(dict(pollen_watch.DEFAULTS, place=MUNICH))
    win = weather_app.Window(app)
    spin(lambda: isinstance(win.alerts, tuple))
    group = rows(win.alerts_box, Adw.PreferencesGroup)[0]
    assert group.get_description() == "Gemeinde Schönau a. Königssee"
    expanders = rows(win.alerts_box, Adw.ExpanderRow)
    assert [e.get_title() for e in expanders] == ["UNWETTER Schnee",
                                                  "WARNING of GALE-FORCE GUSTS", "Frost"]
    assert " until " in expanders[0].get_subtitle()
    assert " until " not in expanders[2].get_subtitle()  # no end given
    assert "Gusts\n\nTake care" in [lbl.get_label() for lbl in rows(expanders[1], Gtk.Label)]
    # The place keeps the name chosen
    assert win.title.get_subtitle() == "München"
    assert weather_app.warnings_app() is None
    assert not [r for r in rows(win.alerts_box) if r.get_title() == "Open Warnings"]
    # No warnings; with the Warnings app installed a way there
    log = tmp_path / "opened"
    entry = tmp_path / "de.cais.Warnings.desktop"
    entry.write_text("[Desktop Entry]\nType=Application\nName=W\n"
                     f"Exec=sh -c 'echo x > {log}'\n")
    monkeypatch.setattr(weather_app, "warnings_app",
                        lambda: Gio.DesktopAppInfo.new_from_filename(str(entry)))
    radar.routes[geo.BRIGHTSKY_ALERTS] = {"alerts": [], "location": {"name": "M"}}
    win.alerts = None
    win.load_alerts()
    spin(lambda: isinstance(win.alerts, tuple))
    assert "No Weather Warnings" in titles(win.alerts_box)
    find(win.alerts_box, Adw.ButtonRow).emit("activated")
    spin(lambda: log.exists())
    monkeypatch.setattr(weather_app, "warnings_app", lambda: None)
    win.open_warnings()  # removed meanwhile: nothing happens
    close(win)


def test_pollen_page(radar, app):
    pollen_watch.save_config(dict(pollen_watch.DEFAULTS, place=MUNICH))
    win = weather_app.Window(app)
    spin(lambda: isinstance(win.pollen, dict) and win.pollen_found)
    assert win.pollen_found == "120/121" and pollen_watch.load_state()["auto_region"] == "120/121"
    group = rows(win.pollen_box, Adw.PreferencesGroup)[0]
    assert group.get_description() == "Allgäu/Oberbayern/Bay. Wald (Bayern)"
    days = rows(win.pollen_box, Adw.ActionRow)[0]
    labels = [lbl.get_label() for lbl in rows(days, Gtk.Label) if lbl.get_label()]
    assert labels == ["Today", "Tomorrow", (date.today() + timedelta(days=2)).strftime("%a")]
    hazel = find(win.pollen_box, Adw.ActionRow, lambda r: r.get_title() == "Hazel")
    assert [lbl.get_label() for lbl in rows(hazel, Gtk.Label)][-3:] == ["None", "Medium", "High"]
    alder = find(win.pollen_box, Adw.ActionRow, lambda r: r.get_title() == "Alder")
    assert [lbl.get_label() for lbl in rows(alder, Gtk.Label)][-3:] == ["Low", "High", "–"]
    combo = find(win.pollen_box, Adw.ComboRow, lambda r: r.get_title() == "Region")
    assert combo.get_selected() == 0 and combo.get_subtitle() == "From the place shown"
    # A region chosen by hand
    combo.set_selected(1)
    assert pollen_watch.load_config()["region"] == "50/-1"
    spin(lambda: rows(win.pollen_box, Adw.PreferencesGroup)[0].get_description()
         == "Brandenburg und Berlin")
    win.find_region()  # nothing to find for a region chosen by hand
    # Back to automatic, at a place outside every region
    radar.routes[dwd.WFS] = {"features": []}
    combo = find(win.pollen_box, Adw.ComboRow, lambda r: r.get_title() == "Region")
    win.pollen_found = None
    win.state.pop("auto_region")
    combo.set_selected(0)
    spin(lambda: "Choose a region below" in titles(win.pollen_box))
    combo = find(win.pollen_box, Adw.ComboRow, lambda r: r.get_title() == "Region")
    assert combo.get_subtitle() == "Not found for this place"
    win.area_found(None, geo.FetchError("x"))
    # A region without a forecast for today
    win.cfg["region"] = "120/121"
    win.pollen = dict(POLLEN, last_update="2000-01-01 11:00 Uhr")
    win.update_pollen()
    assert "No forecast at the moment" in titles(win.pollen_box)
    win.pollen = None
    win.update_pollen()
    assert find(win.pollen_box, Adw.Spinner)
    close(win)


def test_pollen_alert_settings(radar, app):
    pollen_watch.save_config(dict(pollen_watch.DEFAULTS, place=MUNICH))
    win = weather_app.Window(app)
    spin(lambda: isinstance(win.pollen, dict))
    on = find(win.pollen_box, Adw.SwitchRow)
    level = find(win.pollen_box, Adw.ComboRow, lambda r: r.get_title() == "Level")
    types = find(win.pollen_box, Adw.ExpanderRow)
    assert not level.get_sensitive() and types.get_subtitle() == "None chosen"
    on.set_active(True)
    assert level.get_sensitive() and pollen_watch.load_config()["pollen_alert"]["on"]
    level.set_selected(2)
    assert pollen_watch.load_config()["pollen_alert"]["level"] == "high"
    checks = rows(types, Gtk.CheckButton)
    checks[3].set_active(True)  # Birch
    checks[0].set_active(True)  # Hazel
    assert pollen_watch.load_config()["pollen_alert"]["types"] == ["Hasel", "Birke"]
    assert types.get_subtitle() == "Hazel, Birch"
    checks[0].set_active(False)
    win.toggle_type("Birke", True, types)  # already chosen
    assert pollen_watch.load_config()["pollen_alert"]["types"] == ["Birke"]
    on.set_active(False)
    assert not types.get_sensitive()
    close(win)


def test_radar_about_and_application(radar, monkeypatch):
    application = weather_app.App()
    application.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
    assert application.register(None)
    application.activate()
    win, = application.get_windows()
    application.activate()
    assert application.get_windows() == [win]
    about = win.show_about()
    assert about.get_application_name() == "Weather Radar"
    about.close()
    win.activate_action("about", None)
    win.destroy()
    checked = []
    monkeypatch.setattr(pollen_watch, "main", lambda: checked.append(1) or 0)
    assert weather_app.main(["weather-radar-de", "--pollen-check"]) == 0 and checked == [1]
    monkeypatch.setattr(weather_app.App, "run", lambda self, argv: len(argv))
    assert weather_app.main(["weather-radar-de", "x"]) == 1
    monkeypatch.setattr(sys, "argv", ["weather-radar-de"])
    assert weather_app.main() == 1
