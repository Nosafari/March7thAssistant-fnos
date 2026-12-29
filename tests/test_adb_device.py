#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""局域网 ADB 设备检查的模拟单元测试（不接触真实设备）。"""

import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
PANEL_DIR = HERE.parent / "app" / "panel"
if str(PANEL_DIR) not in sys.path:
    sys.path.insert(0, str(PANEL_DIR))

import adb_device

SERIAL = "192.168.1.50:5555"


def completed(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess(args=["adb"], returncode=returncode, stdout=stdout, stderr=stderr)


class AdbDeviceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.adb = self.data / "adb" / "platform-tools" / "adb"
        self.adb.parent.mkdir(parents=True)
        self.adb.write_bytes(b"adb")
        os.chmod(self.adb, 0o755)
        self.jar = self.data / "adb" / "m7a-device-service.jar"
        self.write_jar(self.jar)
        self.empty_bin = self.data / "empty-bin"
        self.empty_bin.mkdir()
        self.env = {"PATH": str(self.empty_bin), "HOME": str(self.data / "home")}

    @staticmethod
    def write_jar(path, names=("classes.dex",), content=b"dex\n035\x00"):
        with zipfile.ZipFile(path, "w") as jar:
            for name in names:
                jar.writestr(name, content)

    def test_inspect_devices_filters_lan_authorized_only(self):
        output = "\n".join([
            "List of devices attached",
            "192.168.1.50:5555 device product:x model:y transport_id:1",
            "10.0.0.8:5555 device product:x model:y transport_id:2",
            "172.31.255.1:5555 device product:x model:y transport_id:3",
            "172.32.0.1:5555 device product:x model:y transport_id:4",
            "8.8.8.8:5555 device product:x model:y transport_id:5",
            "127.0.0.1:5555 device product:x model:y transport_id:6",
            "[fd00::1]:5555 device product:x model:y transport_id:7",
            "emulator-5554 device product:x model:y transport_id:8",
            "usb-serial device product:x model:y transport_id:9",
            "192.168.1.60:5555 unauthorized transport_id:10",
            "192.168.1.61:5555 offline transport_id:11",
            "192.168.1.62:5555 no permissions transport_id:12",
            "10.0.0.1:0 device transport_id:13",
            "192.168.1.63:65536 device transport_id:14",
            "192.168.1.50:5555 device product:x model:y transport_id:15",
            "",
        ])
        with patch.object(adb_device.subprocess, "run", return_value=completed(output)) as mocked:
            result = adb_device.inspect_devices(self.data, self.env)
        self.assertEqual(
            result["devices"],
            [SERIAL, "10.0.0.8:5555", "172.31.255.1:5555"],
        )
        self.assertTrue(result["ready"])
        self.assertIn("3", result["message"])
        command = mocked.call_args.args[0]
        kwargs = mocked.call_args.kwargs
        self.assertEqual(command, [str(self.adb.resolve()), "devices", "-l"])
        self.assertIs(kwargs["shell"], False)
        self.assertEqual(kwargs["timeout"], adb_device.ADB_TIMEOUT_SECONDS)
        self.assertEqual(kwargs["env"], self.env)
        self.assertNotIn("connect", command)

    def test_inspect_devices_falls_back_to_path_adb(self):
        self.adb.unlink()
        name = "adb.exe" if os.name == "nt" else "adb"
        fallback = self.empty_bin / name
        fallback.write_bytes(b"adb")
        os.chmod(fallback, 0o755)
        output = SERIAL + " device product:x model:y transport_id:1\n"
        with patch.object(adb_device.subprocess, "run", return_value=completed(output)) as mocked:
            result = adb_device.inspect_devices(self.data, self.env)
        self.assertTrue(result["ready"])
        self.assertEqual(mocked.call_args.args[0][0], str(fallback.resolve()))

    def test_inspect_devices_missing_adb(self):
        self.adb.unlink()
        with patch.object(adb_device.subprocess, "run") as mocked:
            result = adb_device.inspect_devices(self.data, self.env)
        self.assertEqual(result["devices"], [])
        self.assertFalse(result["ready"])
        self.assertIn("adb", result["message"])
        mocked.assert_not_called()

    def test_inspect_devices_validates_jar(self):
        output = SERIAL + " device product:x model:y transport_id:1\n"
        cases = [
            ("missing", lambda: self.jar.unlink(), "JAR"),
            ("no_classes", lambda: self.write_jar(self.jar, names=("META-INF/MANIFEST.MF",)), "classes.dex"),
            ("empty_classes", lambda: self.write_jar(self.jar, content=b""), "classes.dex 为空"),
            ("corrupt", lambda: self.jar.write_bytes(b"not a zip"), "无效"),
        ]
        for name, action, expected in cases:
            with self.subTest(name=name):
                self.write_jar(self.jar)
                action()
                with patch.object(adb_device.subprocess, "run", return_value=completed(output)):
                    result = adb_device.inspect_devices(self.data, self.env)
                self.assertEqual(result["devices"], [SERIAL])
                self.assertFalse(result["ready"])
                self.assertIn(expected, result["message"])

    def test_inspect_devices_no_eligible_device(self):
        output = "List of devices attached\n8.8.8.8:5555 device\n192.168.1.2:5555 unauthorized\n"
        with patch.object(adb_device.subprocess, "run", return_value=completed(output)):
            result = adb_device.inspect_devices(self.data, self.env)
        self.assertEqual(result["devices"], [])
        self.assertFalse(result["ready"])
        self.assertIn("RFC1918", result["message"])

    def test_preflight_success_for_each_client(self):
        clients = {
            "cn": "com.miHoYo.hkrpg",
            "bilibili": "com.miHoYo.hkrpg.bilibili",
            "global": "com.HoYoverse.hkrpgoversea",
        }
        for client, package in clients.items():
            with self.subTest(client=client):
                calls = []

                def fake_run(cmd, **kwargs):
                    calls.append((cmd, kwargs))
                    args = cmd[1:]
                    if args == ["devices", "-l"]:
                        return completed(SERIAL + " device product:x model:y transport_id:1\n")
                    if args == ["-s", SERIAL, "shell", "getprop", "ro.build.version.sdk"]:
                        return completed("34\n")
                    if args == ["-s", SERIAL, "shell", "pm", "list", "packages", package]:
                        return completed("package:android\npackage:%s\n" % package)
                    raise AssertionError("unexpected command: %r" % (cmd,))

                with patch.object(adb_device.subprocess, "run", side_effect=fake_run):
                    result = adb_device.preflight(self.data, self.env, SERIAL, client)
                self.assertEqual(result, {
                    "adb_path": str(self.adb.resolve()),
                    "adb_service_jar": str(self.jar.resolve()),
                })
                self.assertEqual(len(calls), 3)
                self.assertEqual(calls[0][0], [str(self.adb.resolve()), "devices", "-l"])
                self.assertEqual(
                    calls[1][0],
                    [str(self.adb.resolve()), "-s", SERIAL, "shell", "getprop", "ro.build.version.sdk"],
                )
                self.assertEqual(
                    calls[2][0],
                    [str(self.adb.resolve()), "-s", SERIAL, "shell", "pm", "list", "packages", package],
                )
                for cmd, kwargs in calls:
                    self.assertIs(kwargs["shell"], False)
                    self.assertEqual(kwargs["timeout"], adb_device.ADB_TIMEOUT_SECONDS)
                    self.assertNotIn("connect", cmd)

    def test_preflight_rejects_unlisted_or_unauthorized_serial(self):
        outputs = [
            "192.168.1.99:5555 device product:x model:y transport_id:1\n",
            SERIAL + " unauthorized transport_id:1\n",
            SERIAL + " offline transport_id:1\n",
        ]
        for output in outputs:
            with self.subTest(output=output):
                with patch.object(adb_device.subprocess, "run", return_value=completed(output)) as mocked:
                    with self.assertRaisesRegex(ValueError, "列表"):
                        adb_device.preflight(self.data, self.env, SERIAL, "cn")
                self.assertEqual(mocked.call_count, 1)
                self.assertNotIn("connect", mocked.call_args.args[0])

    def test_preflight_rejects_invalid_serial_before_adb(self):
        invalid = [
            "8.8.8.8:5555",
            "127.0.0.1:5555",
            "192.168.1.5",
            "example.com:5555",
            "[fe80::1]:5555",
            "192.168.1.5:0",
            "192.168.1.5:65536",
            "192.168.1.5:5555 ",
            "",
        ]
        with patch.object(adb_device.subprocess, "run") as mocked:
            for serial in invalid:
                with self.subTest(serial=serial):
                    with self.assertRaisesRegex(ValueError, "RFC1918"):
                        adb_device.preflight(self.data, self.env, serial, "cn")
        mocked.assert_not_called()

    def test_preflight_rejects_invalid_client(self):
        with patch.object(adb_device.subprocess, "run") as mocked:
            with self.assertRaisesRegex(ValueError, "cn"):
                adb_device.preflight(self.data, self.env, SERIAL, "cloud")
        mocked.assert_not_called()

    def test_preflight_requires_valid_jar(self):
        self.jar.unlink()
        with patch.object(adb_device.subprocess, "run") as mocked:
            with self.assertRaisesRegex(ValueError, "JAR"):
                adb_device.preflight(self.data, self.env, SERIAL, "cn")
        mocked.assert_not_called()

    def test_preflight_rejects_old_android(self):
        def fake_run(cmd, **kwargs):
            args = cmd[1:]
            if args == ["devices", "-l"]:
                return completed(SERIAL + " device\n")
            if args == ["-s", SERIAL, "shell", "getprop", "ro.build.version.sdk"]:
                return completed("28\n")
            raise AssertionError(cmd)

        with patch.object(adb_device.subprocess, "run", side_effect=fake_run):
            with self.assertRaisesRegex(ValueError, "Android 10"):
                adb_device.preflight(self.data, self.env, SERIAL, "cn")

    def test_preflight_rejects_missing_game_package(self):
        def fake_run(cmd, **kwargs):
            args = cmd[1:]
            if args == ["devices", "-l"]:
                return completed(SERIAL + " device\n")
            if args == ["-s", SERIAL, "shell", "getprop", "ro.build.version.sdk"]:
                return completed("33\n")
            if args[:5] == ["-s", SERIAL, "shell", "pm", "list"]:
                return completed("package:com.miHoYo.hkrpg\n")
            raise AssertionError(cmd)

        with patch.object(adb_device.subprocess, "run", side_effect=fake_run):
            with self.assertRaisesRegex(ValueError, "未安装"):
                adb_device.preflight(self.data, self.env, SERIAL, "bilibili")

    def test_timeout_and_command_failure(self):
        output = SERIAL + " device\n"
        with patch.object(
            adb_device.subprocess, "run",
            side_effect=subprocess.TimeoutExpired(cmd=["adb"], timeout=adb_device.ADB_TIMEOUT_SECONDS),
        ):
            result = adb_device.inspect_devices(self.data, self.env)
        self.assertFalse(result["ready"])
        self.assertIn("超时", result["message"])

        with patch.object(
            adb_device.subprocess, "run",
            side_effect=subprocess.TimeoutExpired(cmd=["adb"], timeout=adb_device.ADB_TIMEOUT_SECONDS),
        ):
            with self.assertRaisesRegex(ValueError, "超时"):
                adb_device.preflight(self.data, self.env, SERIAL, "cn")

        with patch.object(adb_device.subprocess, "run", return_value=completed(output, returncode=1)):
            result = adb_device.inspect_devices(self.data, self.env)
        self.assertFalse(result["ready"])
        self.assertIn("失败", result["message"])


if __name__ == "__main__":
    unittest.main()
