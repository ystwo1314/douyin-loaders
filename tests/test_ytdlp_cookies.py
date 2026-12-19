"""YouTube Cookie 来源：参数透传、状态探测与可操作错误提示。"""

import json
import sys
import types
from pathlib import Path

import pytest

from config.config_loader import ConfigLoader
from core import ytdlp_cookies
from core.ytdlp_downloader import YtDlpAuthRequiredError, YtDlpDownloader

NETSCAPE = (
    "# Netscape HTTP Cookie File\n"
    ".youtube.com\tTRUE\t/\tTRUE\t1893456000\tSID\tsuper-secret-value\n"
    ".youtube.com\tTRUE\t/\tTRUE\t1893456000\tHSID\tanother-secret\n"
    ".google.com\tTRUE\t/\tFALSE\t1893456000\tNID\tthird-secret\n"
)


def _config(tmp_path, **ytdlp):
    payload = {"path": str(tmp_path / "Downloaded"), "ytdlp": ytdlp}
    config_path = tmp_path / "config.yml"
    config_path.write_text(json.dumps(payload), encoding="utf-8")
    return ConfigLoader(str(config_path))


def _downloader(tmp_path, **ytdlp):
    return YtDlpDownloader(_config(tmp_path, **ytdlp))


def test_file_status_reports_count_and_mtime_without_values(tmp_path):
    cookies = tmp_path / "cookies.txt"
    cookies.write_text(NETSCAPE, encoding="utf-8")

    status = ytdlp_cookies.describe("file", "cookies.txt", "edge", tmp_path)
    serialized = json.dumps(status, ensure_ascii=False)

    assert status["valid"] is True
    assert status["count"] == 3
    assert status["modifiedAt"] > 0
    assert "super-secret-value" not in serialized
    assert "another-secret" not in serialized
    assert status["warning"] == ""


def test_json_cookie_file_is_rejected_with_guidance(tmp_path):
    (tmp_path / "cookies.json").write_text('{"sessionid": "secret"}', encoding="utf-8")

    status = ytdlp_cookies.describe("file", "cookies.json", "edge", tmp_path)

    assert status["valid"] is False
    assert "Netscape" in status["message"]
    assert "Get cookies.txt" in status["warning"]
    assert "secret" not in json.dumps(status, ensure_ascii=False)


def test_browser_status_finds_cookie_database(tmp_path, monkeypatch):
    root = tmp_path / "Microsoft" / "Edge" / "User Data" / "Default" / "Network"
    root.mkdir(parents=True)
    (root / "Cookies").write_bytes(b"sqlite")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    status = ytdlp_cookies.describe("browser", "", "edge", tmp_path)

    assert status["valid"] is True
    assert status["browser"] == "edge"
    assert status["path"].endswith("Cookies")
    assert "App-Bound" in status["warning"]


def test_browser_status_explains_missing_database(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "empty"))
    status = ytdlp_cookies.describe("browser", "", "chrome", tmp_path)

    assert status["valid"] is False
    assert "未找到" in status["message"]


def test_legacy_cookies_file_without_mode_is_treated_as_file(tmp_path):
    assert ytdlp_cookies.normalize_mode("", "cookies.txt") == "file"
    assert ytdlp_cookies.normalize_mode("", "") == "none"
    assert ytdlp_cookies.normalize_mode("browser", "cookies.txt") == "browser"


def test_file_mode_passes_cookiefile_option(tmp_path):
    (tmp_path / "cookies.txt").write_text(NETSCAPE, encoding="utf-8")
    options = _downloader(tmp_path, cookies_mode="file", cookies_file="cookies.txt")._build_options()

    assert options["cookiefile"].endswith("cookies.txt")
    assert "cookiesfrombrowser" not in options


def test_browser_mode_passes_cookiesfrombrowser_option(tmp_path):
    options = _downloader(
        tmp_path,
        cookies_mode="browser",
        cookies_browser="chrome",
        cookies_browser_profile="Profile 1",
    )._build_options()

    assert options["cookiesfrombrowser"] == ("chrome", "Profile 1", None, None)
    assert "cookiefile" not in options


def test_none_mode_passes_no_cookies(tmp_path):
    options = _downloader(tmp_path, cookies_mode="none", cookies_file="cookies.txt")._build_options()

    assert "cookiefile" not in options
    assert "cookiesfrombrowser" not in options


def test_missing_cookie_file_raises_actionable_error(tmp_path):
    downloader = _downloader(tmp_path, cookies_mode="file", cookies_file="missing.txt")

    with pytest.raises(YtDlpAuthRequiredError) as info:
        downloader._build_options()

    assert "cookies.txt 文件不存在" in str(info.value)
    assert info.value.action == "ytdlp-cookies"


def test_run_uses_temporary_cookie_copy_and_keeps_original(tmp_path, monkeypatch):
    """yt-dlp 会回写 cookiefile；任务必须用临时副本，原文件保持不变。"""
    original = tmp_path / "cookies.txt"
    original.write_text(NETSCAPE, encoding="utf-8")
    seen = {}

    class FakeYoutubeDL:
        def __init__(self, options):
            seen["cookiefile"] = options["cookiefile"]
            seen["existsDuringRun"] = Path(seen["cookiefile"]).is_file()

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def extract_info(self, _url, download=True):
            with open(seen["cookiefile"], "a", encoding="utf-8") as handle:
                handle.write(".youtube.com\tTRUE\t/\tTRUE\t0\tINJECTED\tx\n")
            raise RuntimeError("boom")

    monkeypatch.setitem(sys.modules, "yt_dlp", types.SimpleNamespace(YoutubeDL=FakeYoutubeDL))
    downloader = _downloader(tmp_path, cookies_mode="file", cookies_file="cookies.txt")

    with pytest.raises(RuntimeError, match="boom"):
        downloader._run("https://www.youtube.com/watch?v=x")

    assert seen["existsDuringRun"] is True
    assert Path(seen["cookiefile"]) != original
    assert not Path(seen["cookiefile"]).exists()
    assert "INJECTED" not in original.read_text(encoding="utf-8")


def test_bot_check_error_is_translated_to_actionable_message(tmp_path, monkeypatch):
    class FakeYoutubeDL:
        def __init__(self, _options):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def extract_info(self, _url, download=True):
            raise RuntimeError(
                "ERROR: [youtube] GVbuuuKKYnc: Sign in to confirm you're not a bot. "
                "Use --cookies-from-browser or --cookies for the authentication."
            )

    fake_module = types.SimpleNamespace(YoutubeDL=FakeYoutubeDL)
    monkeypatch.setitem(sys.modules, "yt_dlp", fake_module)
    downloader = _downloader(tmp_path, cookies_mode="none")

    with pytest.raises(YtDlpAuthRequiredError) as info:
        downloader._run("https://www.youtube.com/watch?v=GVbuuuKKYnc")

    message = str(info.value)
    assert "需要配置 YouTube Cookie" in message
    assert "设置" in message
    assert info.value.action == "ytdlp-cookies"


def test_bot_check_with_invalid_cookies_asks_to_reset(tmp_path, monkeypatch):
    """带着 Cookie 仍被拦时，提示应指向「Cookie 未生效」，而不是让用户再配一遍。"""

    class FakeYoutubeDL:
        def __init__(self, _options):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def extract_info(self, _url, download=True):
            raise RuntimeError(
                "ERROR: [youtube] GVbuuuKKYnc: Sign in to confirm you're not a bot."
            )

    fake_module = types.SimpleNamespace(YoutubeDL=FakeYoutubeDL)
    monkeypatch.setitem(sys.modules, "yt_dlp", fake_module)
    cookies = tmp_path / "cookies.txt"
    cookies.write_text(
        "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t1893456000\tSID\tx\n",
        encoding="utf-8",
    )
    downloader = _downloader(tmp_path, cookies_mode="file", cookies_file=str(cookies))

    with pytest.raises(YtDlpAuthRequiredError) as info:
        downloader._run("https://www.youtube.com/watch?v=GVbuuuKKYnc")

    message = str(info.value)
    assert "需要配置 YouTube Cookie" not in message
    assert "Cookie 未生效" in message
    assert info.value.action == "ytdlp-cookies"


def test_browser_decrypt_error_suggests_exporting_cookies(tmp_path, monkeypatch):
    class FakeYoutubeDL:
        def __init__(self, _options):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def extract_info(self, _url, download=True):
            raise RuntimeError("ERROR: Failed to decrypt with DPAPI (App-Bound Encryption)")

    monkeypatch.setitem(sys.modules, "yt_dlp", types.SimpleNamespace(YoutubeDL=FakeYoutubeDL))
    downloader = _downloader(tmp_path, cookies_mode="browser", cookies_browser="edge")

    with pytest.raises(YtDlpAuthRequiredError) as info:
        downloader._run("https://www.youtube.com/watch?v=GVbuuuKKYnc")

    assert "cookies.txt" in str(info.value)
    assert "App-Bound" in str(info.value) or "加密" in str(info.value)


def test_build_options_enable_js_runtime_and_ejs(tmp_path, monkeypatch):
    node_path = r"C:\Program Files\nodejs\node.exe"
    monkeypatch.setattr("core.ytdlp_downloader.detect_js_runtime", lambda: ("node", node_path))

    options = _downloader(tmp_path, cookies_mode="none")._build_options()

    assert options["js_runtimes"] == {"node": {"path": node_path}}
    assert options["remote_components"] == ["ejs:github"]


def test_build_options_include_bundled_ffmpeg_and_progress_hook(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "core.ytdlp_downloader.resolve_ffmpeg_path", lambda: r"C:\bundle\ffmpeg.exe"
    )

    options = _downloader(tmp_path, cookies_mode="none")._build_options()

    assert options["ffmpeg_location"] == r"C:\bundle\ffmpeg.exe"
    assert len(options["progress_hooks"]) == 1


def test_default_video_format_prefers_mp4_compatible_codecs(tmp_path):
    """默认不再让 yt-dlp 挑 AV1/VP9 + Opus，否则 mp4 会「有画面没声音」。"""
    options = _downloader(tmp_path, cookies_mode="none")._build_options()

    fmt = options["format"]
    assert fmt.startswith("bv*[vcodec~='^(avc|h264)']+ba[acodec~='^(mp4a|aac)']")
    # 兜底只允许合流（合流自带兼容音频），不能退回 bv*+ba。
    assert not fmt.endswith("+ba/b")
    assert fmt.split("/")[-1] == "b"


def test_quality_choices_keep_height_and_mp4_codecs(tmp_path):
    for quality, height in (("1080p", 1080), ("720p", 720), ("480p", 480)):
        options = _downloader(
            tmp_path, cookies_mode="none", video_quality=quality
        )._build_options()

        fmt = options["format"]
        assert "[height<={0}]".format(height) in fmt
        assert "avc" in fmt
        assert "mp4a" in fmt


def test_custom_format_expression_still_wins(tmp_path):
    options = _downloader(tmp_path, cookies_mode="none", format="best")._build_options()

    assert options["format"] == "best"


def test_audio_mode_keeps_audio_only_chain(tmp_path):
    options = _downloader(tmp_path, cookies_mode="none", content_mode="audio")._build_options()

    assert options["format"] == "ba/b"


def test_video_subtitles_mode_ignores_audio_only_quality(tmp_path):
    """内容模式优先：画质残留「仅音频」时仍要下载视频，否则「视频 + 字幕」只剩音频。"""
    options = _downloader(
        tmp_path,
        cookies_mode="none",
        content_mode="video_subtitles",
        video_quality="audio",
        subtitle_langs="zh-Hans, zh, en",
        subtitle_format="srt",
    )._build_options()

    assert options["format"].startswith("bv*[vcodec~='^(avc|h264)']+ba[acodec~='^(mp4a|aac)']")
    assert options["writesubtitles"] is True
    assert options["writeautomaticsub"] is True
    assert options["subtitleslangs"] == ["zh-Hans", "zh", "en"]
    assert options["subtitlesformat"] == "srt"


def test_subtitles_not_requested_in_plain_video_mode(tmp_path):
    options = _downloader(
        tmp_path, cookies_mode="none", content_mode="video", subtitle_langs="zh-Hans"
    )._build_options()

    assert "writesubtitles" not in options
    assert "subtitleslangs" not in options


def test_cancel_token_aborts_download_and_removes_part_file(tmp_path, monkeypatch):
    """取消时通过进度回调中断 yt-dlp，并删掉在写的 .part（不做续传）。"""
    import asyncio

    from utils.process import CancelToken, ProcessCanceled

    partial = tmp_path / "video.webm.part"
    partial.write_bytes(b"partial-data")
    token = CancelToken()
    downloader = YtDlpDownloader(_config(tmp_path), cancel_token=token)

    class FakeYoutubeDL:
        def __init__(self, _options):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def extract_info(self, _url, download=True):
            # 第一次回调记录在写文件；随后取消，再次回调应抛 ProcessCanceled。
            downloader._progress_hook({"tmpfilename": str(partial)})
            asyncio.run(token.cancel())
            downloader._progress_hook({"tmpfilename": str(partial)})
            return {}

    monkeypatch.setitem(sys.modules, "yt_dlp", types.SimpleNamespace(YoutubeDL=FakeYoutubeDL))

    with pytest.raises(ProcessCanceled):
        downloader._run("https://www.youtube.com/watch?v=x")

    assert not partial.exists()


def test_missing_js_runtime_gets_actionable_message(monkeypatch):
    monkeypatch.setattr("core.ytdlp_downloader.detect_js_runtime", lambda: None)

    error = YtDlpDownloader._friendly_error(
        RuntimeError("Signature solving failed"), False, "https://www.youtube.com/watch?v=x"
    )

    assert isinstance(error, RuntimeError)
    assert "Node.js" in str(error)
    assert "Requested format is not available" in str(error)


def test_js_solver_failure_with_runtime_points_to_solver(monkeypatch):
    monkeypatch.setattr("core.ytdlp_downloader.detect_js_runtime", lambda: ("node", "node.exe"))

    error = YtDlpDownloader._friendly_error(
        RuntimeError("n challenge solving failed"), False, "https://www.youtube.com/watch?v=x"
    )

    assert "EJS" in str(error)
    assert "github.com" in str(error)


def test_format_unavailable_mentions_po_token_limit(monkeypatch):
    error = YtDlpDownloader._friendly_error(
        RuntimeError("ERROR: Requested format is not available"),
        False,
        "https://www.youtube.com/watch?v=x",
    )

    assert "360p" in str(error)
    assert "PO Token" in str(error)


def test_stale_cookie_warning_is_translated(monkeypatch):
    error = YtDlpDownloader._friendly_error(
        RuntimeError("The provided YouTube account cookies are no longer valid."),
        True,
        "https://www.youtube.com/watch?v=x",
    )

    assert isinstance(error, YtDlpAuthRequiredError)
    assert "已失效" in str(error)
    assert "重新导出" in str(error)
    assert error.action == "ytdlp-cookies"
