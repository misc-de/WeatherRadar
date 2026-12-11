"""The open data of the Deutscher Wetterdienst the Weather Radar app shows: the precipitation
radar with its forecast (GeoServer WMS), the pollen forecast (pollen hazard index, JSON) and its
regions (WFS), and the weather warnings of a point (Bright Sky, from the DWD's warnings).
Source note: "Datenbasis: Deutscher Wetterdienst".
"""

import math
import re
import struct
import zlib
from datetime import date, datetime, timedelta, timezone

import geo

WMS = "https://maps.dwd.de/geoserver/dwd/wms"
WFS = "https://maps.dwd.de/geoserver/dwd/ows"
# Radar composite and its nowcast (RV product, 1 km, every 5 minutes, about two hours ahead)
RADAR_LAYER = "dwd:Niederschlagsradar"
POLLEN = "https://opendata.dwd.de/climate_environment/health/alerts/s31fg.json"
POLLEN_AREAS = "dwd:Pollenfluggebiete"

# The radar picture: all of the composite in Web Mercator, as the map is drawn
NORTH, WEST, SOUTH, EAST = 56.2, 1.6, 45.3, 19.2
RADAR_WIDTH = 800
STEP = timedelta(minutes=10)
PAST, AHEAD = 6, 11  # frames before and after now: an hour back, 110 minutes ahead

# The colors of the DWD's radar style, from 0.1 mm/h up; everything else in its picture (gray
# where there is no data, the purple line around what the radars see, the colors blended into
# it at the edge) is made transparent. Asked as an 8-bit palette PNG, a color is one entry.
RAIN_COLORS = {"33ffff", "1acc9a", "019934", "4db31b", "99cc01", "cce601", "ffff01", "ffc401",
               "ff8901", "ff4501", "fe0000", "e5004c", "cc0098", "6600cb", "0000fe"}

POLLEN_TYPES = ("Hasel", "Erle", "Esche", "Birke", "Graeser", "Roggen", "Beifuss", "Ambrosia")
# The index as the DWD gives it ("0" none … "3" high, "-1" none given) as a number
POLLEN_VALUES = {"0": 0.0, "0-1": 0.5, "1": 1.0, "1-2": 1.5, "2": 2.0, "2-3": 2.5, "3": 3.0}


def mercator(lat, lon):
    r = 6378137.0
    return (r * math.radians(lon),
            r * math.log(math.tan(math.pi / 4 + math.radians(lat) / 2)))


def radar_size():
    x0, y0 = mercator(SOUTH, WEST)
    x1, y1 = mercator(NORTH, EAST)
    return RADAR_WIDTH, round(RADAR_WIDTH * (y1 - y0) / (x1 - x0))


def radar_frames(now=None):
    """The times of the frames: every ten minutes from an hour back to almost two hours ahead,
    around the last full five minutes (the composite's own rhythm)."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    base = now.replace(second=0, microsecond=0) - timedelta(minutes=now.minute % 5)
    return [base + k * STEP for k in range(-PAST, AHEAD + 1)]


def radar_params(t):
    width, height = radar_size()
    x0, y0 = mercator(SOUTH, WEST)
    x1, y1 = mercator(NORTH, EAST)
    return {
        "service": "WMS", "version": "1.3.0", "request": "GetMap", "layers": RADAR_LAYER,
        "styles": "", "crs": "EPSG:3857", "bbox": f"{x0:.0f},{y0:.0f},{x1:.0f},{y1:.0f}",
        "width": width, "height": height, "format": "image/png8", "transparent": "true",
        "time": t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:00.000Z")}


def chunks(data):
    """(type, body) of every chunk of a PNG."""
    pos = 8
    while pos + 12 <= len(data):
        (n,) = struct.unpack(">I", data[pos:pos + 4])
        yield data[pos + 4:pos + 8], data[pos + 8:pos + 8 + n]
        pos += 12 + n


def chunk(kind, body):
    return struct.pack(">I", len(body)) + kind + body + \
        struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)


def rain_only(data):
    """The palette PNG with only the rain colors left visible: its transparency (tRNS) is
    written anew, the pixels stay as they are."""
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise geo.FetchError("radar: not a PNG")
    parts = list(chunks(data))
    palette = next((body for kind, body in parts if kind == b"PLTE"), None)
    if palette is None:
        raise geo.FetchError("radar: no palette")
    alpha = bytes(255 if palette[i:i + 3].hex() in RAIN_COLORS else 0
                  for i in range(0, len(palette) - 2, 3))
    out = [data[:8]]
    for kind, body in parts:
        if kind == b"tRNS":
            continue
        out.append(chunk(kind, body))
        if kind == b"PLTE":
            out.append(chunk(b"tRNS", alpha))
    return b"".join(out)


def radar_frame(t):
    """The PNG of one frame, transparent where it is dry."""
    return rain_only(geo.fetch(WMS, radar_params(t), timeout=30))


# --- pollen -----------------------------------------------------------------------------------

def pollen_data():
    data = geo.fetch_json(POLLEN)
    if not isinstance(data, dict) or not isinstance(data.get("content"), list):
        raise geo.FetchError("pollen: unexpected answer")
    return data


def region_key(item):
    return f"{item.get('region_id')}/{item.get('partregion_id')}"


def regions(data):
    """(key, name, state) of every region, in the DWD's order. Name is the part of the state
    where the state is split, else the state."""
    out = []
    for item in data["content"]:
        part = item.get("partregion_name") or ""
        state = item.get("region_name") or ""
        if item.get("partregion_id") in (-1, None) or not part:
            out.append((region_key(item), state, ""))
        else:
            out.append((region_key(item), part, state))
    return out


def _normal(name):
    return re.sub(r"[^a-z0-9]", "", str(name).lower().replace("ä", "a").replace("ö", "o")
                  .replace("ü", "u").replace("ß", "ss"))


def region_for_name(data, name):
    """The key of the region the DWD's area map calls name, or None."""
    want = _normal(name)
    for key, rname, _state in regions(data):
        if _normal(rname) == want:
            return key
    return None


def pollen_area(lat, lon):
    """The name of the pollen region a point lies in, from the DWD's map of the regions; None
    outside them."""
    lat, lon = geo.rounded(lat, lon)
    data = geo.fetch_json(WFS, {
        "service": "WFS", "version": "2.0.0", "request": "GetFeature",
        "typeNames": POLLEN_AREAS, "outputFormat": "application/json",
        "propertyName": "GEN", "srsName": "EPSG:4326",
        # EPSG:4326 in WFS 2.0: latitude first
        "CQL_FILTER": f"INTERSECTS(THE_GEOM,POINT({lat} {lon}))"})
    for feature in (data.get("features") or []) if isinstance(data, dict) else []:
        name = (feature.get("properties") or {}).get("GEN")
        if name:
            return str(name)
    return None


def issue_date(data):
    """The day the forecast was issued on ("today" of the file): last_update, '2026-12-10 11:00
    Uhr'."""
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(data.get("last_update") or ""))
    if not m:
        raise geo.FetchError("pollen: no date")
    return date(int(m[1]), int(m[2]), int(m[3]))


def pollen_value(text):
    return POLLEN_VALUES.get(str(text).strip())


def pollen(data, key, today=None):
    """The forecast of a region from today on: (days, {type: [value or None per day]}) with up
    to three days. The file names its days relative to when it was issued (11:00): before the
    new one comes, its "tomorrow" is today."""
    today = today or date.today()
    item = next((i for i in data["content"] if region_key(i) == key), None)
    if item is None:
        return [], {}
    issued = issue_date(data)
    fields = {issued: "today", issued + timedelta(days=1): "tomorrow",
              issued + timedelta(days=2): "dayafter_to"}
    days = [d for d in (today + timedelta(days=i) for i in range(3)) if d in fields]
    values = {}
    for t in POLLEN_TYPES:
        given = (item.get("Pollen") or {}).get(t) or {}
        values[t] = [pollen_value(given.get(fields[d], "-1")) for d in days]
    # A day without any value (the day after tomorrow only comes on Fridays) is left out
    keep = [i for i in range(len(days)) if any(v[i] is not None for v in values.values())]
    return [days[i] for i in keep], {t: [v[i] for i in keep] for t, v in values.items()}


def pollen_class(value):
    """none, low, medium or high, for the colors and words of the app."""
    if value is None or value < 1:
        return "none"
    if value < 2:
        return "low"
    if value < 2.5:
        return "medium"
    return "high"


# --- weather warnings -------------------------------------------------------------------------

SEVERITY_ORDER = {"extreme": 4, "severe": 3, "moderate": 2, "minor": 1}


def alerts(lat, lon, lang="en", now=None):
    """The DWD's warnings in force or coming for a point (its municipality), most severe first:
    (cell name, [dicts with headline, event, severity, onset, expires, description,
    instruction]). Texts in German for German, else in English (the DWD has no other)."""
    lat, lon = geo.rounded(lat, lon)
    data = geo.fetch_json(geo.BRIGHTSKY_ALERTS, {"lat": lat, "lon": lon})
    suffix = "de" if lang == "de" else "en"
    now = now or datetime.now(timezone.utc)
    out = []
    for a in data.get("alerts") or []:
        expires = geo.parse_time(a.get("expires"))
        if expires and expires < now:
            continue
        out.append({
            "headline": a.get(f"headline_{suffix}") or a.get("headline_de") or "",
            "event": a.get(f"event_{suffix}") or a.get("event_de") or "",
            "severity": str(a.get("severity") or "minor").lower(),
            "onset": geo.parse_time(a.get("onset") or a.get("effective")), "expires": expires,
            "description": a.get(f"description_{suffix}") or a.get("description_de") or "",
            "instruction": a.get(f"instruction_{suffix}") or a.get("instruction_de") or "",
        })
    out.sort(key=lambda a: (-SEVERITY_ORDER.get(a["severity"], 0),
                            a["onset"] or datetime.min.replace(tzinfo=timezone.utc)))
    name = ((data.get("location") or {}).get("name") or "")
    return name, out

