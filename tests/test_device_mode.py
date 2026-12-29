import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch, Mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app/panel'))
import panel
import device_mode


class DeviceRouting(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data = self.data = Path(tmp.name)
        src = data / 'src'
        for file in ('module/game/adb_transport.py', 'assets/touch_720/screens.json'):
            target = src / file
            target.parent.mkdir(parents=True)
            target.touch()
        self.choice = dict(mode='adb', serial='192.168.9.5:5555', client='cn')
        self.config = data / 'config.yaml'
        self.config.write_text('refresh_hour: 4 # clock\ncontrol_backend: null\n')
        self.schedule = data / 'schedule.json'
        self.schedule.write_text(json.dumps([dict(time=datetime.now().strftime('%H:%M'), task='power', enabled=True)]))
        self.original = self.schedule.read_bytes()
        def start(p):
            self.addCleanup(p.stop)
            return p.start()
        start(patch.multiple(panel, DATA=data, SRC=src, CONFIG=self.config, VENV=src/'.venv',
                             TASK_STATE=data/'task_state.json', SCHEDULE=self.schedule,
                             SCHEDULE_STATE=data/'schedule_state.json', _task_proc=None,
                             SETTINGS_FILE=data/'settings.json'))
        start(patch.object(panel, 'installed', return_value=True))
        start(patch.object(panel, 'process_alive', return_value=True))
        self.clean = start(patch.object(panel, 'cleanup_browser'))
        self.proc = start(patch.object(panel.subprocess, 'Popen', return_value=Mock(pid=99999)))
        self.pre = start(patch.object(panel.adb_device, 'preflight', return_value=dict(adb_path='/usr/bin/adb', adb_service_jar='/data/adb/service.jar')))

    def tearDown(self):
        self.assertEqual(self.schedule.read_bytes(), self.original)

    def test_cron_adb(self):
        panel.change_device(self.choice)
        panel.scheduler_tick()
        self.proc.assert_called_once()
        self.assertEqual(self.proc.call_args.args[0][1:], ['main.py','power','--after-finish','None'])
        self.assertEqual(self.proc.call_args.kwargs['env']['MARCH7TH_CLOUD_GAME_ENABLE'], 'false')
        self.assertEqual(self.pre.call_count, 2)
        cfg = yaml.safe_load(self.config.read_text())
        self.assertEqual((cfg['control_backend'], cfg['ui_profile'], cfg['adb_serial']), ('adb', 'touch_720',self.choice['serial']))
        self.assertEqual(cfg['adb_service_jar'], '/data/adb/service.jar')
        self.clean.assert_not_called()
        self.assertFalse(panel.start_task('main')[0])
        with self.assertRaises(ValueError):
            panel.change_device({'mode':'cloud'})

    def test_reject_and_cloud_restore(self):
        panel.change_device(self.choice)
        self.assertFalse(panel.start_task('divergent')[0])
        self.pre.side_effect = ValueError('offline')
        self.assertEqual(panel.start_task('daily'), (False, 'offline'))
        self.proc.assert_not_called()
        panel.change_device({'mode':'cloud'})
        self.assertFalse(panel.start_task('adb_check')[0])
        self.assertTrue(panel.start_task('daily')[0])
        self.assertEqual(yaml.safe_load(self.config.read_text())['control_backend'], 'cloud')
        self.clean.assert_called_once()

    def test_invalid_config_no_fallback(self):
        (self.data/'device.json').write_text('{')
        self.assertFalse(panel.start_task('daily')[0])
        self.proc.assert_not_called()

    def test_concurrent_start(self):
        with device_mode.exclusive(self.data):
            self.assertFalse(panel.start_task('main')[0])
        self.proc.assert_not_called()

    def test_failed_selection_preserves_device(self):
        panel.change_device(self.choice)
        self.pre.side_effect = ValueError('unauthorized')
        with self.assertRaises(ValueError):
            panel.change_device(dict(self.choice,serial='192.168.9.6:5555'))
        self.assertEqual(device_mode.load(self.data), self.choice)
