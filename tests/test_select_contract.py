#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HTTP contract for POST/GET /api/values (issue #4: select value types)."""

import http.client
import json
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import urlencode

import yaml

ROOT = Path(__file__).resolve().parents[1]
PANEL = ROOT / 'app/panel'
sys.path.insert(0, str(PANEL))
import panel


class SelectContractTest(unittest.TestCase):
    PASSWORD = 'select-contract-pass-123'
    BASE_CONFIG = (
        'refresh_hour: 4\n'
        'browser_scale_factor: 1.0\n'
        'ui_theme: "auto"\n'
        'instance_team_number: "1"\n'
        'after_finish: "None"\n'
        'log_level: "INFO"\n'
        'update_download_proxy: ""\n'
        'script_path: ""\n'
        'borrow_friends: []\n'
    )

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.config = self.data / 'config.yaml'
        self.config.write_text(self.BASE_CONFIG, encoding='utf-8')
        (self.data / 'logs').mkdir()
        shutil.copyfile(PANEL / 'schema.json', self.data / 'schema.json')
        (self.data / 'panel_password').write_text(self.PASSWORD, encoding='utf-8')

        for key, value in {
            'DATA': self.data,
            'CONFIG': self.config,
            'LOGS': self.data / 'logs',
            'PASSWORD_FILE': self.data / 'panel_password',
            'PASSWORD': '',
            'SCHEMA_RUNTIME': self.data / 'schema.json',
            'SCHEMA_FILE': self.data / 'schema.json',
            '_schema_cache': None,
        }.items():
            self.addCleanup(setattr, panel, key, getattr(panel, key))
            setattr(panel, key, value)

        self.server = panel.ThreadingHTTPServer(('127.0.0.1', 0), panel.Handler)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.cookie = self._login()

    def _request(self, method, path, body=None, content_type=None, cookie=''):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        headers = {}
        if cookie:
            headers['Cookie'] = cookie
        if content_type:
            headers['Content-Type'] = content_type
        try:
            if isinstance(body, str):
                body = body.encode('utf-8')
            conn.request(method, path, body, headers)
            response = conn.getresponse()
            return response.status, response.read().decode('utf-8'), response.getheader('Set-Cookie') or ''
        finally:
            conn.close()

    def _login(self):
        status, _body, set_cookie = self._request(
            'POST', '/login', urlencode({'password': self.PASSWORD}),
            'application/x-www-form-urlencoded')
        self.assertEqual(status, 302)
        cookie = set_cookie.split(';', 1)[0]
        self.assertTrue(cookie.startswith('m7a_session='))
        return cookie

    def _post_values(self, values):
        return self._request(
            'POST', '/api/values', json.dumps({'values': values}, ensure_ascii=False),
            'application/json', self.cookie)[:2]

    def _post_raw(self, body):
        return self._request(
            'POST', '/api/values', body, 'application/json', self.cookie)[:2]

    def _get_values(self):
        status, body, _cookie = self._request('GET', '/api/values', cookie=self.cookie)
        self.assertEqual(status, 200, body)
        return json.loads(body)

    def _yaml(self):
        return yaml.safe_load(self.config.read_text(encoding='utf-8'))

    def _assert_typed(self, key, expected, expected_type):
        data = self._yaml()
        self.assertIn(key, data)
        self.assertEqual(data[key], expected)
        self.assertIs(type(data[key]), expected_type)

        values = self._get_values()
        self.assertIn(key, values)
        self.assertEqual(values[key], expected)
        self.assertIs(type(values[key]), expected_type)

    # ---- numeric selects -------------------------------------------------

    def test_numeric_select_accepts_dropdown_string(self):
        status, body = self._post_values({'refresh_hour': '5'})
        self.assertEqual(status, 200, body)
        self._assert_typed('refresh_hour', 5, int)
        # The regression symptom: integer comparison against the saved value.
        self.assertTrue(4 < self._get_values()['refresh_hour'])

    def test_numeric_select_accepts_json_number(self):
        status, body = self._post_values({'refresh_hour': 7})
        self.assertEqual(status, 200, body)
        self._assert_typed('refresh_hour', 7, int)

    def test_float_select_accepts_dropdown_string(self):
        status, body = self._post_values({'browser_scale_factor': '0.5'})
        self.assertEqual(status, 200, body)
        self._assert_typed('browser_scale_factor', 0.5, float)

    def test_existing_quoted_numeric_is_read_typed_and_resaved_as_int(self):
        text = self.config.read_text(encoding='utf-8').replace(
            'refresh_hour: 4\n', 'refresh_hour: "5"\n')
        self.config.write_text(text, encoding='utf-8')
        values = self._get_values()
        self.assertEqual(values['refresh_hour'], 5)
        self.assertIs(type(values['refresh_hour']), int)

        status, body = self._post_values({'refresh_hour': '5'})
        self.assertEqual(status, 200, body)
        self._assert_typed('refresh_hour', 5, int)

    # ---- string selects and remarks -------------------------------------

    def test_string_select_keeps_string_value(self):
        status, body = self._post_values({'ui_theme': 'dark'})
        self.assertEqual(status, 200, body)
        self._assert_typed('ui_theme', 'dark', str)

    def test_string_select_does_not_coerce_numeric_looking_value(self):
        status, body = self._post_values({'instance_team_number': '2'})
        self.assertEqual(status, 200, body)
        self._assert_typed('instance_team_number', '2', str)

    def test_string_select_keeps_special_literal_string(self):
        status, body = self._post_values({'after_finish': 'None'})
        self.assertEqual(status, 200, body)
        self._assert_typed('after_finish', 'None', str)

    def test_remark_text_round_trips_as_string(self):
        remark = '备注：只走内网代理 #3001'
        status, body = self._post_values({'update_download_proxy': remark})
        self.assertEqual(status, 200, body)
        self._assert_typed('update_download_proxy', remark, str)

    def test_friend_remark_round_trips(self):
        friends = [['三月七', '备注：好友']]
        status, body = self._post_values({'borrow_friends': friends})
        self.assertEqual(status, 200, body)
        self._assert_typed('borrow_friends', friends, list)

    # ---- invalid values -------------------------------------------------

    def test_invalid_values_rejected_without_writing_config(self):
        cases = [
            ('refresh_hour', 'abc'),
            ('refresh_hour', ''),
            ('refresh_hour', '99'),
            ('refresh_hour', '5.5'),
            ('refresh_hour', None),
            ('refresh_hour', True),
            ('refresh_hour', ['5']),
            ('browser_scale_factor', 'abc'),
            ('ui_theme', 'neon'),
            ('ui_theme', None),
            ('instance_team_number', '9'),
        ]
        for key, value in cases:
            with self.subTest(key=key, value=value):
                before_text = self.config.read_text(encoding='utf-8')
                before_values = self._get_values()
                status, body = self._post_values({key: value})
                self.assertEqual(status, 400, '%s=%r -> %s %s' % (key, value, status, body))
                self.assertEqual(self.config.read_text(encoding='utf-8'), before_text)
                self.assertEqual(self._get_values()[key], before_values[key])

    def test_malformed_json_rejected_without_writing_config(self):
        before_text = self.config.read_text(encoding='utf-8')
        status, _body = self._post_raw('{')
        self.assertEqual(status, 400)
        self.assertEqual(self.config.read_text(encoding='utf-8'), before_text)


if __name__ == '__main__':
    unittest.main()
