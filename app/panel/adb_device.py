#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地已授权单台网络 ADB 设备的只读检查与预检。

只读取 `adb devices -l` 中已经连接、状态为 device 的 RFC1918 IPv4:port 设备，
不扫描网段、不执行 adb connect、不暴露任意命令入口。
"""

from __future__ import annotations

import ipaddress
import os
import shutil
import subprocess
import zipfile
from pathlib import Path

ADB_TIMEOUT_SECONDS = 10

_RFC1918_NETWORKS = (
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
)
_CLIENTS = {
    "cn": ("com.miHoYo.hkrpg", "官服"),
    "bilibili": ("com.miHoYo.hkrpg.bilibili", "B 服"),
    "global": ("com.HoYoverse.hkrpgoversea", "国际服"),
}
_DEFAULT_ADB_RELATIVE = Path("adb") / "platform-tools" / "adb"
_DEFAULT_JAR_RELATIVE = Path("adb") / "m7a-device-service.jar"


def _is_executable(path: Path) -> bool:
    try:
        if not path.is_file():
            return False
    except OSError:
        return False
    return os.name == "nt" or os.access(str(path), os.X_OK)


def _resolve_adb_path(data: Path, env: dict) -> Path | None:
    bundled = data / _DEFAULT_ADB_RELATIVE
    if _is_executable(bundled):
        return bundled.resolve()
    path_value = env.get("PATH", os.defpath) if isinstance(env, dict) else os.defpath
    found = shutil.which("adb", path=path_value)
    if found:
        candidate = Path(found).expanduser().resolve()
        if _is_executable(candidate):
            return candidate
    return None


def _jar_problem(path: Path) -> str:
    if not path.is_file():
        return "未找到 ADB 设备端服务 JAR：%s" % path
    try:
        with zipfile.ZipFile(path) as jar:
            if "classes.dex" not in jar.namelist():
                return "ADB 设备端服务 JAR 无效：缺少 classes.dex"
            entry = jar.getinfo("classes.dex")
            if entry.is_dir() or entry.file_size <= 0:
                return "ADB 设备端服务 JAR 无效：classes.dex 为空"
    except (OSError, ValueError, zipfile.BadZipFile):
        return "ADB 设备端服务 JAR 无效：文件损坏或不是有效 JAR"
    return ""


def _is_lan_serial(serial) -> bool:
    if not isinstance(serial, str) or not serial or serial != serial.strip():
        return False
    host, separator, port_text = serial.rpartition(":")
    if not separator or not host or not port_text.isdigit():
        return False
    try:
        address = ipaddress.IPv4Address(host)
    except ipaddress.AddressValueError:
        return False
    port = int(port_text)
    if not 1 <= port <= 65535:
        return False
    return any(address in network for network in _RFC1918_NETWORKS)


def _run(adb: Path, args: tuple, env: dict) -> str:
    environment = dict(env) if isinstance(env, dict) else dict(os.environ)
    try:
        result = subprocess.run(
            [str(adb), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=ADB_TIMEOUT_SECONDS,
            env=environment,
            shell=False,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError("ADB 命令超时") from error
    except OSError as error:
        raise ValueError("无法执行 ADB 命令") from error
    if result.returncode != 0:
        raise ValueError("ADB 命令执行失败")
    return result.stdout or ""


def _parse_devices(output: str) -> list:
    devices = []
    for line in (output or "").splitlines():
        fields = line.split()
        if len(fields) < 2:
            continue
        serial, state = fields[0], fields[1]
        if state == "device" and _is_lan_serial(serial) and serial not in devices:
            devices.append(serial)
    return devices


def _connected_lan_devices(adb: Path, env: dict) -> list:
    output = _run(adb, ("devices", "-l"), env)
    return _parse_devices(output)


def inspect_devices(data, env) -> dict:
    """只读查看当前可用设备，不连接、不扫描、不执行任意命令。"""
    data = Path(data).expanduser().resolve()
    env = env if isinstance(env, dict) else {}
    adb = _resolve_adb_path(data, env)
    if adb is None:
        return {
            "devices": [],
            "ready": False,
            "message": "未找到 adb 可执行文件：请放到 %s 或加入 PATH" % (data / _DEFAULT_ADB_RELATIVE),
        }
    try:
        devices = _connected_lan_devices(adb, env)
    except ValueError as error:
        return {"devices": [], "ready": False, "message": str(error)}
    jar_problem = _jar_problem((data / _DEFAULT_JAR_RELATIVE).resolve())
    if jar_problem:
        return {"devices": devices, "ready": False, "message": jar_problem}
    if not devices:
        return {
            "devices": [],
            "ready": False,
            "message": "未发现已授权且已连接的局域网 ADB 设备（仅支持 RFC1918 IPv4:端口）",
        }
    return {
        "devices": devices,
        "ready": True,
        "message": "发现 %d 台已授权局域网 ADB 设备，请选择设备序列号" % len(devices),
    }


def preflight(data, env, serial, client) -> dict:
    """在任务启动前固定检查单台已授权设备、系统版本和游戏客户端。"""
    data = Path(data).expanduser().resolve()
    env = env if isinstance(env, dict) else {}
    if client not in _CLIENTS:
        raise ValueError("游戏客户端必须为 cn、bilibili 或 global")
    if not _is_lan_serial(serial):
        raise ValueError("设备序列号必须是已连接的 RFC1918 IPv4:端口")
    adb = _resolve_adb_path(data, env)
    if adb is None:
        raise ValueError("未找到 adb 可执行文件：请放到 %s 或加入 PATH" % (data / _DEFAULT_ADB_RELATIVE))
    jar = (data / _DEFAULT_JAR_RELATIVE).resolve()
    jar_problem = _jar_problem(jar)
    if jar_problem:
        raise ValueError(jar_problem)
    devices = _connected_lan_devices(adb, env)
    if serial not in devices:
        raise ValueError("设备未在已授权且已连接的局域网 ADB 列表中：%s" % serial)
    sdk_text = _run(adb, ("-s", serial, "shell", "getprop", "ro.build.version.sdk"), env).strip()
    if not sdk_text.isdigit():
        raise ValueError("无法读取设备 Android 版本")
    if int(sdk_text) < 29:
        raise ValueError("设备 Android 版本低于 Android 10（API 29）")
    package, label = _CLIENTS[client]
    output = _run(adb, ("-s", serial, "shell", "pm", "list", "packages", package), env)
    installed = {line.strip() for line in output.splitlines() if line.strip()}
    if "package:" + package not in installed:
        raise ValueError("设备未安装%s对应的游戏客户端（%s）" % (label, package))
    return {"adb_path": str(adb), "adb_service_jar": str(jar)}
