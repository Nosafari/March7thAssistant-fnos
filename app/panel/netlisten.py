#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""面板监听辅助：自定义端口解析、IPv4/IPv6 双栈绑定、回环绑定和端口检测。

只依赖 Python 标准库，面板进程和 cmd/main 共用。
"""

import errno
import http.client
import os
import socket
import sys
import threading
from http.server import ThreadingHTTPServer

DEFAULT_PORT = 8088

_LOOPBACK_NAMES = ("loopback", "local", "localhost", "127.0.0.1", "::1")
_DUAL_NAMES = ("dual", "lan", "all", "any", "0.0.0.0", "::")


def parse_port(value, default=None):
    """解析端口。传入 default 时，空值或非法值回退到默认端口。"""
    text = str(value if value is not None else "").strip()
    if not text:
        if default is not None:
            return int(default)
        raise ValueError("缺少端口")
    if not text.isdigit():
        if default is not None:
            return int(default)
        raise ValueError("端口必须是数字")
    port = int(text)
    if port < 0 or port > 65535:
        if default is not None:
            return int(default)
        raise ValueError("端口超出范围")
    return port


class DualStackHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"
    daemon_threads = True
    block_on_close = False

    def __init__(self, server_address, RequestHandlerClass, family=socket.AF_INET, v6only=None):
        self.address_family = family
        self._v6only = v6only
        super().__init__(server_address, RequestHandlerClass)

    def server_bind(self):
        if self.address_family == socket.AF_INET6 and self._v6only is not None:
            try:
                self.socket.setsockopt(
                    socket.IPPROTO_IPV6,
                    socket.IPV6_V6ONLY,
                    1 if self._v6only else 0,
                )
            except OSError:
                pass
        super().server_bind()


class ServerGroup(object):
    """一个或多个监听套接字的集合，对外表现成单个 HTTP 服务器。"""

    def __init__(self, servers, labels):
        self.servers = servers
        self.labels = labels
        self.primary = servers[0]
        self._threads = []

    @property
    def port(self):
        return self.primary.server_address[1]

    def describe(self):
        return ["%s:%d" % (label, self.port) for label in self.labels]

    def serve_forever(self, poll_interval=0.5):
        self._threads = []
        for server in self.servers[1:]:
            thread = threading.Thread(
                target=server.serve_forever,
                kwargs={"poll_interval": poll_interval},
                daemon=True,
            )
            thread.start()
            self._threads.append(thread)
        try:
            self.primary.serve_forever(poll_interval=poll_interval)
        finally:
            for server in self.servers[1:]:
                try:
                    server.shutdown()
                except Exception:
                    pass
            for thread in self._threads:
                thread.join(timeout=2)

    def shutdown(self):
        for server in self.servers:
            try:
                server.shutdown()
            except Exception:
                pass

    def server_close(self):
        for server in self.servers:
            try:
                server.server_close()
            except Exception:
                pass


def _ipv6_available():
    if not socket.has_ipv6:
        return False
    try:
        probe = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    except OSError:
        return False
    try:
        probe.close()
        return True
    except Exception:
        return False


def _ipv6_unavailable_error(exc):
    codes = (
        getattr(errno, "EAFNOSUPPORT", -1),
        getattr(errno, "EPROTONOSUPPORT", -1),
        getattr(errno, "ENOPROTOOPT", -1),
        getattr(errno, "EADDRNOTAVAIL", -1),
        10047,
        10049,
    )
    return getattr(exc, "errno", None) in codes or getattr(exc, "winerror", None) in codes


def _addr_in_use_error(exc):
    codes = (getattr(errno, "EADDRINUSE", -1), 10048, 98, 48)
    return getattr(exc, "errno", None) in codes or getattr(exc, "winerror", None) == 10048


def _make_server(handler_cls, family, host, port, v6only):
    return DualStackHTTPServer((host, port), handler_cls, family=family, v6only=v6only)


def _bind_dual(handler_cls, port):
    if _ipv6_available():
        try:
            server = _make_server(handler_cls, socket.AF_INET6, "::", port, False)
            return [server], ["[::]"]
        except OSError as exc:
            if not _ipv6_unavailable_error(exc):
                raise
    server = _make_server(handler_cls, socket.AF_INET, "0.0.0.0", port, None)
    return [server], ["0.0.0.0"]


def _bind_loopback(handler_cls, port):
    servers = []
    labels = []
    if _ipv6_available():
        try:
            servers.append(_make_server(handler_cls, socket.AF_INET6, "::1", port, True))
            labels.append("[::1]")
            if port == 0:
                port = servers[0].server_address[1]
        except OSError as exc:
            if not _ipv6_unavailable_error(exc):
                raise
    try:
        servers.append(_make_server(handler_cls, socket.AF_INET, "127.0.0.1", port, None))
        labels.append("127.0.0.1")
    except Exception:
        for server in servers:
            try:
                server.server_close()
            except Exception:
                pass
        raise
    return servers, labels


def _bind_hosts(handler_cls, hosts, port):
    servers = []
    labels = []
    for host in hosts:
        host = host.strip()
        if not host:
            continue
        if host.startswith("[") and host.endswith("]"):
            host = host[1:-1]
        if ":" in host:
            v6only = host != "::"
            server = _make_server(handler_cls, socket.AF_INET6, host, port, v6only)
            label = "[%s]" % host
        else:
            server = _make_server(handler_cls, socket.AF_INET, host, port, None)
            label = host
        servers.append(server)
        labels.append(label)
        if port == 0:
            port = server.server_address[1]
    if not servers:
        raise ValueError("没有可用的监听地址")
    return servers, labels


def create_servers(handler_cls, port, allow_lan=True, bind=None, *, allow_ipv6=False):
    """Only explicit opt-in allows non-loopback IPv6, including legacy dual binds."""
    port = parse_port(port)
    raw = (bind or "").strip()
    if not allow_lan or raw.lower() in _LOOPBACK_NAMES:
        return ServerGroup(*_bind_loopback(handler_cls, port))
    if allow_ipv6 is not True:
        if not raw or raw.lower() in _DUAL_NAMES:
            raw = '0.0.0.0'
        if ':' in raw:
            raise ValueError('未开启 IPv6 网络访问，拒绝绑定 IPv6 地址')
        return ServerGroup(*_bind_hosts(handler_cls, raw.split(','), port))
    if raw:
        lowered = raw.lower()
        if lowered in _LOOPBACK_NAMES:
            servers, labels = _bind_loopback(handler_cls, port)
        elif lowered in _DUAL_NAMES:
            servers, labels = _bind_dual(handler_cls, port)
        else:
            hosts = [item.strip() for item in raw.split(",") if item.strip()]
            if not hosts:
                servers, labels = _bind_dual(handler_cls, port) if allow_lan else _bind_loopback(handler_cls, port)
            else:
                servers, labels = _bind_hosts(handler_cls, hosts, port)
    elif allow_lan:
        servers, labels = _bind_dual(handler_cls, port)
    else:
        servers, labels = _bind_loopback(handler_cls, port)
    return ServerGroup(servers, labels)


def _proc_listening_ports():
    ports = set()
    for name in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(name, "r", encoding="utf-8", errors="replace") as handle:
                next(handle, None)
                for line in handle:
                    fields = line.split()
                    if len(fields) < 4 or fields[3] != "0A":
                        continue
                    local = fields[1]
                    if ":" not in local:
                        continue
                    try:
                        ports.add(int(local.rsplit(":", 1)[1], 16))
                    except ValueError:
                        pass
        except Exception:
            continue
    return ports


def _connect_alive(family, host, port):
    try:
        sock = socket.socket(family, socket.SOCK_STREAM)
    except OSError:
        return False
    sock.settimeout(0.3)
    try:
        return sock.connect_ex((host, port)) == 0
    except OSError:
        return False
    finally:
        try:
            sock.close()
        except Exception:
            pass


def _bind_probe_free(family, host, port, v6only):
    try:
        sock = socket.socket(family, socket.SOCK_STREAM)
    except OSError:
        return True
    try:
        if family == socket.AF_INET6 and v6only is not None:
            try:
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1 if v6only else 0)
            except OSError:
                pass
        sock.bind((host, port))
        return True
    except OSError as exc:
        if _addr_in_use_error(exc):
            return False
        if getattr(exc, "errno", None) == getattr(errno, "EACCES", -2):
            return False
        return True
    finally:
        try:
            sock.close()
        except Exception:
            pass


def port_in_use(port):
    """检测 TCP 端口是否已被占用（同时覆盖 IPv4 与 IPv6）。"""
    port = parse_port(port)
    if port == 0:
        return False
    if os.path.exists("/proc/net/tcp"):
        if port in _proc_listening_ports():
            return True
    if _connect_alive(socket.AF_INET, "127.0.0.1", port):
        return True
    if _ipv6_available() and _connect_alive(socket.AF_INET6, "::1", port):
        return True
    if not _bind_probe_free(socket.AF_INET, "0.0.0.0", port, None):
        return True
    if _ipv6_available():
        if not _bind_probe_free(socket.AF_INET6, "::", port, True):
            return True
    return False


def probe_health(port, timeout=1.0):
    """探测面板 /healthz，IPv4 回环与 IPv6 回环依次尝试。"""
    port = parse_port(port)
    for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        if family == socket.AF_INET6 and not _ipv6_available():
            continue
        conn = None
        try:
            conn = http.client.HTTPConnection(host, port, timeout=timeout)
            conn.request("GET", "/healthz")
            response = conn.getresponse()
            response.read(64)
            if response.status == 200:
                return True
        except Exception:
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    return False


def _cli(argv):
    if len(argv) < 3:
        print("usage: netlisten.py check-port <port> | probe <port>", file=sys.stderr)
        return 1
    command = argv[1]
    try:
        port = parse_port(argv[2])
        if port < 1 or port > 65535:
            raise ValueError("端口超出范围")
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if command == "check-port":
        if port_in_use(port):
            print("occupied")
            return 2
        print("free")
        return 0
    if command == "probe":
        return 0 if probe_health(port) else 1
    print("unknown command: %s" % command, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(_cli(sys.argv))
