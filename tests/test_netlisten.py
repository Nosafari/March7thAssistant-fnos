#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""双栈监听与端口检测本地测试。"""

import http.client
import os
import socket
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler

HERE = os.path.dirname(os.path.abspath(__file__))
PANEL_DIR = os.path.join(os.path.dirname(HERE), "app", "panel")
if PANEL_DIR not in sys.path:
    sys.path.insert(0, PANEL_DIR)

import netlisten


class HealthHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        if self.path == "/healthz":
            body = b"ok"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()


class RunningServer(object):
    def __init__(self, group):
        self.group = group
        self.port = group.port
        self.thread = threading.Thread(target=group.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)

    def __enter__(self):
        self.thread.start()
        deadline = time.time() + 5
        while time.time() < deadline:
            if netlisten.probe_health(self.port, timeout=0.3):
                break
            time.sleep(0.05)
        else:
            self.group.shutdown()
            raise AssertionError("server did not become ready")
        return self

    def __exit__(self, exc_type, exc, tb):
        self.group.shutdown()
        self.thread.join(timeout=5)
        self.group.server_close()
        return False


def get_health(host, port):
    conn = None
    try:
        conn = http.client.HTTPConnection(host, port, timeout=1.5)
        conn.request("GET", "/healthz")
        response = conn.getresponse()
        body = response.read()
        return response.status, body
    finally:
        if conn is not None:
            conn.close()


def ipv6_loopback_reachable():
    if not socket.has_ipv6:
        return False
    try:
        server = netlisten.create_servers(HealthHandler, 0, allow_lan=True, bind="::1")
    except OSError:
        return False
    try:
        with RunningServer(server) as running:
            try:
                return get_health("::1", running.port) == (200, b"ok")
            except Exception:
                return False
    except Exception:
        return False


def local_ipv6_candidates():
    candidates = []
    if ipv6_loopback_reachable():
        candidates.append("::1")
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET6)
    except OSError:
        infos = []
    for info in infos:
        address = info[4][0]
        if address == "::1" or address.lower().startswith("fe80"):
            continue
        if address not in candidates:
            candidates.append(address)
    return candidates


class NetListenTests(unittest.TestCase):
    def test_parse_port(self):
        self.assertEqual(netlisten.parse_port("8088"), 8088)
        self.assertEqual(netlisten.parse_port("", 9123), 9123)
        self.assertEqual(netlisten.parse_port("abc", 9123), 9123)
        self.assertEqual(netlisten.parse_port("70000", 9123), 9123)
        with self.assertRaises(ValueError):
            netlisten.parse_port("abc")

    def test_default_ipv4_only(self):
        for bind in (None, 'dual', '0.0.0.0', '::'):
            group = netlisten.create_servers(HealthHandler, 0, bind=bind)
            with RunningServer(group) as server:
                self.assertEqual(group.labels, ['0.0.0.0'])
                self.assertEqual(get_health('127.0.0.1', server.port), (200, b'ok'))
                if socket.has_ipv6:
                    with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
                        probe.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                        probe.bind(('::', server.port))

    def test_dual_stack_allows_ipv4_and_ipv6(self):
        group = netlisten.create_servers(HealthHandler, 0, allow_lan=True, allow_ipv6=True)
        self.assertEqual(group.labels, ["[::]"] if netlisten._ipv6_available() else ["0.0.0.0"])
        with RunningServer(group) as server:
            self.assertEqual(get_health("127.0.0.1", server.port), (200, b"ok"))
            ipv6_targets = [host for host in local_ipv6_candidates() if not host.startswith("fe80")]
            if not ipv6_targets:
                self.skipTest("current host has no reachable IPv6 address")
            reachable = False
            for host in ipv6_targets:
                try:
                    if get_health(host, server.port) == (200, b"ok"):
                        reachable = True
                        break
                except Exception:
                    continue
            self.assertTrue(reachable, "dual-stack listener did not answer on IPv6: %s" % ipv6_targets)
            self.assertTrue(netlisten.port_in_use(server.port))

    def test_loopback_only_serves_both_stacks(self):
        group = netlisten.create_servers(HealthHandler, 0, allow_lan=False)
        if netlisten._ipv6_available():
            self.assertIn("[::1]", group.labels)
        self.assertIn("127.0.0.1", group.labels)
        with RunningServer(group) as server:
            self.assertEqual(get_health("127.0.0.1", server.port), (200, b"ok"))
            if socket.has_ipv6 and ipv6_loopback_reachable():
                self.assertEqual(get_health("::1", server.port), (200, b"ok"))
            else:
                # 沙箱或系统禁用 IPv6 回环时，至少确认只监听了回环地址。
                self.assertNotIn("[::]", group.labels)
                self.assertNotIn("0.0.0.0", group.labels)
            self.assertTrue(netlisten.port_in_use(server.port))

    def test_legacy_bind_values_map_to_dual_and_loopback(self):
        dual = netlisten.create_servers(HealthHandler, 0, allow_lan=True, bind="0.0.0.0", allow_ipv6=True)
        with RunningServer(dual) as server:
            self.assertEqual(get_health("127.0.0.1", server.port), (200, b"ok"))
            if netlisten._ipv6_available():
                self.assertIn("[::]", dual.labels)
        loop = netlisten.create_servers(HealthHandler, 0, allow_lan=True, bind="127.0.0.1")
        with RunningServer(loop) as server:
            self.assertEqual(get_health("127.0.0.1", server.port), (200, b"ok"))
            if netlisten._ipv6_available():
                self.assertIn("[::1]", loop.labels)

    def test_loopback_overrides_dual_host(self):
        group = netlisten.create_servers(HealthHandler, 0, allow_lan=False, bind="dual", allow_ipv6=True)
        with RunningServer(group) as server:
            self.assertEqual(get_health("127.0.0.1", server.port), (200, b"ok"))
            self.assertNotIn('[::]', group.labels)
            self.assertNotIn('0.0.0.0', group.labels)

    def test_port_conflict_detected(self):
        group = netlisten.create_servers(HealthHandler, 0, allow_lan=True)
        with RunningServer(group) as server:
            self.assertTrue(netlisten.port_in_use(server.port))
            with self.assertRaises(OSError):
                netlisten.create_servers(HealthHandler, server.port, allow_lan=True)
        time.sleep(0.2)
        self.assertFalse(netlisten.port_in_use(server.port))


if __name__ == "__main__":
    unittest.main()
