import pytest

from auth import CookieManager
from config import ConfigLoader
from control import QueueManager, RateLimiter, RetryHandler
from core.api_client import DouyinAPIClient
from core.downloader_factory import DownloaderFactory
from core.user_downloader import UserDownloader
from core.video_downloader import VideoDownloader
from storage import FileManager


@pytest.mark.asyncio
async def test_downloader_factory_routes_supported_types(tmp_path):
    config = ConfigLoader()
    config.update(path=str(tmp_path))
    file_manager = FileManager(str(tmp_path))
    cookie_manager = CookieManager(str(tmp_path / ".cookies.json"))
    api_client = DouyinAPIClient({})

    common = dict(
        config=config,
        api_client=api_client,
        file_manager=file_manager,
        cookie_manager=cookie_manager,
        database=None,
        rate_limiter=RateLimiter(max_per_second=5),
        retry_handler=RetryHandler(max_retries=1),
        queue_manager=QueueManager(max_workers=1),
    )

    try:
        assert isinstance(DownloaderFactory.create("video", **common), VideoDownloader)
        assert isinstance(DownloaderFactory.create("gallery", **common), VideoDownloader)
        assert isinstance(DownloaderFactory.create("user", **common), UserDownloader)
    finally:
        await api_client.close()


def test_downloader_factory_returns_none_for_removed_batch_types():
    # 主页/合集/音乐批量入口已下线：工厂不再为这两种类型构造下载器。
    for url_type in ("collection", "music"):
        assert (
            DownloaderFactory.create(
                url_type,
                config=None,
                api_client=None,
                file_manager=None,
                cookie_manager=None,
            )
            is None
        )


def test_downloader_factory_returns_none_for_unknown_type():
    result = DownloaderFactory.create(
        "unknown",
        config=None,
        api_client=None,
        file_manager=None,
        cookie_manager=None,
    )
    assert result is None
