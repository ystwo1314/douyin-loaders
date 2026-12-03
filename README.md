# douyin-loaders CLI

Command-line media downloader for content you have the rights to use.

This repository is the **public CLI snapshot**. The desktop client and all paid
capabilities (transcoding, subtitles, covers/clips, multi-source, media library
and export) are **not** part of this repository.

## What works

- YouTube / TikTok and other yt-dlp supported sites
- Date filters, retries, rate limiting, download history
- Optional download-completion notifications
- Optional REST API mode (`--serve`)

## Douyin limitation

Douyin links are **rejected by the CLI** with a message pointing to the desktop
client. There is no local request signing and no browser session in this public
build. `--hot-board` and `--search` are kept as CLI flags, but they call Douyin
web endpoints and will fail with `SigningDisabledError` in this build.

## Install

Python 3.9+. Live replay remux and some format merging require a system
`ffmpeg` binary on `PATH`.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
source .venv/bin/activate
pip install -e .
```

Copy the example config and edit the links:

```bash
cp config.example.yml config.yml
douyin-dl -c config.yml
```

Useful flags:

```bash
douyin-dl --help
douyin-dl -u "https://www.youtube.com/watch?v=..." -p ./Downloaded/
douyin-dl -c config.yml --verbose
python run.py --help
```

REST mode requires the optional server extra:

```bash
pip install -e ".[server]"
douyin-dl --serve --serve-host 127.0.0.1 --serve-port 8000
```

## Tests

```bash
pip install -e ".[dev,server,browser]"
python -m pytest tests/
ruff check .
```

## Compliance

Download only material you own, are licensed to use, or that applicable law
permits. Do not use this tool for re-uploading, redistribution, or bypassing
technical protection measures. Platform-side changes may make features
unavailable.

## License

MIT. This project is derived from the MIT-licensed
[`jiji262/douyin-downloader`](https://github.com/jiji262/douyin-downloader); the
original copyright notice is preserved in [LICENSE](LICENSE).
