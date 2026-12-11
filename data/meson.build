install_data(app_id + '.desktop', install_dir: get_option('datadir') / 'applications')
install_data(app_id + '.metainfo.xml', install_dir: get_option('datadir') / 'metainfo')
install_data('icons' / app_id + '.svg',
             install_dir: get_option('datadir') / 'icons/hicolor/scalable/apps')
install_data('icons' / app_id + '-symbolic.svg',
             install_dir: get_option('datadir') / 'icons/hicolor/symbolic/apps')

# The check in the background: a user timer, on in every session; its service does nothing until
# the app saved its settings (ConditionPathExists)
userunitdir = get_option('prefix') / 'lib/systemd/user'
configure_file(
  input: 'weather-radar-de-pollen.service.in',
  output: 'weather-radar-de-pollen.service',
  configuration: conf,
  install: true,
  install_dir: userunitdir,
)
install_data('weather-radar-de-pollen.timer', install_dir: userunitdir)
install_symlink('weather-radar-de-pollen.timer',
                pointing_to: '..' / 'weather-radar-de-pollen.timer',
                install_dir: userunitdir / 'timers.target.wants')

desktop_file_validate = find_program('desktop-file-validate', required: false)
if desktop_file_validate.found()
  test('desktop file', desktop_file_validate, args: [files(app_id + '.desktop')])
endif
appstreamcli = find_program('appstreamcli', required: false)
if appstreamcli.found()
  test('metainfo', appstreamcli,
       args: ['validate', '--no-net', '--explain', files(app_id + '.metainfo.xml')])
endif
