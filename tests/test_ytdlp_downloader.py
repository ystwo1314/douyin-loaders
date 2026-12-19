import pytest

from config import ConfigLoader
from core.ytdlp_downloader import YtDlpDownloader, is_douyin_url, is_ytdlp_url


class _FakeProgressReporter:
    def __init__(self):
        self.steps = []
        self.items = []
        self.total = None

    def update_step(self, step, detail=""):
        self.steps.append(("update", step, detail))

    def advance_step(self, step, detail=""):
        self.steps.append(("advance", step, detail))

    def set_item_total(self, total, detail=""):
        self.total = total

    def advance_item(self, status, detail="", reason=""):
        self.items.append((status, detail))


class _FakeYDL:
    info = {"id": "abc", "title": "demo"}

    def __init__(self, options):
        self.options = options

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def extract_info(self, url, download=True):
        assert download is True
        return self.info


def test_is_ytdlp_url_routes_non_douyin_hosts():
    assert is_ytdlp_url("https://www.youtube.com/watch?v=abc")
    assert is_ytdlp_url("https://youtu.be/abc")
    assert is_ytdlp_url("https://www.tiktok.com/@user/video/123")
    assert is_ytdlp_url("https://vm.tiktok.com/abc/")
    assert is_ytdlp_url("https://vimeo.com/123456")


def test_is_ytdlp_url_keeps_douyin_on_native_path():
    assert is_douyin_url("https://www.douyin.com/video/123")
    assert is_douyin_url("https://v.douyin.com/short-link/")
    assert is_douyin_url("https://live.douyin.com/123456")
    assert not is_ytdlp_url("https://www.douyin.com/video/123")
    assert not is_ytdlp_url("https://v.douyin.com/short-link/")
    assert not is_ytdlp_url("ftp://example.com/video")
    assert not is_ytdlp_url("not-a-url")


def test_build_options_reuses_config(tmp_path):
    config = ConfigLoader()
    config.update(
        path=str(tmp_path),
        proxy="http://127.0.0.1:8899",
        thread=3,
        retry_times=7,
    )
    options = YtDlpDownloader(config)._build_options()

    assert options["outtmpl"]["default"] == str(
        tmp_path / "%(title)s [%(id)s].%(ext)s"
    )
    assert options["proxy"] == "http://127.0.0.1:8899"
    assert options["concurrent_fragment_downloads"] == 3
    assert options["retries"] == 7
    assert options["fragment_retries"] == 7


def test_build_options_omits_empty_proxy(tmp_path):
    config = ConfigLoader()
    config.update(path=str(tmp_path), proxy="")
    options = YtDlpDownloader(config)._build_options()
    assert "proxy" not in options
    assert "cookiefile" not in options


def test_build_options_accepts_netscape_cookies(tmp_path):
    cookies = tmp_path / "cookies.txt"
    cookies.write_text(
        "# Netscape HTTP Cookie File\n"
        ".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tabc\n",
        encoding="utf-8",
    )
    config = ConfigLoader()
    config.update(path=str(tmp_path), ytdlp={"cookies_file": str(cookies)})

    options = YtDlpDownloader(config)._build_options()

    assert options["cookiefile"] == str(cookies)


def test_build_options_resolves_relative_cookies_against_config_dir(tmp_path):
    (tmp_path / "cookies.txt").write_text(
        "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\tabc\n",
        encoding="utf-8",
    )
    config_file = tmp_path / "config.yml"
    config_file.write_text("path: ./Downloaded/\nytdlp:\n  cookies_file: cookies.txt\n", encoding="utf-8")
    config = ConfigLoader(str(config_file))

    options = YtDlpDownloader(config)._build_options()

    assert options["cookiefile"] == str(tmp_path / "cookies.txt")


def test_build_options_rejects_project_json_cookies(tmp_path):
    cookies = tmp_path / "cookies.json"
    cookies.write_text('{"ttwid": "abc"}', encoding="utf-8")
    config = ConfigLoader()
    config.update(path=str(tmp_path), ytdlp={"cookies_file": str(cookies)})

    with pytest.raises(RuntimeError, match="Netscape"):
        YtDlpDownloader(config)._build_options()


def test_build_options_rejects_missing_cookies_file(tmp_path):
    config = ConfigLoader()
    config.update(path=str(tmp_path), ytdlp={"cookies_file": "not-exists.txt"})

    with pytest.raises(RuntimeError, match="不存在"):
        YtDlpDownloader(config)._build_options()


async def test_download_counts_single_video(monkeypatch, tmp_path):
    config = ConfigLoader()
    config.update(path=str(tmp_path))
    reporter = _FakeProgressReporter()

    monkeypatch.setattr("yt_dlp.YoutubeDL", _FakeYDL)

    result = await YtDlpDownloader(config, progress_reporter=reporter).download(
        "https://youtu.be/abc"
    )

    assert (result.total, result.success, result.failed, result.skipped) == (1, 1, 0, 0)
    assert reporter.total == 1
    assert reporter.items == [("success", "demo")]


async def test_download_counts_playlist_entries(monkeypatch, tmp_path):
    config = ConfigLoader()
    config.update(path=str(tmp_path))

    class _PlaylistYDL(_FakeYDL):
        info = {
            "_type": "playlist",
            "entries": [
                {"id": "1", "title": "first"},
                {"id": "2", "title": "second"},
            ],
        }

    monkeypatch.setattr("yt_dlp.YoutubeDL", _PlaylistYDL)

    result = await YtDlpDownloader(config).download("https://www.youtube.com/playlist?list=x")

    assert (result.total, result.success) == (2, 2)


async def test_download_propagates_ytdlp_errors(monkeypatch, tmp_path):
    config = ConfigLoader()
    config.update(path=str(tmp_path))

    class _FailingYDL(_FakeYDL):
        def extract_info(self, url, download=True):
            raise RuntimeError("sign in required")

    monkeypatch.setattr("yt_dlp.YoutubeDL", _FailingYDL)

    with pytest.raises(RuntimeError, match="sign in required"):
        await YtDlpDownloader(config).download("https://www.tiktok.com/@user/video/1")


def test_progress_hook_only_tracks_merge_intermediates(tmp_path):
    """只有需要合并时才记录 .fNNN 中间文件，避免误删已完成的单流产物。"""
    downloader = YtDlpDownloader(ConfigLoader())
    single = tmp_path / "single.mp4"

    downloader._progress_hook(
        {
            "status": "downloading",
            "filename": str(single),
            "tmpfilename": str(single) + ".part",
            "info_dict": {},
        }
    )

    assert str(single) not in downloader._partial_files
    assert str(single) + ".part" in downloader._partial_files

    downloader._progress_hook(
        {
            "status": "downloading",
            "filename": str(tmp_path / "demo.f137.mp4"),
            "tmpfilename": str(tmp_path / "demo.f137.mp4.part"),
            "info_dict": {"requested_formats": [{"format_id": "137"}, {"format_id": "140"}]},
        }
    )

    assert str(tmp_path / "demo.f137.mp4") in downloader._partial_files


async def test_failure_removes_merge_intermediates(monkeypatch, tmp_path):
    """失败后不保留 .fNNN 中间文件，避免用户把「有画面没声音」的 mp4 当成完成品。"""
    video = tmp_path / "demo.f137.mp4"
    audio_part = tmp_path / "demo.f140.m4a.part"
    video.write_bytes(b"video-only")
    audio_part.write_bytes(b"half-audio")

    holder = {}

    class _MergeFailYDL(_FakeYDL):
        def extract_info(self, url, download=True):
            holder["downloader"]._progress_hook(
                {
                    "status": "downloading",
                    "filename": str(video),
                    "tmpfilename": str(audio_part),
                    "info_dict": {
                        "requested_formats": [{"format_id": "137"}, {"format_id": "140"}]
                    },
                }
            )
            raise RuntimeError("boom")

    monkeypatch.setattr("yt_dlp.YoutubeDL", _MergeFailYDL)

    config = ConfigLoader()
    config.update(path=str(tmp_path))
    downloader = YtDlpDownloader(config)
    holder["downloader"] = downloader

    with pytest.raises(RuntimeError, match="boom"):
        await downloader.download("https://www.youtube.com/watch?v=abc")

    assert not video.exists()
    assert not audio_part.exists()


async def test_cli_download_url_routes_non_douyin_to_ytdlp(monkeypatch, tmp_path):
    import cli.main as main_module

    config = ConfigLoader()
    config.update(path=str(tmp_path))
    calls = []

    async def _fake_download(url, config, database=None, progress_reporter=None, cancel_token=None):
        calls.append(url)
        return "ytdlp-result"

    monkeypatch.setattr(main_module, "download_with_ytdlp", _fake_download)

    result = await main_module.download_url("https://youtu.be/abc", config, None)

    assert result == "ytdlp-result"
    assert calls == ["https://youtu.be/abc"]

