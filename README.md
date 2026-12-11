# Weather Radar

The rain radar of the German Weather Service with its forecast on a map, the weather warnings of
your place and the pollen forecast with an alert in the morning. A GTK 4, libadwaita and
libshumate app for phones and desktops, for Germany.

- **Radar:** the DWD's precipitation radar (RV product, 1 km) from an hour back to almost two
  hours ahead in steps of 10 minutes, over the gray basemap.de map. One picture covers the whole
  composite, so panning and zooming fetch nothing; frames are fetched three at a time as 8-bit
  palette PNGs, and only the colors of the rain scale are kept.
- **Weather warnings:** for the place shown, from the DWD through Bright Sky, in German or
  English.
- **Pollen:** the DWD's pollen hazard index for today, tomorrow and, on Fridays, the day after,
  in the region found for the place (the DWD's map of the regions) or the one you choose. The
  pollen alert notifies once a morning when one of your pollen is expected at the level you
  chose (a systemd user timer every hour from 7 to 12 o'clock).
- **Place:** the current location (GeoClue) or a place found by name (Open-Meteo's geocoding of
  GeoNames).
- **Privacy:** no account, no key, no tracking. A position leaves the device rounded to two
  decimal places (about a kilometer).

If the [Warnings](https://github.com/misc-de/Warnings) app is installed, the warnings page links
to it; notifications of warnings are left to that app.

## Building

Needs Python 3, PyGObject, GTK 4, libadwaita, libshumate and GeoClue at run time, Meson and
gettext to build.

```
meson setup _build --prefix=/usr
meson compile -C _build
meson install -C _build
```

This installs `weather-radar-de`, its launcher `de.cais.WeatherRadar.desktop`, the AppStream
data, the translations and the user timer `weather-radar-de-pollen.timer` (on in every session;
its service does nothing until the app saved its settings).

`weather-radar-de --pollen-check` runs the pollen alert by hand.

## Tests

```
pytest tests
```

The tests reach neither the network nor the buses or display of the host: the services are fakes
of the test, D-Bus services run on a private dbus-daemon, and the window runs on a private
Broadway display (`gtk4-broadwayd`).

## Translations

German, Spanish, French, Italian, Dutch, Polish, Portuguese and Russian, in `po/`.

## License

MIT, see `LICENSE`. Radar, warnings and pollen: Datenbasis Deutscher Wetterdienst (open data);
map: © GeoBasis-DE / BKG, CC BY 4.0 (basemap.de); place search by Open-Meteo (GeoNames,
CC BY 4.0).
