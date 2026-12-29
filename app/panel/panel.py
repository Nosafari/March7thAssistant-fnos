#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""三月七小助手 · 飞牛原生控制台

不依赖 Docker。面板负责：
- 安装源码、Python 运行时、依赖、浏览器、OCR 模型
- 运行任务、定时调度、停止任务
- 配置表单、队伍编辑、日志、登录二维码
- 更新源码

只依赖 Python 标准库。
"""

import base64
import hashlib
import hmac
import math
import html
import panel_access
import device_mode
import adb_device
import json
import os
import platform
import re
import secrets
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from collections import deque
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

import netlisten

APP_DEST = Path(os.environ.get("M7A_APP_DEST", Path(__file__).resolve().parent.parent))
DATA = Path(os.environ.get("M7A_DATA_DIR", "/var/apps/com.m7a.fnos/var"))
PANEL_DIR = Path(__file__).resolve().parent
PORT = netlisten.parse_port(os.environ.get("M7A_PANEL_PORT", "8088"), 8088)
if PORT < 1 or PORT > 65535:
    PORT = 8088
NETWORK_LOCK = threading.Lock()


def network_policy():
    try:
        data = json.loads((DATA / 'network.json').read_text(encoding='utf-8'))
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError):
        data = None
    lan = isinstance(data, dict) and data.get('allow_lan', True) is True
    return {'allow_lan': lan, 'allow_ipv6': lan and data.get('allow_ipv6') is True}


def save_network(data):
    if not isinstance(data, dict) or not data or any(k not in ('allow_lan', 'allow_ipv6') or type(v) is not bool for k, v in data.items()):
        raise ValueError('网络开关必须为布尔值')
    with NETWORK_LOCK:
        policy = network_policy()
        policy.update(data)
        if not policy['allow_lan']:
            if data.get('allow_ipv6'):
                raise ValueError('请先允许局域网访问')
            policy['allow_ipv6'] = False
        panel_access.private_write(DATA / 'network.json', json.dumps(policy))
        return policy


BIND = os.environ.get('M7A_BIND')
ACTIVE_NETWORK = network_policy()
PASSWORD = os.environ.get("M7A_PANEL_PASSWORD", "")
USERNAME = os.environ.get("M7A_PANEL_USER", "m7a")
MIRROR = os.environ.get("M7A_MIRROR", "cn")

SRC = DATA / "src"
VENV = SRC / ".venv"
LOGS = DATA / "logs"
RUNS = LOGS / "runs"
BROWSER = DATA / "browser"
CONFIG = DATA / "config.yaml"
INSTALL_STATE = DATA / "install_state.json"
INSTALL_LOG = DATA / "install.log"
TASK_STATE = DATA / "task_state.json"
SCHEDULE = DATA / "schedule.json"
SCHEDULE_STATE = DATA / "schedule_state.json"
RUNTIME = DATA / "runtime"
PYTHON_DIR = DATA / "python"

COOKIE_NAME = "m7a_session"
SETTINGS_FILE = DATA / "settings.json"
PASSWORD_FILE = DATA / "panel_password"


def ensure_initial_password():
    panel_access.bootstrap(DATA, fallback=PASSWORD)


def current_password():
    return panel_access.read_password(DATA) or PASSWORD


def login_page(error=''):
    if panel_access.initial_active(DATA):
        hint = '安装时未设置密码。请让管理员在飞牛文件管理地址栏打开以下目录，查看 <code>initial_password.txt</code>，登录后请修改密码。<br><code dir="ltr">%s</code>' % html.escape(str(DATA))
    else:
        hint = '请输入安装时设置的面板密码。升级或迁移后请用原密码，此时无需查找初始密码文件。'
    return render_template('login.html', hint=hint, error=error)


def session_token():
    return hmac.new(current_password().encode("utf-8"), b"m7a-native-v1", hashlib.sha256).hexdigest()


def load_settings():
    data = read_json(SETTINGS_FILE, {})
    if not isinstance(data, dict):
        data = {}
    data.setdefault("mirror", MIRROR)
    data.setdefault("channel", "stable")
    return data


def resolve_source():
    channel = load_settings().get("channel", "stable")
    if channel == "beta":
        return {
            "channel": "beta",
            "ref": "main",
            "label": "公测版 main",
            "url": TARBALL_MAIN,
        }
    try:
        req = urllib.request.Request(RELEASES_API, headers={"User-Agent": "m7a-panel"})
        data = json.loads(urllib.request.urlopen(req, timeout=20).read())
        tag = str(data.get("tag_name") or "").strip()
        if tag:
            return {
                "channel": "stable",
                "ref": tag,
                "label": "正式版 %s" % tag,
                "url": "https://codeload.github.com/moesnow/March7thAssistant/tar.gz/refs/tags/%s" % tag,
            }
    except Exception as exc:
        append_log("[install] release lookup failed: %s" % exc)
    return {
        "channel": "stable",
        "ref": "main",
        "label": "正式版（未取到 tag，回退 main）",
        "url": TARBALL_MAIN,
    }


def index_url():
    mirror = load_settings().get("mirror", MIRROR)
    return INDEX_MIRROR.get(mirror, INDEX_MIRROR["cn"])

MAX_LOG_LINES = 500
MAX_BODY = 1024 * 1024

INDEX_MIRROR = {
    "cn": "https://mirrors.aliyun.com/pypi/simple/",
    "global": "https://pypi.org/simple",
}
PYTHON_MIRROR = "https://registry.npmmirror.com/-/binary/python-build-standalone"
TARBALL_MAIN = "https://codeload.github.com/moesnow/March7thAssistant/tar.gz/refs/heads/main"
RELEASES_API = "https://api.github.com/repos/moesnow/March7thAssistant/releases/latest"

TASKS = [
    ("main", "完整运行", "日常 · 体力 · 领奖"),
    ("adb_check", "安卓设备自检", "检测安卓设备与游戏画面"),
    ("daily", "每日实训", "实训 + 领奖"),
    ("power", "清体力", "按体力计划"),
    ("routine", "日常", "委托、支援、活动"),
    ("currencywars", "货币战争", ""),
    ("divergent", "差分宇宙", ""),
    ("unknowable", "模拟宇宙·不可知域", ""),
    ("fight", "锄大地", "耗时较长"),
    ("universe", "模拟宇宙", "耗时较长"),
    ("forgottenhall", "混沌回忆", ""),
    ("purefiction", "虚构叙事", ""),
    ("apocalyptic", "末日幻影", ""),
    ("character_export", "角色面板导出", "导出 characters.json"),
    ("redemption", "兑换码", ""),
    ("notify", "测试推送", ""),
]
TASK_NAME = {tid: name for tid, name, _ in TASKS}

INSTALL_STEPS = [
    ("source", "下载源码"),
    ("runtime", "准备 Python 3.12"),
    ("deps", "安装依赖"),
    ("browser", "下载浏览器"),
    ("ocr", "初始化 OCR"),
    ("finalize", "收尾"),
]

INSTANCE_TYPES = ["拟造花萼（金）", "拟造花萼（赤）", "凝滞虚影", "侵蚀隧洞", "饰品提取"]
FORM_FIELDS = [
    {"key": "power_enable", "label": "清体力总开关", "type": "bool"},
    {"key": "instance_type", "label": "默认副本", "type": "select", "options": INSTANCE_TYPES},
    {"key": "use_reserved_trailblaze_power", "label": "使用后备开拓力", "type": "bool"},
    {"key": "use_fuel", "label": "使用燃料", "type": "bool"},
    {"key": "echo_of_war_enable", "label": "优先打历战余响", "type": "bool"},
    {"key": "notify_pushplus_enable", "label": "PushPlus 推送", "type": "bool"},
    {"key": "notify_pushplus_token", "label": "PushPlus Token", "type": "text"},
    {"key": "notify_pushdeer_enable", "label": "PushDeer 推送", "type": "bool"},
    {"key": "notify_pushdeer_token", "label": "PushDeer Token", "type": "text"},
]
TEAM_KEYS = [
    ("forgottenhall_team1", "混沌回忆一队"),
    ("forgottenhall_team2", "混沌回忆二队"),
    ("purefiction_team1", "虚构叙事一队"),
    ("purefiction_team2", "虚构叙事二队"),
    ("apocalyptic_team1", "末日幻影一队"),
    ("apocalyptic_team2", "末日幻影二队"),
]


# ---------------------------------------------------------------- util

def now_text():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def append_log(text):
    DATA.mkdir(parents=True, exist_ok=True)
    with INSTALL_LOG.open("a", encoding="utf-8") as handle:
        handle.write(text + "\n")


def tail_lines(path, count):
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        return list(deque(handle, maxlen=count))


def fmt_ts(ts):
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return ""


def build_env(extra=None):
    """应用用户没有可写的 HOME，uv 和 pip 的缓存全部落在数据目录。"""
    home = DATA / "home"
    cache = DATA / "cache"
    for path in (home, cache, DATA / "share"):
        path.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.setdefault("PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
    env.setdefault("LANG", "C.UTF-8")
    env.update({
        "HOME": str(home),
        "XDG_CACHE_HOME": str(cache),
        "XDG_DATA_HOME": str(DATA / "share"),
        "UV_CACHE_DIR": str(cache / "uv"),
        "UV_PYTHON_INSTALL_DIR": str(PYTHON_DIR),
        "UV_PYTHON_INSTALL_MIRROR": PYTHON_MIRROR,
        "UV_DEFAULT_INDEX": index_url(),
        "UV_INDEX_URL": index_url(),
    })
    if extra:
        env.update(extra)
    return env


# ---------------------------------------------------------------- install

def default_install_state():
    return {
        "status": "idle",
        "current": None,
        "steps": {key: "pending" for key, _ in INSTALL_STEPS},
        "error": None,
        "started_at": None,
        "finished_at": None,
        "source_version": None,
    }


def load_install():
    state = read_json(INSTALL_STATE, None)
    if not isinstance(state, dict):
        return default_install_state()
    base = default_install_state()
    base.update(state)
    steps = base.get("steps") or {}
    for key, _ in INSTALL_STEPS:
        steps.setdefault(key, "pending")
    base["steps"] = steps
    return base


def save_install(state):
    write_json(INSTALL_STATE, state)


def stale_install_check():
    """面板重启后安装线程已不存在，把残留的 running 判为中断。"""
    state = load_install()
    if state.get("status") == "running":
        alive = _install_thread is not None and _install_thread.is_alive()
        if not alive:
            state["status"] = "failed"
            state["error"] = "上次安装中断，可以重试"
            state["finished_at"] = now_text()
            for key, value in state.get("steps", {}).items():
                if value == "running":
                    state["steps"][key] = "pending"
            save_install(state)
    return state


def set_step(key, status, error=None):
    state = load_install()
    state["steps"][key] = status
    state["current"] = key
    if error:
        state["error"] = error
    save_install(state)


def installed():
    state = load_install()
    return state.get("status") == "done" and all(
        state["steps"].get(key) == "done" for key, _ in INSTALL_STEPS
    ) and VENV.exists() and (CONFIG.exists() or (SRC / "assets/config/config.example.yaml").exists())


def run_cmd(cmd, cwd=None, env=None, logfile=None, timeout=None):
    env = env or os.environ.copy()
    DATA.mkdir(parents=True, exist_ok=True)
    with (logfile or INSTALL_LOG).open("a", encoding="utf-8") as handle:
        handle.write("\n$ " + " ".join(str(x) for x in cmd) + "\n")
        handle.flush()
        proc = subprocess.Popen(
            cmd, cwd=str(cwd) if cwd else None, env=env,
            stdout=handle, stderr=subprocess.STDOUT, start_new_session=True,
        )
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            code = -1
        handle.write("[exit %s]\n" % code)
        handle.flush()
    return code


def find_uv():
    candidates = [
        RUNTIME / "bin" / "uv",
        Path("/usr/local/bin/uv"),
        Path.home() / ".local/bin/uv",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    found = shutil.which("uv")
    return Path(found) if found else None


def ensure_uv():
    uv = find_uv()
    if uv:
        return uv
    index = index_url()
    append_log("[install] uv not found, installing via pip --target")
    code = run_cmd([sys.executable, "-m", "pip", "install", "--target", str(RUNTIME), "uv", "-i", index])
    if code != 0:
        raise RuntimeError("uv 安装失败，系统缺少 pip 或网络不通")
    uv = RUNTIME / "bin" / "uv"
    if not uv.exists():
        raise RuntimeError("uv 安装后找不到可执行文件")
    return uv


def switch_source(incoming):
    if not (incoming / 'assets/config/config.example.yaml').is_file():
        raise RuntimeError('源码包缺少配置模板，已保留原环境')
    if not SRC.exists():
        incoming.rename(SRC)
        return
    previous = DATA / ('src.previous-' + secrets.token_hex(6))
    moved = []
    SRC.rename(previous)
    try:
        for rel in ('.venv', '3rdparty/WebBrowser'):
            old, new = previous / rel, incoming / rel
            if old.exists() or old.is_symlink():
                if new.parent.is_symlink():
                    raise RuntimeError('源码包含异常链接')
                new.parent.mkdir(parents=True, exist_ok=True)
                if new.exists() or new.is_symlink():
                    new.rename(previous / ('incoming-' + new.name))
                old.rename(new)
                moved.append((old, new))
        incoming.rename(SRC)
    except Exception:
        for old, new in reversed(moved):
            new.rename(old)
        previous.rename(SRC)
        raise
    shutil.rmtree(previous, ignore_errors=True)


def step_source(force=False):
    DATA.mkdir(parents=True, exist_ok=True)
    info = resolve_source()
    append_log("[install] source %s" % info["label"])
    tarball = DATA / "src.tar.gz"
    with urllib.request.urlopen(info["url"], timeout=120) as resp, tarball.open("wb") as out:
        shutil.copyfileobj(resp, out)
    if tarball.stat().st_size < 1024 * 1024:
        raise RuntimeError("源码包异常，大小不足 1MB")
    tmp = DATA / "src_extract"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    with tarfile.open(tarball, "r:gz") as tf:
        try:
            tf.extractall(tmp, filter="data")
        except TypeError:
            tf.extractall(tmp)
    roots = [p for p in tmp.iterdir() if p.is_dir()]
    if len(roots) != 1:
        raise RuntimeError("源码包结构异常")
    switch_source(roots[0])
    shutil.rmtree(tmp, ignore_errors=True)
    tarball.unlink(missing_ok=True)
    state = load_install()
    state["source_version"] = time.strftime("%Y-%m-%d %H:%M")
    state["source_ref"] = info["ref"]
    state["source_label"] = info["label"]
    state["source_channel"] = info["channel"]
    save_install(state)
    append_log("[install] source ready: %s" % SRC)


def step_runtime():
    uv = ensure_uv()
    PYTHON_DIR.mkdir(parents=True, exist_ok=True)
    env = build_env()
    code = run_cmd([str(uv), "python", "install", "3.12"], env=env)
    if code != 0:
        raise RuntimeError("Python 3.12 安装失败")
    append_log("[install] python ready")


def step_deps():
    uv = ensure_uv()
    env = build_env()
    code = run_cmd([str(uv), "venv", "--clear", "--python", "3.12", str(VENV)], cwd=SRC, env=env)
    if code != 0:
        raise RuntimeError("创建虚拟环境失败")
    requirements = DATA / "requirements-docker.txt"
    code = run_cmd(
        [str(uv), "export", "--only-group", "docker", "--format", "requirements-txt",
         "--no-hashes", "--frozen", "--output-file", str(requirements)],
        cwd=SRC, env=env,
    )
    if code != 0:
        raise RuntimeError("导出依赖清单失败")
    code = run_cmd(
        [str(uv), "pip", "install", "-r", str(requirements),
         "--index-url", env["UV_DEFAULT_INDEX"],
         "--python", str(VENV / "bin" / "python")],
        cwd=SRC, env=env,
    )
    if code != 0:
        raise RuntimeError("安装 Python 依赖失败")
    append_log("[install] deps ready")


def py_exe():
    return VENV / "bin" / "python"


ARM64_BROWSER_VERSIONS = ("158.0.8127.107", "153.0.8001.0")
X86_BROWSER_VERSIONS = ("140.0.7339.207", "153.0.8001.0", "158.0.8127.107")
BROWSER_ENV_FILE = DATA / "browser_env.json"


def _browser_lib():
    if str(PANEL_DIR) not in sys.path:
        sys.path.insert(0, str(PANEL_DIR))
    import browser_download
    return browser_download


def _browser_platform():
    return _browser_lib().detect_platform()


def fetch_file(url, target, timeout=120, **kwargs):
    """兼容旧调用：交给独立模块做续传、重试和大小校验。"""
    lib = _browser_lib()
    kwargs.setdefault("retries", 3)
    kwargs.setdefault("log", append_log)
    return lib.download_file(url, target, timeout=timeout, **kwargs)


def _install_builtin_browser():
    lib = _browser_lib()
    platform_dir = _browser_platform()
    if platform_dir == "linux-arm64":
        root = DATA / "browser_arm64"
        layout = "flat"
        versions = ARM64_BROWSER_VERSIONS
    else:
        # x86 放进上游认可的内置目录，环境变量同时指向这里
        root = SRC / "3rdparty" / "WebBrowser"
        layout = "cache"
        versions = X86_BROWSER_VERSIONS
    env = lib.install_browser(
        root=root,
        platform_dir=platform_dir,
        versions=versions,
        layout=layout,
        env_path=BROWSER_ENV_FILE,
        log=append_log,
    )
    append_log("[install] 内置浏览器就绪: %s (%s)" % (env.get("MARCH7TH_BROWSER_PATH"), platform_dir))
    return env


def download_arm64_browser():
    lib = _browser_lib()
    try:
        env = lib.install_browser(
            root=DATA / "browser_arm64",
            platform_dir="linux-arm64",
            versions=ARM64_BROWSER_VERSIONS,
            layout="flat",
            env_path=BROWSER_ENV_FILE,
            log=append_log,
        )
        append_log("[install] arm64 内置浏览器就绪: %s" % env.get("MARCH7TH_BROWSER_PATH"))
        return env
    except Exception as exc:
        raise RuntimeError("arm64 内置浏览器下载失败: %s" % exc)


def _use_system_browser():
    lib = _browser_lib()
    env = lib.find_system_browser()
    if not env:
        return None
    write_json(BROWSER_ENV_FILE, env)
    append_log("[install] 使用系统浏览器: %s / %s" % (
        env.get("MARCH7TH_BROWSER_PATH"), env.get("MARCH7TH_DRIVER_PATH")))
    return env


def _try_upstream_browser_download():
    env = build_env({"MARCH7TH_BROWSER_DOWNLOAD_USE_MIRROR": "true"})
    code = run_cmd([str(py_exe()), "build.py", "--task", "browser"], cwd=SRC, env=env)
    if code != 0:
        raise RuntimeError("上游 build.py 浏览器下载失败 (exit %s)" % code)
    lib = _browser_lib()
    root = SRC / "3rdparty" / "WebBrowser"
    installed = lib.locate_installed_browser(
        root, "linux64", layout="cache", versions=X86_BROWSER_VERSIONS
    ) or lib.locate_installed_browser(root, "linux64", layout="cache", versions=None)
    if not installed:
        raise RuntimeError("上游 build.py 已结束，但找不到可用的 chrome/chromedriver")
    write_json(BROWSER_ENV_FILE, installed)
    append_log("[install] 上游浏览器就绪: %s" % installed.get("MARCH7TH_BROWSER_PATH"))
    return installed


def step_browser():
    lib = _browser_lib()
    platform_dir = _browser_platform()
    override = lib.configured_browser()
    if override:
        write_json(BROWSER_ENV_FILE, override)
        append_log("[install] 使用指定浏览器: %s / %s" % (
            override.get("MARCH7TH_BROWSER_PATH"), override.get("MARCH7TH_DRIVER_PATH")))
        return

    errors = []
    try:
        _install_builtin_browser()
        return
    except Exception as exc:
        errors.append("内置浏览器: %s" % exc)
        append_log("[install] %s 内置浏览器下载失败，尝试回退: %s" % (platform_dir, exc))

    env = _use_system_browser()
    if env:
        return
    errors.append("系统浏览器: 未找到 chromium/chromedriver")

    if platform_dir != "linux-arm64":
        try:
            _try_upstream_browser_download()
            return
        except Exception as exc:
            errors.append("上游下载: %s" % exc)
            append_log("[install] 上游浏览器下载失败: %s" % exc)

    suffix = "。请安装 chromium 和 chromium-driver，或设置 MARCH7TH_BROWSER_PATH / MARCH7TH_DRIVER_PATH"
    if platform_dir == "linux-arm64":
        raise RuntimeError("arm64 浏览器不可用：%s%s" % ("；".join(errors), suffix))
    raise RuntimeError("浏览器下载失败：%s%s" % ("；".join(errors), suffix))


def step_ocr():
    code = run_cmd([str(py_exe()), "build.py", "--task", "ocr"], cwd=SRC, env=build_env())
    if code != 0:
        raise RuntimeError("OCR 初始化失败")
    append_log("[install] ocr ready")


def link_or_copy(src, dst):
    if dst.exists() or dst.is_symlink():
        if dst.is_symlink() or dst.is_file():
            dst.unlink()
        else:
            shutil.rmtree(dst, ignore_errors=True)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        os.symlink(src, dst)
    else:
        shutil.copytree(src, dst)


def install_scheduler_cron():
    scheduler = PANEL_DIR / "scheduler.py"
    python = VENV / "bin" / "python"
    if not python.exists() or not scheduler.exists():
        return
    line = "* * * * * M7A_DATA_DIR=%s M7A_APP_DEST=%s %s %s >> %s 2>&1" % (
        DATA, PANEL_DIR.parent, python, scheduler, DATA / "scheduler.log")
    try:
        result = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=10)
        lines = [item for item in (result.stdout or "").splitlines() if "panel/scheduler.py" not in item]
        subprocess.run(["crontab", "-"], input="\n".join(lines + [line]) + "\n", text=True, timeout=10, check=True)
        append_log("[install] cron updated")
    except Exception as exc:
        append_log("[install] cron update failed: %s" % exc)


def step_finalize():
    LOGS.mkdir(parents=True, exist_ok=True)
    BROWSER.mkdir(parents=True, exist_ok=True)
    # config
    if not CONFIG.exists():
        example = SRC / "assets/config/config.example.yaml"
        if not example.exists():
            raise RuntimeError("找不到配置模板")
        shutil.copy2(example, CONFIG)
    # logs 软链
    link_or_copy(LOGS, SRC / "logs")
    # config 软链
    link_or_copy(CONFIG, SRC / "config.yaml")
    # browser profile 软链
    profile = SRC / "3rdparty/WebBrowser/UserProfile"
    profile.parent.mkdir(parents=True, exist_ok=True)
    link_or_copy(BROWSER, profile)
    try:
        install_scheduler_cron()
    except Exception:
        pass
    try:
        regenerate_schema()
        append_log("[install] schema regenerated")
    except Exception as exc:
        append_log("[install] schema regenerate failed: %s" % exc)
    append_log("[install] finalize done")


STEP_FUNCS = {
    "source": step_source,
    "runtime": step_runtime,
    "deps": step_deps,
    "browser": step_browser,
    "ocr": step_ocr,
    "finalize": step_finalize,
}

_install_lock = threading.Lock()
_install_thread = None


def install_worker(force=False, update_only=False):
    state = load_install()
    state["status"] = "running"
    state["error"] = None
    state["started_at"] = now_text()
    state["finished_at"] = None
    steps = [item for item in INSTALL_STEPS if not update_only or item[0] in ("source", "finalize")]
    if force:
        for key, _ in steps:
            state["steps"][key] = "pending"
    save_install(state)
    append_log("\n===== install start %s =====" % now_text())
    for key, label in steps:
        state = load_install()
        if state["steps"].get(key) == "done":
            continue
        set_step(key, "running")
        append_log("[install] %s" % label)
        try:
            STEP_FUNCS[key]()
        except Exception as exc:
            set_step(key, "failed", str(exc))
            state = load_install()
            state["status"] = "failed"
            state["finished_at"] = now_text()
            save_install(state)
            append_log("[install] FAILED %s: %s" % (label, exc))
            return
        set_step(key, "done")
    state = load_install()
    state["status"] = "done"
    state["current"] = None
    state["finished_at"] = now_text()
    save_install(state)
    append_log("[install] all done %s" % now_text())


def start_install(force=False, update_only=False):
    global _install_thread
    with _install_lock:
        if _install_thread and _install_thread.is_alive():
            return False, "安装正在进行"
        _install_thread = threading.Thread(target=install_worker, args=(force, update_only), daemon=True)
        _install_thread.start()
        return True, None


# ---------------------------------------------------------------- task

_task_proc = None


def task_snapshot():
    state = read_json(TASK_STATE, {"status": "idle"})
    pid = state.get("pid")
    if state.get("status") == "running" and pid:
        if not process_alive(pid):
            state["status"] = "finished"
            state["finished_at"] = now_text()
            state["exit_code"] = None
            save_task(state)
    return state


def save_task(state):
    write_json(TASK_STATE, state)


def process_alive(pid):
    try:
        os.kill(int(pid), 0)
    except Exception:
        return False
    try:
        stat = Path("/proc/%s/stat" % pid).read_text()
        if stat.rsplit(")", 1)[-1].split()[0] == "Z":
            return False
    except Exception:
        pass
    return True


def cleanup_browser():
    """清掉上次残留的 Chrome/驱动和用户目录锁，避免第二次启动失败。"""
    profile = str(BROWSER)
    patterns = [
        "--user-data-dir=" + profile,
        "chromedriver.*" + profile,
    ]
    for pattern in patterns:
        try:
            subprocess.run(["pkill", "-f", "--", pattern], timeout=5)
        except Exception:
            pass
    for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        target = BROWSER / name
        try:
            if target.is_symlink() or target.exists():
                target.unlink()
        except Exception:
            pass


def ensure_headless_config(overrides=None):
    """NAS 没有显示器，未登录时不能切有窗口模式，否则浏览器必起不来。"""
    text = read_config_text()
    if not text:
        return
    repaired = repair_select_values(text)
    text_before = text
    text = repaired
    for key, value in (overrides or {}).items():
        if len(scalar_pattern(key).findall(text)) > 1:
            raise ValueError('配置项重复，请检查：%s' % key)
        text = set_scalar(text, key, value)
    changed = text_before != text
    if parse_bool(get_scalar(text, "browser_headless_restart_on_not_logged_in"), True):
        text = set_scalar(text, "browser_headless_restart_on_not_logged_in", False)
        changed = True
    if not parse_bool(get_scalar(text, "browser_headless_enable"), False):
        text = set_scalar(text, "browser_headless_enable", True)
        changed = True
    if changed:
        backup_config()
        tmp = CONFIG.with_name(CONFIG.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, CONFIG)


def change_device(payload):
    choice = device_mode.selection(payload)
    with device_mode.exclusive(DATA):
        if task_snapshot().get('status') == 'running':
            raise ValueError('任务运行中，请先停止任务再切换设备')
        if not installed():
            raise ValueError('请先完成资源安装')
        device_mode.validate(choice, DATA, SRC, build_env())
        device_mode.save(DATA, choice)
    return device_mode.view(choice, TASK_NAME)


def start_task(task_id):
    try:
        with device_mode.exclusive(DATA):
            return _start_task_locked(task_id)
    except (ValueError, OSError) as exc:
        return False, str(exc)


def _start_task_locked(task_id):
    global _task_proc
    if not isinstance(task_id, str) or task_id not in TASK_NAME:
        return False, "未知任务"
    if not installed():
        return False, "资源还没装好"
    state = task_snapshot()
    if state.get("status") == "running" and process_alive(state.get("pid")):
        return False, "已有任务在运行：%s" % state.get("name", state.get("task"))
    choice = device_mode.load(DATA)
    adb = choice['mode'] == 'adb'
    if task_id not in device_mode.view(choice, TASK_NAME)['allowed_tasks']:
        return False, '当前运行方式不支持此任务，未执行'
    if not CONFIG.is_file():
        return False, '配置文件不存在，请先完成资源安装'
    env = build_env({
        'M7A_DATA_DIR': str(DATA),
        "MARCH7TH_CLOUD_GAME_ENABLE": "false" if adb else "true",
        "MARCH7TH_BROWSER_HEADLESS_ENABLE": "true",
        "MARCH7TH_DOCKER_STARTED": "true",
        "MARCH7TH_LOG_LEVEL": "INFO",
        "TZ": os.environ.get("TZ", "Asia/Shanghai"),
    })
    env["PATH"] = str(VENV / "bin") + os.pathsep + env.get("PATH", "")
    env.pop('M7A_SESSION_LAYOUT', None)
    if adb:
        overrides = device_mode.validate(choice, DATA, SRC, env)
        ensure_headless_config(overrides)
        browser_env = {}
    else:
        ensure_headless_config({'control_backend': 'cloud', 'ui_profile': 'pc_1080'})
        cleanup_browser()
        browser_env = read_json(DATA / 'browser_env.json', {})
    if isinstance(browser_env, dict):
        for key, value in browser_env.items():
            if value:
                env[str(key)] = str(value)
    log_path = DATA / "task.log"
    handle = log_path.open("a", encoding="utf-8")
    handle.write("\n===== %s %s =====\n" % (now_text(), TASK_NAME[task_id]))
    handle.flush()
    try:
        proc = subprocess.Popen(
            [str(py_exe()), "main.py", task_id, "--after-finish", "None"],
            cwd=str(SRC), env=env, stdout=handle, stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except Exception as exc:
        return False, "启动失败：%s" % exc
    finally:
        handle.close()
    _task_proc = proc
    save_task({
        "task": task_id,
        "name": TASK_NAME[task_id],
        "mode": choice['mode'],
        "pid": proc.pid,
        "status": "running",
        "started_at": now_text(),
        "finished_at": None,
        "exit_code": None,
    })
    return True, None


def stop_task():
    state = task_snapshot()
    if state.get("status") != "running":
        return False, "当前没有运行中的任务"
    pid = state.get("pid")
    try:
        os.killpg(int(pid), signal.SIGTERM)
    except Exception:
        try:
            os.kill(int(pid), signal.SIGTERM)
        except Exception:
            pass
    for _ in range(10):
        if not process_alive(pid):
            break
        time.sleep(0.5)
    if process_alive(pid):
        try:
            os.killpg(int(pid), signal.SIGKILL)
        except Exception:
            pass
    state["status"] = "stopped"
    state["finished_at"] = now_text()
    save_task(state)
    return True, None


def poll_task():
    global _task_proc
    state = read_json(TASK_STATE, {"status": "idle"})
    if state.get("status") != "running":
        return
    pid = state.get("pid")
    if not pid:
        return
    code = None
    if _task_proc and _task_proc.pid == int(pid):
        code = _task_proc.poll()
        if code is None:
            return
    elif process_alive(pid):
        return
    state["exit_code"] = code
    state["finished_at"] = now_text()
    state["status"] = "success" if code == 0 else ("failed" if code is not None else "finished")
    save_task(state)


def _profile_has_login():
    if not BROWSER.exists():
        return False
    candidates = []
    for pattern in ("Default/Cookies", "*/Default/Cookies", "Default/Network/Cookies", "*/Default/Network/Cookies"):
        candidates.extend(BROWSER.glob(pattern))
    for target in candidates:
        try:
            if target.is_file() and target.stat().st_size > 100:
                return True
        except Exception:
            pass
    return False


ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def clean_lines(path, count):
    return [ANSI_RE.sub("", line) for line in tail_lines(path, count)]


def account_state():
    profile_exists = _profile_has_login()
    uid = None
    nickname = None
    for folder in (SRC / "userdata" / "gacha", SRC / "gacha", DATA / "gacha"):
        if not folder.is_dir():
            continue
        for item in folder.glob("*.json"):
            data = read_json(item, None)
            if isinstance(data, dict):
                if not uid:
                    value = data.get("uid") or data.get("UID")
                    if value:
                        uid = str(value)
                if not nickname:
                    nickname = data.get("nickname") or data.get("nick_name") or data.get("name")
            if not uid and item.stem.isdigit():
                uid = item.stem
            if uid and nickname:
                break
        if uid:
            break
    if not uid:
        for name in ("characters.json", "userdata/characters.json"):
            data = read_json(SRC / name, None)
            if isinstance(data, dict):
                value = data.get("uid") or data.get("UID")
                if value:
                    uid = str(value)
                nickname = nickname or data.get("nickname") or data.get("name")
                break
    if not uid:
        log_path = latest_log()
        if log_path:
            text = "".join(tail_lines(log_path, 300))
            match = re.search(r"UID[：:\s]*(\d{6,})", text)
            if match:
                uid = match.group(1)
    mtime = None
    if BROWSER.exists():
        try:
            mtime = int(BROWSER.stat().st_mtime)
        except Exception:
            pass
    return {"logged_in": bool(profile_exists or uid), "uid": uid, "nickname": nickname, "profile_mtime": mtime}


def account_relogin():
    if not installed():
        return False, "资源还没装好"
    stop_task()
    if BROWSER.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        BROWSER.rename(DATA / ("browser.bak." + stamp))
    BROWSER.mkdir(parents=True, exist_ok=True)
    profile = SRC / "3rdparty/WebBrowser/UserProfile"
    try:
        if profile.is_symlink() or profile.exists():
            if profile.is_symlink() or profile.is_file():
                profile.unlink()
            else:
                shutil.rmtree(profile, ignore_errors=True)
        if os.name == "posix":
            os.symlink(BROWSER, profile)
    except Exception:
        pass
    return start_task("main")


def account_clear():
    stop_task()
    if BROWSER.exists():
        shutil.rmtree(BROWSER, ignore_errors=True)
    BROWSER.mkdir(parents=True, exist_ok=True)
    return True, None


CHARACTER_NAMES = SRC / "assets/config/character_names.json"
ACCOUNTS = DATA / "accounts"


def character_names():
    data = read_json(CHARACTER_NAMES, {})
    return data if isinstance(data, dict) else {}


def list_accounts():
    if not ACCOUNTS.is_dir():
        return []
    return sorted(p.name for p in ACCOUNTS.iterdir() if p.is_dir())


def _profile_ignore(path, names):
    skip = set()
    for name in names:
        if name in ("SingletonLock", "SingletonSocket", "SingletonCookie") or name.endswith(".lock"):
            skip.add(name)
            continue
        try:
            st = os.lstat(os.path.join(path, name))
            if stat.S_ISSOCK(st.st_mode) or stat.S_ISFIFO(st.st_mode):
                skip.add(name)
        except Exception:
            skip.add(name)
    return skip


def _copy_profile(source, dest):
    shutil.copytree(source, dest, ignore=_profile_ignore, symlinks=True)


def save_account(name):
    if not _profile_has_login():
        return False, "当前没有登录态，先扫码登录再保存"
    safe = re.sub(r"[^\w\u4e00-\u9fff-]", "_", (name or "").strip())
    if not safe:
        return False, "名字不能为空"
    dest = ACCOUNTS / safe
    ACCOUNTS.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    _copy_profile(BROWSER, dest)
    return True, None


def _relink_profile():
    profile = SRC / "3rdparty/WebBrowser/UserProfile"
    try:
        if profile.is_symlink() or profile.exists():
            if profile.is_symlink() or profile.is_file():
                profile.unlink()
            else:
                shutil.rmtree(profile, ignore_errors=True)
        if os.name == "posix":
            os.symlink(BROWSER, profile)
    except Exception:
        pass


def switch_account(name):
    source = ACCOUNTS / (name or "")
    if not source.is_dir():
        return False, "存档不存在"
    stop_task()
    if BROWSER.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        BROWSER.rename(DATA / ("browser.bak." + stamp))
    shutil.copytree(source, BROWSER, ignore=_profile_ignore, symlinks=True)
    _relink_profile()
    return start_task("game")


def prelogin():
    return start_task("game")


def backup_data():
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = DATA / ("backup-" + stamp)
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    if (DATA / 'accounts').is_dir():
        shutil.copytree(DATA / 'accounts', dest / 'accounts', ignore=_profile_ignore, symlinks=True, dirs_exist_ok=True)
    if CONFIG.is_file():
        shutil.copy2(CONFIG, dest / "config.yaml")
    if LOGS.is_dir():
        shutil.copytree(LOGS, dest / "logs", ignore=shutil.ignore_patterns("runs"), dirs_exist_ok=True)
    return True, str(dest)


# ---------------------------------------------------------------- schedule

def load_schedule():
    data = read_json(SCHEDULE, None)
    if not isinstance(data, list):
        return []
    return data


def scheduler_tick():
    if not installed():
        return
    schedule = load_schedule()
    state = read_json(SCHEDULE_STATE, {})
    now = datetime.now()
    minute_key = now.strftime("%Y-%m-%d %H:%M")
    changed = False
    for index, job in enumerate(schedule):
        if not isinstance(job, dict) or not job.get("enabled", True):
            continue
        if str(job.get("time") or "") != now.strftime("%H:%M"):
            continue
        fire_key = "%s@%s" % (minute_key, index)
        if state.get(fire_key):
            continue
        if job.get('task') == 'adb_check':
            ok, error = False, '安卓自检只能手动运行'
        else:
            ok, error = start_task(job.get("task"))
        state[fire_key] = "fired" if ok else ("skipped: %s" % error)
        changed = True
    if changed:
        today = now.strftime("%Y-%m-%d")
        write_json(SCHEDULE_STATE, {k: v for k, v in state.items() if k[:10] >= today})


def scheduler_tick_locked():
    lock_path = DATA / "scheduler.lock"
    try:
        import fcntl
        with open(lock_path, "a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            scheduler_tick()
    except BlockingIOError:
        return


def scheduler_loop():
    while True:
        try:
            poll_task()
        except Exception as exc:
            print("poll error:", exc, flush=True)
        try:
            scheduler_tick_locked()
        except Exception as exc:
            print("schedule error:", exc, flush=True)
        time.sleep(15)


# ---------------------------------------------------------------- config

def read_config_text():
    try:
        return CONFIG.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""


def scalar_pattern(key):
    return re.compile(r"^(" + re.escape(key) + r":)[ \t]*(.*)$", re.M)


def get_scalar(text, key, default=None):
    match = scalar_pattern(key).search(text)
    if not match:
        return default
    raw = match.group(2).strip()
    if raw and raw[0] in "\"'":
        quote = raw[0]
        end = raw.find(quote, 1)
        return raw[1:end] if end > 0 else raw[1:]
    return raw.split(" #", 1)[0].strip()


def yaml_value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)


def set_scalar(text, key, value):
    pattern = scalar_pattern(key)
    replacement = yaml_value(value)
    if pattern.search(text):
        def replace(match):
            raw = match.group(2)
            # Preserve a trailing YAML comment, not a hash inside a quoted value.
            comment = re.fullmatch(r'''(?:"(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^'"#].*?)([ \t]+#.*)''', raw)
            suffix = comment.group(1) if comment else (' ' + raw if raw.startswith('#') else '')
            return '%s %s%s' % (match.group(1), replacement, suffix)
        return pattern.sub(replace, text, count=1)
    if text and not text.endswith("\n"):
        text += "\n"
    return text + "%s: %s\n" % (key, replacement)


def parse_bool(value, default=False):
    if value is None:
        return default
    return str(value).strip().lower() in ("true", "1", "yes", "on")


def _key_line_index(lines, key):
    for index, line in enumerate(lines):
        if re.match(r"^" + re.escape(key) + r":", line):
            return index
    return -1


def _block_end(lines, start):
    last = start
    index = start + 1
    while index < len(lines):
        line = lines[index]
        if line.strip() == "":
            probe = index + 1
            while probe < len(lines) and lines[probe].strip() == "":
                probe += 1
            if probe < len(lines) and lines[probe].startswith((" ", "\t", "-")):
                index = probe
                continue
            break
        if line.startswith((" ", "\t", "-")):
            last = index
            index += 1
            continue
        break
    return last + 1


def get_team(text, key):
    lines = text.splitlines()
    index = _key_line_index(lines, key)
    if index < 0:
        return []
    rest = lines[index][lines[index].find(":") + 1:]
    inline = rest.split("#", 1)[0].strip()
    value = None
    if inline and inline not in ("[]", "null", "~"):
        try:
            value = __import__("ast").literal_eval(inline)
        except Exception:
            return []
    else:
        end = _block_end(lines, index)
        block = [line.strip() for line in lines[index + 1:end] if line.strip()]
        parsed = []
        cursor = 0
        while cursor < len(block):
            item = block[cursor]
            if not item.startswith("- "):
                cursor += 1
                continue
            content = item[2:].strip()
            if content.startswith("- "):
                name = content[2:].strip()
                count = 0
                if cursor + 1 < len(block) and re.match(r"^- -?\d+$", block[cursor + 1]):
                    try:
                        count = int(block[cursor + 1][2:].strip())
                    except Exception:
                        count = 0
                    cursor += 1
                parsed.append([name, count])
            else:
                try:
                    v = __import__("ast").literal_eval(content)
                    if isinstance(v, (list, tuple)) and len(v) >= 2:
                        parsed.append([str(v[0]), int(v[1]) if isinstance(v[1], int) else 0])
                except Exception:
                    pass
            cursor += 1
        value = parsed
    if not isinstance(value, list):
        return []
    result = []
    for item in value:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            result.append([str(item[0]), int(item[1]) if isinstance(item[1], int) else 0])
    return result


def set_team(text, key, team):
    cleaned = []
    for item in team[:4]:
        name = str(item[0]).strip() if item else ""
        count = int(item[1]) if len(item) > 1 and str(item[1]).strip() not in ("", "-") else 0
        if name:
            cleaned.append([name, count])
    lines = text.splitlines()
    index = _key_line_index(lines, key)
    new_block = ["  - " + repr(item) for item in cleaned] or ["  []"]
    if index < 0:
        lines.append(key + ":")
        lines.extend(new_block)
        return "\n".join(lines) + "\n"
    head = lines[index]
    colon = head.find(":")
    comment = ""
    rest = head[colon + 1:]
    if "#" in rest:
        comment = "  " + rest[rest.find("#"):].strip()
    lines[index:_block_end(lines, index)] = [head[:colon + 1] + comment] + new_block
    return "\n".join(lines) + "\n"


def config_form():
    text = read_config_text()
    scalars = {}
    for field in FORM_FIELDS:
        if field["type"] == "bool":
            scalars[field["key"]] = parse_bool(get_scalar(text, field["key"]))
        elif field['type'] == 'select':
            key = field['key']
            scalars[key] = get_value(text, key, 'select', schema_fields().get(key, field))
        else:
            scalars[field["key"]] = get_scalar(text, field["key"], "")
    teams = {key: get_team(text, key) for key, _ in TEAM_KEYS}
    return {"scalars": scalars, "teams": teams}


def backup_config():
    if CONFIG.is_file():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        try:
            CONFIG.with_name(CONFIG.name + ".bak." + stamp).write_bytes(CONFIG.read_bytes())
        except Exception:
            pass


SCHEMA_RUNTIME = DATA / "schema.json"
SCHEMA_FILE = SCHEMA_RUNTIME if SCHEMA_RUNTIME.exists() else PANEL_DIR / "schema.json"
_schema_cache = None


def schema_file():
    return SCHEMA_RUNTIME if SCHEMA_RUNTIME.exists() else SCHEMA_FILE


def regenerate_schema():
    gen = PANEL_DIR / "gen_schema_runtime.py"
    if not gen.exists():
        return False
    env = build_env({"M7A_SRC": str(SRC), "M7A_SCHEMA_OUT": str(SCHEMA_RUNTIME)})
    subprocess.run([str(py_exe()), str(gen)], cwd=str(PANEL_DIR), env=env, timeout=180,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    global _schema_cache
    _schema_cache = read_json(SCHEMA_RUNTIME, _schema_cache or {"pages": []})
    return True


def load_schema():
    global _schema_cache
    if _schema_cache is None:
        _schema_cache = read_json(schema_file(), {"pages": []})
    return _schema_cache


def schema_fields():
    return {field['key']: field for page in load_schema().get('pages', [])
            for group in page.get('groups', []) for field in group.get('fields', [])}


def schema_types():
    return {key: field['type'] for key, field in schema_fields().items()}


# Sliders accept intermediate values, not only the discrete schema presets.
SLIDER_LIMITS = {'browser_scale_factor': (0.5, 2), 'cloud_game_max_queue_time': (10, 120),
                 'cloud_game_login_timeout': (5, 60)}


def select_value(field, value, *, validate=False):
    kind = field.get('value_type', 'string')
    key = field['key']
    invalid = ValueError('无效选项：%s' % key)
    if value is None or isinstance(value, (dict, list)):
        raise invalid
    raw = str(value).strip()
    if kind == 'bool':
        if raw.lower() not in ('true', 'false', '1', '0', 'yes', 'no', 'on', 'off'):
            raise invalid
        result = parse_bool(raw)
    elif kind == 'number':
        if isinstance(value, bool) or not re.fullmatch(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?', raw):
            raise invalid
        result = float(raw)
        if not math.isfinite(result):
            raise invalid
        if type(field.get('default')) is int and not result.is_integer():
            raise invalid
        if result.is_integer() and type(field.get('default')) is not float:
            result = int(result)
        if key == 'refresh_hour' and (type(result) is not int or not 0 <= result <= 23):
            raise invalid
    else:
        result = str(value)
    if validate:
        if key in SLIDER_LIMITS:
            low, high = SLIDER_LIMITS[key]
            if not low <= result <= high:
                raise invalid
        elif field.get('options'):
            options = (o['value'] if isinstance(o, dict) else o for o in field['options'])
            if not any(result == select_value(field, option) for option in options):
                raise invalid
    return result


def repair_select_values(text):
    for key, field in schema_fields().items():
        if field['type'] != 'select' or field.get('value_type') not in ('number', 'bool') or '.' in key:
            continue
        match = scalar_pattern(key).search(text)
        if match and match.group(2).startswith(('"', "'")):
            value = select_value(field, get_scalar(text, key))
            text = set_scalar(text, key, value)
    return text


def get_block_value(text, key):
    lines = text.splitlines()
    index = _key_line_index(lines, key)
    if index < 0:
        return None
    inline = lines[index][lines[index].find(":") + 1:].split("#", 1)[0].strip()
    if inline and inline not in ("[]", "{}", "null", "~"):
        try:
            return __import__("ast").literal_eval(inline)
        except Exception:
            return inline
    end = _block_end(lines, index)
    block = "\n".join(lines[index + 1:end]).strip()
    if not block:
        return None
    try:
        return __import__("ast").literal_eval(block)
    except Exception:
        return None


def get_value(text, key, ftype, field=None):
    if "." in key:
        base, sub = key.split(".", 1)
        obj = get_block_value(text, base)
        if not isinstance(obj, dict) or sub not in obj:
            return ''
        raw = obj[sub]
        if ftype == 'select':
            try:
                return select_value(field or schema_fields().get(key, {'key': key}), raw)
            except ValueError:
                return None
        return raw
    if ftype == "team":
        return get_team(text, key)
    if ftype == "kv_select":
        try:
            import yaml
            data = yaml.safe_load(text) or {}
            value = data.get(key)
            return value if isinstance(value, dict) else None
        except Exception:
            return None
    if ftype in ("power_plan", "kv", "kv_number", "friend_list", "team_list", "template", "channels"):
        return get_block_value(text, key)
    raw = get_scalar(text, key)
    if ftype == 'select' and raw is not None:
        field = field or schema_fields().get(key, {'key': key})
        try:
            return select_value(field, raw)
        except ValueError:
            return None
    if ftype == "switch":
        return parse_bool(raw)
    if ftype == "number":
        try:
            return int(raw)
        except Exception:
            try:
                return float(raw)
            except Exception:
                return 0
    return raw if raw is not None else ""


def set_json_value(text, key, value):
    payload = json.dumps(value, ensure_ascii=False)
    lines = text.splitlines()
    index = _key_line_index(lines, key)
    if index >= 0:
        end = _block_end(lines, index)
        lines[index:end] = ["%s: %s" % (key, payload)]
        return "\n".join(lines) + "\n"
    if text and not text.endswith("\n"):
        text += "\n"
    return text + "%s: %s\n" % (key, payload)


def set_value(text, key, ftype, value, field=None):
    if ftype == 'select':
        field = field or schema_fields().get(key, {'key': key})
        value = select_value(field, value, validate=True)
        if '.' not in key:
            return set_scalar(text, key, value)
    if "." in key:
        base, sub = key.split(".", 1)
        obj = get_block_value(text, base)
        if not isinstance(obj, dict):
            obj = {}
        obj[sub] = value
        return set_json_value(text, base, obj)
    if ftype == "team":
        return set_team(text, key, value if isinstance(value, list) else [])
    if ftype in ("power_plan", "kv", "kv_number", "friend_list", "team_list", "template", "channels", "kv_select"):
        return set_json_value(text, key, value)
    if ftype == "switch":
        return set_scalar(text, key, bool(value))
    if ftype == "number":
        try:
            return set_scalar(text, key, int(value))
        except Exception:
            return set_scalar(text, key, value)
    return set_scalar(text, key, "" if value is None else str(value))


def apply_values(payload):
    text = read_config_text()
    if not text:
        return False, "config.yaml 还没生成"
    fields = schema_fields()
    values = payload.get('values') if isinstance(payload, dict) else None
    if not isinstance(values, dict):
        return False, '配置值格式不正确'
    try:
        for key, value in values.items():
            if key in fields:
                text = set_value(text, key, fields[key]['type'], value, fields[key])
    except ValueError as exc:
        return False, str(exc)
    try:
        text = repair_select_values(text)
        import yaml
        yaml.safe_load(text)
    except ImportError:
        pass
    except Exception as exc:
        return False, "配置格式校验失败：%s" % exc
    backup_config()
    tmp = CONFIG.with_name(CONFIG.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, CONFIG)
    return True, None


def apply_config_form(payload):
    text = read_config_text()
    if not text:
        return False, "config.yaml 还没生成"
    scalars = payload.get("scalars") or {}
    for field in FORM_FIELDS:
        key = field["key"]
        if key not in scalars:
            continue
        value = scalars[key]
        if field["type"] == "bool":
            text = set_scalar(text, key, bool(value))
        elif field["type"] == "select":
            try:
                text = set_value(text, key, 'select', value, {**field, **schema_fields().get(key, {})})
            except ValueError as exc:
                return False, str(exc)
        else:
            text = set_scalar(text, key, str(value))
    teams = payload.get("teams") or {}
    valid = {key for key, _ in TEAM_KEYS}
    for key, team in teams.items():
        if key in valid and isinstance(team, list):
            text = set_team(text, key, team)
    try:
        text = repair_select_values(text)
    except ValueError as exc:
        return False, str(exc)
    backup_config()
    tmp = CONFIG.with_name(CONFIG.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, CONFIG)
    return True, None


def _read_exact(sock, count):
    buf = b""
    while len(buf) < count:
        chunk = sock.recv(count - len(buf))
        if not chunk:
            raise ConnectionError("websocket closed")
        buf += chunk
    return buf


def _ws_connect(host, port, path):
    sock = socket.create_connection((host, port), timeout=5)
    key = base64.b64encode(os.urandom(16)).decode()
    request = (
        "GET %s HTTP/1.1\r\nHost: %s:%s\r\nUpgrade: websocket\r\n"
        "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n"
    ) % (path, host, port, key)
    sock.sendall(request.encode())
    response = b""
    while b"\r\n\r\n" not in response:
        chunk = sock.recv(4096)
        if not chunk:
            raise ConnectionError("handshake failed")
        response += chunk
    return sock


def _ws_send(sock, text):
    data = text.encode()
    header = bytearray([0x81])
    mask = os.urandom(4)
    length = len(data)
    if length < 126:
        header.append(0x80 | length)
    elif length < 65536:
        header.append(0x80 | 126)
        header += struct.pack(">H", length)
    else:
        header.append(0x80 | 127)
        header += struct.pack(">Q", length)
    header += mask
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
    sock.sendall(bytes(header) + masked)


def _ws_recv(sock):
    payload = b""
    while True:
        head = _read_exact(sock, 2)
        fin = head[0] & 0x80
        opcode = head[0] & 0x0F
        masked = head[1] & 0x80
        length = head[1] & 0x7F
        if length == 126:
            length = struct.unpack(">H", _read_exact(sock, 2))[0]
        elif length == 127:
            length = struct.unpack(">Q", _read_exact(sock, 8))[0]
        mask = _read_exact(sock, 4) if masked else None
        data = _read_exact(sock, length)
        if mask:
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        if opcode == 0x8:
            raise ConnectionError("closed")
        if opcode == 0x9:
            continue
        payload += data
        if fin:
            return payload


def _debug_port():
    proc = Path("/proc")
    if not proc.is_dir():
        return None
    for pid_dir in proc.iterdir():
        if not pid_dir.name.isdigit():
            continue
        try:
            raw = (pid_dir / "cmdline").read_bytes().decode("utf-8", "replace")
        except Exception:
            continue
        if "m7a" not in raw:
            continue
        for arg in raw.split("\0"):
            if arg.startswith("--remote-debugging-port="):
                try:
                    return int(arg.split("=", 1)[1])
                except ValueError:
                    return None
    return None


def cdp_screenshot():
    port = _debug_port()
    if not port:
        return None
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/json" % port, timeout=3) as resp:
            pages = json.loads(resp.read())
    except Exception:
        return None
    target = None
    for page in pages:
        if page.get("type") == "page" and page.get("webSocketDebuggerUrl"):
            target = page["webSocketDebuggerUrl"]
            break
    if not target:
        return None
    parsed = urlparse(target)
    sock = None
    try:
        sock = _ws_connect(parsed.hostname, parsed.port, parsed.path)
        _ws_send(sock, json.dumps({"id": 1, "method": "Page.captureScreenshot",
                                   "params": {"format": "jpeg", "quality": 60}}))
        for _ in range(20):
            message = json.loads(_ws_recv(sock))
            if message.get("id") == 1:
                data = (message.get("result") or {}).get("data")
                return base64.b64decode(data) if data else None
    except Exception:
        return None
    finally:
        if sock:
            try:
                sock.close()
            except Exception:
                pass
    return None


def panel_version():
    try:
        value = (PANEL_DIR / "VERSION").read_text(encoding="utf-8").strip()
        if value:
            return value
    except Exception:
        pass
    for manifest in (Path(__file__).resolve().parents[1] / "manifest", Path("/var/apps/com.m7a.fnos/manifest")):
        try:
            match = re.search(r"^version\s*=\s*(\S+)", manifest.read_text(encoding="utf-8"), re.M)
            if match:
                return match.group(1)
        except Exception:
            continue
    return "unknown"


def overview_reading(text, key):
    match = re.search(
        r"^%s:\s*(?:#.*)?\n\s+value:\s*([^\s#]+)\s*\n\s+timestamp:\s*([^\s#]+)" % re.escape(key),
        text, re.M)
    if not match:
        return None
    try:
        return {"value": float(match.group(1)), "timestamp": float(match.group(2))}
    except ValueError:
        return None


def _version_key(value):
    return tuple(int(part) for part in re.findall(r"\d+", str(value or "")))


def github_update():
    urls = (
        "https://api.github.com/repos/moesnow/March7thAssistant/releases/latest",
        "https://github.kotori.top/https://api.github.com/repos/moesnow/March7thAssistant/releases/latest",
    )
    for url in urls:
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "m7a-fnos"})
            with urllib.request.urlopen(request, timeout=10) as response:
                data = json.loads(response.read())
            tag = str(data.get("tag_name") or "").strip()
            if tag:
                return {"latest": tag, "url": data.get("html_url") or "", "notes": data.get("body") or ""}
        except Exception:
            continue
    return None


def check_update():
    current = str((latest_run() or {}).get("version") or "").strip()
    github = github_update()
    if github:
        latest = github["latest"]
        if current and _version_key(latest) <= _version_key(current):
            return {"ok": True, "up_to_date": True, "current": current, "latest": current, "source": "GitHub"}
        return {"ok": True, "up_to_date": False, "current": current, "latest": latest,
                "url": github["url"], "notes": github["notes"], "source": "GitHub"}
    return {"ok": False, "error": "检查更新失败：无法访问 GitHub Releases", "current": current}


def weekly_status(text):
    now = datetime.now()
    monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    start = monday.timestamp()

    def number(key):
        try:
            return float(get_scalar(text, key) or 0)
        except Exception:
            return 0.0

    def enabled(key):
        return parse_bool(get_scalar(text, key))

    items = [
        (enabled("echo_of_war_enable"), number("echo_of_war_timestamp")),
        (enabled("currencywars_enable"), number("currencywars_timestamp")),
        (enabled("weekly_divergent_enable"), number("weekly_divergent_timestamp")),
        (any(enabled(k) for k in ("forgottenhall_enable", "purefiction_enable", "apocalyptic_enable")),
         max(number("forgottenhall_timestamp"), number("purefiction_timestamp"), number("apocalyptic_timestamp"))),
    ]
    active = [(on, ts) for on, ts in items if on]
    done = sum(1 for _, ts in active if ts >= start)
    return {"done": done, "total": len(active), "week_start": start}


def uninstall_all(dry_run=True):
    names = ["src", "python", "browser", "ocr", "logs", "config.yaml", "accounts",
             "update", "updates", "browser_arm64", "browser_env.json", "schema.json", "install_state.json", "task_state.json",
             "schedule_state.json", "schedule.json", "panel.log", "scheduler.log"]
    targets = []
    for name in names:
        path = DATA / name
        if path.exists() or path.is_symlink():
            targets.append(path)
    targets.extend(DATA.glob("backup-*"))
    targets.extend(DATA.glob("config.yaml.bak*"))
    if dry_run:
        return {"ok": True, "dry_run": True, "items": [str(path) for path in targets]}
    try:
        stop_task()
    except Exception:
        pass
    try:
        result = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=10)
        lines = [line for line in (result.stdout or "").splitlines() if "panel/scheduler.py" not in line]
        subprocess.run(["crontab", "-"], input="\n".join(lines) + "\n", text=True, timeout=10)
    except Exception:
        pass
    removed = []
    for path in targets:
        try:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
            removed.append(str(path))
        except Exception:
            continue
    return {"ok": True, "removed": removed}


FPK_REPO = "Nosafari/March7thAssistant-fnos"


def client_release():
    urls = (
        "https://api.github.com/repos/%s/releases/latest" % FPK_REPO,
        "https://github.kotori.top/https://api.github.com/repos/%s/releases/latest" % FPK_REPO,
    )
    for url in urls:
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "m7a-fnos"})
            with urllib.request.urlopen(request, timeout=10) as response:
                data = json.loads(response.read())
            tag = str(data.get("tag_name") or "").strip()
            assets = data.get("assets") or []
            fpk = next((item for item in assets if str(item.get("name", "")).endswith(".fpk")), None)
            if tag:
                return {
                    "tag": tag,
                    "url": (fpk or {}).get("browser_download_url") or "",
                    "name": (fpk or {}).get("name") or "",
                    "notes": data.get("body") or "",
                }
        except Exception:
            continue
    return None


def check_client_update():
    current = panel_version()
    release = client_release()
    if not release:
        return {"ok": False, "error": "无法访问 GitHub Releases", "current": current}
    latest = release["tag"].lstrip("v")
    if _version_key(latest) <= _version_key(current):
        return {"ok": True, "up_to_date": True, "current": current, "latest": current}
    return {"ok": True, "up_to_date": False, "current": current, "latest": latest,
            "url": release["url"], "name": release["name"], "notes": release["notes"]}


def download_client_update():
    info = check_client_update()
    if not info.get("ok"):
        return False, info.get("error") or "检查更新失败"
    if info.get("up_to_date"):
        return False, "已经是最新版本"
    if not info.get("url"):
        return False, "没有找到 FPK 下载地址"
    target_dir = DATA / "updates"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / (info["name"] or ("m7a-native-" + info["latest"] + ".fpk"))
    with urllib.request.urlopen(info["url"], timeout=120) as response, target.open("wb") as out:
        shutil.copyfileobj(response, out)
    return True, str(target)


def channel_catalog_data():
    text = read_config_text()
    added = get_value(text, "notification_added_channels", "channels") or []
    try:
        if str(SRC) not in sys.path:
            sys.path.insert(0, str(SRC))
        from module.channel_catalog import CHANNELS
    except Exception:
        return {"channels": [], "added": added}
    channels = []
    for channel in CHANNELS:
        if channel.id == "winotify":
            continue
        fields = []
        for field in channel.fields:
            fields.append({
                "key": field.key, "label": field.label, "kind": field.kind,
                "description": field.description, "required": field.required,
                "secret": field.secret, "choices": list(field.choices),
                "placeholder": field.placeholder, "value": get_value(text, field.key,
                    "switch" if field.kind == "switch" else ("number" if field.kind == "number" else "text")),
            })
        channels.append({
            "id": channel.id, "name": channel.name, "description": channel.description,
            "enable_key": channel.enable_key, "enable": get_value(text, channel.enable_key, "switch"),
            "fields": fields,
        })
    return {"channels": channels, "added": added}


WORKFLOWS = DATA / "workflows"


def list_workflows():
    items = []
    if WORKFLOWS.is_dir():
        for path in sorted(WORKFLOWS.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            items.append({
                "name": path.stem,
                "title": data.get("name") or path.stem,
                "steps": len(data.get("steps") or []),
                "mtime": datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
            })
    return items


def gacha_overview():
    directory = DATA / "gacha"
    accounts = []
    if directory.is_dir():
        for path in sorted(directory.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            info = data.get("info") or {}
            records = data.get("list") or []
            uid = str(info.get("uid") or path.stem)
            five = sum(1 for row in records if str(row.get("rank_type")) == "5")
            times = [row.get("time") for row in records if row.get("time")]
            accounts.append({
                "uid": uid, "count": len(records), "five": five,
                "updated": info.get("updated") or (max(times) if times else ""),
            })
    return {"accounts": accounts}


def latest_run():
    if not RUNS.is_dir():
        return None
    active = read_json(RUNS / "active.json", None)
    if isinstance(active, dict):
        run_id = active.get("id") or active.get("run_id")
        if run_id:
            data = read_json(RUNS / (str(run_id) + ".json"), None)
            if isinstance(data, dict):
                return data
    files = [p for p in RUNS.glob("*.json") if p.name != "active.json"]
    if not files:
        return None
    newest = max(files, key=lambda p: p.stat().st_mtime)
    data = read_json(newest, None)
    return data if isinstance(data, dict) else None


def latest_log():
    candidates = []
    for folder in (LOGS, SRC / "logs"):
        if folder.is_dir():
            candidates.extend(p for p in folder.glob("*.log") if p.is_file())
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.stat().st_mtime)


# ---------------------------------------------------------------- http

TEMPLATES = PANEL_DIR / "templates"


def render_template(name, **kwargs):
    text = (TEMPLATES / name).read_text(encoding="utf-8")
    for key, value in kwargs.items():
        text = text.replace("__%s__" % key.upper(), value)
    return text


class Handler(BaseHTTPRequestHandler):
    server_version = "m7a-native/3.0"

    def log_message(self, fmt, *args):
        pass

    def is_authed(self):
        if not current_password():
            return False
        token = session_token()
        cookie = self.headers.get("Cookie") or ""
        for part in cookie.split(";"):
            key, _, value = part.strip().partition("=")
            if key == COOKIE_NAME and hmac.compare_digest(value, token):
                return True
        auth = self.headers.get("Authorization") or ""
        if auth.startswith("Bearer ") and hmac.compare_digest(auth[7:].strip(), token):
            return True
        if auth.startswith("Basic "):
            try:
                raw = base64.b64decode(auth[6:]).decode("utf-8", "replace")
                user, _, password = raw.partition(":")
                if user == USERNAME and hmac.compare_digest(password.encode(), current_password().encode()):
                    return True
            except Exception:
                pass
        return False

    def send_bytes(self, status, data, content_type="text/plain; charset=utf-8", headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def send_text(self, status, body, content_type="text/plain; charset=utf-8", headers=None):
        self.send_bytes(status, body.encode("utf-8"), content_type, headers)

    def send_json(self, status, payload):
        self.send_text(status, json.dumps(payload, ensure_ascii=False), "application/json; charset=utf-8")

    def redirect(self, location, cookie=None):
        self.send_response(302)
        self.send_header("Location", location)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def read_body(self, limit=MAX_BODY):
        length = int(self.headers.get("Content-Length") or 0)
        if length > limit:
            return None
        return self.rfile.read(length).decode("utf-8", "replace")

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/healthz":
            self.send_text(200, "ok")
            return
        if path == "/login":
            self.send_text(200, login_page(), "text/html; charset=utf-8")
            return
        if not self.is_authed():
            if path.startswith("/api/"):
                self.send_json(401, {"error": "unauthorized"})
            else:
                self.redirect("/login")
            return

        if path == "/":
            page = render_template(
                "index.html",
                tasks=json.dumps(TASKS, ensure_ascii=False),
                fields=json.dumps(FORM_FIELDS, ensure_ascii=False),
                teams=json.dumps(TEAM_KEYS, ensure_ascii=False),
            )
            self.send_text(200, page, "text/html; charset=utf-8")
            return
        if path == "/assets/avatar.png":
            file = PANEL_DIR / "assets" / "avatar.png"
            if file.is_file():
                self.send_bytes(200, file.read_bytes(), "image/png")
            else:
                self.send_text(404, "not found")
            return
        if path == "/assets/mascot.webp":
            file = PANEL_DIR / "assets" / "mascot.webp"
            if file.is_file():
                self.send_bytes(200, file.read_bytes(), "image/webp")
            else:
                self.send_text(404, "not found")
            return
        if path.startswith("/assets/poses/"):
            name = path.rsplit("/", 1)[-1]
            if re.match(r"^[a-z_]+\.webp$", name):
                file = PANEL_DIR / "assets" / "poses" / name
                if file.is_file():
                    self.send_bytes(200, file.read_bytes(), "image/webp")
                    return
            self.send_text(404, "not found")
            return
        if path == "/api/status":
            state = stale_install_check()
            config_text = read_config_text()
            overview = {
                "power": overview_reading(config_text, "overview_power"),
                "daily": overview_reading(config_text, "overview_daily_activity"),
            }
            self.send_json(200, {
                "installed": installed(),
                "install": state,
                "task": task_snapshot(),
                "overview": overview,
                "weekly": weekly_status(config_text),
                "data_dir": str(DATA),
                "mirror": load_settings().get("mirror", MIRROR),
                "channel": load_settings().get("channel", "stable"),
                "source_label": state.get("source_label"),
                "password_set": bool(current_password()),
                "auth_enabled": bool(current_password()),
                "panel_version": panel_version(),
                "arch": platform.machine(),
                "source_version": (latest_run() or {}).get("version") or state.get("source_version") or "",
            })
            return
        if path == "/api/settings":
            self.send_json(200, {
                "mirror": load_settings().get("mirror", MIRROR),
                "channel": load_settings().get("channel", "stable"),
                "password_set": bool(current_password()),
            })
            return
        if path == "/api/schema":
            self.send_json(200, load_schema())
            return
        if path == "/api/account":
            self.send_json(200, account_state())
            return
        if path == "/api/characters":
            self.send_json(200, character_names())
            return
        if path == "/api/accounts":
            self.send_json(200, {"accounts": list_accounts()})
            return
        if path == "/api/backup":
            ok, result = backup_data()
            if ok:
                self.send_json(200, {"ok": True, "path": result})
            else:
                self.send_text(500, result)
            return
        if path == "/api/run":
            run = latest_run()
            self.send_json(200, {"exists": run is not None, "run": run})
            return
        if path == "/api/live":
            data = cdp_screenshot()
            if data:
                self.send_bytes(200, data, "image/jpeg")
            else:
                self.send_text(404, "no live view")
            return
        if path == "/api/check_update":
            self.send_json(200, check_update())
            return
        if path == "/api/client_update/check":
            self.send_json(200, check_client_update())
            return
        if path == '/api/device':
            try:
                self.send_json(200, device_mode.view(device_mode.load(DATA), TASK_NAME))
            except ValueError as exc:
                self.send_json(409, {'error': str(exc)})
            return
        if path == "/api/network":
            policy = network_policy()
            self.send_json(200, dict(policy, restart=policy != ACTIVE_NETWORK, port=PORT))
            return
        if path == "/api/channels":
            self.send_json(200, channel_catalog_data())
            return
        if path == "/api/workflows":
            self.send_json(200, {"workflows": list_workflows()})
            return
        if path == "/api/workflow":
            name = (parse_qs(urlparse(self.path).query).get("name") or [""])[0]
            target = WORKFLOWS / (name + ".json")
            if re.fullmatch(r"[\w\u4e00-\u9fff-]{1,40}", name) and target.is_file():
                self.send_json(200, json.loads(target.read_text(encoding="utf-8")))
            else:
                self.send_text(404, "not found")
            return
        if path == "/api/values":
            text = read_config_text()
            values = {key: get_value(text, key, field['type'], field) for key, field in schema_fields().items()}
            self.send_json(200, values)
            return
        if path == "/api/install/log":
            query = parse_qs(urlparse(self.path).query)
            try:
                count = max(1, min(MAX_LOG_LINES, int(query.get("n", ["200"])[0])))
            except ValueError:
                count = 200
            if INSTALL_LOG.is_file():
                self.send_text(200, "".join(clean_lines(INSTALL_LOG, count)))
            else:
                self.send_text(200, "")
            return
        if path == "/api/tasks":
            self.send_json(200, TASKS)
            return
        if path == "/api/logs":
            query = parse_qs(urlparse(self.path).query)
            try:
                count = max(1, min(MAX_LOG_LINES, int(query.get("n", ["200"])[0])))
            except ValueError:
                count = 200
            log_path = latest_log()
            if not log_path:
                self.send_text(200, "", headers={"X-Log-File": ""})
                return
            try:
                lines = clean_lines(log_path, count)
            except Exception as exc:
                self.send_text(500, "读取日志失败：%s" % exc)
                return
            self.send_text(200, "".join(lines).lstrip("\ufeff"), headers={"X-Log-File": log_path.name})
            return
        if path == "/api/qrcode":
            qr = LOGS / "qrcode_login.png"
            if qr.is_file():
                stat = qr.stat()
                self.send_json(200, {"exists": True, "mtime": int(stat.st_mtime), "mtime_text": fmt_ts(stat.st_mtime)})
            else:
                self.send_json(200, {"exists": False})
            return
        if path == "/api/qrcode.png":
            qr = LOGS / "qrcode_login.png"
            if qr.is_file():
                self.send_bytes(200, qr.read_bytes(), "image/png")
            else:
                self.send_text(404, "not found")
            return
        if path == "/api/config":
            if not CONFIG.is_file():
                self.send_text(404, "config.yaml 还没生成")
                return
            self.send_text(200, read_config_text())
            return
        if path == "/api/form":
            self.send_json(200, config_form())
            return
        if path == "/api/schedule":
            self.send_json(200, load_schedule())
            return
        if path == "/logout":
            self.redirect("/login", cookie="%s=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax" % COOKIE_NAME)
            return
        self.send_text(404, "not found")

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/login":
            body = self.read_body(8192) or ""
            password = (parse_qs(body).get("password") or [""])[0]
            expected = current_password()
            if expected and hmac.compare_digest(password.encode(), expected.encode()):
                cookie = "%s=%s; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000" % (COOKIE_NAME, session_token())
                self.redirect("/", cookie=cookie)
            else:
                self.send_text(401, login_page('密码不正确'), "text/html; charset=utf-8")
            return
        if not self.is_authed():
            self.send_json(401, {"error": "unauthorized"})
            return
        body = self.read_body()

        if path == "/api/backup":
            ok, result = backup_data()
            if ok:
                self.send_json(200, {"ok": True, "path": result})
            else:
                self.send_text(500, result)
            return
        if path == "/api/uninstall":
            try:
                payload = json.loads(body or "{}")
            except Exception:
                payload = {}
            confirmed = isinstance(payload, dict) and payload.get('dry_run') is False and payload.get('confirm') == 'uninstall-resources'
            self.send_json(200, uninstall_all(dry_run=not confirmed))
            return
        if path in ('/api/device', '/api/device/inspect'):
            if self.headers.get_content_type() != 'application/json':
                self.send_json(415, {'error': '请使用 JSON 请求'})
                return
            try:
                if path.endswith('/inspect'):
                    result = adb_device.inspect_devices(DATA, build_env())
                else:
                    result = change_device(json.loads(body or '{}'))
                self.send_json(200, result)
            except (ValueError, OSError) as exc:
                self.send_json(400, {'error': str(exc)})
            return
        if path == "/api/network":
            try:
                data = json.loads(body or "{}")
                policy = save_network(data)
                self.send_json(200, dict(policy, ok=True, restart=policy != ACTIVE_NETWORK, port=PORT))
            except ValueError as exc:
                self.send_text(400, str(exc))
            except Exception as exc:
                self.send_text(500, "保存失败：%s" % exc)
            return
        if path == "/api/client_update/download":
            ok, result = download_client_update()
            if ok:
                self.send_json(200, {"ok": True, "path": result})
            else:
                self.send_text(409, result)
            return
        if path == "/api/upload/banner":
            try:
                payload = json.loads(body or "{}")
                raw = str(payload.get("data") or "")
                if "," in raw:
                    raw = raw.split(",", 1)[1]
                data = base64.b64decode(raw)
            except Exception:
                self.send_json(400, {"error": "invalid image"})
                return
            if not data or len(data) > 8 * 1024 * 1024:
                self.send_json(400, {"error": "image too large"})
                return
            target = DATA / "banner.png"
            target.write_bytes(data)
            ok, error = apply_values({"values": {"banner_path": str(target)}})
            if ok:
                self.send_json(200, {"ok": True, "path": str(target)})
            else:
                self.send_json(500, {"error": error})
            return
        if path == "/api/workflow/new":
            try:
                payload = json.loads(body or "{}")
            except Exception:
                payload = {}
            name = str(payload.get("name") or "").strip()
            if not re.fullmatch(r"[\w\u4e00-\u9fff-]{1,40}", name):
                self.send_json(400, {"error": "invalid name"})
                return
            WORKFLOWS.mkdir(parents=True, exist_ok=True)
            target = WORKFLOWS / (name + ".json")
            if target.exists():
                self.send_json(409, {"error": "exists"})
                return
            target.write_text(json.dumps({"name": name, "steps": []}, ensure_ascii=False, indent=2), encoding="utf-8")
            self.send_json(200, {"ok": True, "name": name})
            return
        if path == "/api/workflow/delete":
            try:
                payload = json.loads(body or "{}")
            except Exception:
                payload = {}
            name = str(payload.get("name") or "").strip()
            target = WORKFLOWS / (name + ".json")
            if re.fullmatch(r"[\w\u4e00-\u9fff-]{1,40}", name) and target.is_file():
                target.unlink()
                self.send_json(200, {"ok": True})
            else:
                self.send_json(404, {"error": "not found"})
            return
        if path == "/api/install/start":
            force = False
            try:
                force = bool(json.loads(body or "{}").get("force"))
            except Exception:
                pass
            ok, error = start_install(force)
            if ok:
                self.send_json(200, {"ok": True})
            else:
                self.send_text(409, error)
            return
        if path.startswith(('/api/account/', '/api/accounts/')):
            try:
                if device_mode.load(DATA)['mode'] == 'adb':
                    self.send_text(409, '安卓模式下请在手机管理账号')
                    return
            except ValueError as exc:
                self.send_text(409, str(exc))
                return
        if path == "/api/account/relogin":
            ok, error = account_relogin()
            if ok:
                self.send_json(200, {"ok": True})
            else:
                self.send_text(400, error)
            return
        if path == "/api/account/prelogin":
            ok, error = prelogin()
            if ok:
                self.send_json(200, {"ok": True})
            else:
                self.send_text(400, error)
            return
        if path == "/api/accounts/save":
            try:
                name = str((json.loads(body or "{}") or {}).get("name") or "")
            except Exception:
                name = ""
            ok, error = save_account(name)
            if ok:
                self.send_json(200, {"ok": True})
            else:
                self.send_text(400, error)
            return
        if path == "/api/accounts/switch":
            try:
                name = str((json.loads(body or "{}") or {}).get("name") or "")
            except Exception:
                name = ""
            ok, error = switch_account(name)
            if ok:
                self.send_json(200, {"ok": True})
            else:
                self.send_text(400, error)
            return
        if path == "/api/account/clear":
            ok, error = account_clear()
            if ok:
                self.send_json(200, {"ok": True})
            else:
                self.send_text(400, error)
            return
        if path == "/api/task/start":
            try:
                task_id = (json.loads(body or "{}") or {}).get("task")
            except Exception:
                task_id = None
            ok, error = start_task(task_id)
            if ok:
                self.send_json(200, {"ok": True})
            else:
                self.send_json(400, {'error': error})
            return
        if path == "/api/task/stop":
            ok, error = stop_task()
            if ok:
                self.send_json(200, {"ok": True})
            else:
                self.send_text(400, error)
            return
        if path == "/api/schedule":
            try:
                schedule = json.loads(body or "[]")
            except Exception:
                self.send_text(400, "计划格式不正确")
                return
            if not isinstance(schedule, list):
                self.send_text(400, "计划格式不正确")
                return
            cleaned = []
            for job in schedule[:20]:
                if not isinstance(job, dict):
                    continue
                when = str(job.get("time") or "")
                if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", when):
                    continue
                if job.get('task') == 'adb_check':
                    self.send_text(400, '安卓自检只能手动运行')
                    return
                if job.get("task") not in TASK_NAME:
                    continue
                cleaned.append({"time": when, "task": job["task"], "enabled": bool(job.get("enabled", True))})
            write_json(SCHEDULE, cleaned)
            self.send_json(200, {"ok": True, "schedule": cleaned})
            return
        if path == "/api/values":
            try:
                payload = json.loads(body or "{}")
            except Exception:
                self.send_text(400, "格式不正确")
                return
            ok, error = apply_values(payload or {})
            if ok:
                self.send_json(200, {"ok": True})
            else:
                self.send_text(400, error)
            return
        if path == "/api/form":
            try:
                payload = json.loads(body or "{}")
            except Exception:
                self.send_text(400, "表单格式不正确")
                return
            ok, error = apply_config_form(payload or {})
            if ok:
                self.send_json(200, {"ok": True})
            else:
                self.send_text(400, error)
            return
        if path == "/api/config":
            if not body or not body.strip():
                self.send_text(400, "内容为空")
                return
            try:
                body = repair_select_values(body)
            except ValueError as exc:
                self.send_text(400, str(exc))
                return
            try:
                backup_config()
                tmp = CONFIG.with_name(CONFIG.name + ".tmp")
                tmp.write_text(body, encoding="utf-8")
                os.replace(tmp, CONFIG)
                self.send_json(200, {"ok": True})
            except Exception as exc:
                self.send_text(500, "保存失败：%s" % exc)
            return
        if path == "/api/settings":
            try:
                data = json.loads(body or "{}")
            except Exception:
                self.send_text(400, "格式不正确")
                return
            settings = load_settings()
            if "mirror" in data:
                if data["mirror"] not in INDEX_MIRROR:
                    self.send_text(400, "无效的下载源")
                    return
                settings["mirror"] = data["mirror"]
            if "channel" in data:
                if data["channel"] not in ("stable", "beta"):
                    self.send_text(400, "无效的更新通道")
                    return
                settings["channel"] = data["channel"]
            write_json(SETTINGS_FILE, settings)
            self.send_json(200, {"ok": True})
            return
        if path == "/api/settings/password":
            try:
                data = json.loads(body or "{}")
            except Exception:
                self.send_text(400, "格式不正确")
                return
            old = str(data.get("old") or "")
            new = str(data.get("new") or "")
            if not old or not hmac.compare_digest(old.encode(), current_password().encode()):
                self.send_text(400, "原密码不正确")
                return
            try:
                panel_access.validate(new)
                panel_access.private_write(PASSWORD_FILE, new)
            except ValueError as exc:
                self.send_text(400, str(exc))
                return
            except Exception as exc:
                self.send_text(500, "保存失败：%s" % exc)
                return
            self.send_json(200, {"ok": True})
            return
        if path == "/api/update":
            ok, error = start_install(force=True, update_only=installed())
            if ok:
                self.send_json(200, {"ok": True})
            else:
                self.send_text(409, error)
            return
        self.send_text(404, "not found")


def main():
    DATA.mkdir(parents=True, exist_ok=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    ensure_initial_password()
    stale_install_check()
    threading.Thread(target=scheduler_loop, daemon=True).start()
    try:
        servers = netlisten.create_servers(Handler, PORT, bind=BIND, **ACTIVE_NETWORK)
    except OSError as exc:
        print("m7a native panel failed to listen on port %d: %s" % (PORT, exc), flush=True)
        sys.exit(1)
    print("m7a native panel listening on %s, data=%s" % (", ".join(servers.describe()), DATA), flush=True)
    try:
        servers.serve_forever()
    finally:
        servers.server_close()


if __name__ == "__main__":
    main()
