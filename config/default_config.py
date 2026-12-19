from typing import Any, Dict

DEFAULT_CONFIG: Dict[str, Any] = {
    "path": "./Downloaded/",
    # 平台面板开关。关闭后桌面端会隐藏该平台入口并拒绝该平台的新任务，
    # 不影响已经提交或已经完成的任务。
    "platforms": {
        "douyin": True,
        "youtube": True,
        "tiktok": True,
    },
    # 处理内容开关：默认只保存视频本体。封面 / 音乐 / 头像 / 作品 JSON 都是
    # 附带产物，绝大多数用户并不需要，默认全开会平白多出几倍文件和请求。
    # 只影响新配置；已有 config.yml 里显式写过的值不受影响。
    "video": True,
    "music": False,
    "cover": False,
    "avatar": False,
    "json": False,
    "start_time": "",
    "end_time": "",
    "folderstyle": True,
    # 命名模板：渲染时可用变量见 utils/naming.py:ALLOWED_VARIABLES。默认保持
    # 与历史行为一致（`{date}_{title}_{id}`），用户可在设置中改写。
    "filename_template": "{date}_{title}_{id}",
    "folder_template": "{date}_{title}_{id}",
    # 作者目录层命名方式：
    #   "nickname"    - 作者昵称（默认，最直观，但重名会合并、改名会分裂）
    #   "sec_uid"     - 作者 sec_uid（稳定唯一，但不直观）
    #   "nickname_uid" - 昵称_sec_uid（直观 + 唯一）
    # 切换只影响后续下载，不会迁移已存在的目录。
    "author_dir": "nickname",
    # 是否按下载模式（post / like / mix …）再分一层子文件夹。
    #   True  - 作者目录下再分 post/like/... （默认，与历史行为一致）
    #   False - 不分模式层，文件直接落在作者目录下（复刻 legacy 布局，无 POST 文件夹）
    "group_by_mode": True,
    "download_pinned": False,
    # 下载博主作品时，是否在作者根目录覆盖保存主页地址文本。
    "author_url": False,
    # 下载博主作品时，是否在作者根目录覆盖保存一张主页首屏截图。
    "homepage_screenshot": False,
    # 只保留单链接与「归档我自己的作品」。主页 / 喜欢 / 收藏 / 合集 / 音乐
    # 这些批量模式已下线，
    # 这里的 mode 只接受 post，其他值会被下载入口直接拒绝。
    "mode": ["post"],
    "number": {
        "post": 0,
    },
    # 增量下载首先检查磁盘主文件。磁盘缺失时，True 会重新下载；False 会在数据库
    # 存在有效下载记录（file_path 非空）时继续跳过。默认 True 保持历史行为。
    "redownload_missing_files": True,
    # 各模式是否启用增量下载；False 会强制重下并原子覆盖当前筛选范围。
    "increase": {
        "post": True,
    },
    "thread": 5,
    "retry_times": 3,
    "rate_limit": 2,
    "proxy": "",
    # 视频下载画质。可选值：
    #   "original" - 原画：探测上传原片（ratio=default，转码档列表之外，可比
    #                最高转码档大数倍），比最高转码档大则优先下载；探测失败
    #                退回最高转码档。代价是每条作品多一次探测请求（超时 10s）
    #   "highest"  - 最高转码档（默认）：只在 bit_rate 阶梯里挑，不发探测请求
    #   "lowest"   - 最低可用档（省流量）
    #   "1440p" / "1080p" / "720p" / "540p" / "480p" / "360p"
    #              - 指定分辨率，匹配不到时自动降级到最接近的可用档
    # 注：实际可用档位取决于原视频上传质量；完整尺寸按短边匹配，仅有 width 时兼容旧响应。
    "video_quality": "highest",
    "database": True,
    "database_path": "dy_downloader.db",
    "progress": {
        "quiet_logs": True,
    },
    "transcript": {
        "enabled": False,
        "model": "gpt-4o-mini-transcribe",
        "output_dir": "",
        "response_formats": ["txt", "json"],
        "api_url": "https://api.openai.com/v1/audio/transcriptions",
        "api_key_env": "OPENAI_API_KEY",
        "api_key": "",
        # When true (default), the desktop sidecar runs the source video
        # through ffmpeg locally and uploads only the extracted mono mp3
        # to the transcription endpoint. Saves bandwidth and avoids the
        # OpenAI 25 MiB single-file ceiling. Set to false to fall back to
        # uploading the source video itself (legacy behaviour). The UI
        # deliberately does not surface this toggle — see
        # ``.kiro/specs/transcript-audio-extract-and-ui`` Requirement 1.
        "upload_audio_only": True,
    },
    "auto_cookie": False,
    "browser_fallback": {
        "enabled": True,
        "headless": False,
        "max_scrolls": 240,
        "idle_rounds": 8,
        "wait_timeout_seconds": 600,
    },
    # 下载完成通知（可选）。providers 支持 bark / telegram / webhook。
    "notifications": {
        "enabled": False,
        "on_success": True,
        "on_failure": True,
        "providers": [],
    },
    # 评论采集（可选）。启用后每个作品会额外生成 *_comments.json。
    "comments": {
        "enabled": False,
        "include_replies": False,
        "max_comments": 0,  # 0 = 不限
        "page_size": 20,
    },
    # 单条留言（P2）。默认关闭；打开后仍只允许用户逐条手动提交，
    # 不提供批量、定时、模板群发或自动回复。
    # dry_run=True 时只构造请求、不向平台发送，便于先验证链路。
    "comment_publish": {
        "enabled": False,
        "dry_run": True,
    },
    # 直播录制（可选）。由 live.douyin.com / /follow/live/ 链接触发。
    "live": {
        "max_duration_seconds": 0,  # 0 = 直到流结束
        "chunk_size": 65536,
        "idle_timeout_seconds": 30,
    },
    # yt-dlp 下载通道（YouTube / TikTok 等非抖音站点）。
    "ytdlp": {
        # Cookie 来源：none 不使用；file 用 cookies.txt；browser 从本机浏览器直读。
        # 留空表示自动推断（填了 cookies_file 按 file，否则 none），兼容旧配置。
        "cookies_mode": "",
        # Netscape 格式 cookies.txt 的路径（相对路径按 config.yml 所在目录解析）。
        # 留空且来源为 file 时视为未配置，不向 yt-dlp 传 Cookie。
        "cookies_file": "",
        # 从浏览器读取时使用的浏览器：edge / chrome / chromium / firefox / brave / opera / vivaldi。
        # 新版 Chrome/Edge 可能因 App-Bound Encryption 无法直读，失败时请改用导出的 cookies.txt。
        "cookies_browser": "edge",
        # 可选浏览器 profile 名（如 "Default" / "Profile 1"）；留空由 yt-dlp 自行选择。
        "cookies_browser_profile": "",
        # 内容模式：video 只下视频；audio 只下音频；video_subtitles 同时写字幕。
        # 默认 video，保持接入设置页之前的行为。
        "content_mode": "video",
        # yt-dlp 画质上限；留空或 best 表示使用 yt-dlp 自己的最佳选择。
        "video_quality": "",
        # 高级格式表达式，优先生效；非法表达式会由 yt-dlp 在任务里报错。
        "format": "",
        # 字幕语言优先级（逗号分隔）与格式。
        "subtitle_langs": "zh-Hans, zh, en",
        "subtitle_format": "vtt",
        # 是否让 yt-dlp 额外写一份媒体信息 JSON。
        "write_info_json": False,
    },
    # 实验性开关。默认全关，界面不暴露。
    "experimental": {
        # 允许直连签名（a_bogus / X-Bogus / msToken）访问抖音接口。
        # P0 起默认 False：正式链路只走桌面端的真实浏览器会话。
        # 打开后才会延迟 import experiments.legacy_signing/。
        "allow_direct_signed_api": False,
    },
    # 合规配套。投诉邮箱由运营配置；默认值保证旧版配置升级后界面也能直接显示。
    "compliance": {
        "complaint_email": "ystwo1314@163.com",
    },
    # REST API 服务模式（可选，需 fastapi + uvicorn）。
    "server": {
        "max_jobs": 500,  # 内存中保留的 job 条数上限（不含 in-flight）
        "job_ttl_seconds": 86400,  # 完成态 job 保留时间（秒）
    },
}
