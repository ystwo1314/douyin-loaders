# douyin-loaders CLI

[简体中文](README.md) | English

## Overview

`douyin-loaders` is a command-line media downloader for content you have the rights to use. This repository is the public CLI snapshot and contains only the command-line download path; the desktop client is distributed separately as a graphical release and is shown in “Desktop App” below.

Downloads are provided through [yt-dlp](https://github.com/yt-dlp/yt-dlp) and work with YouTube, TikTok, and other sites supported by yt-dlp. Douyin links are not supported in the CLI: the program rejects them and points to the desktop client.

Download only material you own, are licensed to use, or that applicable law permits you to save.

## Scope

Supported:

- YouTube, TikTok, and other yt-dlp supported sites
- Batch links from the `link` list in `config.yml`, or multiple links with repeated `-u`
- Quality selection, preferring the highest quality and MP4 merging where possible
- Login-restricted content through a `cookies.txt` file or cookies read from a local browser
- Thread count, retry count, rate limiting, and proxy settings
- Download history in SQLite, stored in `dy_downloader.db` by default
- Optional completion notifications (Bark, Telegram, Webhook)
- Optional REST API mode (`--serve`)
- Docker

Not supported:

- Douyin links. The CLI rejects them and points to the desktop client; this repository has no Douyin request signing and no real browser session.
- `--hot-board` and `--search`. The flags are kept, but they call Douyin web endpoints and fail with a clear error in this build.
- This repository's source does not include the desktop client, its graphical interface, or its additional features; see “Desktop App” for its interface and capabilities.

## Desktop App

“流量池” is a desktop client for local media management, distributed as a separate graphical release. This repository contains the CLI source only; the CLI remains independently installable. The desktop client is currently distributed for Windows.

The desktop client is intended for users who want graphical downloads, media organization, transcoding, subtitles, and cover processing. Use Douyin links in the desktop client; the CLI rejects them.

### Capabilities and free/Studio boundary

| Capability | Free | Studio |
| --- | --- | --- |
| Single-link downloads and archiving your own works | Yes | Yes |
| Library browsing, search and sorting by title, author, time, or source | Yes | Yes |
| Library tags, duplicate detection, batch organization, and export | - | Yes |
| Transcoding | - | Yes |
| Subtitle generation | - | Yes |
| Covers and clips | - | Yes |
| Multi-source import and management | - | Yes |
| Multi-platform export | - | Yes |
| Studio plans and entitlement management | - | Yes |

Downloads remain free; not having Studio does not affect single-link downloads or archiving your own works. Studio plans, prices, and exact entitlements are shown in the client.

### Screenshots

| Download workbench | Library |
| --- | --- |
| ![Download workbench](img/desktop/desktop-workbench.png) | ![Library](img/desktop/desktop-library.png) |

| Studio plans | Settings |
| --- | --- |
| ![Studio plans](img/desktop/desktop-plans.png) | ![Settings](img/desktop/desktop-settings.png) |

Captured with a test data directory; no account, order, or personal information is included.

## Requirements

- Python 3.10 or newer, as declared by `requires-python = ">=3.10"` in `pyproject.toml`.
- A system `ffmpeg` binary. Video/audio merging and some format remuxing require it on `PATH`.
- Node.js or Deno. `yt-dlp-ejs` needs a JavaScript runtime for YouTube signature and n-challenge handling; without one you may see `Requested format is not available`.
- Network access to the target sites.

## Installation

```bash
git clone https://github.com/ystwo1314/douyin-loaders.git
cd douyin-loaders

python -m venv .venv
# Windows: .venv\Scripts\activate
source .venv/bin/activate

pip install -e .
```

The installation provides the `douyin-dl` command. You can also run `python run.py`.

Optional extras:

```bash
# REST API mode
pip install -e ".[server]"

# Browser cookie reading
pip install -e ".[browser]"

# Development and tests
pip install -e ".[dev,server,browser]"
```

## Configuration

Copy the example config:

```bash
cp config.example.yml config.yml
```

The CLI reads `config.yml` in the current directory by default. Use `-c` to point to another file.

Common settings:

| Setting | Description |
| --- | --- |
| `link` | List of links to download; multiple entries are allowed |
| `path` | Output directory, default `./Downloaded/` |
| `video` / `music` / `cover` / `avatar` / `json` | Media and metadata to save |
| `filename_template` / `folder_template` | File and folder name templates |
| `thread` | Number of concurrent workers |
| `retry_times` | Retries after a failed download |
| `rate_limit` | Rate limit setting |
| `proxy` | Proxy URL; leave empty to disable |
| `database` / `database_path` | Download history toggle and database path |
| `video_quality` | `highest`, `lowest`, `1080p`, `720p`, `480p`, and so on |
| `progress.quiet_logs` | Reduce console logging |
| `notifications` | Bark, Telegram, and Webhook notification settings |
| `server` | REST job count and retention settings |
| `ytdlp.cookies_mode` | `none`, `file`, or `browser` |
| `ytdlp.cookies_file` | Netscape cookie file path for `file` mode |
| `ytdlp.cookies_browser` | Browser to read in `browser` mode, such as `edge`, `chrome`, or `firefox` |
| `ytdlp.cookies_browser_profile` | Browser profile; leave empty for the default profile |

### Getting cookies

Public content usually needs no cookies. Configure cookies when you hit login walls, age restrictions, or member-only content:

1. `none`: do not read cookies; download public content only.
2. `file`: export a Netscape-format `cookies.txt` with a browser extension, set `cookies_mode` to `file`, and set `cookies_file` to its actual path. An absolute path is recommended.
3. `browser`: set `cookies_mode` to `browser` and choose a browser in `cookies_browser`. Reading may fail while the browser is running or when the system encrypts cookies; use `file` mode instead.

Cookies expire and can also become invalid after logout, a password change, or platform risk checks. Export or read them again when that happens. Do not commit cookie files to the repository.

## Common commands

```bash
# Version and help
douyin-dl --version
douyin-dl --help

# Download one link
douyin-dl -u "https://www.youtube.com/watch?v=VIDEO_ID" -p ./Downloaded/

# Repeat -u for multiple links
douyin-dl -u "https://www.youtube.com/watch?v=VIDEO_ID" -u "https://www.tiktok.com/@user/video/ID"

# Use a config file
douyin-dl -c config.yml

# Verbose output
douyin-dl -c config.yml --verbose
```

You can also use the entry script directly:

```bash
python run.py -u "https://www.youtube.com/watch?v=VIDEO_ID" -p ./Downloaded/
```

### REST API mode

Install the `server` extra and start the service:

```bash
pip install -e ".[server]"
douyin-dl -c config.yml --serve --serve-host 127.0.0.1 --serve-port 8000
```

Main endpoints:

```text
GET  /api/v1/health
POST /api/v1/download
GET  /api/v1/jobs/{job_id}
GET  /api/v1/jobs
```

Example:

```bash
curl http://127.0.0.1:8000/api/v1/health

curl -X POST http://127.0.0.1:8000/api/v1/download \
  -H "Content-Type: application/json" \
  -d '{"url":"https://www.youtube.com/watch?v=VIDEO_ID"}'
```

### `--hot-board` and `--search`

Both flags are still present, but they target Douyin web endpoints:

```bash
douyin-dl --hot-board
douyin-dl --search "keyword"
```

This public build has no local Douyin signing and no real browser session, so these commands cannot retrieve data and only print a clear error. For regular downloads, use links from yt-dlp supported sites.

## Docker

```bash
docker build -t douyin-loaders .

# Linux / macOS
docker run --rm \
  -v "$PWD/Downloaded:/app/Downloaded" \
  -v "$PWD/config.yml:/app/config.yml:ro" \
  douyin-loaders -c config.yml
```

Windows PowerShell:

```powershell
docker build -t douyin-loaders .

docker run --rm `
  -v "${PWD}/Downloaded:/app/Downloaded" `
  -v "${PWD}/config.yml:/app/config.yml:ro" `
  douyin-loaders -c config.yml
```

If the container has no `config.yml`, you can pass links with `-u` instead. When format merging is needed, make sure `ffmpeg` is available in the container or on the host.

## FAQ

### Cookies are invalid or expired

Symptoms include login walls, 403 responses, warnings that cookies may be invalid, or YouTube asking you to sign in. Try:

- Check that `ytdlp.cookies_mode` matches `cookies_file` / `cookies_browser`.
- Export a fresh Netscape `cookies.txt`, or close the browser and switch to `file` mode.
- Verify the system clock is accurate and that another program is not clearing cookies.
- Never commit cookie files or configs containing cookies.

### Why are Douyin links unavailable?

The CLI has no Douyin request signing and does not start a real browser session, so Douyin web endpoints are unreachable. To avoid misleading failures, the program rejects Douyin links and points to the desktop client. `--hot-board` and `--search` depend on the same endpoints and are therefore unavailable in the CLI.

### ffmpeg is missing

Video/audio merging and some remuxing require `ffmpeg`. Install it and verify:

```bash
ffmpeg -version
```

### `Requested format is not available`

This is usually a missing JavaScript runtime or an outdated yt-dlp. Install Node.js or Deno and upgrade the dependencies:

```bash
pip install -U yt-dlp yt-dlp-ejs
```

### Where are the downloaded files?

The default output directory is `./Downloaded/`. Download history is stored in `dy_downloader.db` by default; adjust it with `database` and `database_path`.

## Development and tests

```bash
pip install -e ".[dev,server,browser]"
python -m pytest tests/
ruff check .
```

## Community

Want to discuss or report issues? Scan the code to join the community:

<a href="https://qm.qq.com/q/3El9RpQlYk"><img src="img/community-qr.png" alt="Community QR code" width="200" /></a>

## License

Based on jiji262/douyin-downloader (MIT). Original copyright notices retained.

MIT License. The copyright notice for this project is:

```text
Copyright (c) 2026 jiji262
Copyright (c) 2026 ystwo1314
```

See [LICENSE](LICENSE) for the full text.

## Third-party components

| Component | Purpose | License |
| --- | --- | --- |
| yt-dlp | Site extraction and downloads | Unlicense |
| yt-dlp-ejs | YouTube signature and n-challenge handling | Unlicense AND MIT AND ISC |
| aiohttp | Async HTTP client | Apache-2.0 |
| httpx | HTTP client | BSD-3-Clause |
| aiofiles | Async file I/O | Apache-2.0 |
| aiosqlite | Async SQLite | MIT |
| rich | Terminal output and progress | MIT |
| PyYAML | YAML config parsing | MIT |
| python-dateutil | Date and time parsing | Apache-2.0 OR BSD-3-Clause |
| Playwright (optional) | Browser cookie reading | Apache-2.0 |
| FastAPI (optional) | REST API | MIT |
| uvicorn (optional) | ASGI server | BSD-3-Clause |
| pydantic (optional) | Request and response models | MIT |
| pytest (development) | Test framework | MIT |
| pytest-asyncio (development) | Async test support | Apache-2.0 |
| ruff (development) | Linting | MIT |
| hypothesis (development) | Property-based testing | MPL-2.0 |
| FFmpeg (system dependency, not bundled) | Media merging and remuxing | Depends on the build, usually LGPL or GPL |

Refer to each upstream project for the authoritative license terms.

## Compliance

Download only material you own, are licensed to use, or that applicable law permits you to save. Do not use this tool for re-uploading, redistribution, or circumventing technical protection measures. Platform interfaces and site policies may change, and features may become unavailable at any time.

Infringement / takedown requests: `ystwo1314@163.com`.
