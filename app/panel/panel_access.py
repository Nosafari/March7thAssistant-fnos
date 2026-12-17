"""Panel bootstrap, shared by the installation callback and the service."""
import json
import os
import secrets
import tempfile
from pathlib import Path


def private_write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            out.write(text)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def validate(value):
    if not 8 <= len(value) <= 128 or value.strip() != value or any(not c.isprintable() for c in value):
        raise ValueError('面板密码需为 8 至 128 个可见字符，首尾不能有空格')


def read_password(data):
    try:
        return (data / 'panel_password').read_text(encoding='utf-8').strip()
    except FileNotFoundError:
        return ''


def bootstrap(data, supplied='', fallback=''):
    if read_password(data):
        return
    if supplied:
        validate(supplied)
    value = supplied or fallback or ('m7a-' + secrets.token_hex(12))
    if not (supplied or fallback):
        private_write(data / 'initial_password.txt', '首次登录密码：%s\n登录后请在设置里修改。\n' % value)
    private_write(data / 'panel_password', value)


def initial_active(data):
    try:
        note = (data / 'initial_password.txt').read_text(encoding='utf-8')
        return note.startswith('首次登录密码：' + read_password(data) + '\n')
    except (OSError, UnicodeError):
        return False


if __name__ == '__main__':
    data = Path(os.environ['TRIM_PKGVAR'])
    port = os.environ.get('wizard_panel_port', '')
    if port and not (port.isascii() and port.isdecimal() and len(port) <= 5 and 1024 <= int(port) <= 65535):
        raise SystemExit('面板端口必须是 1024 至 65535 的整数')
    try:
        bootstrap(data, os.environ.get('wizard_panel_password', ''), os.environ.get('M7A_PANEL_PASSWORD', ''))
    except ValueError as exc:
        raise SystemExit(str(exc))
    if port:
        private_write(data / 'panel_port', str(int(port)) + '\n')
    settings = data / 'settings.json'
    mirror = os.environ.get('wizard_mirror')
    if mirror in ('cn', 'global') and not settings.exists():
        private_write(settings, json.dumps({'mirror': mirror}))
