import asyncio
import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import aiosqlite


def order_cover_mirrors(urls: List[Any]) -> List[str]:
    """封面镜像排序:p3-* 域名 403 概率高,置后;保序截断 3 个。

    Kept identical to the desktop sibling (shared-`aweme` semantics) so
    both projects persist mirrors in the same order.
    """
    cleaned = [u for u in urls if isinstance(u, str) and u]
    non_p3 = [u for u in cleaned if not urlparse(u).netloc.startswith("p3-")]
    p3 = [u for u in cleaned if urlparse(u).netloc.startswith("p3-")]
    return (non_p3 + p3)[:3]


def _escape_like(value: str) -> str:
    """Escape LIKE wildcards so user input matches literally.

    Pair with ``LIKE ? ESCAPE '\\'`` — otherwise a search for ``100%``
    behaves as a prefix wildcard instead of the literal string.
    """
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _cover_urls_from_metadata(metadata: str) -> str:
    """Extract an ordered cover-mirror JSON array from an aweme metadata blob.

    Returns '' when the blob is empty, unparseable, or carries no
    ``video.cover.url_list`` — the backfill leaves those rows untouched.
    """
    if not metadata:
        return ""
    try:
        meta = json.loads(metadata)
    except (ValueError, TypeError):
        return ""
    if not isinstance(meta, dict):
        return ""
    video = meta.get("video")
    cover = video.get("cover") if isinstance(video, dict) else None
    url_list = cover.get("url_list") if isinstance(cover, dict) else None
    if not isinstance(url_list, list):
        return ""
    ordered = order_cover_mirrors(url_list)
    return json.dumps(ordered) if ordered else ""


_MY_CONTENT_STATE_SQL = {
    "like": "platform_state IN ('liked', 'both')",
    "collect": "platform_state IN ('collected', 'both')",
}

_MY_CONTENT_SOURCE_LABELS = {"like": "liked", "collect": "collected"}


def platform_state_members(state: str) -> set:
    """把 ``platform_state`` 展开成来源集合，未知值按「什么都没留下」处理。"""
    if state == "both":
        return {"like", "collect"}
    if state in _MY_CONTENT_SOURCE_LABELS.values():
        for source, label in _MY_CONTENT_SOURCE_LABELS.items():
            if label == state:
                return {source}
    return set()


def platform_state_from_members(members: set) -> str:
    if "like" in members and "collect" in members:
        return "both"
    if "like" in members:
        return "liked"
    if "collect" in members:
        return "collected"
    return "removed"


def platform_state_includes(state: str, source: str) -> bool:
    return source in platform_state_members(state)


def merge_platform_state(state: str, source: str) -> str:
    members = platform_state_members(state)
    members.add(source)
    return platform_state_from_members(members)


class Database:
    def __init__(self, db_path: str = "dy_downloader.db"):
        self.db_path = db_path
        self._initialized = False
        self._conn: Optional[aiosqlite.Connection] = None
        # 延迟到首次 _get_conn 调用时在当前 event loop 上创建 Lock，
        # 避免在 __init__ 阶段抢到错误的 loop。
        self._conn_lock: Optional[asyncio.Lock] = None

    async def _get_conn(self) -> aiosqlite.Connection:
        if self._conn is not None:
            return self._conn
        if self._conn_lock is None:
            self._conn_lock = asyncio.Lock()
        async with self._conn_lock:
            if self._conn is None:
                self._conn = await aiosqlite.connect(self.db_path)
        return self._conn

    async def initialize(self):
        if self._initialized:
            return

        db = await self._get_conn()

        # WAL gives concurrent reader/writer; NORMAL avoids fsync on every commit
        # (loses at most last few txns on power loss — acceptable for download history).
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("PRAGMA synchronous=NORMAL")

        await db.execute("""
            CREATE TABLE IF NOT EXISTS aweme (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                aweme_id TEXT UNIQUE NOT NULL,
                aweme_type TEXT NOT NULL,
                title TEXT,
                author_id TEXT,
                author_name TEXT,
                create_time INTEGER,
                download_time INTEGER,
                file_path TEXT,
                metadata TEXT
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS download_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                url TEXT NOT NULL,
                url_type TEXT NOT NULL,
                download_time INTEGER,
                total_count INTEGER,
                success_count INTEGER,
                config TEXT
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS transcript_job (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                aweme_id TEXT NOT NULL,
                video_path TEXT NOT NULL,
                transcript_dir TEXT,
                text_path TEXT,
                json_path TEXT,
                model TEXT NOT NULL,
                status TEXT NOT NULL,
                skip_reason TEXT,
                error_message TEXT,
                created_at INTEGER,
                updated_at INTEGER,
                UNIQUE(aweme_id, video_path, model)
            )
        """)

        # `job` persists the task-center JobManager records so they survive
        # a sidecar restart. Only terminal jobs (success / failed / cancelled)
        # are ever written here — see server/jobs.py. `last_retry_summary`
        # and `overrides` are stored as JSON text.
        await db.execute("""
            CREATE TABLE IF NOT EXISTS job (
                job_id              TEXT PRIMARY KEY,
                url                 TEXT NOT NULL,
                status              TEXT NOT NULL,
                created_at          TEXT NOT NULL,
                started_at          TEXT,
                finished_at         TEXT,
                total               INTEGER NOT NULL DEFAULT 0,
                success             INTEGER NOT NULL DEFAULT 0,
                failed              INTEGER NOT NULL DEFAULT 0,
                skipped             INTEGER NOT NULL DEFAULT 0,
                error               TEXT,
                author_nickname     TEXT,
                author_sec_uid      TEXT,
                retry_count         INTEGER NOT NULL DEFAULT 0,
                last_retry_at       TEXT,
                last_retry_summary  TEXT,
                retry_history       TEXT,
                overrides           TEXT
            )
        """)

        # 侵权投诉处理记录。入口只是通道，真正可追溯的是这张表：
        # 收到时间 / 投诉主体 / 诉求 / 处置 / 状态。
        await db.execute("""
            CREATE TABLE IF NOT EXISTS complaint_report (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                received_at INTEGER NOT NULL,
                reporter TEXT NOT NULL,
                claim TEXT NOT NULL,
                disposition TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'open',
                note TEXT NOT NULL DEFAULT ''
            )
        """)

        # 素材库（P2-1）：纯增量新表，不修改 `aweme` / `download_history` 的
        # 既有列与语义。`library_item` 是素材项，`library_file` 存文件路径与
        # 内容哈希（分块 SHA-256 + 大小），`library_tag` 存标签。
        await db.execute("""
            CREATE TABLE IF NOT EXISTS library_item (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_key TEXT UNIQUE NOT NULL,
                aweme_id TEXT NOT NULL DEFAULT '',
                source_type TEXT NOT NULL DEFAULT 'single',
                media_kind TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                author_id TEXT NOT NULL DEFAULT '',
                author_name TEXT NOT NULL DEFAULT '',
                duration_ms INTEGER NOT NULL DEFAULT 0,
                width INTEGER NOT NULL DEFAULT 0,
                height INTEGER NOT NULL DEFAULT 0,
                note TEXT NOT NULL DEFAULT '',
                publish_time INTEGER NOT NULL DEFAULT 0,
                job_id TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL DEFAULT 0
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS library_file (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_id INTEGER NOT NULL,
                path TEXT NOT NULL UNIQUE,
                file_name TEXT NOT NULL DEFAULT '',
                role TEXT NOT NULL DEFAULT '',
                size_bytes INTEGER NOT NULL DEFAULT 0,
                content_hash TEXT NOT NULL DEFAULT '',
                chunk_size INTEGER NOT NULL DEFAULT 0,
                chunk_count INTEGER NOT NULL DEFAULT 0,
                mtime_ns INTEGER NOT NULL DEFAULT 0,
                exists_flag INTEGER NOT NULL DEFAULT 1,
                ignored_flag INTEGER NOT NULL DEFAULT 0,
                indexed_at INTEGER NOT NULL DEFAULT 0
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS library_tag (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_id INTEGER NOT NULL,
                tag TEXT NOT NULL,
                created_at INTEGER NOT NULL DEFAULT 0,
                UNIQUE(item_id, tag)
            )
        """)

        # 「我的收藏 / 我的喜欢」(P1)：只记录当前登录账号自己的收藏与喜欢。
        # 与素材库共用 item_key，已下载的作品不重复建条目，只补平台状态。
        # 平台侧取消喜欢/收藏时写 removed_at，不删本地行——「曾经收藏过什么」
        # 也是用户自己的历史，删掉就找不回来了。
        await db.execute("""
            CREATE TABLE IF NOT EXISTS my_content_state (
                item_key TEXT PRIMARY KEY,
                aweme_id TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                author_id TEXT NOT NULL DEFAULT '',
                author_name TEXT NOT NULL DEFAULT '',
                publish_time INTEGER NOT NULL DEFAULT 0,
                liked_at INTEGER NOT NULL DEFAULT 0,
                collected_at INTEGER NOT NULL DEFAULT 0,
                platform_state TEXT NOT NULL DEFAULT '',
                removed_at INTEGER NOT NULL DEFAULT 0,
                first_seen_at INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL DEFAULT 0,
                payload TEXT NOT NULL DEFAULT ''
            )
        """)

        # 每个来源（like / collect）一行的同步游标：cursor 用于中断后续跑，
        # 一次完整走完（has_more=0）后归零，下次按增量重扫。
        await db.execute("""
            CREATE TABLE IF NOT EXISTS my_content_sync (
                source TEXT PRIMARY KEY,
                cursor INTEGER NOT NULL DEFAULT 0,
                page INTEGER NOT NULL DEFAULT 0,
                pages INTEGER NOT NULL DEFAULT 0,
                fetched INTEGER NOT NULL DEFAULT 0,
                added INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'idle',
                error TEXT NOT NULL DEFAULT '',
                last_sync_at INTEGER NOT NULL DEFAULT 0,
                last_full_sync_at INTEGER NOT NULL DEFAULT 0,
                last_duration_ms INTEGER NOT NULL DEFAULT 0
            )
        """)

        await db.execute("CREATE INDEX IF NOT EXISTS idx_aweme_id ON aweme(aweme_id)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_author_id ON aweme(author_id)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_download_time ON aweme(download_time)")
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_transcript_aweme_id ON transcript_job(aweme_id)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_transcript_status ON transcript_job(status)"
        )
        await db.execute("CREATE INDEX IF NOT EXISTS idx_job_created_at ON job(created_at)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_job_status ON job(status)")
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_complaint_status ON complaint_report(status)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_library_item_created ON library_item(created_at)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_library_item_source ON library_item(source_type)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_library_file_item ON library_file(item_id)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_library_file_hash ON library_file(content_hash)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_library_tag_tag ON library_tag(tag)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_library_tag_item ON library_tag(item_id)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_my_content_liked ON my_content_state(liked_at)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_my_content_collected ON my_content_state(collected_at)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_my_content_publish ON my_content_state(publish_time)"
        )

        # Incremental migration: add author_sec_uid column to legacy aweme tables.
        # Running initialize() twice must be a no-op.
        cursor = await db.execute("PRAGMA table_info(aweme)")
        existing_columns = {row[1] for row in await cursor.fetchall()}
        if "author_sec_uid" not in existing_columns:
            await db.execute("ALTER TABLE aweme ADD COLUMN author_sec_uid TEXT")

        # Incremental migration: add retry_history column to legacy job
        # tables so pre-existing DB files (created before retry-history
        # persistence landed) continue to work. NULL for old rows; the
        # restore path maps NULL -> [] so the renderer gracefully shows
        # no history for those jobs.
        cursor = await db.execute("PRAGMA table_info(job)")
        existing_job_columns = {row[1] for row in await cursor.fetchall()}
        if "retry_history" not in existing_job_columns:
            await db.execute("ALTER TABLE job ADD COLUMN retry_history TEXT")

        # Incremental migration: my_content_sync 增加 page，用于「按页范围同步」
        # 中断后从指定页续跑；旧库没有该列时补成 0（表示未知，从头开始）。
        cursor = await db.execute("PRAGMA table_info(my_content_sync)")
        existing_sync_columns = {row[1] for row in await cursor.fetchall()}
        if "page" not in existing_sync_columns:
            await db.execute(
                "ALTER TABLE my_content_sync ADD COLUMN page INTEGER NOT NULL DEFAULT 0"
            )

        # 增量迁移：素材文件「忽略失效提醒」开关。老库没有该列时补上，
        # 重复执行 initialize() 仍是幂等的。
        cursor = await db.execute("PRAGMA table_info(library_file)")
        existing_file_columns = {row[1] for row in await cursor.fetchall()}
        if "ignored_flag" not in existing_file_columns:
            await db.execute(
                "ALTER TABLE library_file ADD COLUMN ignored_flag INTEGER NOT NULL DEFAULT 0"
            )

        # Incremental migration (2026-07, synced from the desktop sibling):
        # cover mirrors + job linkage on the shared aweme table. The
        # one-shot backfill below only runs when the column is first
        # added, so re-running initialize() never re-scans metadata.
        if "cover_urls" not in existing_columns:
            await db.execute(
                "ALTER TABLE aweme ADD COLUMN cover_urls TEXT NOT NULL DEFAULT ''"
            )
            # Commit the ALTER before the backfill so a crash mid-backfill
            # leaves an explicit (column present, partially filled) state
            # instead of rolling the column back with the data.
            await db.commit()
            # Keyset-paginate: metadata blobs are full aweme-detail JSON
            # (often 50-300 KB each) — fetching the whole table at once
            # would spike memory on heavy libraries.
            last_id = 0
            while True:
                cursor = await db.execute(
                    "SELECT id, metadata FROM aweme "
                    "WHERE id > ? AND metadata IS NOT NULL AND metadata != '' "
                    "ORDER BY id LIMIT 500",
                    (last_id,),
                )
                rows = await cursor.fetchall()
                if not rows:
                    break
                updates = []
                for row_id, metadata in rows:
                    cover_urls = _cover_urls_from_metadata(metadata)
                    if cover_urls:
                        updates.append((cover_urls, row_id))
                    last_id = row_id
                if updates:
                    await db.executemany(
                        "UPDATE aweme SET cover_urls = ? WHERE id = ?", updates
                    )
                await db.commit()
        if "job_id" not in existing_columns:
            await db.execute(
                "ALTER TABLE aweme ADD COLUMN job_id TEXT NOT NULL DEFAULT ''"
            )

        await db.commit()
        self._initialized = True

    async def is_downloaded(self, aweme_id: str) -> bool:
        # Row existence is NOT enough: rows can exist with an empty
        # file_path (e.g. synced from the desktop sibling's my-content
        # feature). Treating those as "downloaded" would make like-mode
        # incremental batches stop at the first such row.
        db = await self._get_conn()
        cursor = await db.execute(
            "SELECT id FROM aweme WHERE aweme_id = ? "
            "AND file_path IS NOT NULL AND file_path != ''",
            (aweme_id,),
        )
        result = await cursor.fetchone()
        return result is not None

    # Preserving upsert: metadata-ish fields always update, but download
    # artifacts (file_path / metadata / download_time) and enrichments
    # (cover_urls / job_id) survive upserts that arrive without them.
    # Kept identical to the desktop sibling (its my-content sync writes
    # empty projections that must not clobber downloaded rows).
    _AWEME_UPSERT_SQL = """
        INSERT INTO aweme
        (aweme_id, aweme_type, title, author_id, author_name, author_sec_uid,
         create_time, download_time, file_path, metadata, cover_urls, job_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(aweme_id) DO UPDATE SET
          aweme_type = CASE WHEN COALESCE(excluded.aweme_type, '') != ''
                            THEN excluded.aweme_type
                            ELSE aweme.aweme_type END,
          title = CASE WHEN COALESCE(excluded.title, '') != ''
                       THEN excluded.title
                       ELSE aweme.title END,
          author_id = CASE WHEN COALESCE(excluded.author_id, '') != ''
                           THEN excluded.author_id
                           ELSE aweme.author_id END,
          author_name = CASE WHEN COALESCE(excluded.author_name, '') != ''
                             THEN excluded.author_name
                             ELSE aweme.author_name END,
          author_sec_uid = CASE WHEN COALESCE(excluded.author_sec_uid, '') != ''
                                THEN excluded.author_sec_uid
                                ELSE aweme.author_sec_uid END,
          create_time = CASE WHEN COALESCE(excluded.create_time, 0) != 0
                             THEN excluded.create_time
                             ELSE aweme.create_time END,
          download_time = CASE WHEN COALESCE(excluded.file_path, '') != ''
                               THEN excluded.download_time
                               ELSE aweme.download_time END,
          file_path = CASE WHEN COALESCE(excluded.file_path, '') != ''
                           THEN excluded.file_path
                           ELSE aweme.file_path END,
          metadata = CASE WHEN COALESCE(excluded.metadata, '') != ''
                          THEN excluded.metadata
                          ELSE aweme.metadata END,
          cover_urls = CASE WHEN excluded.cover_urls != '' AND excluded.cover_urls != '[]'
                            THEN excluded.cover_urls
                            ELSE aweme.cover_urls END,
          job_id = CASE WHEN excluded.job_id != ''
                        THEN excluded.job_id
                        ELSE aweme.job_id END
    """

    @staticmethod
    def _aweme_upsert_row(
        item: Dict[str, Any], sec_uid: Optional[str], now_ts: int
    ) -> tuple:
        file_path = item.get("file_path") or ""
        return (
            item.get("aweme_id"),
            item.get("aweme_type"),
            item.get("title"),
            item.get("author_id"),
            item.get("author_name"),
            sec_uid,
            item.get("create_time"),
            now_ts if file_path else None,
            item.get("file_path"),
            item.get("metadata"),
            item.get("cover_urls") or "",
            item.get("job_id") or "",
        )

    async def add_aweme(
        self,
        aweme_data: Dict[str, Any],
        *,
        author_sec_uid: Optional[str] = None,
    ):
        db = await self._get_conn()
        # Prefer the explicit kwarg; fall back to a key on the payload so existing
        # callers (tests, legacy downloaders) keep working.
        sec_uid = author_sec_uid if author_sec_uid is not None else aweme_data.get("author_sec_uid")
        await db.execute(
            self._AWEME_UPSERT_SQL,
            self._aweme_upsert_row(aweme_data, sec_uid, int(datetime.now().timestamp())),
        )
        await db.commit()

    async def add_aweme_batch(self, items: List[Dict[str, Any]]) -> None:
        """Upsert N awemes in a single transaction (same preserving semantics
        as :meth:`add_aweme`)."""
        if not items:
            return
        db = await self._get_conn()
        now_ts = int(datetime.now().timestamp())
        rows = [
            self._aweme_upsert_row(item, item.get("author_sec_uid"), now_ts)
            for item in items
        ]
        await db.executemany(self._AWEME_UPSERT_SQL, rows)
        await db.commit()

    async def get_latest_aweme_time(self, author_id: str) -> Optional[int]:
        # Same downloaded-only rule as is_downloaded(): non-downloaded rows
        # must not poison the author increment baseline.
        db = await self._get_conn()
        cursor = await db.execute(
            "SELECT MAX(create_time) FROM aweme WHERE author_id = ? "
            "AND file_path IS NOT NULL AND file_path != ''",
            (author_id,),
        )
        result = await cursor.fetchone()
        return result[0] if result and result[0] else None

    async def add_history(self, history_data: Dict[str, Any]):
        db = await self._get_conn()
        await db.execute(
            """
            INSERT INTO download_history
            (url, url_type, download_time, total_count, success_count, config)
            VALUES (?, ?, ?, ?, ?, ?)
        """,
            (
                history_data.get("url"),
                history_data.get("url_type"),
                int(datetime.now().timestamp()),
                history_data.get("total_count"),
                history_data.get("success_count"),
                history_data.get("config"),
            ),
        )
        await db.commit()

    async def get_aweme_history(
        self,
        *,
        page: int = 1,
        size: int = 50,
        author: Optional[str] = None,
        date_from: Optional[int] = None,
        date_to: Optional[int] = None,
        aweme_type: Optional[str] = None,
        title: Optional[str] = None,
        author_sec_uid: Optional[str] = None,
        job_id: Optional[str] = None,
        sort: str = "download_time",
    ) -> Dict[str, Any]:
        """Paginated aweme history, newest download first by default.

        `date_from` / `date_to` are unix-seconds (filter against `create_time`).
        `aweme_type` matches the `aweme_type` column (e.g. 'video', 'gallery').
        `title` and `author` are case-insensitive substring matches;
        `author_sec_uid` and `job_id` are exact.
        `sort` is ``download_time`` (default) or ``create_time`` — both DESC.
        """
        db = await self._get_conn()
        # Rows without a file_path carry no downloaded artifact (the desktop
        # sibling's my-content sync inserts such rows) — History is a
        # download log, so they are always excluded.
        where: list = ["file_path IS NOT NULL AND file_path != ''"]
        params: list = []
        if author:
            where.append("LOWER(COALESCE(author_name, '')) LIKE ? ESCAPE '\\'")
            params.append(f"%{_escape_like(author.lower())}%")
        if author_sec_uid:
            where.append("author_sec_uid = ?")
            params.append(author_sec_uid)
        if job_id:
            where.append("job_id = ?")
            params.append(job_id)
        if date_from is not None:
            where.append("create_time >= ?")
            params.append(int(date_from))
        if date_to is not None:
            where.append("create_time <= ?")
            params.append(int(date_to))
        if aweme_type:
            where.append("aweme_type = ?")
            params.append(aweme_type)
        if title:
            where.append("LOWER(COALESCE(title, '')) LIKE ? ESCAPE '\\'")
            params.append(f"%{_escape_like(title.lower())}%")
        where_sql = ("WHERE " + " AND ".join(where)) if where else ""

        cursor = await db.execute(f"SELECT COUNT(*) FROM aweme {where_sql}", params)
        row = await cursor.fetchone()
        total = int(row[0]) if row else 0

        order_sql = (
            "create_time DESC, id DESC"
            if sort == "create_time"
            else "download_time DESC, id DESC"
        )
        offset = max(0, (page - 1) * size)
        cursor = await db.execute(
            f"SELECT aweme_id, aweme_type, title, author_id, author_name, "
            f"author_sec_uid, create_time, download_time, file_path, cover_urls, job_id "
            f"FROM aweme {where_sql} ORDER BY {order_sql} LIMIT ? OFFSET ?",
            params + [int(size), int(offset)],
        )
        rows = await cursor.fetchall()

        def _parse_covers(raw: Any) -> List[str]:
            if not raw:
                return []
            try:
                parsed = json.loads(raw)
            except (ValueError, TypeError):
                return []
            if not isinstance(parsed, list):
                return []
            return [u for u in parsed if isinstance(u, str) and u]

        items = [
            {
                "aweme_id": r[0],
                "aweme_type": r[1],
                "title": r[2],
                "author_id": r[3],
                "author_name": r[4],
                "author_sec_uid": r[5],
                "create_time": r[6],
                "download_time": r[7],
                "file_path": r[8],
                "cover_urls": _parse_covers(r[9]),
                "job_id": r[10] or "",
            }
            for r in rows
        ]
        return {"total": total, "page": int(page), "size": int(size), "items": items}

    async def get_aweme_file_path(self, aweme_id: str) -> Optional[str]:
        """按作品 id 取档案里记录的本地路径；没有记录返回 None。

        作品档案的「清理失效记录」要先确认文件确实已缺失，才能删行，
        所以需要单独读一次原始路径（不经过 get_aweme_history 的过滤）。
        """
        db = await self._get_conn()
        cursor = await db.execute(
            "SELECT file_path FROM aweme WHERE aweme_id = ?", (str(aweme_id),)
        )
        row = await cursor.fetchone()
        return row[0] if row else None

    async def get_aweme_count_by_author(self, author_id: str) -> int:
        db = await self._get_conn()
        cursor = await db.execute("SELECT COUNT(*) FROM aweme WHERE author_id = ?", (author_id,))
        result = await cursor.fetchone()
        return result[0] if result else 0

    async def get_top_authors(self, *, days: int, limit: int) -> List[Dict[str, Any]]:
        """Return the most-downloaded authors in the last ``days`` days.

        Aggregates rows in `aweme` with ``create_time >= now - days*86400`` and
        non-empty / non-null ``author_sec_uid``. Groups by ``author_sec_uid``
        and orders by ``COUNT(*) DESC, author_sec_uid ASC`` (stable tie-break
        so property tests are deterministic). Truncates to ``limit`` rows.

        ``author_name`` for each result row is the latest non-empty
        ``author_name`` for that ``sec_uid`` (ordered by ``download_time``
        descending). If all rows for that sec_uid have empty/null names,
        falls back to the Chinese placeholder ``"未知作者"``.

        Each returned dict contains ``sec_uid`` / ``author_name`` /
        ``download_count``.
        """
        cutoff = int(datetime.now().timestamp()) - int(days) * 86400
        db = await self._get_conn()
        cursor = await db.execute(
            """
            SELECT a.author_sec_uid,
                   (SELECT a2.author_name FROM aweme a2
                     WHERE a2.author_sec_uid = a.author_sec_uid
                       AND a2.author_name IS NOT NULL
                       AND a2.author_name != ''
                     ORDER BY a2.download_time DESC
                     LIMIT 1) AS author_name,
                   COUNT(*) AS download_count
              FROM aweme a
             WHERE a.create_time >= ?
               AND a.author_sec_uid IS NOT NULL
               AND a.author_sec_uid != ''
             GROUP BY a.author_sec_uid
             ORDER BY download_count DESC, a.author_sec_uid ASC
             LIMIT ?
            """,
            (cutoff, int(limit)),
        )
        rows = await cursor.fetchall()
        return [
            {
                "sec_uid": row[0],
                "author_name": row[1] if row[1] else "未知作者",
                "download_count": int(row[2]),
            }
            for row in rows
        ]

    async def upsert_transcript_job(self, job_data: Dict[str, Any]):
        now_ts = int(datetime.now().timestamp())
        db = await self._get_conn()
        await db.execute(
            """
            INSERT INTO transcript_job (
                aweme_id,
                video_path,
                transcript_dir,
                text_path,
                json_path,
                model,
                status,
                skip_reason,
                error_message,
                created_at,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(aweme_id, video_path, model) DO UPDATE SET
                transcript_dir = excluded.transcript_dir,
                text_path = excluded.text_path,
                json_path = excluded.json_path,
                status = excluded.status,
                skip_reason = excluded.skip_reason,
                error_message = excluded.error_message,
                updated_at = excluded.updated_at
        """,
            (
                job_data.get("aweme_id"),
                job_data.get("video_path"),
                job_data.get("transcript_dir"),
                job_data.get("text_path"),
                job_data.get("json_path"),
                job_data.get("model") or "gpt-4o-mini-transcribe",
                job_data.get("status"),
                job_data.get("skip_reason"),
                job_data.get("error_message"),
                now_ts,
                now_ts,
            ),
        )
        await db.commit()

    async def get_transcript_job(self, aweme_id: str) -> Optional[Dict[str, Any]]:
        db = await self._get_conn()
        cursor = await db.execute(
            """
            SELECT aweme_id, video_path, transcript_dir, text_path, json_path,
                   model, status, skip_reason, error_message, created_at, updated_at
            FROM transcript_job
            WHERE aweme_id = ?
            ORDER BY updated_at DESC, id DESC
            LIMIT 1
            """,
            (aweme_id,),
        )
        row = await cursor.fetchone()
        if not row:
            return None
        return {
            "aweme_id": row[0],
            "video_path": row[1],
            "transcript_dir": row[2],
            "text_path": row[3],
            "json_path": row[4],
            "model": row[5],
            "status": row[6],
            "skip_reason": row[7],
            "error_message": row[8],
            "created_at": row[9],
            "updated_at": row[10],
        }

    async def delete_aweme_by_ids(self, aweme_ids: List[str]) -> int:
        """Delete aweme rows by their string id. Returns the number of rows removed.

        Empty input is a no-op that returns 0 without issuing any SQL.

        Uses a parameterized ``DELETE ... WHERE aweme_id IN (?,?,...)`` statement
        because ``aiosqlite.Cursor.rowcount`` is not reliably populated after
        ``executemany`` across all versions. Chunked at 500 ids per statement to
        stay well below SQLite's host-parameter limit (historically 999).
        """
        if not aweme_ids:
            return 0
        # De-duplicate input while preserving a stable order. Duplicate ids would
        # otherwise match the same row twice in different chunks and inflate the
        # returned count beyond the rows actually affected.
        seen: Dict[str, None] = {}
        for aid in aweme_ids:
            if aid not in seen:
                seen[aid] = None
        unique_ids = list(seen.keys())

        db = await self._get_conn()
        if self._conn_lock is None:
            self._conn_lock = asyncio.Lock()
        deleted = 0
        chunk_size = 500
        async with self._conn_lock:
            for start in range(0, len(unique_ids), chunk_size):
                chunk = unique_ids[start : start + chunk_size]
                placeholders = ",".join("?" for _ in chunk)
                cursor = await db.execute(
                    f"DELETE FROM aweme WHERE aweme_id IN ({placeholders})",
                    chunk,
                )
                if cursor.rowcount is not None and cursor.rowcount > 0:
                    deleted += cursor.rowcount
            await db.commit()
        return deleted

    async def truncate_history(self) -> None:
        """Delete every row from `aweme` and `download_history`.

        Does not touch disk files or any other table (e.g. transcript_job).
        """
        db = await self._get_conn()
        if self._conn_lock is None:
            self._conn_lock = asyncio.Lock()
        async with self._conn_lock:
            await db.execute("DELETE FROM aweme")
            await db.execute("DELETE FROM download_history")
            await db.commit()

    # ------------------------------------------------------------------
    # Task-center job persistence (see server/jobs.py)
    # ------------------------------------------------------------------

    async def upsert_job(self, job_dict: Dict[str, Any]) -> None:
        """Insert or replace a task-center job record.

        Accepts the dict produced by :py:meth:`server.jobs.DownloadJob.to_dict`
        plus an optional ``overrides`` key (the JobManager stores overrides
        separately on the in-memory job but we persist them too so future
        retries/re-runs can inherit them). Unknown keys are ignored — any
        renderer-only computed fields (``url_type``, ``duration_ms`` etc.)
        are recomputed from raw columns on read.
        """
        db = await self._get_conn()
        if self._conn_lock is None:
            self._conn_lock = asyncio.Lock()

        last_retry_summary = job_dict.get("last_retry_summary")
        retry_history = job_dict.get("retry_history")
        overrides = job_dict.get("overrides")
        params = (
            job_dict.get("job_id"),
            job_dict.get("url") or "",
            job_dict.get("status") or "",
            job_dict.get("created_at") or "",
            job_dict.get("started_at"),
            job_dict.get("finished_at"),
            int(job_dict.get("total") or 0),
            int(job_dict.get("success") or 0),
            int(job_dict.get("failed") or 0),
            int(job_dict.get("skipped") or 0),
            job_dict.get("error"),
            job_dict.get("author_nickname"),
            job_dict.get("author_sec_uid"),
            int(job_dict.get("retry_count") or 0),
            job_dict.get("last_retry_at"),
            json.dumps(last_retry_summary) if last_retry_summary else None,
            json.dumps(retry_history) if retry_history else None,
            json.dumps(overrides) if overrides else None,
        )
        async with self._conn_lock:
            await db.execute(
                """
                INSERT OR REPLACE INTO job (
                    job_id, url, status, created_at, started_at, finished_at,
                    total, success, failed, skipped, error,
                    author_nickname, author_sec_uid,
                    retry_count, last_retry_at, last_retry_summary,
                    retry_history, overrides
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                params,
            )
            await db.commit()

    async def delete_jobs(self, job_ids: List[str]) -> int:
        """Delete job rows by id. Returns the number of rows deleted."""
        if not job_ids:
            return 0
        seen: Dict[str, None] = {}
        for jid in job_ids:
            if jid and jid not in seen:
                seen[jid] = None
        unique_ids = list(seen.keys())
        if not unique_ids:
            return 0

        db = await self._get_conn()
        if self._conn_lock is None:
            self._conn_lock = asyncio.Lock()
        deleted = 0
        chunk_size = 500
        async with self._conn_lock:
            for start in range(0, len(unique_ids), chunk_size):
                chunk = unique_ids[start : start + chunk_size]
                placeholders = ",".join("?" for _ in chunk)
                cursor = await db.execute(
                    f"DELETE FROM job WHERE job_id IN ({placeholders})",
                    chunk,
                )
                if cursor.rowcount is not None and cursor.rowcount > 0:
                    deleted += cursor.rowcount
            await db.commit()
        return deleted

    async def load_terminal_jobs(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """Load persisted terminal jobs ordered by created_at DESC.

        Only rows whose ``status`` is a terminal value (success / failed /
        cancelled) are returned. Running/pending rows shouldn't exist on
        disk — see server/jobs.py — but we filter defensively in case an
        older build left stale rows.
        """
        db = await self._get_conn()
        if self._conn_lock is None:
            self._conn_lock = asyncio.Lock()

        sql = (
            "SELECT job_id, url, status, created_at, started_at, finished_at, "
            "total, success, failed, skipped, error, author_nickname, "
            "author_sec_uid, retry_count, last_retry_at, last_retry_summary, "
            "retry_history, overrides FROM job "
            "WHERE status IN ('success', 'failed', 'cancelled') "
            "ORDER BY created_at DESC"
        )
        if limit is not None and limit > 0:
            sql += f" LIMIT {int(limit)}"

        async with self._conn_lock:
            cursor = await db.execute(sql)
            rows = await cursor.fetchall()

        result: List[Dict[str, Any]] = []
        for row in rows:
            summary_raw = row[15]
            history_raw = row[16]
            overrides_raw = row[17]
            try:
                summary = json.loads(summary_raw) if summary_raw else None
            except (TypeError, ValueError):
                summary = None
            try:
                history = json.loads(history_raw) if history_raw else []
                if not isinstance(history, list):
                    history = []
            except (TypeError, ValueError):
                history = []
            try:
                overrides = json.loads(overrides_raw) if overrides_raw else None
            except (TypeError, ValueError):
                overrides = None
            result.append(
                {
                    "job_id": row[0],
                    "url": row[1],
                    "status": row[2],
                    "created_at": row[3],
                    "started_at": row[4],
                    "finished_at": row[5],
                    "total": row[6] or 0,
                    "success": row[7] or 0,
                    "failed": row[8] or 0,
                    "skipped": row[9] or 0,
                    "error": row[10],
                    "author_nickname": row[11],
                    "author_sec_uid": row[12],
                    "retry_count": row[13] or 0,
                    "last_retry_at": row[14],
                    "last_retry_summary": summary,
                    "retry_history": history,
                    "overrides": overrides,
                }
            )
        return result

    # ------------------------------------------------------ complaint records
    async def add_complaint_report(
        self,
        reporter: str,
        claim: str,
        disposition: str = "",
        status: str = "open",
        note: str = "",
    ) -> int:
        """登记一条侵权投诉，返回自增 id。

        ``reporter`` 是投诉主体（权利人 / 代理人），``claim`` 是诉求，
        ``disposition`` 是处置动作（下架 / 驳回 / 转法务…），``status``
        只有 open / handling / closed 三种业务取值。
        """
        await self.initialize()
        db = await self._get_conn()
        received_at = int(datetime.now().timestamp())
        cursor = await db.execute(
            "INSERT INTO complaint_report "
            "(received_at, reporter, claim, disposition, status, note) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (received_at, reporter, claim, disposition, status, note),
        )
        await db.commit()
        return int(cursor.lastrowid or 0)

    async def list_complaint_reports(
        self, status: Optional[str] = None, limit: int = 100
    ) -> List[Dict[str, Any]]:
        await self.initialize()
        db = await self._get_conn()
        sql = "SELECT * FROM complaint_report"
        params: List[Any] = []
        if status:
            sql += " WHERE status = ?"
            params.append(status)
        sql += " ORDER BY received_at DESC LIMIT ?"
        params.append(max(1, int(limit)))
        cursor = await db.execute(sql, params)
        rows = await cursor.fetchall()
        columns = [column[0] for column in cursor.description]
        return [dict(zip(columns, row)) for row in rows]

    async def update_complaint_report(
        self,
        report_id: int,
        disposition: Optional[str] = None,
        status: Optional[str] = None,
        note: Optional[str] = None,
    ) -> bool:
        await self.initialize()
        db = await self._get_conn()
        fields = []
        params: List[Any] = []
        for column, value in (
            ("disposition", disposition),
            ("status", status),
            ("note", note),
        ):
            if value is not None:
                fields.append("{0} = ?".format(column))
                params.append(value)
        if not fields:
            return False
        params.append(int(report_id))
        cursor = await db.execute(
            "UPDATE complaint_report SET {0} WHERE id = ?".format(", ".join(fields)),
            params,
        )
        await db.commit()
        return cursor.rowcount > 0

    # -------------------------------------------------------------- library
    # P2-1 素材库：表结构见 initialize()。这里的查询全部只读/增量，不触碰
    # `aweme` / `download_history` 的既有行。
    _LIBRARY_ITEM_COLUMNS = (
        "id, item_key, aweme_id, source_type, media_kind, title, author_id, "
        "author_name, duration_ms, width, height, note, publish_time, job_id, "
        "created_at, updated_at"
    )

    _LIBRARY_ITEM_UPSERT_SQL = """
        INSERT INTO library_item
        (item_key, aweme_id, source_type, media_kind, title, author_id,
         author_name, duration_ms, width, height, note, publish_time, job_id,
         created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(item_key) DO UPDATE SET
          aweme_id = CASE WHEN excluded.aweme_id != ''
                          THEN excluded.aweme_id ELSE library_item.aweme_id END,
          source_type = excluded.source_type,
          media_kind = CASE WHEN excluded.media_kind != ''
                            THEN excluded.media_kind ELSE library_item.media_kind END,
          title = CASE WHEN excluded.title != ''
                       THEN excluded.title ELSE library_item.title END,
          author_id = CASE WHEN excluded.author_id != ''
                           THEN excluded.author_id ELSE library_item.author_id END,
          author_name = CASE WHEN excluded.author_name != ''
                             THEN excluded.author_name ELSE library_item.author_name END,
          duration_ms = CASE WHEN excluded.duration_ms != 0
                             THEN excluded.duration_ms ELSE library_item.duration_ms END,
          width = CASE WHEN excluded.width != 0
                       THEN excluded.width ELSE library_item.width END,
          height = CASE WHEN excluded.height != 0
                        THEN excluded.height ELSE library_item.height END,
          note = CASE WHEN excluded.note != ''
                      THEN excluded.note ELSE library_item.note END,
          publish_time = CASE WHEN excluded.publish_time != 0
                              THEN excluded.publish_time ELSE library_item.publish_time END,
          job_id = CASE WHEN excluded.job_id != ''
                        THEN excluded.job_id ELSE library_item.job_id END,
          updated_at = excluded.updated_at
    """

    async def library_upsert_item(self, item: Dict[str, Any]) -> int:
        """插入或更新素材项，返回自增 id（created_at 仅在首次插入时写入）。"""
        await self.initialize()
        db = await self._get_conn()
        now_ts = int(datetime.now().timestamp())
        created_at = item.get("created_at")
        created_at = int(created_at) if created_at else now_ts
        await db.execute(
            self._LIBRARY_ITEM_UPSERT_SQL,
            (
                item.get("item_key"),
                item.get("aweme_id") or "",
                item.get("source_type") or "single",
                item.get("media_kind") or "",
                item.get("title") or "",
                item.get("author_id") or "",
                item.get("author_name") or "",
                int(item.get("duration_ms") or 0),
                int(item.get("width") or 0),
                int(item.get("height") or 0),
                item.get("note") or "",
                int(item.get("publish_time") or 0),
                item.get("job_id") or "",
                created_at,
                now_ts,
            ),
        )
        await db.commit()
        cursor = await db.execute(
            "SELECT id FROM library_item WHERE item_key = ?", (item.get("item_key"),)
        )
        row = await cursor.fetchone()
        return int(row[0]) if row else 0

    async def library_file_stat_index(self, item_id: int) -> Dict[str, Dict[str, Any]]:
        """返回该素材项已登记文件的 path → {size_bytes, mtime_ns, ...} 映射。

        索引器据此跳过「大小与 mtime 都没变」的文件，避免每次入库重复哈希。
        """
        db = await self._get_conn()
        cursor = await db.execute(
            "SELECT path, size_bytes, mtime_ns, content_hash, chunk_size, chunk_count, "
            "ignored_flag FROM library_file WHERE item_id = ?",
            (int(item_id),),
        )
        rows = await cursor.fetchall()
        return {
            row[0]: {
                "size_bytes": int(row[1] or 0),
                "mtime_ns": int(row[2] or 0),
                "content_hash": row[3] or "",
                "chunk_size": int(row[4] or 0),
                "chunk_count": int(row[5] or 0),
                "ignored": bool(row[6]),
            }
            for row in rows
        }

    async def library_sync_files(self, item_id: int, files: List[Dict[str, Any]]) -> None:
        """写入当前存在的媒体文件，并把该素材项下已消失的文件标记为缺失。"""
        db = await self._get_conn()
        now_ts = int(datetime.now().timestamp())
        paths: List[str] = []
        for record in files or []:
            path = str(record.get("path") or "")
            if not path:
                continue
            paths.append(path)
            await db.execute(
                """
                INSERT INTO library_file
                (item_id, path, file_name, role, size_bytes, content_hash,
                 chunk_size, chunk_count, mtime_ns, exists_flag, indexed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(path) DO UPDATE SET
                    item_id = excluded.item_id,
                    file_name = excluded.file_name,
                    role = excluded.role,
                    size_bytes = excluded.size_bytes,
                    content_hash = CASE WHEN excluded.content_hash != ''
                                        THEN excluded.content_hash
                                        ELSE library_file.content_hash END,
                    chunk_size = excluded.chunk_size,
                    chunk_count = excluded.chunk_count,
                    mtime_ns = excluded.mtime_ns,
                    exists_flag = 1,
                    indexed_at = excluded.indexed_at
                """,
                (
                    int(item_id),
                    path,
                    record.get("file_name") or "",
                    record.get("role") or "",
                    int(record.get("size_bytes") or 0),
                    record.get("content_hash") or "",
                    int(record.get("chunk_size") or 0),
                    int(record.get("chunk_count") or 0),
                    int(record.get("mtime_ns") or 0),
                    now_ts,
                ),
            )
        if paths:
            placeholders = ",".join("?" for _ in paths)
            await db.execute(
                "UPDATE library_file SET exists_flag = 0 "
                "WHERE item_id = ? AND path NOT IN ({0})".format(placeholders),
                [int(item_id)] + paths,
            )
        else:
            await db.execute(
                "UPDATE library_file SET exists_flag = 0 WHERE item_id = ?",
                (int(item_id),),
            )
        await db.commit()

    async def library_mark_files_missing(self, file_ids: List[int]) -> None:
        if not file_ids:
            return
        db = await self._get_conn()
        placeholders = ",".join("?" for _ in file_ids)
        await db.execute(
            "UPDATE library_file SET exists_flag = 0 WHERE id IN ({0})".format(placeholders),
            [int(value) for value in file_ids],
        )
        await db.commit()

    async def library_file_by_path(self, path: str) -> Optional[Dict[str, Any]]:
        """按路径查文件记录；本地播放端点用它判断「这个文件是否登记过」。"""
        text = str(path or "")
        if not text:
            return None
        await self.initialize()
        db = await self._get_conn()
        cursor = await db.execute(
            "SELECT id, item_id, path, role, size_bytes FROM library_file "
            "WHERE path = ? LIMIT 1",
            (text,),
        )
        row = await cursor.fetchone()
        if not row:
            return None
        return {
            "id": int(row[0]),
            "item_id": int(row[1]),
            "path": row[2] or "",
            "role": row[3] or "",
            "size_bytes": int(row[4] or 0),
        }

    async def library_get_file(self, file_id: int) -> Optional[Dict[str, Any]]:
        """读取单条文件记录（整理入口需要 item_id / 原路径 / 哈希）。"""
        db = await self._get_conn()
        cursor = await db.execute(
            "SELECT id, item_id, path, file_name, role, size_bytes, content_hash, "
            "chunk_size, chunk_count, mtime_ns, exists_flag, ignored_flag, indexed_at "
            "FROM library_file WHERE id = ?",
            (int(file_id),),
        )
        row = await cursor.fetchone()
        if not row:
            return None
        return {
            "id": int(row[0]),
            "item_id": int(row[1]),
            "path": row[2],
            "file_name": row[3] or "",
            "role": row[4] or "",
            "size_bytes": int(row[5] or 0),
            "content_hash": row[6] or "",
            "chunk_size": int(row[7] or 0),
            "chunk_count": int(row[8] or 0),
            "mtime_ns": int(row[9] or 0),
            "exists": bool(row[10]),
            "ignored": bool(row[11]),
            "indexed_at": int(row[12] or 0),
        }

    async def library_set_files_ignored(
        self, file_ids: List[int], ignored: bool = True
    ) -> int:
        """把文件记录标记为「忽略失效提醒」（不删除记录、不删磁盘文件）。"""
        if not file_ids:
            return 0
        db = await self._get_conn()
        placeholders = ",".join("?" for _ in file_ids)
        cursor = await db.execute(
            "UPDATE library_file SET ignored_flag = ? WHERE id IN ({0})".format(placeholders),
            [1 if ignored else 0] + [int(value) for value in file_ids],
        )
        await db.commit()
        return int(cursor.rowcount or 0)

    async def library_delete_files(self, file_ids: List[int]) -> int:
        """只删索引记录，不动磁盘文件。"""
        if not file_ids:
            return 0
        db = await self._get_conn()
        placeholders = ",".join("?" for _ in file_ids)
        cursor = await db.execute(
            "DELETE FROM library_file WHERE id IN ({0})".format(placeholders),
            [int(value) for value in file_ids],
        )
        await db.commit()
        return int(cursor.rowcount or 0)

    async def library_delete_files_by_paths(self, item_id: int, paths: List[str]) -> int:
        """按素材项 + 路径删除死记录（重新入库时清理旧路径）。"""
        if not paths:
            return 0
        db = await self._get_conn()
        placeholders = ",".join("?" for _ in paths)
        cursor = await db.execute(
            "DELETE FROM library_file WHERE item_id = ? AND path IN ({0})".format(placeholders),
            [int(item_id)] + [str(path) for path in paths],
        )
        await db.commit()
        return int(cursor.rowcount or 0)

    async def library_relocate_file(self, file_id: int, record: Dict[str, Any]) -> bool:
        """把一条文件记录指向新路径，并写入重新哈希后的元数据。

        ``library_file.path`` 有唯一约束；若新路径已被别的记录占用，先删除
        那条旧记录，保证「同一路径只对应一条索引」。
        """
        db = await self._get_conn()
        new_path = str(record.get("path") or "")
        if not new_path:
            return False
        await db.execute(
            "DELETE FROM library_file WHERE path = ? AND id != ?", (new_path, int(file_id))
        )
        cursor = await db.execute(
            "UPDATE library_file SET path = ?, file_name = ?, role = ?, size_bytes = ?, "
            "content_hash = ?, chunk_size = ?, chunk_count = ?, mtime_ns = ?, "
            "exists_flag = 1, ignored_flag = 0, indexed_at = ? WHERE id = ?",
            (
                new_path,
                record.get("file_name") or "",
                record.get("role") or "",
                int(record.get("size_bytes") or 0),
                record.get("content_hash") or "",
                int(record.get("chunk_size") or 0),
                int(record.get("chunk_count") or 0),
                int(record.get("mtime_ns") or 0),
                int(datetime.now().timestamp()),
                int(file_id),
            ),
        )
        await db.commit()
        return bool(cursor.rowcount)

    async def library_delete_item(self, item_id: int, remove_tags: bool = False) -> bool:
        """删除素材项及其文件索引；``remove_tags`` 控制是否同时清标签。"""
        db = await self._get_conn()
        await db.execute("DELETE FROM library_file WHERE item_id = ?", (int(item_id),))
        if remove_tags:
            await db.execute("DELETE FROM library_tag WHERE item_id = ?", (int(item_id),))
        cursor = await db.execute(
            "DELETE FROM library_item WHERE id = ?", (int(item_id),)
        )
        await db.commit()
        return bool(cursor.rowcount)

    async def library_set_tags(self, item_id: int, tags: List[str]) -> None:
        """整体替换某个素材项的标签；空列表即清空。"""
        db = await self._get_conn()
        now_ts = int(datetime.now().timestamp())
        await db.execute("DELETE FROM library_tag WHERE item_id = ?", (int(item_id),))
        if tags:
            await db.executemany(
                "INSERT OR IGNORE INTO library_tag (item_id, tag, created_at) VALUES (?, ?, ?)",
                [(int(item_id), str(tag), now_ts) for tag in tags],
            )
        await db.commit()

    async def library_update_note(self, item_id: int, note: str) -> bool:
        await self.initialize()
        db = await self._get_conn()
        cursor = await db.execute(
            "UPDATE library_item SET note = ?, updated_at = ? WHERE id = ?",
            (str(note or ""), int(datetime.now().timestamp()), int(item_id)),
        )
        await db.commit()
        return cursor.rowcount > 0

    @staticmethod
    def _library_item_row(row: Any) -> Dict[str, Any]:
        return {
            "id": int(row[0]),
            "item_key": row[1],
            "aweme_id": row[2] or "",
            "source_type": row[3] or "single",
            "media_kind": row[4] or "",
            "title": row[5] or "",
            "author_id": row[6] or "",
            "author_name": row[7] or "",
            "duration_ms": int(row[8] or 0),
            "width": int(row[9] or 0),
            "height": int(row[10] or 0),
            "note": row[11] or "",
            "publish_time": int(row[12] or 0),
            "job_id": row[13] or "",
            "created_at": int(row[14] or 0),
            "updated_at": int(row[15] or 0),
        }

    async def _library_attach_details(self, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """为素材项批量补齐文件、标签与重复计数。"""
        if not items:
            return items
        db = await self._get_conn()
        ids = [item["id"] for item in items]
        placeholders = ",".join("?" for _ in ids)
        params = [int(value) for value in ids]

        cursor = await db.execute(
            "SELECT id, item_id, path, file_name, role, size_bytes, content_hash, "
            "chunk_size, chunk_count, mtime_ns, exists_flag, ignored_flag, indexed_at "
            "FROM library_file WHERE item_id IN ({0}) ORDER BY id".format(placeholders),
            params,
        )
        # 公开 CLI 不包含素材库索引实现；这里只做最小文件状态检查，
        # 保留数据库方法的可调用性。
        def _verify_file_record(entry: Dict[str, Any]) -> str:
            if entry.get("ignored"):
                return "ignored"
            return "ok" if Path(str(entry.get("path") or "")).is_file() else "missing"

        def _summarize_file_states(files: List[Dict[str, Any]]) -> Dict[str, Any]:
            counts = {"ok": 0, "missing": 0, "changed": 0, "ignored": 0}
            for file_entry in files:
                status = str(file_entry.get("status") or "ok")
                counts[status] = counts.get(status, 0) + 1
            result = {"file_count": len(files)}
            result.update({"{0}_count".format(key): value for key, value in counts.items()})
            return result

        files_by_item: Dict[int, List[Dict[str, Any]]] = {}
        for row in await cursor.fetchall():
            entry = {
                "id": int(row[0]),
                "path": row[2],
                "file_name": row[3] or "",
                "role": row[4] or "",
                "size_bytes": int(row[5] or 0),
                "content_hash": row[6] or "",
                "chunk_size": int(row[7] or 0),
                "chunk_count": int(row[8] or 0),
                "mtime_ns": int(row[9] or 0),
                "ignored": bool(row[11]),
                "indexed_at": int(row[12] or 0),
            }
            status = _verify_file_record(entry)
            entry["status"] = status
            entry["exists"] = status == "ok"
            files_by_item.setdefault(int(row[1]), []).append(entry)

        cursor = await db.execute(
            "SELECT item_id, tag FROM library_tag WHERE item_id IN ({0}) ORDER BY tag".format(
                placeholders
            ),
            params,
        )
        tags_by_item: Dict[int, List[str]] = {}
        for row in await cursor.fetchall():
            tags_by_item.setdefault(int(row[0]), []).append(row[1])

        hashes = {
            entry.get("content_hash")
            for files in files_by_item.values()
            for entry in files
            if entry.get("content_hash")
        }
        duplicate_counts: Dict[str, int] = {}
        if hashes:
            hash_list = list(hashes)
            # 图集可能产生上百个哈希，分块查询以避开 SQLite 的宿主参数上限。
            for start in range(0, len(hash_list), 400):
                chunk = hash_list[start : start + 400]
                hash_placeholders = ",".join("?" for _ in chunk)
                cursor = await db.execute(
                    "SELECT content_hash, COUNT(DISTINCT item_id) FROM library_file "
                    "WHERE content_hash IN ({0}) GROUP BY content_hash".format(
                        hash_placeholders
                    ),
                    chunk,
                )
                duplicate_counts.update(
                    {row[0]: int(row[1]) for row in await cursor.fetchall()}
                )

        for item in items:
            files = files_by_item.get(item["id"], [])
            summary = _summarize_file_states(files)
            item["files"] = files
            item.update(summary)
            item["tags"] = tags_by_item.get(item["id"], [])
            item["fileCount"] = len(files)
            item["totalSize"] = sum(entry["size_bytes"] for entry in files)
            item["primaryPath"] = self._library_primary_path(files)
            item["coverPath"] = self._library_cover_path(files)
            item["primaryExists"] = summary["okFiles"] > 0
            # 重复计数 = 共享同一内容哈希的其它素材项数量。
            duplicate_count = 0
            for entry in files:
                shared = duplicate_counts.get(entry.get("content_hash") or "", 0)
                if shared > 1:
                    duplicate_count = max(duplicate_count, shared - 1)
            item["duplicate"] = duplicate_count > 0
            item["duplicateCount"] = duplicate_count
        return items

    @staticmethod
    def _library_primary_path(files: List[Dict[str, Any]]) -> str:
        priority = {"video": 0, "image": 1, "audio": 2, "cover": 3}
        candidates = [entry for entry in files if entry.get("exists")]
        if not candidates:
            # 全部失效时仍返回一个路径（优先未忽略的），方便前端展示与
            # 重新定位；不要因为主文件缺失就把路径清空。
            candidates = [entry for entry in files if not entry.get("ignored")] or files
        if not candidates:
            return ""
        candidates.sort(key=lambda entry: priority.get(entry.get("role"), 9))
        return candidates[0]["path"]

    @staticmethod
    def _library_cover_path(files: List[Dict[str, Any]]) -> str:
        for entry in files:
            if entry.get("role") == "cover" and entry.get("exists"):
                return entry["path"]
        for entry in files:
            if entry.get("role") == "image" and entry.get("exists"):
                return entry["path"]
        return ""

    async def library_get_item(self, item_id: int) -> Optional[Dict[str, Any]]:
        await self.initialize()
        db = await self._get_conn()
        cursor = await db.execute(
            "SELECT {0} FROM library_item WHERE id = ?".format(self._LIBRARY_ITEM_COLUMNS),
            (int(item_id),),
        )
        row = await cursor.fetchone()
        if not row:
            return None
        item = self._library_item_row(row)
        await self._library_attach_details([item])

        hashes = sorted(
            {
                entry.get("content_hash")
                for entry in item.get("files", [])
                if entry.get("content_hash")
            }
        )
        duplicates: List[Dict[str, Any]] = []
        if hashes and item.get("duplicate"):
            placeholders = ",".join("?" for _ in hashes)
            cursor = await db.execute(
                "SELECT DISTINCT i.id, i.title, i.author_name, i.source_type, f.path "
                "FROM library_file f JOIN library_item i ON i.id = f.item_id "
                "WHERE f.content_hash IN ({0}) AND f.item_id != ? "
                "ORDER BY i.id LIMIT 50".format(placeholders),
                hashes + [int(item_id)],
            )
            duplicates = [
                {
                    "id": int(row[0]),
                    "title": row[1] or "",
                    "author_name": row[2] or "",
                    "source_type": row[3] or "",
                    "path": row[4] or "",
                }
                for row in await cursor.fetchall()
            ]
        item["duplicates"] = duplicates
        return item

    async def library_query_items(
        self,
        *,
        page: int = 1,
        size: int = 24,
        title: str = "",
        author: str = "",
        tag: str = "",
        source: str = "",
        date_from: Optional[int] = None,
        date_to: Optional[int] = None,
        duplicates_only: bool = False,
        sort: str = "created_at",
        order: str = "desc",
    ) -> Dict[str, Any]:
        """按标题/作者/标签/时间/来源/重复筛选，返回分页结果。"""
        await self.initialize()
        db = await self._get_conn()
        where: List[str] = []
        params: List[Any] = []
        if title:
            where.append("LOWER(COALESCE(title, '')) LIKE ? ESCAPE '\\'")
            params.append("%{0}%".format(_escape_like(title.lower())))
        if author:
            where.append(
                "(LOWER(COALESCE(author_name, '')) LIKE ? ESCAPE '\\' OR author_id = ?)"
            )
            params.append("%{0}%".format(_escape_like(author.lower())))
            params.append(author)
        if tag:
            where.append(
                "EXISTS (SELECT 1 FROM library_tag t "
                "WHERE t.item_id = library_item.id AND t.tag = ?)"
            )
            params.append(tag)
        if source:
            where.append("source_type = ?")
            params.append(source)
        if date_from is not None:
            where.append("created_at >= ?")
            params.append(int(date_from))
        if date_to is not None:
            where.append("created_at <= ?")
            params.append(int(date_to))
        if duplicates_only:
            where.append(
                "EXISTS (SELECT 1 FROM library_file f1 "
                "JOIN library_file f2 ON f2.content_hash = f1.content_hash "
                "AND f2.content_hash != '' AND f2.item_id != f1.item_id "
                "WHERE f1.item_id = library_item.id)"
            )
        where_sql = ("WHERE " + " AND ".join(where)) if where else ""

        cursor = await db.execute(
            "SELECT COUNT(*) FROM library_item {0}".format(where_sql), params
        )
        row = await cursor.fetchone()
        total = int(row[0]) if row else 0

        sort_sql = {
            "title": "title COLLATE NOCASE",
            "duration": "duration_ms",
            "size": (
                "(SELECT COALESCE(SUM(size_bytes), 0) FROM library_file f "
                "WHERE f.item_id = library_item.id AND f.exists_flag = 1)"
            ),
        }.get(sort, "created_at")
        direction = "ASC" if str(order or "").lower() == "asc" else "DESC"
        offset = max(0, (int(page) - 1) * int(size))
        cursor = await db.execute(
            "SELECT {0} FROM library_item {1} ORDER BY {2} {3}, id DESC LIMIT ? OFFSET ?".format(
                self._LIBRARY_ITEM_COLUMNS, where_sql, sort_sql, direction
            ),
            params + [int(size), offset],
        )
        items = [self._library_item_row(row) for row in await cursor.fetchall()]
        await self._library_attach_details(items)
        return {"total": total, "page": int(page), "size": int(size), "items": items}

    async def library_duplicate_groups(self, *, limit: int = 100) -> Dict[str, Any]:
        """按内容哈希聚合重复文件组。"""
        await self.initialize()
        db = await self._get_conn()
        cursor = await db.execute(
            "SELECT content_hash, MAX(size_bytes), COUNT(DISTINCT item_id), COUNT(*) "
            "FROM library_file WHERE content_hash != '' AND exists_flag = 1 "
            "GROUP BY content_hash HAVING COUNT(DISTINCT item_id) > 1 "
            "ORDER BY COUNT(DISTINCT item_id) DESC, MAX(size_bytes) DESC LIMIT ?",
            (max(1, int(limit)),),
        )
        groups: List[Dict[str, Any]] = []
        for content_hash, size_bytes, item_count, file_count in await cursor.fetchall():
            cursor = await db.execute(
                "SELECT DISTINCT i.id, i.title, i.author_name, i.source_type, f.path "
                "FROM library_file f JOIN library_item i ON i.id = f.item_id "
                "WHERE f.content_hash = ? ORDER BY i.id",
                (content_hash,),
            )
            items = [
                {
                    "id": int(row[0]),
                    "title": row[1] or "",
                    "author_name": row[2] or "",
                    "source_type": row[3] or "",
                    "path": row[4] or "",
                }
                for row in await cursor.fetchall()
            ]
            groups.append(
                {
                    "contentHash": content_hash,
                    "size": int(size_bytes or 0),
                    "itemCount": int(item_count or 0),
                    "fileCount": int(file_count or 0),
                    "items": items,
                }
            )
        return {"total": len(groups), "groups": groups}

    async def library_duplicate_summary(self) -> Dict[str, int]:
        """重复文件概要：重复内容组数与涉及文件数（列表页提示用）。"""
        await self.initialize()
        db = await self._get_conn()
        cursor = await db.execute(
            "SELECT COUNT(*) FROM ("
            "SELECT content_hash FROM library_file "
            "WHERE content_hash != '' AND exists_flag = 1 "
            "GROUP BY content_hash HAVING COUNT(DISTINCT item_id) > 1)"
        )
        row = await cursor.fetchone()
        groups = int(row[0]) if row else 0
        files = 0
        if groups:
            cursor = await db.execute(
                "SELECT COUNT(*) FROM library_file WHERE content_hash IN ("
                "SELECT content_hash FROM library_file "
                "WHERE content_hash != '' AND exists_flag = 1 "
                "GROUP BY content_hash HAVING COUNT(DISTINCT item_id) > 1)"
            )
            row = await cursor.fetchone()
            files = int(row[0]) if row else 0
        return {"groups": groups, "files": files}

    async def library_external_summary(self) -> List[Dict[str, Any]]:
        """外部平台素材的逐项汇总（供多平台整理视图统计）。"""
        await self.initialize()
        db = await self._get_conn()
        cursor = await db.execute(
            "SELECT i.item_key, COUNT(DISTINCT f.id), COALESCE(SUM(f.size_bytes), 0) "
            "FROM library_item i "
            "LEFT JOIN library_file f ON f.item_id = i.id AND f.exists_flag = 1 "
            "WHERE i.source_type = 'external' GROUP BY i.id"
        )
        return [
            {
                "item_key": row[0] or "",
                "files": int(row[1] or 0),
                "sizeBytes": int(row[2] or 0),
            }
            for row in await cursor.fetchall()
        ]

    async def backup_to(self, target_path: str) -> str:
        """用 SQLite 在线备份把索引写到 ``target_path``（可跨平台）。"""
        await self.initialize()
        db = await self._get_conn()
        target = Path(str(target_path))
        if target.resolve() == Path(self.db_path).resolve():
            raise ValueError("备份路径不能与当前数据库相同")
        target.parent.mkdir(parents=True, exist_ok=True)
        destination = await aiosqlite.connect(str(target))
        try:
            await db.backup(destination)
        finally:
            await destination.close()
        return str(target)

    async def restore_from(self, source_path: str) -> None:
        """用备份文件覆盖当前索引；调用方需先校验备份格式。"""
        source = Path(str(source_path))
        if not source.is_file():
            raise FileNotFoundError(str(source))
        await self.close()
        self._initialized = False
        # 旧库可能残留 WAL/SHM，不清理会在重开时把恢复前的数据回放回来。
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(self.db_path) + suffix)
            try:
                sidecar.unlink()
            except FileNotFoundError:
                pass
        shutil.copy2(str(source), self.db_path)
        await self.initialize()

    async def library_list_tags(self, *, limit: int = 200) -> List[Dict[str, Any]]:
        await self.initialize()
        db = await self._get_conn()
        cursor = await db.execute(
            "SELECT tag, COUNT(*) FROM library_tag GROUP BY tag "
            "ORDER BY COUNT(*) DESC, tag ASC LIMIT ?",
            (max(1, int(limit)),),
        )
        return [{"tag": row[0], "count": int(row[1])} for row in await cursor.fetchall()]

    async def library_aweme_scan_targets(
        self, *, limit: int = 200, offset: int = 0
    ) -> List[Dict[str, Any]]:
        """历史库扫描目标（最近下载优先），用于把老数据补登进素材库。"""
        await self.initialize()
        db = await self._get_conn()
        cursor = await db.execute(
            "SELECT aweme_id, aweme_type, title, author_id, author_name, create_time, "
            "download_time, file_path, metadata, job_id FROM aweme "
            "WHERE file_path IS NOT NULL AND file_path != '' "
            "ORDER BY download_time DESC LIMIT ? OFFSET ?",
            (max(1, int(limit)), max(0, int(offset))),
        )
        columns = (
            "aweme_id",
            "aweme_type",
            "title",
            "author_id",
            "author_name",
            "create_time",
            "download_time",
            "file_path",
            "metadata",
            "job_id",
        )
        return [dict(zip(columns, row)) for row in await cursor.fetchall()]

    # --------------------------------------------------- my content (P1)
    _MY_CONTENT_COLUMNS = (
        "item_key, aweme_id, title, author_id, author_name, publish_time, "
        "liked_at, collected_at, platform_state, removed_at, first_seen_at, "
        "updated_at, payload"
    )

    _MY_CONTENT_UPSERT_SQL = """
        INSERT INTO my_content_state
        (item_key, aweme_id, title, author_id, author_name, publish_time,
         liked_at, collected_at, platform_state, removed_at, first_seen_at,
         updated_at, payload)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(item_key) DO UPDATE SET
          aweme_id = CASE WHEN excluded.aweme_id != ''
                          THEN excluded.aweme_id ELSE my_content_state.aweme_id END,
          title = CASE WHEN excluded.title != ''
                       THEN excluded.title ELSE my_content_state.title END,
          author_id = CASE WHEN excluded.author_id != ''
                           THEN excluded.author_id ELSE my_content_state.author_id END,
          author_name = CASE WHEN excluded.author_name != ''
                             THEN excluded.author_name ELSE my_content_state.author_name END,
          publish_time = CASE WHEN excluded.publish_time != 0
                              THEN excluded.publish_time ELSE my_content_state.publish_time END,
          liked_at = excluded.liked_at,
          collected_at = excluded.collected_at,
          platform_state = excluded.platform_state,
          removed_at = excluded.removed_at,
          updated_at = excluded.updated_at,
          payload = CASE WHEN excluded.payload != ''
                         THEN excluded.payload ELSE my_content_state.payload END
    """

    @staticmethod
    def _my_content_row(row: Any) -> Dict[str, Any]:
        return {
            "item_key": row[0],
            "aweme_id": row[1] or "",
            "title": row[2] or "",
            "author_id": row[3] or "",
            "author_name": row[4] or "",
            "publish_time": int(row[5] or 0),
            "liked_at": int(row[6] or 0),
            "collected_at": int(row[7] or 0),
            "platform_state": row[8] or "",
            "removed_at": int(row[9] or 0),
            "first_seen_at": int(row[10] or 0),
            "updated_at": int(row[11] or 0),
            "payload": row[12] or "",
        }

    async def my_content_sync_state(self, source: str) -> Dict[str, Any]:
        """读取（必要时创建）某个来源的同步游标记录。"""
        await self.initialize()
        db = await self._get_conn()
        await db.execute("INSERT OR IGNORE INTO my_content_sync (source) VALUES (?)", (source,))
        await db.commit()
        cursor = await db.execute(
            "SELECT source, cursor, page, pages, fetched, added, status, error, "
            "last_sync_at, last_full_sync_at, last_duration_ms "
            "FROM my_content_sync WHERE source = ?",
            (source,),
        )
        row = await cursor.fetchone()
        if not row:
            return {
                "source": source,
                "cursor": 0,
                "page": 0,
                "pages": 0,
                "fetched": 0,
                "added": 0,
                "status": "idle",
                "error": "",
                "last_sync_at": 0,
                "last_full_sync_at": 0,
                "last_duration_ms": 0,
            }
        return {
            "source": row[0],
            "cursor": int(row[1] or 0),
            "page": int(row[2] or 0),
            "pages": int(row[3] or 0),
            "fetched": int(row[4] or 0),
            "added": int(row[5] or 0),
            "status": row[6] or "idle",
            "error": row[7] or "",
            "last_sync_at": int(row[8] or 0),
            "last_full_sync_at": int(row[9] or 0),
            "last_duration_ms": int(row[10] or 0),
        }

    _MY_CONTENT_SYNC_FIELDS = (
        "cursor",
        "page",
        "pages",
        "fetched",
        "added",
        "status",
        "error",
        "last_sync_at",
        "last_full_sync_at",
        "last_duration_ms",
    )

    async def my_content_save_sync(self, source: str, **fields: Any) -> None:
        """按白名单字段更新同步游标；未知字段直接忽略，避免写坏表结构。"""
        values = {
            key: fields[key] for key in self._MY_CONTENT_SYNC_FIELDS if key in fields
        }
        if not values:
            return
        await self.initialize()
        db = await self._get_conn()
        await db.execute("INSERT OR IGNORE INTO my_content_sync (source) VALUES (?)", (source,))
        assignments = ", ".join("{0} = ?".format(key) for key in values)
        await db.execute(
            "UPDATE my_content_sync SET {0} WHERE source = ?".format(assignments),
            list(values.values()) + [source],
        )
        await db.commit()

    async def my_content_upsert_items(
        self, source: str, items: List[Dict[str, Any]], *, seen_at: Optional[int] = None
    ) -> Dict[str, int]:
        """把一页作品并入本地状态，返回新增条数与该来源总数。

        ``platform_state`` 在 Python 侧合并（而不是 SQL 里堆 CASE）：同一作品
        可能同时被喜欢和收藏，读-合并-写比在 SQL 里表达四种组合更好验证。
        """
        await self.initialize()
        if not items:
            return {"added": 0, "fetched": 0, "total": 0}
        db = await self._get_conn()
        now_ts = int(seen_at or datetime.now().timestamp())
        keys = [str(item.get("item_key") or "") for item in items]
        keys = [key for key in keys if key]
        existing: Dict[str, Any] = {}
        if keys:
            placeholders = ",".join("?" for _ in keys)
            cursor = await db.execute(
                "SELECT item_key, liked_at, collected_at, platform_state "
                "FROM my_content_state WHERE item_key IN ({0})".format(placeholders),
                keys,
            )
            existing = {row[0]: row for row in await cursor.fetchall()}

        rows: List[Any] = []
        added = 0
        for item in items:
            key = str(item.get("item_key") or "")
            if not key:
                continue
            row = existing.get(key)
            if row is None:
                added += 1
                liked_at = 0
                collected_at = 0
                first_seen_at = now_ts
                state = ""
            else:
                liked_at = int(row[1] or 0)
                collected_at = int(row[2] or 0)
                first_seen_at = 0
                state = row[3] or ""
            if source == "like" and not liked_at:
                liked_at = now_ts
            if source == "collect" and not collected_at:
                collected_at = now_ts
            merged_state = merge_platform_state(state, source)
            removed_at = 0 if merged_state != "removed" else int(item.get("removed_at") or now_ts)
            rows.append(
                (
                    key,
                    str(item.get("aweme_id") or ""),
                    str(item.get("title") or ""),
                    str(item.get("author_id") or ""),
                    str(item.get("author_name") or ""),
                    int(item.get("publish_time") or 0),
                    liked_at,
                    collected_at,
                    merged_state,
                    removed_at,
                    first_seen_at or now_ts,
                    now_ts,
                    str(item.get("payload") or ""),
                )
            )
        if rows:
            await db.executemany(self._MY_CONTENT_UPSERT_SQL, rows)
            await db.commit()
        total = await self._my_content_total(source)
        return {"added": added, "fetched": len(rows), "total": total}

    async def _my_content_total(self, source: str) -> int:
        db = await self._get_conn()
        column = "liked_at" if source == "like" else "collected_at"
        cursor = await db.execute(
            "SELECT COUNT(*) FROM my_content_state WHERE {0} > 0".format(column)
        )
        row = await cursor.fetchone()
        return int(row[0]) if row else 0

    async def my_content_mark_removed(
        self, source: str, seen_keys: List[str], *, removed_at: Optional[int] = None
    ) -> int:
        """完整走完一轮后，把平台侧已取消该来源的作品标记为 removed。

        只处理「本地仍认为该来源有效」的行；不删记录、不清历史时间戳，
        用户下次重新喜欢/收藏时会自动清掉 removed_at。
        """
        await self.initialize()
        db = await self._get_conn()
        column = "liked_at" if source == "like" else "collected_at"
        current_sql = _MY_CONTENT_STATE_SQL[source]
        cursor = await db.execute(
            "SELECT item_key, platform_state FROM my_content_state "
            "WHERE {0} > 0 AND {1}".format(column, current_sql)
        )
        seen = {str(key) for key in seen_keys or [] if key}
        now_ts = int(removed_at or datetime.now().timestamp())
        updates = []
        for key, state in await cursor.fetchall():
            if key in seen:
                continue
            members = platform_state_members(state)
            members.discard(source)
            updates.append((platform_state_from_members(members), now_ts if not members else 0, key))
        if updates:
            await db.executemany(
                "UPDATE my_content_state SET platform_state = ?, removed_at = ?, "
                "updated_at = ? WHERE item_key = ?",
                [(state, removed, now_ts, key) for state, removed, key in updates],
            )
            await db.commit()
        return len(updates)

    async def my_content_query_items(
        self,
        *,
        source: str,
        page: int = 1,
        size: int = 24,
        title: str = "",
        author: str = "",
        date_from: Optional[int] = None,
        date_to: Optional[int] = None,
        state: str = "",
        sort: str = "",
        order: str = "desc",
    ) -> Dict[str, Any]:
        """按日期区间 / 博主 / 关键词检索，并补齐「是否已下载到本地」。"""
        await self.initialize()
        db = await self._get_conn()
        column = "liked_at" if source == "like" else "collected_at"
        where = ["{0} > 0".format(column)]
        params: List[Any] = []
        if title:
            where.append("LOWER(COALESCE(title, '')) LIKE ? ESCAPE '\\'")
            params.append("%{0}%".format(_escape_like(title.lower())))
        if author:
            where.append(
                "(LOWER(COALESCE(author_name, '')) LIKE ? ESCAPE '\\' OR author_id = ?)"
            )
            params.append("%{0}%".format(_escape_like(author.lower())))
            params.append(author)
        if date_from is not None:
            where.append("{0} >= ?".format(column))
            params.append(int(date_from))
        if date_to is not None:
            where.append("{0} <= ?".format(column))
            params.append(int(date_to))
        if state == "current":
            where.append(_MY_CONTENT_STATE_SQL[source])
        elif state == "removed":
            where.append("NOT {0}".format(_MY_CONTENT_STATE_SQL[source]))
        where_sql = "WHERE " + " AND ".join(where)

        cursor = await db.execute(
            "SELECT COUNT(*) FROM my_content_state {0}".format(where_sql), params
        )
        row = await cursor.fetchone()
        total = int(row[0]) if row else 0

        sort_sql = {
            "publish_time": "publish_time",
            "title": "title COLLATE NOCASE",
            "author": "author_name COLLATE NOCASE",
        }.get(sort, column)
        direction = "ASC" if str(order or "").lower() == "asc" else "DESC"
        offset = max(0, (int(page) - 1) * int(size))
        cursor = await db.execute(
            "SELECT {0} FROM my_content_state {1} ORDER BY {2} {3}, item_key DESC "
            "LIMIT ? OFFSET ?".format(self._MY_CONTENT_COLUMNS, where_sql, sort_sql, direction),
            params + [int(size), offset],
        )
        items = [self._my_content_row(row) for row in await cursor.fetchall()]
        for item in items:
            item["source"] = source
            item["current"] = platform_state_includes(item["platform_state"], source)
            item["removed"] = not item["current"]
        await self._my_content_attach_local(items)
        return {"total": total, "page": int(page), "size": int(size), "items": items}

    async def _my_content_attach_local(self, items: List[Dict[str, Any]]) -> None:
        """用素材库登记的真实文件判断「是否已下载到本地」。

        ``exists_flag`` 只在入库时写，所以这里再落一次磁盘判断，避免把
        已经被用户删掉的文件仍显示成「已下载」。
        """
        keys = [item["item_key"] for item in items]
        for item in items:
            item["downloaded"] = False
            item["localPath"] = ""
            item["libraryItemId"] = 0
        if not keys:
            return
        db = await self._get_conn()
        placeholders = ",".join("?" for _ in keys)
        cursor = await db.execute(
            "SELECT i.item_key, i.id, f.path FROM library_item i "
            "JOIN library_file f ON f.item_id = i.id "
            "WHERE i.item_key IN ({0}) ORDER BY f.id".format(placeholders),
            [str(key) for key in keys],
        )
        grouped: Dict[str, Dict[str, Any]] = {}
        for key, item_id, path in await cursor.fetchall():
            entry = grouped.setdefault(key, {"id": int(item_id or 0), "paths": []})
            if path:
                entry["paths"].append(path)
        for item in items:
            entry = grouped.get(item["item_key"])
            if not entry:
                continue
            item["libraryItemId"] = entry["id"]
            for path in entry["paths"]:
                try:
                    if Path(path).is_file():
                        item["downloaded"] = True
                        item["localPath"] = path
                        break
                except OSError:
                    continue

    async def my_content_get_item(self, item_key: str) -> Optional[Dict[str, Any]]:
        await self.initialize()
        db = await self._get_conn()
        cursor = await db.execute(
            "SELECT {0} FROM my_content_state WHERE item_key = ?".format(
                self._MY_CONTENT_COLUMNS
            ),
            (str(item_key),),
        )
        row = await cursor.fetchone()
        if not row:
            return None
        item = self._my_content_row(row)
        items = [item]
        await self._my_content_attach_local(items)
        return item

    async def my_content_summary(self) -> Dict[str, Any]:
        """两个视图的计数与各自同步游标，供列表页顶部展示。"""
        await self.initialize()
        db = await self._get_conn()
        cursor = await db.execute(
            "SELECT "
            "SUM(CASE WHEN liked_at > 0 THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN liked_at > 0 AND {0} THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN collected_at > 0 THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN collected_at > 0 AND {1} THEN 1 ELSE 0 END) "
            "FROM my_content_state".format(
                _MY_CONTENT_STATE_SQL["like"], _MY_CONTENT_STATE_SQL["collect"]
            )
        )
        row = await cursor.fetchone() or (0, 0, 0, 0)
        result: Dict[str, Any] = {
            "like": {"total": int(row[0] or 0), "current": int(row[1] or 0)},
            "collect": {"total": int(row[2] or 0), "current": int(row[3] or 0)},
            "sync": {},
        }
        for source in ("like", "collect"):
            result["sync"][source] = await self.my_content_sync_state(source)
        return result

    async def close(self):
        if self._conn is not None:
            await self._conn.close()
            self._conn = None
