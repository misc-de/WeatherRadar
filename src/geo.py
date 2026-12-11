"""Fetching from the open services, the place search, the phone's location, the saved files and
notifications.

No user-visible text here: each app says things in its own words and translation domain.
"""

import json
import os
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

USER_AGENT = "WeatherRadar/0.1 (+https://github.com/misc-de/WeatherRadar)"
TIMEOUT = 20

# Place search by name: Open-Meteo's geocoding (GeoNames, CC BY 4.0), no key, Germany only, as
# the warnings and the weather data cover only Germany
GEOCODING = "https://geocoding-api.open-meteo.com/v1/search"
# The DWD's weather warnings of a point: Bright Sky (DWD open data)
BRIGHTSKY_ALERTS = "https://api.brightsky.dev/alerts"

GEOCLUE = "org.freedesktop.GeoClue2"
CITY = 4  # geoclue's accuracy level asked for: about a kilometer is enough for radar and pollen


class FetchError(Exception):
    """A service could not be reached or answered with something unusable; status is the HTTP
    status of a refusal."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def fetch(url, params=None, timeout=TIMEOUT):
    """The body of a GET request, as bytes."""
    if params:
        url += "?" + urllib.parse.urlencode(params)
    try:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read()
    except urllib.error.HTTPError as e:
        raise FetchError(f"{url}: {e}", e.code) from e
    except (OSError, ValueError) as e:  # URLError and HTTPError are OSErrors
        raise FetchError(f"{url}: {e}") from e


def fetch_json(url, params=None, timeout=TIMEOUT):
    data = fetch(url, params, timeout)
    try:
        return json.loads(data)
    except ValueError as e:
        raise FetchError(f"{url}: {e}") from e


def ui_lang():
    """The two-letter language the texts of the services are wanted in, from the locale."""
    for var in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(var, "").split(":")[0]
        if value and value != "POSIX" and value != "C" and not value.startswith("C."):
            return value[:2].lower()
    return "en"


def parse_time(text):
    """An ISO time of a service as an aware datetime, or None."""
    if not text:
        return None
    try:
        t = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def rounded(lat, lon):
    """A position as it leaves the phone: two decimal places, about a kilometer."""
    return round(lat, 2), round(lon, 2)


# --- places -----------------------------------------------------------------------------------

def search_places(text, lang="en"):
    """Places in Germany whose name starts with text, as dicts with name, detail (district and
    state), lat and lon; nothing for less than two letters."""
    text = text.strip()
    if len(text) < 2:
        return []
    data = fetch_json(GEOCODING, {"name": text, "count": 10, "language": lang, "format": "json",
                                  "countryCode": "DE"})
    places = []
    for r in data.get("results") or []:
        try:
            lat, lon = float(r["latitude"]), float(r["longitude"])
        except (KeyError, TypeError, ValueError):
            continue
        detail = [r[k] for k in ("admin3", "admin1") if r.get(k) and r.get(k) != r.get("name")]
        places.append({"name": str(r.get("name") or ""), "detail": ", ".join(detail),
                       "lat": lat, "lon": lon})
    return places


# --- the phone's location ---------------------------------------------------------------------

def locate(desktop_id, timeout=30, bus=None, poll=0.5):
    """The phone's position from GeoClue as (lat, lon), or None when none comes in time or it is
    refused. Blocks: call it from a thread. Phosh asks the user the first time."""
    from gi.repository import Gio, GLib

    def call(path, iface, method, args=None, reply=None):
        return bus.call_sync(GEOCLUE, path, iface, method, args,
                             GLib.VariantType(reply) if reply else None,
                             Gio.DBusCallFlags.NONE, 10000, None)

    def prop(path, iface, name):
        return call(path, "org.freedesktop.DBus.Properties", "Get",
                    GLib.Variant("(ss)", (iface, name)), "(v)").unpack()[0]

    try:
        bus = bus or Gio.bus_get_sync(Gio.BusType.SYSTEM)
        client = call("/org/freedesktop/GeoClue2/Manager", GEOCLUE + ".Manager", "GetClient",
                      reply="(o)").unpack()[0]
    except GLib.Error:
        return None
    iface = GEOCLUE + ".Client"
    try:
        for name, value in (("DesktopId", GLib.Variant("s", desktop_id)),
                            ("RequestedAccuracyLevel", GLib.Variant("u", CITY))):
            call(client, "org.freedesktop.DBus.Properties", "Set",
                 GLib.Variant("(ssv)", (iface, name, value)))
        call(client, iface, "Start")
        end = time.monotonic() + timeout
        while True:
            loc = prop(client, iface, "Location")
            if loc and loc != "/":
                return (prop(loc, GEOCLUE + ".Location", "Latitude"),
                        prop(loc, GEOCLUE + ".Location", "Longitude"))
            if time.monotonic() >= end:
                return None
            time.sleep(poll)
    except GLib.Error:
        return None  # refused (Don't Allow), or geoclue went away
    finally:
        try:
            call(client, iface, "Stop")
        except GLib.Error:
            pass


# --- files ------------------------------------------------------------------------------------

def config_dir(app):
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / app


def state_dir(app):
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / app


def load(path, default):
    """A JSON file of the app, or default when it is missing or broken (then of default's type)."""
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default
    return data if isinstance(data, type(default)) else default


def save(path, data):
    """Writes a JSON file whole or not at all."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


# --- notifications ----------------------------------------------------------------------------

def notify(app_id, app_name, title, body, urgency=1, bus=None):
    """A notification from the app. Tapping it starts the app: Phosh opens the launcher named by
    desktop-entry, the process that sent it may be gone by then. True if it was shown."""
    from gi.repository import Gio, GLib
    hints = {"desktop-entry": GLib.Variant("s", app_id), "urgency": GLib.Variant("y", urgency)}
    try:
        bus = bus or Gio.bus_get_sync(Gio.BusType.SESSION)
        bus.call_sync("org.freedesktop.Notifications", "/org/freedesktop/Notifications",
                      "org.freedesktop.Notifications", "Notify",
                      GLib.Variant("(susssasa{sv}i)", (app_name, 0, app_id, title, body,
                                                       ["default", ""], hints, -1)),
                      GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, 5000, None)
    except GLib.Error:
        return False
    return True
