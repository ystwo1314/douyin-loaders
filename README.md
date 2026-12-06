# douyin-loaders CLI

简体中文 | [English](README.en.md)

## 项目简介

`douyin-loaders` 是一个命令行媒体下载工具，用于保存你有权使用的内容。本仓库是公开的 CLI 快照，只包含命令行下载链路；桌面客户端作为独立图形发行版提供，界面见下文「桌面客户端」。

下载能力通过 [yt-dlp](https://github.com/yt-dlp/yt-dlp) 提供，适用于 YouTube、TikTok 以及其他 yt-dlp 支持的站点。抖音链接在 CLI 中不支持：程序会直接拒绝并提示使用桌面客户端。

请只下载你拥有、已获得许可，或当地法律允许保存的内容。

## 功能范围

支持：

- 下载 YouTube、TikTok 及其他 yt-dlp 支持的站点
- 通过 `config.yml` 的 `link` 列表批量提交链接，或用 `-u` 重复指定多个链接
- 选择画质，默认优先最高画质并尽量合并为 MP4
- 使用 `cookies.txt` 文件或直接读取本机浏览器 Cookie，以访问需要登录的内容
- 线程数、重试次数、限速、代理设置
- 使用 SQLite 记录下载历史，默认数据库为 `dy_downloader.db`
- 可选的下载完成通知（Bark、Telegram、Webhook）
- 可选的 REST API 服务模式（`--serve`）
- Docker 运行

不支持：

- 抖音链接。CLI 会拒绝并提示使用桌面客户端；本仓库不包含抖音请求签名和真实浏览器会话。
- `--hot-board` 与 `--search`。参数保留，但它们访问抖音 Web 接口，在当前构建中会给出明确错误提示。
- 本仓库源码不包含桌面客户端、图形界面及其附加功能；桌面客户端的界面与能力见「桌面客户端」一节。

## 桌面客户端

「流量池」是面向本地素材管理的桌面客户端，作为独立图形发行版提供；本仓库只包含 CLI 源码，CLI 仍可单独安装和使用。当前桌面客户端以 Windows 发行版提供。

桌面客户端适合需要图形化下载、素材整理、转码、字幕和封面处理的用户。抖音链接请在桌面客户端中使用；CLI 会直接拒绝抖音链接。

### 能力与免费/付费边界

| 能力 | 免费版 | Studio |
| --- | --- | --- |
| 单链接下载、归档自己的作品 | 支持 | 支持 |
| 素材库浏览，按标题、作者、时间、来源检索与排序 | 支持 | 支持 |
| 素材库标签、重复检测、批量整理与导出 | - | 支持 |
| 转码 | - | 支持 |
| 字幕生成 | - | 支持 |
| 封面与切片 | - | 支持 |
| 多源素材导入与管理 | - | 支持 |
| 多平台导出 | - | 支持 |
| Studio 套餐与权益管理 | - | 支持 |

下载本身保持免费；未开通 Studio 不影响单链接下载和归档自己的作品。Studio 套餐、价格与具体权益以客户端内展示为准。

### 界面截图

| 下载工作台 | 素材库 |
| --- | --- |
| ![下载工作台](img/desktop/desktop-workbench.png) | ![素材库](img/desktop/desktop-library.png) |

| Studio 套餐 | 设置 |
| --- | --- |
| ![Studio 套餐](img/desktop/desktop-plans.png) | ![设置](img/desktop/desktop-settings.png) |

截图使用测试数据目录，未包含账号、订单或个人信息。

## 环境要求

- Python 3.10 及以上，以 `pyproject.toml` 中的 `requires-python = ">=3.10"` 为准。
- 系统 `ffmpeg`。视频与音频合并、部分格式重封装需要它在 `PATH` 中。
- Node.js 或 Deno。`yt-dlp-ejs` 需要 JavaScript 运行时来处理 YouTube 的签名与 n-challenge；缺少时可能出现 `Requested format is not available`。
- 能访问目标站点的网络环境。

## 安装

```bash
git clone https://github.com/ystwo1314/douyin-loaders.git
cd douyin-loaders

python -m venv .venv
# Windows: .venv\Scripts\activate
source .venv/bin/activate

pip install -e .
```

安装后会提供 `douyin-dl` 命令，也可以直接运行 `python run.py`。

可选依赖：

```bash
# REST API 模式
pip install -e ".[server]"

# 浏览器 Cookie 读取
pip install -e ".[browser]"

# 开发与测试
pip install -e ".[dev,server,browser]"
```

## 配置说明

复制示例配置：

```bash
cp config.example.yml config.yml
```

默认读取当前目录的 `config.yml`，也可以用 `-c` 指定其他路径。

常用配置项：

| 配置项 | 说明 |
| --- | --- |
| `link` | 待下载链接列表，可写多个 |
| `path` | 保存目录，默认 `./Downloaded/` |
| `video` / `music` / `cover` / `avatar` / `json` | 选择保存的媒体与元数据 |
| `filename_template` / `folder_template` | 文件名与目录模板 |
| `thread` | 并发线程数 |
| `retry_times` | 单条下载失败后的重试次数 |
| `rate_limit` | 限速设置 |
| `proxy` | 代理地址，留空表示不使用 |
| `database` / `database_path` | 是否记录下载历史及数据库路径 |
| `video_quality` | `highest`、`lowest`、`1080p`、`720p`、`480p` 等 |
| `progress.quiet_logs` | 是否减少控制台日志 |
| `notifications` | Bark、Telegram、Webhook 通知配置 |
| `server` | REST 模式的任务数量与保留时间 |
| `ytdlp.cookies_mode` | `none`、`file`、`browser` |
| `ytdlp.cookies_file` | `file` 模式下的 Netscape 格式 Cookie 文件路径 |
| `ytdlp.cookies_browser` | `browser` 模式读取的浏览器，如 `edge`、`chrome`、`firefox` |
| `ytdlp.cookies_browser_profile` | 浏览器配置文件，留空使用默认配置 |

### Cookie 获取

公开内容通常不需要 Cookie。遇到登录限制、年龄限制或会员内容时，可以配置 Cookie：

1. `none`：不读取 Cookie，只下载公开内容。
2. `file`：用浏览器扩展导出 Netscape 格式的 `cookies.txt`，然后把 `cookies_mode` 设为 `file`，并在 `cookies_file` 中填写实际路径。建议使用绝对路径。
3. `browser`：把 `cookies_mode` 设为 `browser`，在 `cookies_browser` 中指定浏览器。浏览器正在运行或 Cookie 被系统加密时，读取可能失败，此时改用 `file` 模式。

Cookie 会过期，也可能因为退出登录、修改密码或平台风控而失效。失效后重新导出或重新读取即可。不要把 Cookie 文件提交到仓库。

## 常用命令

```bash
# 查看版本与帮助
douyin-dl --version
douyin-dl --help

# 下载单个链接
douyin-dl -u "https://www.youtube.com/watch?v=VIDEO_ID" -p ./Downloaded/

# 重复 -u 指定多个链接
douyin-dl -u "https://www.youtube.com/watch?v=VIDEO_ID" -u "https://www.tiktok.com/@user/video/ID"

# 使用配置文件
douyin-dl -c config.yml

# 输出详细日志
douyin-dl -c config.yml --verbose
```

也可以直接使用入口脚本：

```bash
python run.py -u "https://www.youtube.com/watch?v=VIDEO_ID" -p ./Downloaded/
```

### REST API 模式

安装 `server` 依赖后启动：

```bash
pip install -e ".[server]"
douyin-dl -c config.yml --serve --serve-host 127.0.0.1 --serve-port 8000
```

主要接口：

```text
GET  /api/v1/health
POST /api/v1/download
GET  /api/v1/jobs/{job_id}
GET  /api/v1/jobs
```

示例：

```bash
curl http://127.0.0.1:8000/api/v1/health

curl -X POST http://127.0.0.1:8000/api/v1/download \
  -H "Content-Type: application/json" \
  -d '{"url":"https://www.youtube.com/watch?v=VIDEO_ID"}'
```

### `--hot-board` 与 `--search`

这两个参数仍然保留，但它们用于抖音 Web 接口：

```bash
douyin-dl --hot-board
douyin-dl --search "关键词"
```

当前公开构建没有抖音本地签名，也没有真实浏览器会话，因此这两个命令无法获取数据，只会输出明确错误提示。日常下载请使用 yt-dlp 支持的站点链接。

## Docker 用法

```bash
docker build -t douyin-loaders .

# Linux / macOS
docker run --rm \
  -v "$PWD/Downloaded:/app/Downloaded" \
  -v "$PWD/config.yml:/app/config.yml:ro" \
  douyin-loaders -c config.yml
```

Windows PowerShell：

```powershell
docker build -t douyin-loaders .

docker run --rm `
  -v "${PWD}/Downloaded:/app/Downloaded" `
  -v "${PWD}/config.yml:/app/config.yml:ro" `
  douyin-loaders -c config.yml
```

容器内没有 `config.yml` 时，也可以直接用 `-u` 传入链接。需要合并格式时，请确认容器或宿主机环境中的 `ffmpeg` 可用。

## 常见问题

### Cookie 无效或已过期

现象包括登录限制、403、提示 Cookie 可能无效，或 YouTube 要求登录。处理方式：

- 确认 `ytdlp.cookies_mode` 与 `cookies_file` / `cookies_browser` 匹配。
- 重新导出 Netscape 格式的 `cookies.txt`，或关闭浏览器后改用 `file` 模式。
- 确认系统时间准确，Cookie 没有被其他程序清理。
- 不要把 Cookie 文件或包含 Cookie 的配置提交到仓库。

### 为什么抖音链接不可用

CLI 没有抖音请求签名，也不会启动真实浏览器会话，因此抖音 Web 接口无法访问。为避免给出误导性的失败结果，程序会直接拒绝抖音链接并提示使用桌面客户端。`--hot-board` 与 `--search` 同样依赖这些接口，所以在 CLI 中不可用。

### 提示缺少 ffmpeg

视频与音频合并、部分格式重封装需要 `ffmpeg`。安装后确认：

```bash
ffmpeg -version
```

### 提示 `Requested format is not available`

通常是缺少 JavaScript 运行时，或 yt-dlp 版本过旧。安装 Node.js 或 Deno，并升级依赖：

```bash
pip install -U yt-dlp yt-dlp-ejs
```

### 下载文件在哪里

默认保存在 `./Downloaded/`。下载历史默认写入 `dy_downloader.db`，可通过 `database` 与 `database_path` 调整。

## 开发与测试

```bash
pip install -e ".[dev,server,browser]"
python -m pytest tests/
ruff check .
```

## 社区

想讨论或反馈可以扫码加入圈子：

<a href="https://qm.qq.com/q/3El9RpQlYk"><img src="img/community-qr.png" alt="流量池交流群二维码" width="200" /></a>

## 许可证

Based on jiji262/douyin-downloader (MIT)。原始版权声明已保留。

MIT License。本项目的版权声明为：

```text
Copyright (c) 2026 jiji262
Copyright (c) 2026 ystwo1314
```

完整文本见 [LICENSE](LICENSE)。

## 第三方组件

| 组件 | 用途 | 许可证 |
| --- | --- | --- |
| yt-dlp | 站点解析与下载 | Unlicense |
| yt-dlp-ejs | YouTube 签名与 n-challenge 处理 | Unlicense AND MIT AND ISC |
| aiohttp | 异步 HTTP 客户端 | Apache-2.0 |
| httpx | HTTP 客户端 | BSD-3-Clause |
| aiofiles | 异步文件读写 | Apache-2.0 |
| aiosqlite | 异步 SQLite | MIT |
| rich | 终端输出与进度显示 | MIT |
| PyYAML | YAML 配置解析 | MIT |
| python-dateutil | 日期时间解析 | Apache-2.0 OR BSD-3-Clause |
| Playwright（可选） | 浏览器 Cookie 读取 | Apache-2.0 |
| FastAPI（可选） | REST API | MIT |
| uvicorn（可选） | ASGI 服务器 | BSD-3-Clause |
| pydantic（可选） | 请求与响应模型 | MIT |
| pytest（开发） | 测试框架 | MIT |
| pytest-asyncio（开发） | 异步测试支持 | Apache-2.0 |
| ruff（开发） | 代码检查 | MIT |
| hypothesis（开发） | 属性测试 | MPL-2.0 |
| FFmpeg（系统依赖，不随仓库分发） | 媒体合并与重封装 | 取决于具体构建，通常为 LGPL 或 GPL |

各组件以其上游许可证为准。

## 合规说明

请只下载你拥有、已获得许可，或适用法律允许保存的内容。不要将本工具用于重新上传、再分发，或规避技术保护措施。平台接口和站点规则可能变化，部分功能可能随时不可用。

侵权投诉：`ystwo1314@163.com`。
