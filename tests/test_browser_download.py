#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""浏览器下载全流程测试：本地 HTTP 服务模拟镜像/官方源/断网/续传/校验/回退。"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
import urllib.error
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PANEL_DIR = ROOT / "app" / "panel"
if str(PANEL_DIR) not in sys.path:
    sys.path.insert(0, str(PANEL_DIR))

import browser_download as bd  # noqa: E402


def make_zip(entries):
    """entries: [(arcname, bytes, unix_mode)]"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data, mode in entries:
            info = zipfile.ZipInfo(name)
            info.external_attr = (mode & 0xFFFF) << 16
            zf.writestr(info, data)
    return buf.getvalue()


def fake_payloads(platform_dir):
    chrome_zip = make_zip([
        (
            "chrome-%s/chrome" % platform_dir,
            b"#!/bin/sh\necho chrome-%s\n" % platform_dir.encode(),
            0o100755,
        ),
        ("chrome-%s/libtest.so" % platform_dir, b"lib", 0o100644),
    ])
    driver_zip = make_zip([
        (
            "chromedriver-%s/chromedriver" % platform_dir,
            b"#!/bin/sh\necho driver-%s\n" % platform_dir.encode(),
            0o100755,
        )
    ])
    return chrome_zip, driver_zip


def closed_port():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class _State:
    def __init__(self, routes):
        self.routes = dict(routes)
        self.ranges = []
        self.abort_once = set()
        self.lock = threading.Lock()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        state = self.server.state
        prefix = self.path.split("/", 2)
        if len(prefix) < 3 or prefix[1] not in ("mirror", "official"):
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        key = "/" + prefix[2]
        full_key = "/" + prefix[1] + "/" + prefix[2]
        with state.lock:
            data = state.routes.get(full_key, state.routes.get(key))
        if data is None:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        range_header = self.headers.get("Range")
        if range_header:
            state.ranges.append((key, range_header))
        if key in state.abort_once:
            state.abort_once.remove(key)
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data[: len(data) // 2])
            self.wfile.flush()
            self.close_connection = True
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            return

        start = 0
        if range_header and range_header.startswith("bytes="):
            try:
                start = int(range_header.split("=", 1)[1].split("-", 1)[0])
            except ValueError:
                start = 0
        if start >= len(data) and range_header:
            self.send_response(416)
            self.send_header("Content-Range", "bytes */%d" % len(data))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if start:
            body = data[start:]
            self.send_response(206)
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, len(data) - 1, len(data)))
        else:
            body = data
            self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class LocalServer:
    def __init__(self, routes):
        self.state = _State(routes)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.daemon_threads = True
        self.httpd.state = self.state
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def base(self, prefix):
        return "http://127.0.0.1:%d/%s" % (self.port, prefix)

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class BrowserDownloadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.servers = []

    def tearDown(self):
        for server in self.servers:
            server.close()
        self.tmp.cleanup()

    def start_server(self, routes):
        server = LocalServer(routes)
        self.servers.append(server)
        return server

    def routes_for(self, version, platform_dir, chrome_zip=None, driver_zip=None):
        default_chrome, default_driver = fake_payloads(platform_dir)
        base = "/%s/%s/" % (version, platform_dir)
        return {
            base + "chrome-%s.zip" % platform_dir: chrome_zip or default_chrome,
            base + "chromedriver-%s.zip" % platform_dir: default_driver if driver_zip is None else driver_zip,
        }

    def test_x86_mirror_offline_falls_back_to_official_and_writes_env(self):
        version = "140.0.7339.207"
        server = self.start_server(self.routes_for(version, "linux64"))
        offline = "http://127.0.0.1:%d/mirror" % closed_port()
        root = self.root / "webbrowser"
        env_path = self.root / "browser_env.json"
        env = bd.install_browser(
            root=root,
            platform_dir="linux64",
            versions=(version,),
            layout="cache",
            bases=(offline, server.base("official")),
            env_path=env_path,
            retries=1,
            backoff=0,
            sleep=lambda _: None,
        )
        browser = Path(env["MARCH7TH_BROWSER_PATH"])
        driver = Path(env["MARCH7TH_DRIVER_PATH"])
        self.assertEqual(browser, root / "chrome" / "linux64" / version / "chrome")
        self.assertEqual(driver, root / "chromedriver" / "linux64" / version / "chromedriver")
        self.assertTrue(browser.is_file())
        self.assertTrue(driver.is_file())
        self.assertEqual(json.loads(env_path.read_text(encoding="utf-8")), env)
        self.assertEqual(list(root.glob(".download-*")), [])

    def test_arm64_flat_layout_version_fallback(self):
        bad_version = "158.0.8127.107"
        good_version = "153.0.8001.0"
        server = self.start_server(self.routes_for(good_version, "linux-arm64"))
        root = self.root / "browser_arm64"
        env_path = self.root / "browser_env.json"
        env = bd.install_browser(
            root=root,
            platform_dir="linux-arm64",
            versions=(bad_version, good_version),
            layout="flat",
            bases=(server.base("mirror"),),
            env_path=env_path,
            retries=1,
            backoff=0,
            sleep=lambda _: None,
        )
        self.assertEqual(env["MARCH7TH_BROWSER_PATH"], str(root / "chrome-linux-arm64" / "chrome"))
        self.assertEqual(env["MARCH7TH_DRIVER_PATH"], str(root / "chromedriver-linux-arm64" / "chromedriver"))
        self.assertTrue(Path(env["MARCH7TH_BROWSER_PATH"]).is_file())
        self.assertTrue(Path(env["MARCH7TH_DRIVER_PATH"]).is_file())

    def test_resume_after_broken_connection(self):
        version = "140.0.7339.207"
        routes = self.routes_for(version, "linux64")
        server = self.start_server(routes)
        key = "/%s/linux64/chrome-linux64.zip" % version
        server.state.abort_once.add(key)
        root = self.root / "webbrowser"
        env = bd.install_browser(
            root=root,
            platform_dir="linux64",
            versions=(version,),
            layout="cache",
            bases=(server.base("mirror"),),
            env_path=self.root / "browser_env.json",
            retries=3,
            backoff=0,
            sleep=lambda _: None,
        )
        self.assertTrue(Path(env["MARCH7TH_BROWSER_PATH"]).is_file())
        ranges = [value for k, value in server.state.ranges if k == key]
        self.assertTrue(any(value.startswith("bytes=") for value in ranges), ranges)

    def test_416_stale_partial_redownloads_cleanly(self):
        version = "140.0.7339.207"
        routes = self.routes_for(version, "linux64")
        server = self.start_server(routes)
        target = self.root / "file.bin"
        part = target.with_name("file.bin.part")
        part.write_bytes(b"x" * 100000)
        bd.download_file(
            server.base("mirror") + "/%s/linux64/chrome-linux64.zip" % version,
            target,
            retries=2,
            backoff=0,
            sleep=lambda _: None,
            min_size=1,
        )
        self.assertEqual(target.read_bytes(), routes["/%s/linux64/chrome-linux64.zip" % version])
        self.assertFalse(part.exists())

    def test_corrupt_mirror_zip_falls_back_to_official(self):
        version = "140.0.7339.207"
        good_chrome, good_driver = fake_payloads("linux64")
        routes = self.routes_for(version, "linux64")
        routes["/mirror/%s/linux64/chrome-linux64.zip" % version] = b"not a zip" * 40
        server = self.start_server(routes)
        root = self.root / "webbrowser"
        env = bd.install_browser(
            root=root,
            platform_dir="linux64",
            versions=(version,),
            layout="cache",
            bases=(server.base("mirror"), server.base("official")),
            env_path=self.root / "browser_env.json",
            retries=1,
            backoff=0,
            sleep=lambda _: None,
        )
        self.assertTrue(Path(env["MARCH7TH_BROWSER_PATH"]).is_file())
        # 镜像返回的坏压缩包不能留在正式目录
        self.assertFalse((root / "_archives").exists())
        self.assertIn(b"chrome-linux64", Path(env["MARCH7TH_BROWSER_PATH"]).read_bytes())

    def test_offline_preserves_previous_install_and_env(self):
        version = "140.0.7339.207"
        server = self.start_server(self.routes_for(version, "linux64"))
        root = self.root / "webbrowser"
        env_path = self.root / "browser_env.json"
        env = bd.install_browser(
            root=root,
            platform_dir="linux64",
            versions=(version,),
            layout="cache",
            bases=(server.base("mirror"),),
            env_path=env_path,
            retries=1,
            backoff=0,
            sleep=lambda _: None,
        )
        old_browser = Path(env["MARCH7TH_BROWSER_PATH"]).read_bytes()
        old_env = env_path.read_text(encoding="utf-8")
        server.close()
        offline1 = "http://127.0.0.1:%d/a" % closed_port()
        offline2 = "http://127.0.0.1:%d/b" % closed_port()
        with self.assertRaises(bd.BrowserDownloadError):
            bd.install_browser(
                root=root,
                platform_dir="linux64",
                versions=(version,),
                layout="cache",
                bases=(offline1, offline2),
                env_path=env_path,
                retries=1,
                backoff=0,
                sleep=lambda _: None,
            )
        self.assertEqual(Path(env["MARCH7TH_BROWSER_PATH"]).read_bytes(), old_browser)
        self.assertEqual(env_path.read_text(encoding="utf-8"), old_env)
        self.assertEqual(list(root.glob(".download-*")), [])

    def test_env_write_failure_rolls_back_browser_dirs(self):
        version = "140.0.7339.207"
        server = self.start_server(self.routes_for(version, "linux64"))
        root = self.root / "webbrowser"
        env_path = self.root / "browser_env.json"
        env = bd.install_browser(
            root=root,
            platform_dir="linux64",
            versions=(version,),
            layout="cache",
            bases=(server.base("mirror"),),
            env_path=env_path,
            retries=1,
            backoff=0,
            sleep=lambda _: None,
        )
        old_browser = Path(env["MARCH7TH_BROWSER_PATH"]).read_bytes()
        old_env = env_path.read_text(encoding="utf-8")
        with mock.patch.object(bd, "_atomic_write_json", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                bd.install_browser(
                    root=root,
                    platform_dir="linux64",
                    versions=(version,),
                    layout="cache",
                    bases=(server.base("official"),),
                    env_path=env_path,
                    retries=1,
                    backoff=0,
                    sleep=lambda _: None,
                )
        self.assertEqual(Path(env["MARCH7TH_BROWSER_PATH"]).read_bytes(), old_browser)
        self.assertEqual(env_path.read_text(encoding="utf-8"), old_env)
        self.assertEqual(list(root.glob(".download-*")), [])

    def test_zip_slip_rejected(self):
        bad = make_zip([("../evil", b"x", 0o100644)])
        archive = self.root / "bad.zip"
        archive.write_bytes(bad)
        with self.assertRaises(bd.BrowserVerifyError):
            bd.safe_extract(archive, self.root / "out")

    def test_system_browser_fallback(self):
        browser = self.root / "chromium"
        driver = self.root / "chromedriver"
        browser.write_bytes(b"b")
        driver.write_bytes(b"d")
        found = bd.find_system_browser(
            environ={},
            which=lambda name: str(browser) if name == "chromium" else (str(driver) if name == "chromedriver" else None),
        )
        self.assertEqual(found["MARCH7TH_BROWSER_PATH"], str(browser))
        self.assertEqual(found["MARCH7TH_DRIVER_PATH"], str(driver))
        configured = bd.configured_browser({
            "MARCH7TH_BROWSER_PATH": str(browser),
            "MARCH7TH_DRIVER_PATH": str(driver),
        })
        self.assertEqual(configured["MARCH7TH_BROWSER_PATH"], str(browser))
        self.assertIsNone(bd.configured_browser({"MARCH7TH_BROWSER_PATH": str(self.root / "missing")}))


class PanelIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        data_dir = Path(cls.tmp.name) / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        os.environ["M7A_DATA_DIR"] = str(data_dir)
        spec = importlib.util.spec_from_file_location("m7a_panel_test", PANEL_DIR / "panel.py")
        cls.panel = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.panel)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.tmp2 = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp2.name)
        self.servers = []

    def tearDown(self):
        for server in self.servers:
            server.close()
        self.tmp2.cleanup()

    def _server(self, version, platform_dir):
        chrome_zip, driver_zip = fake_payloads(platform_dir)
        routes = {
            "/%s/%s/chrome-%s.zip" % (version, platform_dir, platform_dir): chrome_zip,
            "/%s/%s/chromedriver-%s.zip" % (version, platform_dir, platform_dir): driver_zip,
        }
        server = LocalServer(routes)
        self.servers.append(server)
        return server

    def test_panel_x86_install_writes_canonical_path_and_env(self):
        version = "140.0.7339.207"
        server = self._server(version, "linux64")
        panel = self.panel
        with mock.patch.object(bd, "DEFAULT_BASES", (server.base("mirror"),)):
            with mock.patch.object(panel, "_browser_platform", return_value="linux64"):
                with mock.patch.object(panel, "DATA", self.base):
                    with mock.patch.object(panel, "SRC", self.base / "src"):
                        with mock.patch.object(panel, "BROWSER_ENV_FILE", self.base / "browser_env.json"):
                            with mock.patch.object(panel, "X86_BROWSER_VERSIONS", (version,)):
                                env = panel._install_builtin_browser()
        expected = self.base / "src" / "3rdparty" / "WebBrowser" / "chrome" / "linux64" / version / "chrome"
        self.assertEqual(Path(env["MARCH7TH_BROWSER_PATH"]), expected)
        self.assertTrue(expected.is_file())
        saved = json.loads((self.base / "browser_env.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["MARCH7TH_BROWSER_PATH"], str(expected))

    def test_panel_arm64_download_wrapper_uses_flat_layout(self):
        version = "158.0.8127.107"
        server = self._server(version, "linux-arm64")
        panel = self.panel
        with mock.patch.object(bd, "DEFAULT_BASES", (server.base("mirror"),)):
            with mock.patch.object(panel, "DATA", self.base):
                with mock.patch.object(panel, "BROWSER_ENV_FILE", self.base / "browser_env.json"):
                    with mock.patch.object(panel, "ARM64_BROWSER_VERSIONS", (version,)):
                        env = panel.download_arm64_browser()
        self.assertEqual(
            env["MARCH7TH_BROWSER_PATH"],
            str(self.base / "browser_arm64" / "chrome-linux-arm64" / "chrome"),
        )
        self.assertTrue(Path(env["MARCH7TH_BROWSER_PATH"]).is_file())

    def test_panel_step_browser_arm64_falls_back_to_system(self):
        panel = self.panel
        fallback = {"MARCH7TH_BROWSER_PATH": "/usr/bin/chromium", "MARCH7TH_DRIVER_PATH": "/usr/bin/chromedriver"}
        with mock.patch.object(panel, "_browser_platform", return_value="linux-arm64"):
            with mock.patch.object(panel, "_browser_lib") as lib:
                lib.return_value.configured_browser.return_value = None
                with mock.patch.object(panel, "_install_builtin_browser", side_effect=RuntimeError("offline")):
                    with mock.patch.object(panel, "_use_system_browser", return_value=fallback):
                        panel.step_browser()

    def test_panel_step_browser_x86_falls_back_to_upstream_then_errors(self):
        panel = self.panel
        with mock.patch.object(panel, "_browser_platform", return_value="linux64"):
            with mock.patch.object(panel, "_browser_lib") as lib:
                lib.return_value.configured_browser.return_value = None
                with mock.patch.object(panel, "_install_builtin_browser", side_effect=RuntimeError("offline")):
                    with mock.patch.object(panel, "_use_system_browser", return_value=None):
                        with mock.patch.object(panel, "_try_upstream_browser_download", return_value={"ok": 1}) as upstream:
                            panel.step_browser()
                            upstream.assert_called_once()
        with mock.patch.object(panel, "_browser_platform", return_value="linux64"):
            with mock.patch.object(panel, "_browser_lib") as lib:
                lib.return_value.configured_browser.return_value = None
                with mock.patch.object(panel, "_install_builtin_browser", side_effect=RuntimeError("offline")):
                    with mock.patch.object(panel, "_use_system_browser", return_value=None):
                        with mock.patch.object(panel, "_try_upstream_browser_download", side_effect=RuntimeError("upstream down")):
                            with self.assertRaises(RuntimeError) as ctx:
                                panel.step_browser()
        self.assertIn("内置浏览器", str(ctx.exception))
        self.assertIn("上游下载", str(ctx.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)
