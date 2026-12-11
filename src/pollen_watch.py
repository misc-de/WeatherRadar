"""Weather Radar: the pollen alert in the morning, started by a user timer every hour from 7 to
12 o'clock; it notifies once a day when one of the chosen pollen is expected at the chosen level
or above. The region is the one chosen in the app, or the one the app found for the location
last (the check never looks up the location itself).
"""

import gettext
from datetime import date

import dwd
import geo

APP = "weather-radar-de"
APP_ID = "de.cais.WeatherRadar"

def _(text):
    return gettext.dgettext(APP, text)



# The thresholds of the alert, as index values of the DWD
ALERT_LEVELS = {"low": 1.0, "medium": 2.0, "high": 2.5}
DEFAULTS = {"place": None, "region": "auto",
            "pollen_alert": {"on": False, "types": [], "level": "medium"}}


def config_path():
    return geo.config_dir(APP) / "config.json"


def state_path():
    return geo.state_dir(APP) / "state.json"


def load_config():
    cfg = dict(DEFAULTS)
    cfg.update(geo.load(config_path(), {}))
    alert = dict(DEFAULTS["pollen_alert"])
    if isinstance(cfg.get("pollen_alert"), dict):
        alert.update(cfg["pollen_alert"])
    alert["types"] = [t for t in alert.get("types") or [] if t in dwd.POLLEN_TYPES]
    if alert.get("level") not in ALERT_LEVELS:
        alert["level"] = "medium"
    cfg["pollen_alert"] = alert
    if not isinstance(cfg.get("place"), dict) or not {"lat", "lon"} <= set(cfg["place"]):
        cfg["place"] = None
    if not isinstance(cfg.get("region"), str):
        cfg["region"] = "auto"
    return cfg


def save_config(cfg):
    geo.save(config_path(), cfg)


def load_state():
    return geo.load(state_path(), {})


def save_state(state):
    geo.save(state_path(), state)


def pollen_name(t):
    return {"Hasel": _("Hazel"), "Erle": _("Alder"), "Esche": _("Ash"), "Birke": _("Birch"),
            "Graeser": _("Grass"), "Roggen": _("Rye"), "Beifuss": _("Mugwort"),
            "Ambrosia": _("Ragweed")}.get(t, t)


def level_name(cls):
    return {"none": _("None"), "low": _("Low"), "medium": _("Medium"),
            "high": _("High")}.get(cls, cls)


def region(cfg, state):
    return state.get("auto_region") if cfg["region"] == "auto" else cfg["region"]


def due(cfg, state, today):
    """Whether today's alert is still to be looked at."""
    alert = cfg["pollen_alert"]
    return alert["on"] and alert["types"] and state.get("alerted") != today.isoformat()


def hits(cfg, days, values, today):
    """The chosen pollen at or above the alert level today: [(type, value)]."""
    if not days or days[0] != today:
        return []
    threshold = ALERT_LEVELS[cfg["pollen_alert"]["level"]]
    return [(t, values[t][0]) for t in cfg["pollen_alert"]["types"]
            if values.get(t) and values[t][0] is not None and values[t][0] >= threshold]


def check(today=None, notify=geo.notify):
    """One look; returns whether a notification went out."""
    today = today or date.today()
    cfg = load_config()
    state = load_state()
    key = region(cfg, state)
    if not due(cfg, state, today) or not key:
        return False
    try:
        data = dwd.pollen_data()
    except geo.FetchError:
        return False  # offline: the next hour
    days, values = dwd.pollen(data, key, today)
    if not days or days[0] != today:
        return False  # nothing for today in the file (yet)
    state["alerted"] = today.isoformat()
    save_state(state)
    found = hits(cfg, days, values, today)
    if not found:
        return False
    body = ", ".join(f"{pollen_name(t)}: {level_name(dwd.pollen_class(v))}" for t, v in found)
    return bool(notify(APP_ID, _("Weather Radar"), _("Pollen Today"), body, 1))


def main():
    check()
    return 0
