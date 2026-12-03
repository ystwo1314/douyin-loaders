"""P0 回归测试：原画探测已随本地签名一并下线。

旧实现依赖 ``/aweme/v1/play/?ratio=default`` 的签名端点探测真实大小，
P0 以后桌面端只走真实浏览器会话、CLI 直连签名默认关闭，因此
``_maybe_promote_original_candidate`` 退化为 no-op：不探测、不重排、不发请求。
"""

import pytest


def _build_video_downloader(tmp_path, video_quality="original"):
    from auth import CookieManager
    from config import ConfigLoader
    from control import QueueManager, RateLimiter, RetryHandler
    from core.api_client import DouyinAPIClient
    from core.video_downloader import VideoDownloader
    from storage import FileManager

    config = ConfigLoader()
    config.update(path=str(tmp_path), video_quality=video_quality)
    return VideoDownloader(
        config,
        DouyinAPIClient({}),
        FileManager(str(tmp_path)),
        CookieManager(str(tmp_path / ".cookies.json")),
        database=None,
        rate_limiter=RateLimiter(max_per_second=5),
        retry_handler=RetryHandler(max_retries=1),
        queue_manager=QueueManager(max_workers=1),
    )


def _candidates():
    return [
        ("https://v26-web.douyinvod.com/watermarked.mp4", {"Referer": "https://www.douyin.com/"}),
        ("https://v11-weba.douyinvod.com/clean.mp4", {}),
    ]


@pytest.mark.asyncio
async def test_original_quality_keeps_candidate_order(tmp_path):
    downloader = _build_video_downloader(tmp_path, video_quality="original")
    aweme = {"video": {"play_addr": {"uri": "v0200abc", "data_size": 163679958}}}
    candidates = _candidates()

    try:
        result = await downloader._maybe_promote_original_candidate(aweme, candidates, None)
    finally:
        await downloader.api_client.close()

    assert result == candidates
    assert result is candidates


@pytest.mark.asyncio
async def test_original_quality_does_not_sign_or_probe(tmp_path, monkeypatch):
    downloader = _build_video_downloader(tmp_path, video_quality="original")
    aweme = {"video": {"play_addr": {"uri": "v0300abc", "data_size": 1000}}}
    candidates = _candidates()

    def _boom(*args, **kwargs):
        raise AssertionError("P0 后不得再构造签名播放地址")

    monkeypatch.setattr(downloader.api_client, "build_signed_path", _boom)
    monkeypatch.setattr(downloader.api_client, "sign_url", _boom)

    try:
        result = await downloader._maybe_promote_original_candidate(aweme, candidates, None)
    finally:
        await downloader.api_client.close()

    assert result == candidates
    assert not hasattr(downloader, "_probe_original_play_source")
