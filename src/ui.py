"""Window parts: work in a thread, rows that wrap, times, the place search.

Texts come from the translation domain the app set with gettext.textdomain().
"""

import gettext
import threading
from datetime import datetime

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

import geo  # noqa: E402


def _(text):
    return gettext.gettext(text)


def run_async(func, done, *args):
    """func(*args) in a thread, then done(result, error) in the main loop."""
    def work():
        try:
            result, error = func(*args), None
        except Exception as e:  # handed to done, which says it in the window
            result, error = None, e
        GLib.idle_add(lambda: done(result, error) and False)
    threading.Thread(target=work, daemon=True).start()


def wrap_row(row):
    row.set_title_lines(0)
    row.set_subtitle_lines(0)
    return row


def clear(box):
    child = box.get_first_child()
    while child:
        nxt = child.get_next_sibling()
        box.remove(child)
        child = nxt


def format_time(t, now=None):
    """An aware datetime in the phone's time zone: only the time for today, else with the date."""
    if not t:
        return ""
    local = t.astimezone()
    now = (now or datetime.now()).astimezone()
    if local.date() == now.date():
        return local.strftime("%H:%M")
    # Translators: date and time, strftime format (%e day, %b month, %H:%M time)
    return local.strftime(_("%b %e, %H:%M")).replace("  ", " ")


class PlaceDialog(Adw.Dialog):
    """Search for a place in Germany by name; on_chosen(place) gets the one tapped. The first row
    is the phone's location, which calls here()."""

    def __init__(self, on_chosen, here):
        super().__init__(title=_("Choose Place"), content_width=360, content_height=560)
        self.on_chosen = on_chosen
        self.serial = 0
        self.pending = 0
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=6,
                      margin_bottom=12, margin_start=12, margin_end=12)
        herelist = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        row = Adw.ActionRow(title=_("Current Location"), activatable=True)
        row.add_prefix(Gtk.Image(icon_name="find-location-symbolic"))
        row.connect("activated", lambda _r: (here(), self.close()))
        herelist.append(row)
        box.append(herelist)
        self.entry = Gtk.SearchEntry(placeholder_text=_("Town or Municipality"))
        self.entry.connect("search-changed", self.on_search_changed)
        box.append(self.entry)
        self.status = Gtk.Label(wrap=True, css_classes=["dim-label"],
                                label=_("Places in Germany"))
        box.append(self.status)
        self.results = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE,
                                   css_classes=["boxed-list"], visible=False)
        scroll = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroll.set_child(self.results)
        box.append(scroll)
        view.set_content(box)
        self.set_child(view)
        self.set_focus(self.entry)

    def on_search_changed(self, _entry):
        self.serial += 1
        if self.pending:
            GLib.source_remove(self.pending)
        self.pending = GLib.timeout_add(400, self.search, self.serial)

    def search(self, serial):
        self.pending = 0
        text = self.entry.get_text().strip()
        if len(text) < 2:
            self.show_results([], None, serial)
            return False
        self.status.set_label(_("Searching…"))
        run_async(geo.search_places, lambda r, e: self.show_results(r, e, serial), text,
                  geo.ui_lang())
        return False

    def show_results(self, places, error, serial):
        if serial != self.serial:
            return  # the text changed since
        self.results.remove_all()
        if error:
            self.status.set_label(_("The search is not available. Is the phone online?"))
        elif not places and len(self.entry.get_text().strip()) >= 2:
            self.status.set_label(_("No place found"))
        else:
            self.status.set_label(_("Places in Germany"))
        for place in places or []:
            row = Adw.ActionRow(title=GLib.markup_escape_text(place["name"]),
                                subtitle=GLib.markup_escape_text(place["detail"]),
                                activatable=True)
            row.add_suffix(Gtk.Image(icon_name="list-add-symbolic"))
            row.connect("activated", lambda _r, p=place: self.choose(p))
            self.results.append(row)
        self.results.set_visible(bool(places))

    def choose(self, place):
        self.on_chosen(dict(place))
        self.close()
