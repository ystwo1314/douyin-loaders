"""yt-dlp 下载通道。

抖音保持原有原生实现；YouTube、TikTok 以及其他 yt-dlp 支持的站点走本模块，
复用 CLI 入口与配置里的 path / proxy / thread / retry_times。
"""

import asyncio
import os
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from config import ConfigLoader
from core.downloader_base import DownloadResult
from core.ffmpeg import resolve_ffmpeg_path
from core.ytdlp_cookies import (
    MODE_BROWSER,
    MODE_NONE,
    copy_cookie_file,
    normalize_browser,
    normalize_mode,
    resolve_cookie_path,
)
from utils.logger import setup_logger
from utils.process import ProcessCanceled

logger = setup_logger("YtDlpDownloader")


class YtDlpAuthRequiredError(RuntimeError):
    """YouTube 要求登录 / 人机校验，且当前 Cookie 来源不可用。"""

    action = "ytdlp-cookies"


# YouTube 的 signature / n challenge 需要 JS 运行时；优先 deno（yt-dlp 自带求解脚本），
# 其次 node（本机最常见）。
_JS_RUNTIME_NAMES = ("deno", "node")


def _runtime_install_paths(name: str) -> List[str]:
    """补充 PATH 之外的常见安装位置（打包后从资源管理器启动时 PATH 可能不完整）。"""
    if os.name != "nt":
        return []
    candidates: List[str] = []
    if name == "node":
        program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
        local_appdata = os.environ.get("LOCALAPPDATA", "")
        candidates.append(os.path.join(program_files, "nodejs", "node.exe"))
        if local_appdata:
            candidates.append(os.path.join(local_appdata, "Programs", "nodejs", "node.exe"))
    elif name == "deno":
        user_profile = os.environ.get("USERPROFILE", "")
        if user_profile:
            candidates.append(os.path.join(user_profile, ".deno", "bin", "deno.exe"))
    return candidates


def detect_js_runtime() -> Optional[Tuple[str, str]]:
    """返回本机可用的 (运行时名, 可执行文件路径)；都没有则返回 None。"""
    for name in _JS_RUNTIME_NAMES:
        found = shutil.which(name)
        if found:
            return name, found
        for candidate in _runtime_install_paths(name):
            if Path(candidate).is_file():
                return name, candidate
    return None


# 抖音域名（含子域）继续交给原有链路，不经过 yt-dlp。
_DOUYIN_HOST_SUFFIXES = ("douyin.com", "iesdouyin.com", "amemv.com")

# mp4 兼容的视频/音频编码。YouTube 对同一个视频通常同时提供 H.264(avc1) 与
# AV1/VP9，音频则是 AAC(m4a) 与 Opus 各一档。不指定编码时 yt-dlp 会挑「最好」
# 的组合（AV1 + Opus），而它允许把 Opus 塞进 mp4——文件能生成，但 Windows
# 自带播放器、QuickTime 等不会解码 mp4 里的 Opus，表现为「只有画面没有声音」。
# 因此视频模式默认优先选 H.264 + AAC，保证产出的 mp4 到处都能出声。
_MP4_VIDEO = "bv*[vcodec~='^(avc|h264)']"
_MP4_AUDIO = "ba[acodec~='^(mp4a|aac)']"


def _mp4_format_chain(height: Optional[int] = None) -> str:
    """生成「优先 mp4 兼容组合」的格式表达式。

    顺序：
    1. H.264 视频 + AAC 音频（最常见的 1080p 及以下组合，合并成 mp4）
    2. 已经是 mp4 的 H.264 合流（部分站点只提供合流）
    3. 任意最佳合流（合流自带兼容音频，容器由站点决定）
    刻意不在末尾追加 ``bv*+ba``：那会退回到 AV1/VP9 + Opus 的组合，正是
    「mp4 无声」的来源。代价是最多拿到 H.264 存在的最高档（YouTube 为 1080p），
    更高的 1440p/4K 只有 VP9/AV1，需要时可在「高级格式表达式」里自行指定。
    """
    suffix = "" if height is None else "[height<={0}]".format(int(height))
    return "/".join(
        [
            _MP4_VIDEO + suffix + "+" + _MP4_AUDIO,
            "b[ext=mp4][vcodec~='^(avc|h264)']" + suffix,
            "b" + suffix,
        ]
    )


# 设置页「默认画质」到 yt-dlp format 的映射。
_QUALITY_FORMATS = {
    "1080p": _mp4_format_chain(1080),
    "720p": _mp4_format_chain(720),
    "480p": _mp4_format_chain(480),
    "audio": "ba/b",
}


def _url_host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


def is_douyin_url(url: str) -> bool:
    host = _url_host(url)
    if not host:
        return False
    return any(host == suffix or host.endswith("." + suffix) for suffix in _DOUYIN_HOST_SUFFIXES)


def is_ytdlp_url(url: str) -> bool:
    """非抖音的 http(s) 链接交给 yt-dlp（YouTube / TikTok / 其他站点）。"""
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    if not (parsed.hostname or "").strip():
        return False
    return not is_douyin_url(url)


_YOUTUBE_HOST_SUFFIXES = ("youtube.com", "youtu.be", "youtube-nocookie.com")
_TIKTOK_HOST_SUFFIXES = ("tiktok.com",)


def platform_from_url(url: str) -> str:
    """把外部链接归到 youtube / tiktok / other，用于素材库来源标注。"""
    host = _url_host(url)
    for suffix in _YOUTUBE_HOST_SUFFIXES:
        if host == suffix or host.endswith("." + suffix):
            return "youtube"
    for suffix in _TIKTOK_HOST_SUFFIXES:
        if host == suffix or host.endswith("." + suffix):
            return "tiktok"
    return "other"


def _downloaded_files(entry: Dict[str, Any]) -> List[str]:
    """收集单条 yt-dlp 结果实际写出的文件路径。"""
    paths: List[str] = []
    for item in entry.get("requested_downloads") or []:
        filepath = (item or {}).get("filepath")
        if filepath:
            paths.append(str(filepath))
    for key in ("filepath", "_filename"):
        value = entry.get(key)
        if value:
            paths.append(str(value))
    return paths


def _library_payload(entry: Dict[str, Any]) -> Dict[str, Any]:
    """把 yt-dlp info 转成素材库需要的基础字段。"""
    try:
        duration_ms = int(float(entry.get("duration") or 0) * 1000)
    except (TypeError, ValueError):
        duration_ms = 0
    vcodec = str(entry.get("vcodec") or "")
    return {
        "title": str(entry.get("title") or entry.get("id") or ""),
        "author_id": str(entry.get("uploader_id") or entry.get("channel_id") or ""),
        "author_name": str(entry.get("uploader") or entry.get("channel") or ""),
        "duration_ms": max(0, duration_ms),
        "width": max(0, _as_int(entry.get("width"))),
        "height": max(0, _as_int(entry.get("height"))),
        "publish_time": max(0, _as_int(entry.get("timestamp") or entry.get("release_timestamp"))),
        "media_kind": "audio" if vcodec == "none" else "video",
        "external_id": str(entry.get("id") or ""),
    }


def _as_int(value: Any) -> int:
    try:
        return int(float(value or 0))
    except (TypeError, ValueError):
        return 0


class YtDlpDownloader:
    """用 yt-dlp 下载非抖音站点内容，返回与抖音下载器一致的 DownloadResult。"""

    def __init__(
        self,
        config: ConfigLoader,
        progress_reporter: Optional[Any] = None,
        database: Optional[Any] = None,
        cancel_token: Optional[Any] = None,
    ):
        self.config = config
        self.progress_reporter = progress_reporter
        self.database = database
        self.cancel_token = cancel_token
        # yt-dlp 取消时留下的 .part 文件，任务结束后按取消语义统一清理。
        self._partial_files: set = set()

    def _output_template(self) -> str:
        # 抖音的 filename_template 是面向抖音作品字段的；yt-dlp 用自己的字段
        # 命名，这里只复用配置里的下载目录，避免两套变量语义互相污染。
        base_path = Path(self.config.get("path") or "./Downloaded/")
        return str(base_path / "%(title)s [%(id)s].%(ext)s")

    def _config_base_dir(self) -> Path:
        config_path = getattr(self.config, "config_path", None)
        return Path(config_path).resolve().parent if config_path else Path.cwd()

    def _resolve_cookies(self) -> Dict[str, Any]:
        """按来源解析 Cookie：none / file（cookies.txt）/ browser（本机浏览器）。"""
        ytdlp_config = self._ytdlp_config()
        raw_path = str(ytdlp_config.get("cookies_file") or "").strip()
        mode = normalize_mode(ytdlp_config.get("cookies_mode"), raw_path)
        result: Dict[str, Any] = {"mode": mode, "file": "", "browser": "", "profile": ""}
        if mode == MODE_NONE:
            return result

        if mode == MODE_BROWSER:
            result["browser"] = normalize_browser(ytdlp_config.get("cookies_browser"))
            result["profile"] = str(ytdlp_config.get("cookies_browser_profile") or "").strip()
            return result

        if not raw_path:
            raise YtDlpAuthRequiredError(
                "已选择 cookies.txt 方式，但设置里没有填写文件路径。"
                "请在「设置 → 当前平台 · YouTube → YouTube 登录 Cookie」填写导出的 cookies.txt 路径，"
                "或改为「从浏览器读取」。"
            )

        cookies_path = resolve_cookie_path(raw_path, self._config_base_dir())
        if not cookies_path.is_file():
            raise YtDlpAuthRequiredError(
                "cookies.txt 文件不存在：{0}。请重新导出，或在设置里改成本机实际路径。".format(
                    cookies_path
                )
            )

        # 项目自带的 tools.cookie_fetcher 输出的是 {name: value} JSON（抖音 Cookie），
        # 没有 domain/expiry 字段，yt-dlp 无法使用；这里提前给出可读提示。
        head = cookies_path.read_text(encoding="utf-8", errors="ignore").lstrip()[:1]
        if head in ("{", "["):
            raise YtDlpAuthRequiredError(
                "cookies.txt 需要 Netscape 格式，当前文件是 JSON：{0}。"
                "抖音登录产出的 cookies.json 不含 domain 字段，无法给 yt-dlp 使用；"
                "请用浏览器插件（如 Get cookies.txt LOCALLY）导出 YouTube 的 cookies.txt。".format(
                    cookies_path
                )
            )
        result["file"] = str(cookies_path)
        return result

    def _ytdlp_config(self) -> Dict[str, Any]:
        value = self.config.get("ytdlp") or {}
        return value if isinstance(value, dict) else {}

    def _progress_hook(self, status: Dict[str, Any]) -> None:
        """记录在写的临时文件，并在每个分片回调点响应取消。

        yt-dlp 是同步阻塞调用，取消只能靠回调抛出异常来中断；.part 会在这里被
        记录下来，取消后统一清理（不做断点续传，见 README/任务说明）。

        需要合并音视频时，两路流会先各写成 ``.fNNN.mp4`` / ``.fNNN.webm``
        中间文件；任务失败或取消时 yt-dlp 不会删掉它们，目录里就会留下一个
        「只有画面」的 mp4。这里只在 ``requested_formats`` 非空（确实在合并）
        时记录 ``filename``，避免误删已经完成的最终文件。
        """
        tmp = status.get("tmpfilename")
        if tmp:
            self._partial_files.add(str(tmp))
        info = status.get("info_dict") or {}
        if status.get("status") == "downloading" and info.get("requested_formats"):
            current = status.get("filename")
            if current:
                self._partial_files.add(str(current))
        if self.cancel_token is not None:
            self.cancel_token.raise_if_canceled()

    def _cleanup_partials(self) -> None:
        for raw in list(self._partial_files):
            for candidate in (Path(raw), Path(str(raw) + ".part")):
                try:
                    candidate.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    logger.warning("清理临时文件失败：%s", candidate)
        self._partial_files.clear()

    def _build_options(self) -> Dict[str, Any]:
        thread_count = max(int(self.config.get("thread", 5) or 5), 1)
        retry_times = max(int(self.config.get("retry_times", 3) or 3), 0)
        options: Dict[str, Any] = {
            "outtmpl": {"default": self._output_template()},
            "retries": retry_times,
            "fragment_retries": retry_times,
            "concurrent_fragment_downloads": thread_count,
            "noprogress": True,
            "quiet": True,
            "no_warnings": True,
            "logger": logger,
        }
        ytdlp_config = self._ytdlp_config()
        content_mode = str(ytdlp_config.get("content_mode") or "video").strip()
        format_expr = str(ytdlp_config.get("format") or "").strip()
        quality = str(ytdlp_config.get("video_quality") or "").strip()

        if content_mode == "audio":
            options["format"] = format_expr or "ba/b"
        elif format_expr:
            # 用户显式填写的高级表达式优先；此时不再保证 mp4 兼容，
            # 由用户自行承担容器/编码组合。
            options["format"] = format_expr
        else:
            if quality == "audio":
                # 「仅音频」是内容模式的语义，不是画质：与视频模式同时存在时以内容模式为准，
                # 否则会出现「选了视频 + 字幕却只下到音频」。
                logger.info("画质「仅音频」与内容模式 %s 冲突，已按视频模式下载", content_mode)
                quality = ""
            mapped = _QUALITY_FORMATS.get(quality) if quality and quality != "best" else None
            # 未指定画质时也要显式限定编码：yt-dlp 默认的 bv*+ba 在 YouTube 上
            # 会产出「mp4 容器 + Opus 音频」，多数播放器有画面无声音。
            options["format"] = mapped or _mp4_format_chain()

        if content_mode == "video_subtitles":
            options["writesubtitles"] = True
            # 自动字幕作为兜底：没有人工字幕的站点仍能产出 .vtt。
            options["writeautomaticsub"] = True
            langs = [
                item.strip()
                for item in str(ytdlp_config.get("subtitle_langs") or "").split(",")
                if item.strip()
            ]
            if langs:
                options["subtitleslangs"] = langs
            subtitle_format = str(ytdlp_config.get("subtitle_format") or "").strip()
            if subtitle_format and subtitle_format != "best":
                options["subtitlesformat"] = subtitle_format

        if bool(ytdlp_config.get("write_info_json")):
            options["writeinfojson"] = True

        cookies = self._resolve_cookies()
        if cookies["file"]:
            options["cookiefile"] = cookies["file"]
        elif cookies["browser"]:
            # yt-dlp 的 cookiesfrombrowser 四元组：(browser, profile, keyring, container)
            options["cookiesfrombrowser"] = (
                cookies["browser"],
                cookies["profile"] or None,
                None,
                None,
            )
        proxy = str(self.config.get("proxy") or "").strip()
        if proxy:
            options["proxy"] = proxy

        # 打包后 PATH 里通常没有 ffmpeg；不显式指定时，需要合并音视频的链接会失败。
        ffmpeg = resolve_ffmpeg_path()
        if ffmpeg:
            options["ffmpeg_location"] = ffmpeg

        # 取消依赖进度回调：yt-dlp 在下载分片时会频繁触发，能及时中断。
        options["progress_hooks"] = [self._progress_hook]

        # YouTube 的 signature / n challenge 需要 JS 运行时才能解出真实视频地址；
        # 不传时 yt-dlp 只会尝试未安装的 deno，导致「Requested format is not available」。
        runtime = detect_js_runtime()
        if runtime:
            runtime_name, runtime_path = runtime
            options["js_runtimes"] = {runtime_name: {"path": runtime_path}}
        # 本地 yt-dlp-ejs 包缺失时允许从 GitHub 拉取求解脚本（有缓存，首次需联网）。
        options["remote_components"] = ["ejs:github"]
        return options

    @staticmethod
    def _collect_entries(info: Dict[str, Any]) -> List[Dict[str, Any]]:
        entries = info.get("entries")
        if entries:
            return [entry for entry in entries if entry]
        return [info]

    @staticmethod
    def _report_downloaded_files(info: Dict[str, Any]) -> None:
        for item in info.get("requested_downloads") or []:
            filepath = item.get("filepath")
            if filepath:
                logger.info("yt-dlp downloaded: %s", filepath)

    def _run(self, url: str) -> Dict[str, Any]:
        try:
            from yt_dlp import YoutubeDL
        except ImportError as exc:  # 依赖声明见 requirements.txt / pyproject.toml
            raise RuntimeError(
                f"缺少 yt-dlp 依赖，请先安装：pip install yt-dlp（原始错误：{exc}）"
            )

        if self.cancel_token is not None:
            self.cancel_token.raise_if_canceled()

        options = self._build_options()
        # yt-dlp 会把 Cookie 回写到 cookiefile；用一次性副本保护用户原文件。
        temp_cookie: Optional[Path] = None
        if options.get("cookiefile"):
            try:
                temp_cookie = copy_cookie_file(Path(options["cookiefile"]))
            except OSError as exc:
                raise YtDlpAuthRequiredError(
                    "无法读取 cookies.txt：{0}。请确认文件存在且当前用户有读取权限。".format(exc)
                ) from exc
            options["cookiefile"] = str(temp_cookie)

        try:
            with YoutubeDL(options) as ydl:
                info = ydl.extract_info(url, download=True)
        except ProcessCanceled:
            self._cleanup_partials()
            raise
        except YtDlpAuthRequiredError:
            # 下载途中才判定 Cookie 失效时，同样清掉半成品，避免留下无声的
            # 中间视频文件被误当成完成品。
            self._cleanup_partials()
            raise
        except Exception as exc:  # noqa: BLE001 — 统一翻译成用户可执行的提示
            if self.cancel_token is not None and self.cancel_token.canceled:
                # 进度回调抛出的取消可能被 yt-dlp 包装成 DownloadError，按取消处理。
                self._cleanup_partials()
                raise ProcessCanceled("任务已取消") from exc
            # 失败（含人机校验、网络中断）也不保留音视频中间文件：本应用不做
            # yt-dlp 断点续传，留下 .fNNN 只会让用户看到「有画面没声音的 mp4」。
            self._cleanup_partials()
            configured = bool(options.get("cookiefile") or options.get("cookiesfrombrowser"))
            friendly = self._friendly_error(exc, configured, url)
            if friendly is not None:
                raise friendly from exc
            raise
        finally:
            if temp_cookie is not None:
                try:
                    temp_cookie.unlink()
                except OSError:
                    logger.warning("临时 Cookie 副本清理失败：%s", temp_cookie)

        if self.cancel_token is not None and self.cancel_token.canceled:
            self._cleanup_partials()
            raise ProcessCanceled("任务已取消")
        if not isinstance(info, dict):
            raise RuntimeError("yt-dlp 未返回可下载内容")
        self._report_downloaded_files(info)
        return info

    @staticmethod
    def _friendly_error(
        exc: Exception, configured: bool = False, url: str = ""
    ) -> Optional[Exception]:
        """识别「需要登录 / 人机校验」「浏览器 Cookie 解密失败」「缺 JS 运行时」三类问题。"""
        text = str(exc)
        lowered = text.lower()
        is_youtube = "youtube.com" in url.lower() or "youtu.be" in url.lower()
        stale_markers = (
            "cookies are no longer valid",
            "rotated in the browser",
        )
        auth_markers = (
            "sign in to confirm",
            "not a bot",
            "confirm you're not a bot",
            "confirm you’re not a bot",
            "login required",
            "requires authentication",
            "use --cookies",
        )
        browser_markers = (
            "app-bound",
            "failed to decrypt",
            "decrypt with dpapi",
            "could not copy",
            "unable to open cookie database",
            "cookie database",
            "keyring",
        )
        if configured and any(marker in lowered for marker in stale_markers):
            return YtDlpAuthRequiredError(
                "当前配置的 YouTube Cookie 已失效：Google 已在浏览器里轮换登录凭据，导出的旧文件不能再用。"
                "请在登录 YouTube 的浏览器里重新导出 cookies.txt（Netscape 格式）后重试。"
            )
        if any(marker in lowered for marker in auth_markers):
            if configured:
                # 已经带了 Cookie 仍被拦：说明凭据失效或导出时未登录，不能误导用户再配一遍。
                return YtDlpAuthRequiredError(
                    "YouTube 仍要求登录验证：当前配置的 Cookie 未生效，可能已失效或导出时未登录 YouTube。"
                    "请重新导出 Netscape 格式 cookies.txt，"
                    "或到「设置 → 当前平台 · YouTube → YouTube 登录 Cookie」改用「从浏览器读取」后重试。"
                )
            return YtDlpAuthRequiredError(
                "需要配置 YouTube Cookie：YouTube 触发了人机校验/登录验证。"
                "请到「设置 → 当前平台 · YouTube → YouTube 登录 Cookie」，"
                "选择导出的 cookies.txt 或从本机浏览器读取后重试。"
            )
        if any(marker in lowered for marker in browser_markers):
            return YtDlpAuthRequiredError(
                "读取浏览器 Cookie 失败（可能被新版 Chrome/Edge 加密或浏览器正在占用）。"
                "请用浏览器扩展导出 Netscape 格式 cookies.txt，"
                "再到「设置 → 当前平台 · YouTube → YouTube 登录 Cookie」切换为「cookies.txt 文件」。"
                "原始原因：{0}".format(text[:200])
            )
        if not is_youtube:
            return None
        js_markers = (
            "signature solving failed",
            "n challenge solving failed",
            "javascript runtime",
            "js runtime",
            "ejs",
        )
        if any(marker in lowered for marker in js_markers):
            runtime = detect_js_runtime()
            if runtime is None:
                return RuntimeError(
                    "YouTube 需要 JavaScript 运行时来解开视频地址，但本机没有检测到 Node.js 或 Deno。"
                    "请安装 Node.js（https://nodejs.org/，安装后重启本应用）后重试。"
                    "缺少运行时会出现「Requested format is not available」，这不是链接失效。"
                )
            return RuntimeError(
                "YouTube 视频地址解析失败：已检测到 {0}，但 EJS 求解器未能运行。"
                "请检查能否访问 github.com（或配置代理）后重试；仍失败请升级 yt-dlp。"
                "原始原因：{1}".format(runtime[0], text[:160])
            )
        if "requested format is not available" in lowered:
            return RuntimeError(
                "无法获取可用的视频格式：可能是所选清晰度不可用，或该视频受 YouTube PO Token / SABR 限制"
                "（未配置 PO Token 时部分视频最高 360p）。请把「默认画质」改为 Best 后再试。"
            )
        return None

    async def _index_entries(self, url: str, entries: List[Dict[str, Any]]) -> None:
        """把 yt-dlp 下载产物并入统一素材库（来源标记为外部平台）。

        登记失败只记调试日志，绝不影响已经完成的下载。
        """
        if self.database is None:
            return
        try:
            from storage.library import SOURCE_EXTERNAL, LibraryIndexer
        except ImportError:  # pragma: no cover - 极小化运行时的兜底
            return

        platform = platform_from_url(url)
        indexer = LibraryIndexer(self.database)
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            files = _downloaded_files(entry)
            if not files:
                continue
            payload = _library_payload(entry)
            external_id = payload.pop("external_id")
            try:
                await indexer.index_download(
                    source_type=SOURCE_EXTERNAL,
                    external_id="{0}:{1}".format(platform, external_id).rstrip(":"),
                    files=files,
                    **payload
                )
            except Exception as exc:  # noqa: BLE001 — 入库失败不影响下载结果
                logger.debug("yt-dlp library index failed for %s: %s", entry.get("id"), exc)

    async def download(self, url: str) -> DownloadResult:
        if self.cancel_token is not None:
            self.cancel_token.raise_if_canceled()
        # yt-dlp 是同步实现，放到线程里跑，避免阻塞 CLI 的 asyncio 事件循环。
        info = await asyncio.to_thread(self._run, url)
        entries = self._collect_entries(info)
        await self._index_entries(url, entries)

        result = DownloadResult()
        result.total = len(entries)
        result.success = len(entries)

        if self.progress_reporter:
            self.progress_reporter.set_item_total(result.total, "yt-dlp 下载条目")
            for entry in entries:
                detail = str(entry.get("title") or entry.get("id") or "")
                self.progress_reporter.advance_item("success", detail)

        return result
