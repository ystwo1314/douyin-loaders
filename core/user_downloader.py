from __future__ import annotations

import sys
import time
from importlib.util import find_spec
from typing import Any, Callable, Dict, List, Optional, Set

import aiofiles

from core.api_client import DouyinAPIClient
from core.downloader_base import BaseDownloader, DownloadResult
from core.metadata import build_author_home_url
from core.user_mode_registry import UserModeRegistry
from core.user_modes.base_strategy import PageRequestFailedError
from utils.logger import setup_logger

logger = setup_logger("UserDownloader")

_BROWSER_DISABLED_REASON = "已在设置中关闭"
# 打包版用 ``--exclude-module=playwright`` 裁掉了浏览器组件，用户装不上；源码
# 运行（含 CLI）时 playwright 只是没装的可选依赖，装上就能用。两句话不能混。
_BROWSER_BACKEND_MISSING_REASON = "当前版本未内置浏览器组件"
_BROWSER_BACKEND_UNINSTALLED_REASON = "未安装浏览器组件（pip install playwright 后重试）"


def _user_info_summary(user_info: Dict[str, Any]) -> Dict[str, Any]:
    safe_keys = (
        "uid",
        "sec_uid",
        "short_id",
        "unique_id",
        "nickname",
        "aweme_count",
        "favoriting_count",
        "follower_count",
        "following_count",
        "total_favorited",
    )
    return {key: user_info.get(key) for key in safe_keys if key in user_info}


class UserDownloader(BaseDownloader):
    # 归档当前登录账号自己的作品 —— 素材库来源标注为 self_archive。
    SOURCE_TYPE = "self_archive"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.mode_registry = UserModeRegistry()
        self._mode_strategy_cache: Dict[str, Any] = {}

    async def download(self, parsed_url: Dict[str, Any]) -> DownloadResult:
        download_started = time.monotonic()
        sec_uid = parsed_url.get("sec_uid")
        if not sec_uid:
            raise RuntimeError("无法从链接中解析出用户 ID，请确认链接是否完整")

        modes = self._configured_modes()
        sec_uid = await self._ensure_self_archive(sec_uid)

        logger.info(
            "User download started: sec_uid=%s modes=%s number=%s increase=%s",
            sec_uid,
            modes,
            self.config.get("number", {}),
            self.config.get("increase", {}),
        )
        user_info = await self._resolve_user_info_logged(sec_uid, modes)
        self._progress_report_author(
            nickname=user_info.get("nickname"),
            sec_uid=user_info.get("sec_uid") or sec_uid,
        )
        await self._save_author_home_url(sec_uid, user_info, modes)
        await self._save_homepage_screenshot(sec_uid, user_info, modes)
        self._progress_update_step("下载模式", f"模式: {', '.join(modes)}")

        result = await self._download_all_modes(modes, sec_uid, user_info)

        logger.info(
            "User download finished: duration_ms=%s total=%s success=%s failed=%s skipped=%s",
            int((time.monotonic() - download_started) * 1000),
            result.total,
            result.success,
            result.failed,
            result.skipped,
        )
        return result

    async def _download_all_modes(
        self, modes: List[str], sec_uid: str, user_info: Dict[str, Any]
    ) -> DownloadResult:
        """依次跑完每个模式；某个模式翻页失败时保住其余模式的成果。

        让异常穿过 ``download()`` 等于把整个 ``result`` 丢掉：server/jobs.py
        只在正常返回分支写计数（docs/spec/gotchas.md「计数器恒为 0」），用户会
        在 500 个文件已经落盘的情况下看到「失败 · 0 项」。改成记下原因后收工，
        与 post 走查的软信号（``incomplete_reason``）语义一致。
        """
        result = DownloadResult()
        seen_aweme_ids: Set[str] = set()
        first_failure: Optional[PageRequestFailedError] = None
        for mode in modes:
            try:
                mode_result = await self._download_mode_logged(
                    mode, sec_uid, user_info, seen_aweme_ids
                )
            except PageRequestFailedError as exc:
                logger.warning("User mode aborted by a failed page: mode=%s reason=%s", mode, exc)
                first_failure = first_failure or exc
                continue
            if mode_result is not None:
                self._merge_result(result, mode_result)
        if first_failure is None:
            return result
        if result.total <= 0:
            raise first_failure
        # 硬失败的原因要盖过软提示（后者只是「没取全」，前者是「这个模式整个没跑成」）。
        result.incomplete_reason = str(first_failure)
        return result

    async def _ensure_self_archive(self, sec_uid: str) -> str:
        """确认目标主页就是当前登录账号，并解析 ``/user/self`` 别名。

        v2 §2.3：主页批量归档只允许"归档我自己的作品"，其他人的主页必须
        走单条作品链接。``/user/self`` 的 ``self`` 是"当前登录者"的别名，
        直接透传给 profile 接口会拿到 ``UserId不合法``，所以在这里统一换成
        真实 sec_uid。
        """
        self._progress_update_step("识别账号", "校验是否为当前登录账号")
        try:
            self_info = await self.api_client.get_self_info()
        except Exception as exc:  # noqa: BLE001 - 任何失败都归为"解析不出账号"
            logger.warning("Resolve current account failed: %s", exc)
            self_info = None

        mine = str((self_info or {}).get("sec_uid") or "").strip()
        if not mine:
            raise RuntimeError(
                "无法识别当前登录账号，请重新登录抖音，"
                "或改用自己主页的完整链接（形如 https://www.douyin.com/user/MS4w...）"
            )
        if str(sec_uid) != "self" and str(sec_uid) != mine:
            raise RuntimeError(
                "主页批量归档已下线：只能归档你自己账号的作品；"
                "下载其他作者请使用单条作品链接"
            )
        logger.info("Self archive verified: sec_uid=%s", mine)
        return mine

    async def _save_author_home_url(
        self,
        sec_uid: str,
        user_info: Dict[str, Any],
        modes: List[str],
    ) -> None:
        if not self._as_bool(self.config.get("author_url", False)):
            return

        effective_sec_uid = str(user_info.get("sec_uid") or sec_uid).strip()
        author_url = build_author_home_url(effective_sec_uid)
        if not author_url or effective_sec_uid == "self":
            logger.warning("Author homepage URL skipped because sec_uid is unavailable")
            return

        author_name = str(user_info.get("nickname") or "unknown")
        try:
            author_dir = self.file_manager.get_author_dir(
                author_name,
                author_sec_uid=effective_sec_uid,
                author_dir_style=self.config.get("author_dir") or "nickname",
            )
            async with aiofiles.open(
                (author_dir / "author_url.txt").resolve(), "w", encoding="utf-8"
            ) as output:
                await output.write(f"{author_url}\n")
        except Exception as exc:
            logger.warning("Author homepage URL failed for %s: %s", effective_sec_uid, exc)

    async def _save_homepage_screenshot(
        self,
        sec_uid: str,
        user_info: Dict[str, Any],
        modes: List[str],
    ) -> None:
        if not self._as_bool(self.config.get("homepage_screenshot", False)):
            return

        effective_sec_uid = str(user_info.get("sec_uid") or sec_uid).strip()
        if not effective_sec_uid or effective_sec_uid == "self":
            logger.warning("Homepage screenshot skipped because sec_uid is unavailable")
            return

        author_name = str(user_info.get("nickname") or "unknown")
        try:
            author_dir = self.file_manager.get_author_dir(
                author_name,
                author_sec_uid=effective_sec_uid,
                author_dir_style=self.config.get("author_dir") or "nickname",
            )
            saved = await self.api_client.save_user_homepage_screenshot(
                effective_sec_uid,
                (author_dir / "主页截图.png").resolve(),
                profile=user_info,
            )
            if not saved:
                logger.warning("Homepage screenshot was not saved for %s", effective_sec_uid)
        except Exception as exc:
            logger.warning("Homepage screenshot failed for %s: %s", effective_sec_uid, exc)

    def _configured_modes(self) -> List[str]:
        """只允许 post。

        配置里若还留着 like/collect/mix/music 等旧值，直接忽略并告警，
        避免历史 config.yml 悄悄把已下线的批量模式带回来。
        """
        raw_modes = self.config.get("mode", ["post"])
        if isinstance(raw_modes, str):
            requested = [raw_modes]
        elif isinstance(raw_modes, list):
            requested = [str(mode).strip() for mode in raw_modes if str(mode).strip()]
        else:
            requested = []
        unsupported = [mode for mode in requested if mode != "post"]
        if unsupported:
            logger.warning(
                "Ignoring removed user modes %s; only 'post' (self archive) is supported",
                unsupported,
            )
        return ["post"]

    async def _resolve_user_info_logged(self, sec_uid: str, modes: List[str]) -> Dict[str, Any]:
        started = time.monotonic()
        user_info = await self._resolve_user_info(sec_uid, modes)
        if not user_info:
            logger.error(
                "Failed to get user info: sec_uid=%s duration_ms=%s",
                sec_uid,
                int((time.monotonic() - started) * 1000),
            )
            raise RuntimeError("获取用户信息失败，请检查 Cookie 是否有效或重新登录抖音")
        logger.info(
            "User info resolved: duration_ms=%s summary=%s",
            int((time.monotonic() - started) * 1000),
            _user_info_summary(user_info),
        )
        return user_info

    async def _download_mode_logged(
        self,
        mode: str,
        sec_uid: str,
        user_info: Dict[str, Any],
        seen_aweme_ids: Set[str],
    ) -> Optional[DownloadResult]:
        strategy = self._get_mode_strategy(mode)
        if strategy is None:
            logger.warning("Unsupported user mode: %s", mode)
            return None
        self._progress_update_step("下载模式", f"开始处理 {mode} 作品")
        started = time.monotonic()
        logger.info("User mode started: mode=%s strategy=%s", mode, type(strategy).__name__)
        result = await strategy.download_mode(sec_uid, user_info, seen_aweme_ids=seen_aweme_ids)
        # 列表被限流截断时 failed 恒为 0，任务会被判成 SUCCESS；把策略记下
        # 的原因搬到结果上，让宿主任务有机会告诉用户「这次没取全」。
        incomplete_reason = getattr(strategy, "incomplete_reason", None)
        if incomplete_reason:
            result.incomplete_reason = str(incomplete_reason)
            logger.warning(
                "User mode returned an incomplete listing: mode=%s reason=%s",
                mode,
                incomplete_reason,
            )
        logger.info(
            "User mode finished: mode=%s duration_ms=%s total=%s success=%s "
            "failed=%s skipped=%s unique_seen=%s",
            mode,
            int((time.monotonic() - started) * 1000),
            result.total,
            result.success,
            result.failed,
            result.skipped,
            len(seen_aweme_ids),
        )
        return result

    @staticmethod
    def _merge_result(target: DownloadResult, source: DownloadResult) -> None:
        target.total += source.total
        target.success += source.success
        target.failed += source.failed
        target.skipped += source.skipped
        if source.incomplete_reason and not target.incomplete_reason:
            target.incomplete_reason = source.incomplete_reason

    def _filter_pinned_items(self, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if self._download_pinned_enabled():
            return items
        return [item for item in items if not self._is_pinned_aweme(item)]

    def _download_pinned_enabled(self) -> bool:
        return self._as_bool(self.config.get("download_pinned", False))

    @staticmethod
    def _is_pinned_aweme(item: Dict[str, Any]) -> bool:
        value = item.get("is_top")
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return bool(value)

    @staticmethod
    def _as_bool(value: Any) -> bool:
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return bool(value)

    async def _resolve_user_info(self, sec_uid: str, modes: List[str]) -> Optional[Dict[str, Any]]:
        self._progress_update_step("获取作者信息", f"sec_uid={sec_uid}")
        return await self.api_client.get_user_info(sec_uid)

    def _get_mode_strategy(self, mode: str):
        normalized_mode = (mode or "").strip()
        if normalized_mode in self._mode_strategy_cache:
            return self._mode_strategy_cache[normalized_mode]

        strategy_cls = self.mode_registry.get(normalized_mode)
        if strategy_cls is None:
            return None

        strategy = strategy_cls(self)
        self._mode_strategy_cache[normalized_mode] = strategy
        return strategy

    async def _download_mode_items(
        self,
        mode: str,
        items: List[Dict[str, Any]],
        author_name: str,
        seen_aweme_ids: Optional[Set[str]] = None,
        *,
        author_sec_uid: Optional[str] = None,
    ) -> DownloadResult:
        if seen_aweme_ids is None:
            seen_aweme_ids = set()
        deduped_items: List[Dict[str, Any]] = []
        local_seen: Set[str] = set()

        for item in items:
            aweme_id = str(item.get("aweme_id") or "").strip()
            if not aweme_id:
                continue
            if aweme_id in seen_aweme_ids or aweme_id in local_seen:
                continue
            local_seen.add(aweme_id)
            seen_aweme_ids.add(aweme_id)
            deduped_items.append(item)

        result = DownloadResult()
        result.total = len(deduped_items)
        self._progress_set_item_total(result.total, "作品待下载")
        self._progress_update_step("下载作品", f"待处理 {result.total} 条")

        # Accumulate per-aweme DB records and flush in a single transaction
        # at the end — avoids one fsync per item across the whole batch.
        db_batch: Optional[List[Dict[str, Any]]] = [] if self.database else None
        increase_config = self.config.get("increase", {})
        force_download = (
            isinstance(increase_config, dict)
            and mode in increase_config
            and not bool(increase_config.get(mode))
        )

        async def _process_aweme(item: Dict[str, Any]):
            aweme_id = item.get("aweme_id")
            if not await self._should_download(
                str(aweme_id or ""),
                force=force_download,
            ):
                saved = await self._collect_comments_for_existing_aweme(
                    item,
                    author_name,
                    mode,
                    author_sec_uid=author_sec_uid,
                )
                status = "success" if saved else "skipped"
                self._progress_advance_item(status, str(aweme_id or "unknown"))
                return {"status": status, "aweme_id": aweme_id}

            success = await self._download_aweme_assets(
                item,
                author_name,
                mode=mode,
                db_batch=db_batch,
                author_sec_uid=author_sec_uid,
            )
            status = "success" if success else "failed"
            self._progress_advance_item(status, str(aweme_id or "unknown"))
            return {
                "status": status,
                "aweme_id": aweme_id,
            }

        download_results = await self.queue_manager.download_batch(_process_aweme, deduped_items)

        if db_batch:
            await self.database.add_aweme_batch(db_batch)

        # download_batch 按 items 顺序回结果，异常条目只剩异常对象，靠 zip 找回 id。
        for item, entry in zip(deduped_items, download_results):
            status = entry.get("status") if isinstance(entry, dict) else None
            if status == "success":
                result.success += 1
            elif status == "failed":
                result.failed += 1
            elif status == "skipped":
                result.skipped += 1
            else:
                result.failed += 1
                self._settle_crashed_item(item, entry)

        return result

    # 向后兼容：旧测试仍直接调用 post 下载入口。
    async def _download_user_post(self, sec_uid: str, user_info: Dict[str, Any]) -> DownloadResult:
        strategy = self._get_mode_strategy("post")
        if strategy is None:
            return DownloadResult()
        return await strategy.download_mode(sec_uid, user_info, seen_aweme_ids=set())

    async def _recover_user_post_with_browser(
        self,
        sec_uid: str,
        user_info: Dict[str, Any],
        aweme_list: List[Dict[str, Any]],
        *,
        item_filter: Optional[Callable[[List[Dict[str, Any]]], List[Dict[str, Any]]]] = None,
    ) -> None:
        unavailable_reason = self._browser_recovery_unavailable_reason()
        if unavailable_reason:
            self._progress_update_step("拉取作品列表", f"浏览器回补不可用（{unavailable_reason}）")
            logger.warning("Browser fallback skipped: %s", unavailable_reason)
            return

        browser_cfg = self.config.get("browser_fallback", {}) or {}
        number_limit = self.config.get("number", {}).get("post", 0)
        # 在分页受限场景下，user_info.aweme_count 常常不可靠（经常只返回 20）
        # 媒体筛选需要先拿到详情才能判断，不能用原始 ID 数提前截断。
        expected_count = 0 if item_filter else int(number_limit or 0)
        if self._post_recovery_limit_reached(aweme_list, number_limit, item_filter):
            logger.info(
                "Browser fallback skipped: number limit reached existing=%s limit=%s",
                len(aweme_list),
                number_limit,
            )
            return

        fallback_started = time.monotonic()
        logger.info(
            "Browser fallback started: existing=%s expected_count=%s headless=%s "
            "max_scrolls=%s idle_rounds=%s timeout_s=%s",
            len(aweme_list),
            expected_count,
            bool(browser_cfg.get("headless", False)),
            int(browser_cfg.get("max_scrolls", 240) or 240),
            int(browser_cfg.get("idle_rounds", 8) or 8),
            int(browser_cfg.get("wait_timeout_seconds", 600) or 600),
        )
        try:
            browser_aweme_ids = await self.api_client.collect_user_post_ids_via_browser(
                sec_uid,
                expected_count=expected_count,
                headless=bool(browser_cfg.get("headless", False)),
                max_scrolls=int(browser_cfg.get("max_scrolls", 240) or 240),
                idle_rounds=int(browser_cfg.get("idle_rounds", 8) or 8),
                wait_timeout_seconds=int(browser_cfg.get("wait_timeout_seconds", 600) or 600),
            )
        except Exception:
            logger.exception(
                "Browser fallback failed: duration_ms=%s",
                int((time.monotonic() - fallback_started) * 1000),
            )
            return

        browser_aweme_items: Dict[str, Dict[str, Any]] = {}
        browser_post_stats: Dict[str, int] = {}
        if hasattr(self.api_client, "pop_browser_post_aweme_items"):
            try:
                browser_aweme_items = self.api_client.pop_browser_post_aweme_items() or {}
            except Exception as exc:
                logger.debug("Fetch browser post items skipped: %s", exc)
        if hasattr(self.api_client, "pop_browser_post_stats"):
            try:
                browser_post_stats = self.api_client.pop_browser_post_stats() or {}
            except Exception as exc:
                logger.debug("Fetch browser post stats skipped: %s", exc)

        if not browser_aweme_ids:
            logger.warning(
                "Browser fallback returned no aweme_id: duration_ms=%s stats=%s",
                int((time.monotonic() - fallback_started) * 1000),
                browser_post_stats,
            )
            return

        existing_ids = {str(item.get("aweme_id")) for item in aweme_list if item.get("aweme_id")}
        missing_ids = [aweme_id for aweme_id in browser_aweme_ids if aweme_id not in existing_ids]
        if not missing_ids:
            logger.info(
                "Browser fallback found no missing items: browser_ids=%s existing=%s "
                "duration_ms=%s",
                len(browser_aweme_ids),
                len(existing_ids),
                int((time.monotonic() - fallback_started) * 1000),
            )
            return

        logger.warning(
            "Recovering aweme details from browser list, missing count=%s",
            len(missing_ids),
        )
        detail_failed = 0
        detail_success = 0
        reused_from_browser_items = 0
        total_missing = len(missing_ids)
        for index, aweme_id in enumerate(missing_ids, start=1):
            if self._post_recovery_limit_reached(aweme_list, number_limit, item_filter):
                break

            if index == 1 or index == total_missing or index % 5 == 0:
                self._progress_update_step("浏览器回补", f"补全详情 {index}/{total_missing}")

            detail = browser_aweme_items.get(str(aweme_id))
            if not detail:
                try:
                    await self.rate_limiter.acquire()
                    detail = await self.api_client.get_video_detail(aweme_id, suppress_error=True)
                except Exception as exc:
                    detail_failed += 1
                    logger.warning(
                        "Browser fallback detail fetch failed for aweme_id=%s: %s",
                        aweme_id,
                        exc,
                    )
                    continue
                if detail:
                    detail_success += 1
            else:
                reused_from_browser_items += 1
            if not detail:
                detail_failed += 1
                continue
            author = detail.get("author", {}) if isinstance(detail, dict) else {}
            detail_sec_uid = author.get("sec_uid") if isinstance(author, dict) else None
            if detail_sec_uid and str(detail_sec_uid) != str(sec_uid):
                logger.warning(
                    "Skip aweme_id=%s due to mismatched sec_uid (%s)",
                    aweme_id,
                    detail_sec_uid,
                )
                continue
            aweme_list.append(detail)

        self._progress_update_step(
            "浏览器回补",
            f"回补完成，复用 {reused_from_browser_items}，补拉成功 {detail_success}，失败 {detail_failed}",
        )
        logger.warning(
            "Browser fallback summary: duration_ms=%s merged_ids=%s selected_ids=%s "
            "post_items=%s post_pages=%s reused=%s detail_success=%s detail_failed=%s",
            int((time.monotonic() - fallback_started) * 1000),
            browser_post_stats.get("merged_ids", 0),
            browser_post_stats.get("selected_ids", len(browser_aweme_ids)),
            browser_post_stats.get("post_items", len(browser_aweme_items)),
            browser_post_stats.get("post_pages", 0),
            reused_from_browser_items,
            detail_success,
            detail_failed,
        )
        if detail_failed > 0:
            logger.warning(
                "Browser fallback detail fetch failed: %s/%s",
                detail_failed,
                total_missing,
            )

    def _browser_recovery_unavailable_reason(self) -> Optional[str]:
        """浏览器回补不可用时给出人话原因，可用时返回 None。"""
        browser_cfg = self.config.get("browser_fallback", {}) or {}
        if not browser_cfg.get("enabled", True):
            return _BROWSER_DISABLED_REASON
        if self._browser_backend_missing():
            return self._browser_backend_missing_reason()
        return None

    @staticmethod
    def _browser_backend_missing_reason() -> str:
        if getattr(sys, "frozen", False):
            return _BROWSER_BACKEND_MISSING_REASON
        return _BROWSER_BACKEND_UNINSTALLED_REASON

    def _browser_backend_missing(self) -> bool:
        """真实 api_client 的回补依赖 playwright，发行版构建用
        ``--exclude-module=playwright`` 把它裁掉了，运行时只会 ImportError
        后返回空列表。测试 / 自定义客户端自带采集实现，不受此限。
        """
        if not isinstance(self.api_client, DouyinAPIClient):
            return False
        return find_spec("playwright") is None

    @staticmethod
    def _post_recovery_limit_reached(
        items: List[Dict[str, Any]],
        number_limit: Any,
        item_filter: Optional[Callable[[List[Dict[str, Any]]], List[Dict[str, Any]]]],
    ) -> bool:
        limit = int(number_limit or 0)
        if limit <= 0:
            return False
        eligible_items = item_filter(items) if item_filter else items
        return len(eligible_items) >= limit
