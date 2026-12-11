project('weather-radar-de',
  version: '0.1',
  meson_version: '>= 0.64.0',
  license: 'MIT',
)

i18n = import('i18n')

app_id = 'de.cais.WeatherRadar'
prefix = get_option('prefix')
pkgdatadir = prefix / get_option('datadir') / meson.project_name()

conf = configuration_data()
conf.set('PKGDATADIR', pkgdatadir)
conf.set('LOCALEDIR', prefix / get_option('localedir'))
conf.set('DOMAIN', meson.project_name())
conf.set('BINDIR', prefix / get_option('bindir'))

configure_file(
  input: meson.project_name() + '.in',
  output: meson.project_name(),
  configuration: conf,
  install: true,
  install_dir: get_option('bindir'),
  install_mode: 'rwxr-xr-x',
)

install_data(
  'src/dwd.py',
  'src/geo.py',
  'src/pollen_watch.py',
  'src/ui.py',
  'src/weather_app.py',
  install_dir: pkgdatadir,
)

subdir('data')
subdir('po')

pytest = find_program('pytest', required: false)
if pytest.found()
  test('pytest', pytest, args: ['-q', meson.project_source_root() / 'tests'],
       workdir: meson.project_source_root(), timeout: 600)
endif
