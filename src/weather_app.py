"""Weather Radar: the DWD's precipitation radar with two hours of forecast on a map of Germany
(basemap.de), the weather warnings for the place, and the pollen forecast with an alert in the
morning. Complements GNOME Weather, which has neither.

    weather-radar-de                 the window
    weather-radar-de --pollen-check  the pollen alert (the user timer)
"""

import gettext
import sys
import time
from datetime import date, datetime, timedelta, timezone

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Shumate", "1.0")
from gi.repository import Adw, Gdk, Gio, GLib, Graphene, Gsk, Gtk, Shumate  # noqa: E402

import dwd  # noqa: E402
import geo  # noqa: E402
import pollen_watch as watch  # noqa: E402
import ui  # noqa: E402
from ui import run_async, wrap_row  # noqa: E402

APP_ID = watch.APP_ID
VERSION = "0.1"
REFRESH = 300  # seconds between two looks while the window is open
HERE_FRESH = 600
FETCH_AT_ONCE = 3  # radar frames fetched side by side (the server takes seconds for one)
PLAY_INTERVAL = 450  # milliseconds per radar frame
END_PAUSE = 4  # frames the last one stays before the loop starts again

# The map below the radar: basemap.de of the federal and state surveying offices, in gray so the
# radar's colors stand out. Germany only, like the radar.
BASEMAP = ("https://sgx.geodatenzentrum.de/wmts_basemapde/tile/1.0.0/"
           "de_basemapde_web_raster_grau/default/GLOBAL_WEBMERCATOR/{z}/{y}/{x}.png")
BASEMAP_LICENSE = "© GeoBasis-DE / BKG ({year}) CC BY 4.0"

gettext.textdomain(watch.APP)
_ = gettext.gettext

CSS = """
.radar-controls { padding: 6px 10px; }
.legend-swatch { min-width: 14px; min-height: 10px; border-radius: 3px; }
.rain-light { background: #1acc9a; }
.rain-moderate { background: #99cc01; }
.rain-heavy { background: #ffc401; }
.rain-very-heavy { background: #fe0000; }
.pollen-badge { border-radius: 6px; padding: 2px 4px; font-weight: bold; }
.pollen-none { background: alpha(currentColor, 0.08); }
.pollen-low { background: #57e389; color: #0b3d1e; }
.pollen-medium { background: #f8e45c; color: #4a3d00; }
.pollen-high { background: #e01b24; color: white; }
.severity-extreme { color: #9141ac; }
.severity-severe { color: #e01b24; }
.severity-moderate { color: #e66100; }
.severity-minor { color: #c88800; }
"""

ALERT_CHOICES = [("low", lambda: _("Low and Up")), ("medium", lambda: _("Medium and Up")),
                 ("high", lambda: _("High Only"))]


def warnings_app():
    """The Warnings app's launcher, None when it is not installed."""
    try:
        return Gio.DesktopAppInfo.new("de.cais.Warnings.desktop")
    except TypeError:  # PyGObject: the constructor returned NULL
        return None


class RadarLayer(Shumate.Layer):
    """One radar picture over the map: it covers the composite's bounds in Web Mercator, so its
    corners put it in place at every zoom (the map does not turn)."""

    __gtype_name__ = "WeatherRadarLayer"

    def __init__(self, viewport):
        super().__init__(viewport=viewport)
        self.texture = None
        viewport.connect("notify", lambda *_a: self.queue_draw())

    def set_texture(self, texture):
        self.texture = texture
        self.queue_draw()

    def bounds(self):
        vp = self.get_viewport()
        x0, y0 = vp.location_to_widget_coords(self, dwd.NORTH, dwd.WEST)
        x1, y1 = vp.location_to_widget_coords(self, dwd.SOUTH, dwd.EAST)
        return x0, y0, x1 - x0, y1 - y0

    def do_snapshot(self, snapshot):
        if self.texture is None:
            return
        rect = Graphene.Rect()
        rect.init(*self.bounds())
        snapshot.push_opacity(0.85)
        snapshot.append_scaled_texture(self.texture, Gsk.ScalingFilter.LINEAR, rect)
        snapshot.pop()


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=_("Weather Radar"), default_width=360,
                         default_height=720)
        self.cfg = watch.load_config()
        self.state = watch.load_state()
        self.position = None  # (lat, lon, name) of the place shown
        self.locating = False
        self.centered = False
        self.frames = []
        self.textures = {}  # frame time -> texture
        self.fetching = set()  # frame times being fetched
        self.frame = 0
        self.playing = 0
        self.pause = 0
        self.alerts = None  # (name, list) or an exception
        self.pollen = None  # the DWD's file, or an exception
        self.pollen_found = None  # the region found for the place
        self.toasts = Adw.ToastOverlay()
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.title = Adw.WindowTitle(title=_("Weather Radar"))
        header.set_title_widget(self.title)
        place = Gtk.Button(icon_name="find-location-symbolic", tooltip_text=_("Choose Place"))
        place.connect("clicked", lambda _b: self.choose_place())
        header.pack_start(place)
        menu = Gio.Menu()
        menu.append(_("About Weather Radar"), "win.about")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                       tooltip_text=_("Main Menu")))
        about = Gio.SimpleAction(name="about")
        about.connect("activate", lambda *_a: self.show_about())
        self.add_action(about)
        view.add_top_bar(header)
        self.stack = Adw.ViewStack()
        self.stack.add_titled_with_icon(self.radar_page(), "radar", _("Radar"),
                                        "weather-showers-symbolic")
        self.stack.add_titled_with_icon(self.alerts_page(), "alerts", _("Warnings"),
                                        "dialog-warning-symbolic")
        self.stack.add_titled_with_icon(self.pollen_page(), "pollen", _("Pollen"),
                                        "emoji-nature-symbolic")
        view.set_content(self.stack)
        view.add_bottom_bar(Adw.ViewSwitcherBar(stack=self.stack, reveal=True))
        self.toasts.set_child(view)
        self.set_content(self.toasts)
        self.update_place()
        self.refresh()
        self.timer = GLib.timeout_add_seconds(REFRESH, self.on_timer)
        self.connect("close-request", self.on_close)

    # --- the radar ---

    def radar_page(self):
        overlay = Gtk.Overlay()
        self.map = Shumate.Map(vexpand=True)
        vp = self.map.get_viewport()
        source = Shumate.RasterRenderer.new_full_from_url(
            "basemap.de", "basemap.de", BASEMAP_LICENSE.format(year=date.today().year),
            "https://basemap.de", 5, 18, 256, Shumate.MapProjection.MERCATOR, BASEMAP)
        vp.set_reference_map_source(source)
        vp.set_min_zoom_level(5)
        vp.set_max_zoom_level(13)
        vp.connect("notify::rotation", lambda v, _p: v.get_rotation() and v.set_rotation(0))
        self.map.add_layer(Shumate.MapLayer.new(source, vp))
        self.radar = RadarLayer(vp)
        self.map.add_layer(self.radar)
        markers = Shumate.MarkerLayer.new(vp)
        self.marker = Shumate.Point(visible=False)
        markers.add_marker(self.marker)
        self.map.add_layer(markers)
        self.map.go_to_full(51.2, 10.4, 5.6)
        overlay.set_child(self.map)
        license = Shumate.License(halign=Gtk.Align.END, valign=Gtk.Align.START,
                                  extra_text=_("Radar: Deutscher Wetterdienst"))
        license.append_map_source(source)
        overlay.add_overlay(license)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin_start=8,
                       margin_end=8, margin_bottom=8, valign=Gtk.Align.END,
                       css_classes=["card", "radar-controls"])
        row = Gtk.Box(spacing=6)
        self.play = Gtk.Button(icon_name="media-playback-start-symbolic",
                               tooltip_text=_("Play"), css_classes=["circular", "flat"])
        self.play.connect("clicked", lambda _b: self.toggle_play())
        row.append(self.play)
        self.scale = Gtk.Scale(hexpand=True, draw_value=False,
                               adjustment=Gtk.Adjustment(lower=0, upper=1, step_increment=1,
                                                         page_increment=1))
        self.scale.connect("value-changed", self.on_scale)
        row.append(self.scale)
        self.spinner = Adw.Spinner(visible=False)
        row.append(self.spinner)
        card.append(row)
        self.when = Gtk.Label(css_classes=["caption-heading"])
        card.append(self.when)
        legend = Gtk.Box(spacing=4, halign=Gtk.Align.CENTER)
        for cls, text in (("rain-light", _("Light")), ("rain-moderate", _("Moderate")),
                          ("rain-heavy", _("Heavy")), ("rain-very-heavy", _("Very Heavy"))):
            legend.append(Gtk.Box(css_classes=["legend-swatch", cls], valign=Gtk.Align.CENTER,
                                  margin_start=6))
            legend.append(Gtk.Label(label=text, css_classes=["caption", "dim-label"]))
        card.append(legend)
        overlay.add_overlay(card)
        return overlay

    def load_radar(self):
        now = datetime.now(timezone.utc)
        frames = dwd.radar_frames(now)
        # Frames ahead change with every forecast run: they are fetched again
        self.textures = {t: tex for t, tex in self.textures.items() if t in frames and t <= now}
        keep = self.frames[self.frame] if self.frames and self.frame < len(self.frames) else None
        self.frames = frames
        self.now_index = dwd.PAST
        adj = self.scale.get_adjustment()
        adj.set_upper(len(frames) - 1)
        self.scale.clear_marks()
        self.scale.add_mark(self.now_index, Gtk.PositionType.BOTTOM, None)
        self.show_frame(frames.index(keep) if keep in frames else self.now_index)
        self.fetch_frames()

    def missing(self):
        """The frames still to fetch, in order: now first, then the ones after it, then the ones
        before."""
        order = list(range(self.now_index, len(self.frames))) + \
            list(range(self.now_index - 1, -1, -1))
        return [self.frames[i] for i in order
                if self.frames[i] not in self.textures and self.frames[i] not in self.fetching]

    def fetch_frames(self):
        for t in self.missing()[:max(0, FETCH_AT_ONCE - len(self.fetching))]:
            self.fetching.add(t)
            run_async(lambda t=t: Gdk.Texture.new_from_bytes(GLib.Bytes(dwd.radar_frame(t))),
                      lambda tex, e, t=t: self.fetched(t, tex, e))
        self.spinner.set_visible(bool(self.fetching))

    def fetched(self, t, texture, error):
        self.fetching.discard(t)
        if error:
            self.spinner.set_visible(bool(self.fetching))
            if t == self.frames[self.frame]:
                self.when.set_label(_("The radar is not available. Is the phone online?"))
            return
        if t in self.frames:
            self.textures[t] = texture
            if self.frames[self.frame] == t:
                self.show_frame(self.frame)
        self.fetch_frames()

    def show_frame(self, i):
        self.frame = i
        if self.scale.get_value() != i:
            self.scale.set_value(i)
        t = self.frames[i]
        self.radar.set_texture(self.textures.get(t))
        label = t.astimezone().strftime("%H:%M")
        if i > self.now_index:
            label = _("%s · Forecast") % label
        elif i == self.now_index:
            label = _("%s · Now") % label
        self.when.set_label(label)

    def on_scale(self, scale):
        i = int(round(scale.get_value()))
        if i != self.frame and self.frames:
            self.show_frame(i)

    def toggle_play(self):
        if self.playing:
            GLib.source_remove(self.playing)
            self.playing = 0
            self.play.set_icon_name("media-playback-start-symbolic")
            self.play.set_tooltip_text(_("Play"))
        else:
            self.pause = 0
            self.playing = GLib.timeout_add(PLAY_INTERVAL, self.step)
            self.play.set_icon_name("media-playback-pause-symbolic")
            self.play.set_tooltip_text(_("Pause"))

    def step(self):
        if self.frame >= len(self.frames) - 1:
            self.pause += 1
            if self.pause < END_PAUSE:
                return True
            self.pause = 0
            self.show_frame(0)
        else:
            self.show_frame(self.frame + 1)
        return True

    # --- the place ---

    def update_place(self):
        """Where the window is for: the chosen place, else the phone's location."""
        place = self.cfg["place"]
        if place:
            self.set_position(place["lat"], place["lon"], place["name"])
            return
        here = self.state.get("here")
        if here and time.time() - here.get("time", 0) < HERE_FRESH:
            self.set_position(here["lat"], here["lon"], here.get("name") or "")
        elif not self.locating:
            self.locating = True
            self.title.set_subtitle(_("Locating…"))
            self.alerts = None
            self.update_alerts()
            run_async(geo.locate, self.located, APP_ID, 60)

    def located(self, pos, error):
        self.locating = False
        if self.cfg["place"]:
            return  # a place was chosen meanwhile
        if not pos:
            here = self.state.get("here")
            if here:
                self.set_position(here["lat"], here["lon"], here.get("name") or "")
            else:
                self.title.set_subtitle(_("Location not available"))
                self.alerts = None
                self.update_alerts()
                self.update_pollen()
            return
        lat, lon = pos
        self.state["here"] = {"lat": round(lat, 2), "lon": round(lon, 2), "time": time.time(),
                              "name": ""}
        watch.save_state(self.state)
        self.set_position(lat, lon, "")

    def set_position(self, lat, lon, name):
        self.position = (lat, lon, name)
        self.title.set_subtitle(name or _("Current Location"))
        self.marker.set_location(lat, lon)
        self.marker.set_visible(True)
        if not self.centered:
            self.centered = True
            self.map.go_to_full(lat, lon, 8)
        self.alerts = None  # those of the place before do not stay while the new ones load
        self.update_alerts()
        self.load_alerts()
        self.find_region()

    def choose_place(self):
        dialog = ui.PlaceDialog(self.place_chosen, here=self.use_here)
        dialog.present(self)
        return dialog

    def place_chosen(self, place):
        self.cfg["place"] = {k: place[k] for k in ("name", "detail", "lat", "lon")}
        watch.save_config(self.cfg)
        self.centered = False
        self.update_place()

    def use_here(self):
        self.cfg["place"] = None
        watch.save_config(self.cfg)
        self.centered = False
        self.state.pop("here", None)
        self.update_place()

    # --- warnings ---

    def alerts_page(self):
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        clamp = Adw.Clamp(maximum_size=600)
        self.alerts_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18,
                                  margin_top=12, margin_bottom=24, margin_start=12,
                                  margin_end=12)
        clamp.set_child(self.alerts_box)
        scroll.set_child(clamp)
        self.update_alerts()
        return scroll

    def load_alerts(self):
        lat, lon, _name = self.position
        run_async(dwd.alerts, self.alerts_loaded, lat, lon, geo.ui_lang())

    def alerts_loaded(self, result, error):
        self.alerts = error or result
        if result and not self.cfg["place"] and result[0]:
            # The municipality of the location, as the DWD names it
            self.title.set_subtitle(result[0])
            if isinstance(self.state.get("here"), dict):
                self.state["here"]["name"] = result[0]
                watch.save_state(self.state)
        self.update_alerts()

    def update_alerts(self):
        ui.clear(self.alerts_box)
        group = Adw.PreferencesGroup(title=_("Weather Warnings"))
        self.alerts_box.append(group)
        if self.alerts is None:
            row = Adw.ActionRow(title=_("Loading…") if self.position or self.locating
                                else _("No place"))
            if self.position or self.locating:
                row.add_prefix(Adw.Spinner())
            group.add(row)
        elif isinstance(self.alerts, Exception):
            group.add(self.status_row(_("Could not load the warnings"), "network-offline-symbolic",
                                      _("Is the phone online?")))
        else:
            name, alerts = self.alerts
            group.set_description(GLib.markup_escape_text(name))
            if not alerts:
                group.add(self.status_row(_("No Weather Warnings"), "object-select-symbolic"))
            for a in alerts:
                group.add(self.alert_row(a))
        if warnings_app():
            hint = Adw.PreferencesGroup(
                description=_("Notifications of weather warnings and of civil protection come "
                              "from the Warnings app"))
            button = Adw.ButtonRow(title=_("Open Warnings"), end_icon_name="go-next-symbolic")
            button.connect("activated", lambda _r: self.open_warnings())
            hint.add(button)
            self.alerts_box.append(hint)

    def open_warnings(self):
        app = warnings_app()
        if app:
            app.launch([], self.get_display().get_app_launch_context())

    def status_row(self, title, icon, subtitle=""):
        row = wrap_row(Adw.ActionRow(title=title, subtitle=subtitle))
        row.add_prefix(Gtk.Image(icon_name=icon))
        return row

    def alert_row(self, a):
        span = ui.format_time(a["onset"])
        if a["expires"]:
            span = _("%(from)s until %(until)s") % {"from": span,
                                                    "until": ui.format_time(a["expires"])}
        row = Adw.ExpanderRow(title=GLib.markup_escape_text(a["headline"]),
                              subtitle=GLib.markup_escape_text(span))
        row.set_title_lines(0)
        row.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic",
                                 css_classes=["severity-" + a["severity"]]))
        text = "\n\n".join(x for x in (a["description"], a["instruction"]) if x)
        label = Gtk.Label(label=text, wrap=True, xalign=0, selectable=True, margin_top=12,
                          margin_bottom=12, margin_start=12, margin_end=12)
        row.add_row(label)
        return row

    # --- pollen ---

    def pollen_page(self):
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        clamp = Adw.Clamp(maximum_size=600)
        self.pollen_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24,
                                  margin_top=12, margin_bottom=24, margin_start=12,
                                  margin_end=12)
        clamp.set_child(self.pollen_box)
        scroll.set_child(clamp)
        self.update_pollen()
        return scroll

    def load_pollen(self):
        run_async(dwd.pollen_data, self.pollen_loaded)

    def pollen_loaded(self, data, error):
        if error and isinstance(self.pollen, dict):
            return  # keep what is shown
        self.pollen = error or data
        self.find_region()
        self.update_pollen()

    def find_region(self):
        if self.cfg["region"] != "auto" or not self.position or \
                not isinstance(self.pollen, dict):
            return
        lat, lon, _name = self.position
        run_async(dwd.pollen_area, self.area_found, lat, lon)

    def area_found(self, name, error):
        if error or not isinstance(self.pollen, dict):
            return
        key = dwd.region_for_name(self.pollen, name) if name else None
        self.pollen_found = key
        if key and self.state.get("auto_region") != key:
            self.state["auto_region"] = key
            watch.save_state(self.state)
        self.update_pollen()

    def region(self):
        if self.cfg["region"] != "auto":
            return self.cfg["region"]
        return self.pollen_found or self.state.get("auto_region")

    def update_pollen(self):
        ui.clear(self.pollen_box)
        if isinstance(self.pollen, Exception):
            self.pollen_box.append(Adw.StatusPage(
                icon_name="network-offline-symbolic", title=_("Could not load the pollen "
                                                              "forecast"),
                description=_("Is the phone online?"), vexpand=True))
            return
        if self.pollen is None:
            self.pollen_box.append(Adw.Spinner(halign=Gtk.Align.CENTER, width_request=32,
                                               height_request=32, margin_top=48))
            return
        regions = dwd.regions(self.pollen)
        key = self.region()
        name = next((f"{r[1]} ({r[2]})" if r[2] else r[1] for r in regions if r[0] == key), "")
        forecast = Adw.PreferencesGroup(title=_("Pollen"),
                                        description=GLib.markup_escape_text(name))
        days, values = dwd.pollen(self.pollen, key) if key else ([], {})
        if not key:
            forecast.add(self.status_row(_("Choose a region below"), "find-location-symbolic"))
        elif not days:
            forecast.add(self.status_row(_("No forecast at the moment"), "dialog-information-"
                                                                          "symbolic"))
        else:
            forecast.add(self.day_row(days))
            for t in dwd.POLLEN_TYPES:
                forecast.add(self.pollen_row(t, values[t]))
        self.pollen_box.append(forecast)
        self.pollen_box.append(self.region_group(regions))
        self.pollen_box.append(self.alert_group())
        self.pollen_box.append(Gtk.Label(label=_("Pollen hazard index of the Deutscher "
                                                 "Wetterdienst, issued daily at 11 o'clock"),
                                          wrap=True, css_classes=["caption", "dim-label"]))

    def badges(self, labels):
        box = Gtk.Box(spacing=4, homogeneous=True, valign=Gtk.Align.CENTER)
        for text, classes in labels:
            box.append(Gtk.Label(label=text, width_request=66, css_classes=classes))
        return box

    def day_row(self, days):
        today = date.today()
        names = []
        for d in days:
            if d == today:
                names.append(_("Today"))
            elif d == today + timedelta(days=1):
                names.append(_("Tomorrow"))
            else:
                names.append(d.strftime("%a"))
        row = Adw.ActionRow(activatable=False)
        row.add_suffix(self.badges([(n, ["caption-heading", "dim-label"]) for n in names]))
        return row

    def pollen_row(self, t, values):
        row = Adw.ActionRow(title=watch.pollen_name(t))
        labels = []
        for v in values:
            cls = dwd.pollen_class(v)
            labels.append(("–" if v is None else watch.level_name(cls),
                           ["pollen-badge", "pollen-" + cls, "caption"]))
        row.add_suffix(self.badges(labels))
        return row

    def region_group(self, regions):
        group = Adw.PreferencesGroup()
        names = [_("Automatic")] + [f"{n} ({s})" if s else n for _k, n, s in regions]
        combo = Adw.ComboRow(title=_("Region"), model=Gtk.StringList.new(names),
                             enable_search=True)
        keys = ["auto"] + [k for k, _n, _s in regions]
        combo.set_selected(keys.index(self.cfg["region"]) if self.cfg["region"] in keys else 0)
        if self.cfg["region"] == "auto":
            combo.set_subtitle(_("From the place shown") if self.region()
                               else _("Not found for this place"))

        def changed(row, _p):
            self.cfg["region"] = keys[row.get_selected()]
            watch.save_config(self.cfg)
            GLib.idle_add(lambda: (self.update_pollen(), self.find_region()) and False)

        combo.connect("notify::selected", changed)
        group.add(combo)
        return group

    def alert_group(self):
        alert = self.cfg["pollen_alert"]
        group = Adw.PreferencesGroup(title=_("Pollen Alert"),
                                     description=_("A notification in the morning when one of "
                                                   "your pollen is expected"))
        on = Adw.SwitchRow(title=_("Pollen Alert"), active=alert["on"])
        group.add(on)
        level = Adw.ComboRow(title=_("Level"),
                             model=Gtk.StringList.new([f() for _k, f in ALERT_CHOICES]))
        keys = [k for k, _f in ALERT_CHOICES]
        level.set_selected(keys.index(alert["level"]))
        group.add(level)
        types = Adw.ExpanderRow(title=_("Pollen Types"))
        chosen = ", ".join(watch.pollen_name(t) for t in alert["types"])
        types.set_subtitle(chosen or _("None chosen"))
        for t in dwd.POLLEN_TYPES:
            check = Gtk.CheckButton(active=t in alert["types"], valign=Gtk.Align.CENTER)
            row = Adw.ActionRow(title=watch.pollen_name(t), activatable_widget=check)
            row.add_prefix(check)
            check.connect("toggled", lambda c, t=t: self.toggle_type(t, c.get_active(), types))
            types.add_row(row)
        group.add(types)
        for widget in (level, types):
            widget.set_sensitive(alert["on"])

        def switched(row, _p):
            alert["on"] = row.get_active()
            level.set_sensitive(alert["on"])
            types.set_sensitive(alert["on"])
            watch.save_config(self.cfg)

        def level_changed(row, _p):
            alert["level"] = keys[row.get_selected()]
            watch.save_config(self.cfg)

        on.connect("notify::active", switched)
        level.connect("notify::selected", level_changed)
        return group

    def toggle_type(self, t, active, expander):
        types = self.cfg["pollen_alert"]["types"]
        if active and t not in types:
            types.append(t)
        elif not active and t in types:
            types.remove(t)
        types.sort(key=dwd.POLLEN_TYPES.index)
        watch.save_config(self.cfg)
        expander.set_subtitle(", ".join(watch.pollen_name(x) for x in types) or _("None chosen"))

    # --- the rest ---

    def refresh(self):
        self.load_radar()
        self.load_pollen()
        if self.position:
            self.load_alerts()

    def on_timer(self):
        self.refresh()
        return True

    def on_close(self, _window):
        GLib.source_remove(self.timer)
        if self.playing:
            GLib.source_remove(self.playing)
            self.playing = 0
        return False

    def show_about(self):
        about = Adw.AboutDialog(application_name=_("Weather Radar"), application_icon=APP_ID,
                                version=VERSION, developer_name="misc-de",
                                license_type=Gtk.License.MIT_X11,
                                website="https://github.com/misc-de/WeatherRadar",
                                comments=_("Rain radar with forecast, weather warnings and "
                                           "pollen for Germany"))
        about.add_legal_section(_("Radar, Warnings and Pollen"),
                                "Datenbasis: Deutscher Wetterdienst", Gtk.License.CUSTOM,
                                _("Open data of the DWD; warnings through Bright Sky"))
        about.add_legal_section(_("Map"), BASEMAP_LICENSE.format(year=date.today().year),
                                Gtk.License.CUSTOM, "basemap.de")
        about.add_legal_section(_("Place Search"), "Open-Meteo, GeoNames",
                                Gtk.License.CUSTOM, "CC BY 4.0")
        about.present(self)
        return about


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        GLib.set_application_name(_("Weather Radar"))

    def do_startup(self):
        Adw.Application.do_startup(self)
        css = Gtk.CssProvider()
        css.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def do_activate(self):
        win = self.get_active_window() or Window(self)
        win.present()


def main(argv=None):
    argv = list(sys.argv if argv is None else argv)
    if "--pollen-check" in argv[1:]:
        return watch.main()
    return App().run(argv[:1])
