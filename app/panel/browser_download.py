#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""浏览器下载、校验、原子安装与回退。

只依赖 Python 标准库。面板运行在飞牛 fnOS（Linux）上，支持 x86_64 和
arm64 的 Chrome for Testing + ChromeDriver：

* 镜像源（npmmirror）失败后自动回退官方源（googleapis）。
* 多个浏览器版本依次尝试，浏览器和驱动必须同版本。
* 下载支持 HTTP Range 断点续传；416 或区间异常时丢弃残片重下。
* 校验下载大小、ZIP CRC、必需文件、可执行权限，拒绝路径穿越。
* 先解压到临时目录，全部校验通过后再原子替换；失败保留旧版本和旧配置。
* 安装成功后写入 browser_env.json，供任务启动时注入
  MARCH7TH_BROWSER_PATH / MARCH7TH_DRIVER_PATH。
"""

from __future__ import annotations

import os
import platform as _platform
import re
import shutil
import stat
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

MIRROR_BASE = "https://registry.npmmirror.com/-/binary/chrome-for-testing"
OFFICIAL_BASE = "https://storage.googleapis.com/chrome-for-testing-public"
DEFAULT_BASES = (MIRROR_BASE, OFFICIAL_BASE)

BROWSER_VERSIONS = {
    "linux64": ("140.0.7339.207", "153.0.8001.0", "158.0.8127.107"),
    "linux-arm64": ("158.0.8127.107", "153.0.8001.0"),
}

CHUNK_SIZE = 256 * 1024
DEFAULT_TIMEOUT = 60
DEFAULT_RETRIES = 3
DEFAULT_BACKOFF = 1.0
STALE_STAGING_SECONDS = 3600

_SYSTEM_BROWSER_CANDIDATES = (
    "chromium",
    "chromium-browser",
    "google-chrome",
    "google-chrome-stable",
)
_SYSTEM_DRIVER_CANDIDATES = ("chromedriver", "chromium-driver")


class BrowserError(RuntimeError):
    """浏览器相关错误基类。"""


class BrowserDownloadError(BrowserError):
    """下载失败或下载源不可用。"""


class BrowserVerifyError(BrowserError):
    """下载内容或解压结果校验失败。"""


class _FatalDownloadError(BrowserDownloadError):
    """不可重试的下载错误（例如 404）。"""


def _log(log, message):
    if log is None:
        return
    try:
        log(message)
    except Exception:
        pass


def detect_platform(system=None, machine=None):
    """返回当前 Linux 平台对应的 Chrome for Testing 平台目录名。"""
    sysname = (system if system is not None else _platform.system()) or ""
    mach = ((machine if machine is not None else _platform.machine()) or "").lower()
    if sysname.lower().startswith("linux"):
        if mach in ("aarch64", "arm64"):
            return "linux-arm64"
        return "linux64"
    raise BrowserError("暂不支持的平台: %s %s" % (sysname, mach or "unknown"))


def asset_names(platform_dir):
    """返回某个平台目录对应的 Chrome / 驱动压缩包名和顶层目录名。"""
    return {
        "chrome_zip": "chrome-%s.zip" % platform_dir,
        "driver_zip": "chromedriver-%s.zip" % platform_dir,
        "chrome_dir": "chrome-%s" % platform_dir,
        "driver_dir": "chromedriver-%s" % platform_dir,
        "browser_exe": "chrome",
        "driver_exe": "chromedriver",
    }


def _opener_default(request, timeout=DEFAULT_TIMEOUT):
    return urllib.request.urlopen(request, timeout=timeout)


def _open_response(opener, request, timeout):
    try:
        return opener(request, timeout=timeout)
    except TypeError:
        return opener(request)


def _status_code(response):
    status = getattr(response, "status", None)
    if status is None:
        getcode = getattr(response, "getcode", None)
        if callable(getcode):
            return getcode()
    return status if status is not None else 200


def _parse_content_range(value, existing):
    """解析 Content-Range，返回 (start, total)，无法解析返回 (None, 0)。"""
    if not value or "/" not in value:
        return None, 0
    left, right = value.rsplit("/", 1)
    total = 0
    if right.strip() != "*":
        try:
            total = int(right.strip())
        except ValueError:
            total = 0
    try:
        start = int(left.strip().split()[1].split("-")[0])
    except (IndexError, ValueError):
        start = None
    return start, total


def download_file(
    url,
    target,
    *,
    opener=None,
    timeout=DEFAULT_TIMEOUT,
    retries=DEFAULT_RETRIES,
    backoff=DEFAULT_BACKOFF,
    sleep=time.sleep,
    log=None,
    min_size=1,
):
    """下载文件到 target，支持断点续传、重试和大小校验。"""
    opener = opener or _opener_default
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    attempts = max(1, int(retries))
    last_error = None

    for attempt in range(attempts):
        existing = part.stat().st_size if part.exists() else 0
        headers = {"User-Agent": "m7a-fnos"}
        if existing:
            headers["Range"] = "bytes=%d-" % existing
        request = urllib.request.Request(url, headers=headers)
        try:
            try:
                response = _open_response(opener, request, timeout)
            except urllib.error.HTTPError as exc:
                code = exc.code
                try:
                    exc.close()
                except Exception:
                    pass
                if code == 416:
                    part.unlink(missing_ok=True)
                    last_error = BrowserDownloadError("HTTP 416 续传位置无效: %s" % url)
                    _log(log, "[install] 浏览器续传位置无效，重新下载: %s" % url)
                    if attempt + 1 < attempts:
                        sleep(backoff * (attempt + 1))
                    continue
                last_error = BrowserDownloadError("HTTP %s: %s" % (code, url))
                if 400 <= code < 500:
                    raise _FatalDownloadError(str(last_error))
                raise BrowserDownloadError(str(last_error))

            with response:
                status = _status_code(response)
                if status == 416:
                    part.unlink(missing_ok=True)
                    last_error = BrowserDownloadError("HTTP 416 续传位置无效: %s" % url)
                    _log(log, "[install] 浏览器续传位置无效，重新下载: %s" % url)
                    if attempt + 1 < attempts:
                        sleep(backoff * (attempt + 1))
                    continue
                if status not in (200, 206):
                    raise BrowserDownloadError("HTTP %s: %s" % (status, url))

                headers_map = getattr(response, "headers", None) or {}
                total = 0
                if status == 206:
                    content_range = headers_map.get("Content-Range", "")
                    start, total = _parse_content_range(content_range, existing)
                    if existing == 0 or start is None or start != existing:
                        part.unlink(missing_ok=True)
                        last_error = BrowserDownloadError(
                            "续传区间不匹配: %r (期望从 %d 开始)" % (content_range, existing)
                        )
                        if attempt + 1 < attempts:
                            sleep(backoff * (attempt + 1))
                        continue
                    mode = "ab"
                else:
                    content_length = headers_map.get("Content-Length")
                    if content_length:
                        try:
                            total = int(content_length)
                        except ValueError:
                            total = 0
                    mode = "wb"
                    existing = 0

                done = existing
                last_report = done
                step = max(total // 10, 1024 * 1024) if total else 1024 * 1024
                with part.open(mode) as out:
                    while True:
                        chunk = response.read(CHUNK_SIZE)
                        if not chunk:
                            break
                        out.write(chunk)
                        done += len(chunk)
                        if done - last_report >= step:
                            last_report = done
                            if total:
                                _log(
                                    log,
                                    "[install] 浏览器下载 %d%% (%d/%d)"
                                    % (done * 100 // total, done, total),
                                )
                            else:
                                _log(log, "[install] 浏览器下载 %d MB" % (done // 1024 // 1024))

                actual = part.stat().st_size
                if total and actual != total:
                    raise BrowserDownloadError(
                        "下载大小不匹配: %d/%d (%s)" % (actual, total, url)
                    )
                if actual < min_size:
                    part.unlink(missing_ok=True)
                    raise BrowserVerifyError("下载文件过小: %d 字节 (%s)" % (actual, url))
                os.replace(part, target)
                return target
        except _FatalDownloadError:
            raise
        except BrowserVerifyError:
            raise
        except BrowserDownloadError as exc:
            last_error = exc
            _log(log, "[install] 浏览器下载失败(%d/%d): %s" % (attempt + 1, attempts, exc))
        except urllib.error.HTTPError as exc:
            code = exc.code
            try:
                exc.close()
            except Exception:
                pass
            last_error = BrowserDownloadError("HTTP %s: %s" % (code, url))
            if 400 <= code < 500:
                raise _FatalDownloadError(str(last_error))
            _log(log, "[install] 浏览器下载失败(%d/%d): %s" % (attempt + 1, attempts, last_error))
        except Exception as exc:
            last_error = BrowserDownloadError("下载异常: %s (%s)" % (exc, url))
            _log(log, "[install] 浏览器下载失败(%d/%d): %s" % (attempt + 1, attempts, last_error))

        if attempt + 1 < attempts:
            try:
                sleep(backoff * (attempt + 1))
            except Exception:
                pass

    if isinstance(last_error, BrowserError):
        raise last_error
    raise BrowserDownloadError("下载失败: %s" % (last_error or url))


def verify_zip(path, required_members=()):
    """校验 ZIP 可读、CRC 完整、包含必需成员。"""
    path = Path(path)
    try:
        with zipfile.ZipFile(path) as archive:
            bad = archive.testzip()
            if bad is not None:
                raise BrowserVerifyError("压缩包校验失败: %s" % bad)
            names = {name.replace("\\", "/") for name in archive.namelist()}
    except zipfile.BadZipFile as exc:
        raise BrowserVerifyError("压缩包损坏: %s" % exc)
    except BrowserVerifyError:
        raise
    except Exception as exc:
        raise BrowserVerifyError("压缩包读取失败: %s" % exc)
    missing = [name for name in required_members if name not in names]
    if missing:
        raise BrowserVerifyError("压缩包缺少文件: %s" % ", ".join(missing))


def source_root_paths(root, platform_dir, version, layout="cache"):
    """返回某个版本安装后的 (browser, driver, browser_dir, driver_dir)。"""
    names = asset_names(platform_dir)
    root = Path(root)
    if layout == "flat":
        browser_dir = root / names["chrome_dir"]
        driver_dir = root / names["driver_dir"]
    else:
        browser_dir = root / "chrome" / platform_dir / version
        driver_dir = root / "chromedriver" / platform_dir / version
    return (
        browser_dir / names["browser_exe"],
        driver_dir / names["driver_exe"],
        browser_dir,
        driver_dir,
    )


def _safe_target(dest_root, raw_name):
    normalized = raw_name.replace("\\", "/")
    if not normalized or normalized.endswith("/"):
        return None
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise BrowserVerifyError("压缩包包含绝对路径: %s" % raw_name)
    parts = [part for part in normalized.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise BrowserVerifyError("压缩包包含越界路径: %s" % raw_name)
    if not parts:
        return None
    target = dest_root.joinpath(*parts)
    try:
        target.relative_to(dest_root)
    except ValueError:
        raise BrowserVerifyError("压缩包路径越界: %s" % raw_name)
    return target


def safe_extract(archive, dest):
    """安全解压 ZIP，校验 CRC 并拒绝路径穿越和越界符号链接。"""
    archive = Path(archive)
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    dest_root = dest.resolve()
    with zipfile.ZipFile(archive) as zf:
        bad = zf.testzip()
        if bad is not None:
            raise BrowserVerifyError("压缩包校验失败: %s" % bad)
        for info in zf.infolist():
            target = _safe_target(dest_root, info.filename)
            if target is None:
                continue
            mode = (info.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                link_target = zf.read(info).decode("utf-8", errors="replace").strip()
                resolved = (target.parent / link_target).resolve()
                try:
                    resolved.relative_to(dest_root)
                except ValueError:
                    raise BrowserVerifyError("压缩包包含越界软链: %s" % info.filename)
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() or target.is_symlink():
                    target.unlink()
                if os.name == "posix":
                    os.symlink(link_target, target)
                else:
                    target.write_bytes(b"")
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as source, target.open("wb") as out:
                shutil.copyfileobj(source, out)
            perm = mode & 0o777
            if perm:
                try:
                    os.chmod(target, perm)
                except OSError:
                    pass
            if perm & 0o111:
                try:
                    target.chmod(target.stat().st_mode | 0o111)
                except OSError:
                    pass


def verify_browser_files(browser, driver):
    """确认浏览器和驱动都是可执行文件。"""
    for label, value in (("浏览器", browser), ("驱动", driver)):
        path = Path(value)
        try:
            is_file = path.is_file()
        except OSError:
            is_file = False
        if not is_file:
            raise BrowserVerifyError("缺少%s文件: %s" % (label, path))
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise BrowserVerifyError("无法读取%s文件: %s (%s)" % (label, path, exc))
        if size <= 0:
            raise BrowserVerifyError("%s文件为空: %s" % (label, path))
        if os.name == "posix" and not os.access(str(path), os.X_OK):
            raise BrowserVerifyError("%s没有可执行权限: %s" % (label, path))


def _mark_executable(path):
    try:
        path.chmod(path.stat().st_mode | 0o755)
    except OSError:
        pass


def _mark_tree_executable(root):
    for current, _, files in os.walk(root):
        for name in files:
            path = Path(current) / name
            if path.is_symlink():
                continue
            _mark_executable(path)


def _clear_path(path):
    path = Path(path)
    try:
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.exists():
            shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass


def _cleanup_stale_staging(root):
    try:
        now = time.time()
        for item in Path(root).glob(".download-*"):
            try:
                if now - item.stat().st_mtime > STALE_STAGING_SECONDS:
                    shutil.rmtree(item, ignore_errors=True)
            except OSError:
                continue
    except OSError:
        pass


def _atomic_write_json(path, payload):
    import json

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.flush()
        try:
            os.fsync(handle.fileno())
        except OSError:
            pass
    os.replace(tmp, path)


def _download_member(archive, url, required, *, opener, timeout, retries, backoff, sleep, log, min_size):
    if archive.exists():
        try:
            verify_zip(archive, required)
            return archive
        except BrowserVerifyError as exc:
            _log(log, "[install] 复用缓存压缩包失败，重新下载: %s (%s)" % (archive.name, exc))
            _clear_path(archive)
            _clear_path(archive.with_name(archive.name + ".part"))
    download_file(
        url,
        archive,
        opener=opener,
        timeout=timeout,
        retries=retries,
        backoff=backoff,
        sleep=sleep,
        log=log,
        min_size=min_size,
    )
    verify_zip(archive, required)
    return archive


def _commit_version(
    root,
    platform_dir,
    version,
    layout,
    extract_dir,
    names,
    env_path,
    log,
):
    """把已校验的临时目录替换到正式位置，失败时恢复旧目录和旧环境文件。"""
    root = Path(root)
    browser_src = extract_dir / names["chrome_dir"]
    driver_src = extract_dir / names["driver_dir"]
    browser_exe = browser_src / names["browser_exe"]
    driver_exe = driver_src / names["driver_exe"]
    if not browser_exe.is_file() or not driver_exe.is_file():
        raise BrowserVerifyError("解压后找不到 chrome/chromedriver")
    _mark_tree_executable(browser_src)
    _mark_tree_executable(driver_src)
    verify_browser_files(browser_exe, driver_exe)

    final_browser, final_driver, final_browser_dir, final_driver_dir = source_root_paths(
        root, platform_dir, version, layout=layout
    )
    token = "%d-%d" % (os.getpid(), int(time.time() * 1000))
    moves = []
    created = []
    old_env_bytes = None
    env_path = Path(env_path) if env_path else None
    if env_path and env_path.exists():
        try:
            old_env_bytes = env_path.read_bytes()
        except OSError:
            old_env_bytes = None

    def _place(src_dir, dst_dir):
        dst_dir.parent.mkdir(parents=True, exist_ok=True)
        backup = dst_dir.with_name(dst_dir.name + ".bak-" + token)
        had_old = dst_dir.exists()
        if had_old:
            os.replace(str(dst_dir), str(backup))
            moves.append((backup, dst_dir))
        shutil.move(str(src_dir), str(dst_dir))
        created.append(dst_dir)

    try:
        _place(browser_src, final_browser_dir)
        _place(driver_src, final_driver_dir)
        verify_browser_files(final_browser, final_driver)
        env = {
            "MARCH7TH_BROWSER_PATH": str(final_browser),
            "MARCH7TH_DRIVER_PATH": str(final_driver),
        }
        if env_path:
            _atomic_write_json(env_path, env)
        for backup, _ in moves:
            _clear_path(backup)
        _log(
            log,
            "[install] 浏览器安装完成: %s %s (browser=%s)"
            % (platform_dir, version, env["MARCH7TH_BROWSER_PATH"]),
        )
        return env
    except Exception:
        for path in reversed(created):
            _clear_path(path)
        for backup, dst in reversed(moves):
            try:
                if dst.exists() or dst.is_symlink():
                    _clear_path(dst)
                os.replace(str(backup), str(dst))
            except OSError:
                pass
        if env_path and old_env_bytes is not None:
            try:
                env_path.write_bytes(old_env_bytes)
            except OSError:
                pass
        raise


def install_browser(
    *,
    root,
    platform_dir,
    versions=None,
    layout="cache",
    bases=None,
    env_path=None,
    opener=None,
    log=None,
    timeout=DEFAULT_TIMEOUT,
    retries=DEFAULT_RETRIES,
    backoff=DEFAULT_BACKOFF,
    sleep=time.sleep,
    min_archive_size=64,
):
    """下载、校验并安装浏览器，返回写入 browser_env 的路径字典。"""
    root = Path(root)
    versions = tuple(versions or BROWSER_VERSIONS.get(platform_dir) or ())
    if not versions:
        raise BrowserError("没有可用的浏览器版本: %s" % platform_dir)
    bases = tuple(base.rstrip("/") for base in (bases or DEFAULT_BASES) if base)
    if not bases:
        raise BrowserError("没有可用的下载源")
    names = asset_names(platform_dir)
    root.mkdir(parents=True, exist_ok=True)
    _cleanup_stale_staging(root)
    staging_root = root / (".download-%d-%d" % (os.getpid(), int(time.time() * 1000)))
    errors = []
    selected = None
    try:
        for version in versions:
            version_dir = staging_root / version
            archive_dir = version_dir / "_archives"
            archive_dir.mkdir(parents=True, exist_ok=True)
            chrome_archive = archive_dir / names["chrome_zip"]
            driver_archive = archive_dir / names["driver_zip"]
            chrome_required = "%s/%s" % (names["chrome_dir"], names["browser_exe"])
            driver_required = "%s/%s" % (names["driver_dir"], names["driver_exe"])
            for base in bases:
                extract_dir = version_dir / "_extract"
                _clear_path(extract_dir)
                try:
                    chrome_url = "%s/%s/%s/%s" % (base, version, platform_dir, names["chrome_zip"])
                    driver_url = "%s/%s/%s/%s" % (base, version, platform_dir, names["driver_zip"])
                    _log(log, "[install] 下载浏览器 %s" % chrome_url)
                    _download_member(
                        chrome_archive,
                        chrome_url,
                        [chrome_required],
                        opener=opener,
                        timeout=timeout,
                        retries=retries,
                        backoff=backoff,
                        sleep=sleep,
                        log=log,
                        min_size=min_archive_size,
                    )
                    _log(log, "[install] 下载驱动 %s" % driver_url)
                    _download_member(
                        driver_archive,
                        driver_url,
                        [driver_required],
                        opener=opener,
                        timeout=timeout,
                        retries=retries,
                        backoff=backoff,
                        sleep=sleep,
                        log=log,
                        min_size=min_archive_size,
                    )
                    safe_extract(chrome_archive, extract_dir)
                    safe_extract(driver_archive, extract_dir)
                    browser = extract_dir / names["chrome_dir"] / names["browser_exe"]
                    driver = extract_dir / names["driver_dir"] / names["driver_exe"]
                    _mark_tree_executable(extract_dir / names["chrome_dir"])
                    _mark_tree_executable(extract_dir / names["driver_dir"])
                    verify_browser_files(browser, driver)
                    selected = {
                        "version": version,
                        "base": base,
                        "extract_dir": extract_dir,
                        "browser": browser,
                        "driver": driver,
                    }
                    break
                except Exception as exc:
                    message = "%s/%s: %s" % (base, version, exc)
                    errors.append(message)
                    _log(log, "[install] 浏览器源不可用: %s" % message)
                    _clear_path(extract_dir)
                    continue
            if selected:
                break
            _clear_path(version_dir)
        if not selected:
            raise BrowserDownloadError(
                "所有下载源均失败: %s" % "；".join(errors[-4:] or ["未知错误"])
            )

        env = _commit_version(
            root=root,
            platform_dir=platform_dir,
            version=selected["version"],
            layout=layout,
            extract_dir=selected["extract_dir"],
            names=names,
            env_path=env_path,
            log=log,
        )
        return env
    finally:
        _clear_path(staging_root)


def locate_installed_browser(root, platform_dir, layout="cache", versions=None):
    """在安装目录中查找已校验的浏览器，返回环境变量字典或 None。"""
    versions = tuple(versions or BROWSER_VERSIONS.get(platform_dir) or ())
    root = Path(root)
    for version in versions:
        browser, driver, _, _ = source_root_paths(root, platform_dir, version, layout=layout)
        try:
            verify_browser_files(browser, driver)
            return {
                "MARCH7TH_BROWSER_PATH": str(browser),
                "MARCH7TH_DRIVER_PATH": str(driver),
            }
        except BrowserVerifyError:
            continue
    if layout == "cache":
        names = asset_names(platform_dir)
        browser_root = root / "chrome" / platform_dir
        if browser_root.is_dir():
            for child in sorted(browser_root.iterdir(), reverse=True):
                if not child.is_dir():
                    continue
                version = child.name
                browser, driver, _, _ = source_root_paths(root, platform_dir, version, layout="cache")
                try:
                    verify_browser_files(browser, driver)
                    return {
                        "MARCH7TH_BROWSER_PATH": str(browser),
                        "MARCH7TH_DRIVER_PATH": str(driver),
                    }
                except BrowserVerifyError:
                    continue
    return None


def configured_browser(environ=None):
    """读取并校验显式配置的浏览器路径；两者都存在时返回环境变量字典。"""
    env = os.environ if environ is None else environ
    browser = env.get("MARCH7TH_BROWSER_PATH")
    driver = env.get("MARCH7TH_DRIVER_PATH")
    if not browser or not driver:
        return None
    try:
        verify_browser_files(browser, driver)
    except BrowserVerifyError:
        return None
    return {
        "MARCH7TH_BROWSER_PATH": str(browser),
        "MARCH7TH_DRIVER_PATH": str(driver),
    }


def find_system_browser(environ=None, which=None):
    """查找系统 chromium/chromedriver，找不到返回 None。"""
    env = os.environ if environ is None else environ
    which = shutil.which if which is None else which
    browser = env.get("MARCH7TH_BROWSER_PATH")
    driver = env.get("MARCH7TH_DRIVER_PATH")
    if browser:
        try:
            verify_browser_files(browser, browser)
        except BrowserVerifyError:
            browser = None
    if driver:
        try:
            verify_browser_files(driver, driver)
        except BrowserVerifyError:
            driver = None
    if not browser:
        for name in _SYSTEM_BROWSER_CANDIDATES:
            found = which(name)
            if found:
                browser = found
                break
    if not driver:
        for name in _SYSTEM_DRIVER_CANDIDATES:
            found = which(name)
            if found:
                driver = found
                break
    if not browser or not driver:
        return None
    try:
        verify_browser_files(browser, driver)
    except BrowserVerifyError:
        return None
    return {
        "MARCH7TH_BROWSER_PATH": str(browser),
        "MARCH7TH_DRIVER_PATH": str(driver),
    }
