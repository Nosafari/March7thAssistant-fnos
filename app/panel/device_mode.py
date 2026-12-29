"""One explicit, pre-authorized network device per fnOS application."""
import json
import threading
from contextlib import contextmanager
from pathlib import Path

import adb_device
import panel_access

ADB_TASKS = ('main', 'routine', 'daily', 'power', 'redemption', 'notify', 'adb_check')
CLIENTS = ('cn', 'bilibili', 'global')
_mutex = threading.Lock()


@contextmanager
def exclusive(data):
    # Cron and the HTTP server run in separate processes on fnOS.
    if not _mutex.acquire(blocking=False):
        raise ValueError('任务或设备切换正在处理，请稍后重试')
    try:
        with (data / 'task-start.lock').open('a+') as handle:
            try:
                import fcntl
            except ImportError:
                # Windows development only; fnOS always uses flock.
                if __import__('os').name != 'nt':
                    raise
            else:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise ValueError('另一个进程正在启动任务或切换设备') from None
            yield
    finally:
        _mutex.release()


def selection(payload):
    if not isinstance(payload, dict) or payload.get('mode') not in ('adb', 'cloud'):
        raise ValueError('运行方式无效，请重新选择')
    if payload['mode'] == 'cloud':
        return {'mode': 'cloud', 'serial': '', 'client': 'cn'}
    serial, client = payload.get('serial'), payload.get('client')
    if not isinstance(serial, str) or not serial.strip() or client not in CLIENTS:
        raise ValueError('请明确选择已授权的设备与游戏客户端')
    return {'mode': 'adb', 'serial': serial, 'client': client}


def load(data):
    try:
        raw = (data / 'device.json').read_text(encoding='utf-8')
    except FileNotFoundError:
        return selection({'mode':'cloud'})
    except OSError as exc:
        raise ValueError('无法读取运行方式，请检查权限') from exc
    try:
        return selection(json.loads(raw))
    except ValueError as exc:
        raise ValueError('运行方式配置损坏，请重新保存；已阻止任务启动') from exc


def view(choice, tasks):
    allowed = ADB_TASKS if choice['mode'] == 'adb' else [t for t in tasks if t != 'adb_check']
    return dict(choice, allowed_tasks=list(allowed))


def validate(choice, data, src, env):
    if choice['mode'] != 'adb':
        return {}
    if not (src / 'module/game/adb_transport.py').is_file() or not (src / 'assets/touch_720/screens.json').is_file():
        raise ValueError('当前核心缺少安卓控制模块或触屏资源，请更新源码')
    paths = adb_device.preflight(data, env, choice['serial'], choice['client'])
    return dict(control_backend='adb', ui_profile='touch_720', adb_device_type='auto',
                adb_serial=choice['serial'], adb_game_client=choice['client'],
                adb_path=str(paths['adb_path']), adb_service_jar=str(paths['adb_service_jar']))


def save(data, choice):
    panel_access.private_write(data / 'device.json', json.dumps(choice))
