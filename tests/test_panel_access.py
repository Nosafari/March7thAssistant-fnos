import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
PANEL = ROOT / 'app/panel'
sys.path.insert(0, str(PANEL))
import panel
import panel_access as access


class PanelTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        for k, v in dict(DATA=self.data, PASSWORD_FILE=self.data/'panel_password', PASSWORD='').items():
            self.addCleanup(setattr, panel, k, getattr(panel, k))
            setattr(panel, k, v)

    def test_wizard_and_migration(self):
        schedule = self.data / 'schedule.json'
        schedule.write_bytes(b'untouched')
        for password in ['密码测试123456', 'another-password']:
            env = dict(os.environ, TRIM_PKGVAR=str(self.data), wizard_panel_password=password, wizard_mirror='global')
            subprocess.run([sys.executable, '-B', str(PANEL/'panel_access.py')], env=env, check=True)
        self.assertEqual(panel.current_password(), '密码测试123456')
        self.assertNotIn('initial_password.txt', panel.login_page())
        self.assertEqual(json.loads((self.data/'settings.json').read_text())['mirror'], 'global')
        self.assertEqual(schedule.read_bytes(), b'untouched')

    def test_network_opt_in(self):
        config = self.data / 'network.json'
        self.assertEqual(panel.network_policy(), {'allow_lan': True, 'allow_ipv6': False})
        for raw in ('{}', '{"allow_lan":true}', '{"allow_ipv6":"true"}', '{"allow_ipv6":1}', '{'):
            config.write_text(raw)
            self.assertFalse(panel.network_policy()['allow_ipv6'])
        config.write_text('{"allow_lan":true}')
        for value in ('true', 1, None):
            with self.assertRaises(ValueError):
                panel.save_network({'allow_ipv6':value})
        panel.save_network({'allow_ipv6':True})
        self.assertTrue(panel.network_policy()['allow_ipv6'])
        panel.save_network({'allow_lan':False})
        with self.assertRaises(ValueError):
            panel.save_network({'allow_ipv6':True})
        panel.save_network({'allow_lan':True})
        self.assertFalse(panel.network_policy()['allow_ipv6'])

    def test_install_port(self):
        env = dict(os.environ, TRIM_PKGVAR=str(self.data), wizard_panel_password='')
        args = [sys.executable, '-B', str(PANEL/'panel_access.py')]
        for port in ('18089', '', '1023', '65536', 'abc'):
            p = subprocess.run(args, env=dict(env, wizard_panel_port=port), capture_output=True)
            self.assertEqual(p.returncode == 0, port in ('18089', ''))
            self.assertEqual((self.data/'panel_port').read_text().strip(), '18089')
        ui = json.loads((ROOT/'app/ui/config').read_text(encoding='utf-8'))
        self.assertEqual(ui['.url']['com.m7a.fnos.Application']['port'], '${wizard_panel_port}')
        self.assertIn('service_port          = ${wizard_panel_port}', (ROOT/'manifest').read_text(encoding='utf-8'))

    def test_login(self):
        panel.ensure_initial_password()
        old = panel.current_password()
        self.assertTrue(access.initial_active(self.data))
        server = panel.ThreadingHTTPServer(('127.0.0.1', 0), panel.Handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        def req(url, body=None, cookie=''):
            conn = http.client.HTTPConnection(*server.server_address, timeout=3)
            conn.request('POST' if body else 'GET', url, body, {'Cookie': cookie})
            r = conn.getresponse()
            result = r.status, r.read().decode(), r.getheader('Set-Cookie')
            conn.close()
            return result
        self.assertEqual(req('/api/settings')[0], 401)
        page = req('/login')[1]
        self.assertIn('initial_password.txt', page)
        self.assertIn(str(self.data), page)
        self.assertNotIn(old, page)
        self.assertEqual(req('/login', urlencode({'password':'bad'}))[0], 401)
        cookie = req('/login', urlencode({'password':old}))[2].split(';')[0]
        self.assertEqual(req('/',cookie=cookie)[0], 200)
        for body in ('{}', '{', '[]', '{"dry_run":false}'):
            with patch.object(panel, 'uninstall_all', return_value={'dry_run': True}) as uninstall:
                status, result, _ = req('/api/uninstall',body,cookie)
                self.assertEqual(status, 200)
                uninstall.assert_called_once_with(dry_run=True)
        for new, status in [('',400), ('short',400), ('测试密码123456',200)]:
            self.assertEqual(req('/api/settings/password',json.dumps(dict(old=old,new=new)),cookie)[0], status)
        self.assertNotIn('initial_password.txt',req('/login')[1])
        self.assertEqual(req('/api/settings',cookie=cookie)[0],401)
        self.assertTrue(req('/login',urlencode({'password':new}))[2])

    def test_account_backup(self):
        for k, v in dict(CONFIG=self.data/'config.yaml', LOGS=self.data/'logs').items():
            self.addCleanup(setattr, panel, k, getattr(panel, k))
            setattr(panel, k, v)
        (self.data/'accounts').mkdir()
        (self.data/'accounts/profile').write_bytes(b'fixture')
        ok, dest = panel.backup_data()
        self.assertTrue(ok)
        self.assertEqual((Path(dest)/'accounts/profile').read_bytes(), b'fixture')

    def test_source_swap_and_rollback(self):
        live, incoming = self.data/'src', self.data/'new'
        self.addCleanup(setattr, panel, 'SRC', panel.SRC)
        panel.SRC = live
        for item in (live/'.venv/bin/python', live/'3rdparty/WebBrowser/chrome', incoming/'assets/config/config.example.yaml'):
            item.parent.mkdir(parents=True)
            item.write_bytes(b'ok')
        (incoming/'3rdparty').write_bytes(b'bad layout')
        with self.assertRaises(OSError):
            panel.switch_source(incoming)
        self.assertEqual((live/'.venv/bin/python').read_bytes(), b'ok')
        (incoming/'3rdparty').rename(incoming/'example')
        panel.switch_source(incoming)
        for rel in ('.venv/bin/python','3rdparty/WebBrowser/chrome','assets/config/config.example.yaml'):
            self.assertEqual((live/rel).read_bytes(), b'ok')

    def test_store(self):
        manifest = dict(s.split('=',1) for s in (ROOT/'manifest').read_text(encoding='utf-8').splitlines() if '=' in s)
        manifest = {k.strip():v.strip() for k,v in manifest.items()}
        self.assertEqual(manifest['version'], panel.panel_version())
        first, *_, last = manifest['desc'].split('<br>')
        self.assertIn('非官方社区移植版',first)
        self.assertIn('https://github.com/moesnow/March7thAssistant',first)
        self.assertIn('https://github.com/Nosafari/March7thAssistant-fnos',last)
        self.assertTrue(last.endswith('遵循原项目GPL3.0协议开源，对于飞牛版前端的相关问题请联系本端作者，谢谢'))
