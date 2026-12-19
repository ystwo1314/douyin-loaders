"""yt-dlp 登录 Cookie 的来源解析与状态探测。

只处理「来源」：文件路径、浏览器名、Cookie 数量与修改时间。
不读取、不记录、不回显任何 Cookie 值；浏览器数据库只做存在性与时间检查。
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Dict, Optional

MODE_NONE = "none"
MODE_FILE = "file"
MODE_BROWSER = "browser"
MODES = (MODE_NONE, MODE_FILE, MODE_BROWSER)

BROWSER_CHOICES = (
    "edge",
    "chrome",
    "chromium",
    "firefox",
    "brave",
    "opera",
    "vivaldi",
)
BROWSER_LABELS = {
    "edge": "Microsoft Edge",
    "chrome": "Google Chrome",
    "chromium": "Chromium",
    "firefox": "Mozilla Firefox",
    "brave": "Brave",
    "opera": "Opera",
    "vivaldi": "Vivaldi",
}

_CHROMIUM_ROOTS = {
    "edge": ("LOCALAPPDATA", "Microsoft", "Edge", "User Data"),
    "chrome": ("LOCALAPPDATA", "Google", "Chrome", "User Data"),
    "chromium": ("LOCALAPPDATA", "Chromium", "User Data"),
    "brave": ("LOCALAPPDATA", "BraveSoftware", "Brave-Browser", "User Data"),
    "vivaldi": ("LOCALAPPDATA", "Vivaldi", "User Data"),
}

# Chrome/Edge 127+ 的 Cookie 使用 App-Bound Encryption（v20），
# yt-dlp 在没有浏览器配合时通常无法解密，需要提示改用导出文件。
_ENCRYPTION_WARNING = (
    "新版 Chrome/Edge 的 Cookie 可能使用 App-Bound Encryption，"
    "直读失败时请用浏览器扩展导出 Netscape 格式 cookies.txt，再切换到「cookies.txt 文件」。"
)


def normalize_mode(value: Any, cookies_file: str = "") -> str:
    """兼容旧配置：没有 cookies_mode 但填了文件路径时按 file 处理。"""
    text = str(value or "").strip().lower()
    if text in MODES:
        return text
    return MODE_FILE if str(cookies_file or "").strip() else MODE_NONE


def normalize_browser(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text in BROWSER_CHOICES:
        return text
    if text in ("msedge", "microsoft edge"):
        return "edge"
    if text in ("google chrome", "google-chrome"):
        return "chrome"
    return "edge"


def resolve_cookie_path(raw: Any, base_dir: Path) -> Path:
    path = Path(str(raw or "").strip()).expanduser()
    if not path.is_absolute():
        path = Path(base_dir) / path
    return path


def _modified(path: Path) -> float:
    try:
        return float(path.stat().st_mtime)
    except OSError:
        return 0.0


def describe_cookie_file(path: Path) -> Dict[str, Any]:
    """检查 Netscape cookies.txt：存在、可解析条数、最后修改时间。"""
    result: Dict[str, Any] = {
        "exists": False,
        "valid": False,
        "count": 0,
        "modifiedAt": 0.0,
        "message": "文件不存在",
        "warning": "",
    }
    if not path.is_file():
        return result

    result["exists"] = True
    result["modifiedAt"] = _modified(path)
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError as exc:
        result["message"] = "无法读取：{0}".format(exc)
        return result

    if text.lstrip()[:1] in ("{", "["):
        result["message"] = "格式不是 Netscape cookies.txt（当前是 JSON）"
        result["warning"] = (
            "请用浏览器扩展（如 Get cookies.txt LOCALLY）导出 Netscape 格式，"
            "不要直接使用抖音登录产出的 cookies.json。"
        )
        return result

    count = 0
    for line in text.splitlines():
        value = line.strip()
        if not value or value.startswith("#"):
            continue
        if len(value.split("\t")) >= 7:
            count += 1
    result["count"] = count
    result["valid"] = count > 0
    if count:
        result["message"] = "已识别 {0} 条 Netscape Cookie".format(count)
    else:
        result["message"] = "已填充文件，但未解析到 Netscape Cookie"
        result["warning"] = "文件可能是空的或格式被改动，请重新导出。"
    return result


def _chromium_profile_dirs(root: Path):
    if not root.is_dir():
        return []
    candidates = []
    default = root / "Default"
    if default.is_dir():
        candidates.append(default)
    for child in sorted(root.iterdir()):
        if child.is_dir() and child.name.startswith("Profile "):
            candidates.append(child)
    return candidates


def find_browser_cookie_db(browser: str) -> Optional[Path]:
    """定位浏览器 Cookie 数据库；找不到返回 None。只做路径探测。"""
    browser = normalize_browser(browser)
    if browser == "firefox":
        base = Path(os.environ.get("APPDATA", "")) / "Mozilla" / "Firefox" / "Profiles"
        if not base.is_dir():
            return None
        newest = None
        for profile in base.iterdir():
            candidate = profile / "cookies.sqlite"
            if candidate.is_file():
                if newest is None or _modified(candidate) > _modified(newest):
                    newest = candidate
        return newest

    if browser == "opera":
        base = Path(os.environ.get("APPDATA", "")) / "Opera Software" / "Opera Stable"
        candidate = base / "Network" / "Cookies"
        return candidate if candidate.is_file() else None

    parts = _CHROMIUM_ROOTS.get(browser)
    if not parts:
        return None
    root = Path(os.environ.get(parts[0], ""))
    for item in parts[1:]:
        root = root / item
    newest = None
    for profile in _chromium_profile_dirs(root):
        for candidate in (profile / "Network" / "Cookies", profile / "Cookies"):
            if candidate.is_file() and (newest is None or _modified(candidate) > _modified(newest)):
                newest = candidate
    return newest


def describe_cookie_browser(browser: str) -> Dict[str, Any]:
    browser = normalize_browser(browser)
    label = BROWSER_LABELS.get(browser, browser)
    db = find_browser_cookie_db(browser)
    result: Dict[str, Any] = {
        "browser": browser,
        "browserLabel": label,
        "found": bool(db),
        "path": str(db) if db else "",
        "modifiedAt": _modified(db) if db else 0.0,
        "valid": bool(db),
        "warning": _ENCRYPTION_WARNING,
        "message": "",
    }
    if db:
        result["message"] = "已找到 {0} 的 Cookie 数据库".format(label)
    else:
        result["message"] = "未找到 {0} 的 Cookie 数据库；请确认已在该浏览器登录 YouTube".format(label)
    return result


def describe(
    mode: Any,
    cookies_file: Any,
    cookies_browser: Any,
    base_dir: Path,
) -> Dict[str, Any]:
    """给设置页 / 状态接口的统一结果；只含元信息，不含 Cookie 值。"""
    mode = normalize_mode(mode, str(cookies_file or ""))
    browser = normalize_browser(cookies_browser)
    payload: Dict[str, Any] = {
        "mode": mode,
        "configured": mode != MODE_NONE,
        "valid": False,
        "source": "none",
        "path": "",
        "browser": "",
        "browserLabel": "",
        "count": 0,
        "modifiedAt": 0.0,
        "message": "未使用 YouTube Cookie（只下载公开内容）",
        "warning": "",
    }
    if mode == MODE_FILE:
        raw = str(cookies_file or "").strip()
        payload["source"] = MODE_FILE
        if not raw:
            payload["message"] = "已选择 cookies.txt，但还没有填写文件路径"
            payload["warning"] = "可留空直接下载公开内容；遇到人机校验时需要配置。"
            return payload
        path = resolve_cookie_path(raw, base_dir)
        info = describe_cookie_file(path)
        payload.update(path=str(path), valid=info["valid"], count=info["count"],
                       modifiedAt=info["modifiedAt"], message=info["message"],
                       warning=info["warning"])
        return payload
    if mode == MODE_BROWSER:
        info = describe_cookie_browser(browser)
        payload.update(
            source=MODE_BROWSER,
            browser=info["browser"],
            browserLabel=info["browserLabel"],
            path=info["path"],
            valid=info["valid"],
            modifiedAt=info["modifiedAt"],
            message=info["message"],
            warning=info["warning"],
        )
        return payload
    return payload


def copy_cookie_file(path: Path) -> Path:
    """给单次任务用临时副本，避免 yt-dlp 回写用户导出的 cookies.txt。"""
    import shutil
    import tempfile

    handle, temp_name = tempfile.mkstemp(prefix="ytdlp-cookies-", suffix=".txt")
    os.close(handle)
    temp = Path(temp_name)
    shutil.copyfile(str(path), str(temp))
    return temp


def format_timestamp(value: Any) -> str:
    try:
        stamp = float(value or 0)
    except (TypeError, ValueError):
        stamp = 0
    if stamp <= 0:
        return ""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp))
