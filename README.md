# fnOS 视频字幕流水线（Web 管理端）

给飞牛 NAS 用的视频字幕自动化服务：

```text
115 下载目录 / 其他下载目录
  -> 检测视频下载完成
  -> ffmpeg 抽取 16k 单声道音频
  -> 调用 OpenAI 兼容 ASR 接口
  -> 调用 OpenAI 兼容大模型接口翻译
  -> 输出双语 SRT + 目标语言 SRT
  -> 校验字幕后删除原视频（可关闭）
```

本机不下载 Whisper 模型、不安装 CUDA、不调用本地 GPU。语音识别和翻译在云端或你自己的本地网关上完成；NAS 只负责下载、ffmpeg 抽音频、上传和写文件。

自带 Web 管理端，可在外网通过 HTTPS 反代登录后：

- 修改 ASR / LLM 地址、模型和 API Key
- ASR 可选 OpenAI 兼容（Groq/OpenAI/本地 Whisper 网关）或阿里云百炼 Filetrans
- 主翻译模型拒绝某批字幕时，可自动切换到备用翻译 API/模型
- 字幕输出可选“双语 + 纯译文 / 仅纯译文 / 仅双语”
- LLM 断句重排、可选校正原文
- 当前文件转写时预取下一集音频
- 浏览飞牛 NAS 上挂载的 115 目录，选择文件复制到监听目录后自动处理
- 测试 LLM / ASR 连通性
- 手动选择监听目录、输出目录和要处理的视频文件
- 暂停 / 继续 / 立即扫描
- 查看任务队列、处理阶段、运行日志和监听文件
- 开关“成功后删除源视频”

## 输出示例

输入：

```text
/watch/电影/Example.Movie.2026.mkv
```

输出：

```text
/output/电影/Example.Movie.2026.bilingual.srt
/output/电影/Example.Movie.2026.zh.srt
```

双语字幕默认：

```text
中文翻译
Original subtitle
```

可通过 `BILINGUAL_ORDER=source_first` 改成原文在上。

## 本地测试

项目自带单元测试、Web 端到端测试和真实 HTTP 冒烟测试所需逻辑。当前环境已经跑通：

```bash
python -m unittest discover -s tests -v
```

覆盖内容：

- ffmpeg 抽音频、ASR 分片、翻译、双语 SRT
- 成功后才删源
- 翻译失败保留源文件
- 登录、CSRF、设置保存、API Key 不回显
- Web 任务队列真实处理视频并删除源文件

本地不开 Docker 时，需要先安装依赖并设置环境变量：

```bash
python -m pip install -r requirements.txt
```

PowerShell 示例：

```powershell
$env:WATCH_DIR=".\data\in"
$env:OUTPUT_DIR=".\data\out"
$env:STATE_DIR=".\data\state"
$env:ASR_BASE_URL="http://127.0.0.1:3000/v1"
$env:ASR_MODEL="whisper-1"
$env:LLM_BASE_URL="http://127.0.0.1:3000/v1"
$env:LLM_MODEL="deepseek-chat"
$env:WEB_USERNAME="admin"
$env:WEB_PASSWORD="change-this-password"
$env:WEB_SECRET_KEY="change-this-to-a-long-random-string"
python -m subtitle_pipeline --web --host 127.0.0.1 --port 8787
```

然后访问 `http://127.0.0.1:8787`。本地调试建议 `DELETE_SOURCE=false`。

项目还带了一个 Windows 本机演示脚本：

```powershell
.\local-start.ps1
```

它会启动一个返回固定假字幕的 mock 网关、生成 4 秒演示视频，并启动 Web 管理端。登录密码是 `fnos-local-2026`，停止用：

```powershell
.\local-stop.ps1
```

演示只用于看流程；接真实网关时在设置页改 ASR / LLM 地址和 Key。

## 飞牛 NAS 部署

### 1. 放项目

把整个 `fnos-subtitle-pipeline` 目录放到 NAS，例如：

```text
/vol1/1000/docker/fnos-subtitle-pipeline
```

在飞牛 Docker 的 Compose 页面导入 `docker-compose.yml`，或者 SSH：

```bash
cd /vol1/1000/docker/fnos-subtitle-pipeline
cp .env.example .env
```

### 2. 改 `.env`

下载/输出目录：

```dotenv
HOST_DOWNLOAD_DIR=/vol1/1000/115download
HOST_OUTPUT_DIR=/vol1/1000/subtitles
HOST_STATE_DIR=/vol1/1000/docker/fnos-subtitle-pipeline/state
```

Web 管理端：

```dotenv
# 127.0.0.1 只给本机反向代理访问；局域网直连改成 0.0.0.0
WEB_BIND_IP=127.0.0.1
WEB_PORT=8787
WEB_USERNAME=admin
WEB_PASSWORD=换成一个强密码
WEB_SECRET_KEY=换成一串足够长的随机字符
WEB_COOKIE_SECURE=false
```

API 网关：

```dotenv
ASR_BASE_URL=http://host.docker.internal:3000/v1
ASR_API_KEY=你的网关Key
ASR_MODEL=whisper-1

LLM_BASE_URL=http://host.docker.internal:3000/v1
LLM_API_KEY=你的网关Key
LLM_MODEL=deepseek-chat

DELETE_SOURCE=false
```

第一次部署先 `DELETE_SOURCE=false`，在 Web 端确认 SRT 正常后再打开删源。

### 3. 启动

```bash
docker compose up -d --build
docker compose logs -f
```

容器默认启动 Web 管理端，监听容器内 `8787`。宿主机端口由 `WEB_PORT` 决定，容器内端口固定为 `8787`。

### 4. 访问

- 局域网直连：`WEB_BIND_IP=0.0.0.0`，访问 `http://NAS_IP:8787`
- 只走反向代理：保持 `WEB_BIND_IP=127.0.0.1`，反代到 `http://127.0.0.1:8787`
- 外网：**必须** HTTPS 反向代理或 VPN，`WEB_COOKIE_SECURE=true`

不要把 `8787` 直接映射到公网。更稳的做法是 Tailscale / WireGuard，或者 Caddy/Nginx + HTTPS + 访问控制。

### 5. 让 115 下载到监听目录

把 115 客户端或浏览器的下载目录设为 `HOST_DOWNLOAD_DIR`，或者下载完成后移动进去。

本工具**不负责生成或解析 115 直链**。115 直链通常有时效，并可能绑定登录态、User-Agent 或 IP，直接交给云端 ASR 拉取通常不可行；正确做法是先下载到 NAS，再由本服务抽音频上传。

## Web 管理端

| 页面 | 内容 |
| --- | --- |
| `/` | 队列、成功/失败统计、当前阶段、监听文件、日志 |
| `/settings` | 目录、ASR、LLM、字幕、删源、扫描策略 |
| `/healthz` | 无认证健康检查，给 Docker 用 |

设置页的“监听目录”和“输出目录”可以直接输入，也可以点“浏览”使用服务端目录选择器。监听目录必须是已存在目录；输出目录不存在会自动创建。保存后当前任务会完成，随后工作线程切换到新目录。

仪表盘的“选择文件”只能选当前监听目录内的视频。要处理其他目录的视频，先把监听目录切换过去。

Docker 里看到的是容器文件系统，不是 NAS 宿主机全盘。要选择其他宿主机目录，先在 `docker-compose.yml` 里增加 volume 挂载，再在 Web 目录浏览器里选择容器内路径。目录浏览范围由 `FS_BROWSE_ROOTS` 控制，默认 `/`。

设置会写入 `STATE_DIR/web-settings.json`，权限为 `0600`。任务历史写入 `STATE_DIR/web-jobs.json`，最多保留 200 条。

API Key 不会在页面回显：

- 输入框留空 = 保持原 Key
- 勾选“清除已保存的 Key” = 清空
- 页面只显示“Key 已设置 / 未设置”

“测试 ASR”会用 1 秒静音 WAV 请求网关，主要验证地址、Key、模型是否能连通。某些 ASR 服务会拒绝静音或返回空结果，这不代表真实视频不可用；最终以样片任务为准。

## 本地网关要求

ASR 和 LLM 都按 OpenAI 兼容接口调用：

```text
POST {ASR_BASE_URL}/audio/transcriptions
POST {LLM_BASE_URL}/chat/completions
```

ASR 请求使用：

```text
model=ASR_MODEL
response_format=verbose_json
```

并优先读取 `segments[].start/end/text`。如果网关不支持 `verbose_json`，会自动尝试 `response_format=srt`。

推荐 `whisper-1` 或明确支持 `verbose_json` 时间戳的 Whisper 兼容模型。只返回整段文本、不返回时间戳的模型无法生成合格 SRT。

网关地址：

- 网关跑在 NAS 宿主机：`http://host.docker.internal:3000/v1`
- 网关是同一 Docker 网络里的容器：`http://网关容器名:3000/v1`
- 网关只监听 `127.0.0.1`：容器访问不到，需要监听 `0.0.0.0` 或 NAS 局域网 IP
- ASR 可以直接指到云端 OpenAI 兼容服务，例如 Groq/OpenAI；LLM 再指回本地网关

## 阿里云百炼 Filetrans

ASR 服务商选**阿里云百炼 Filetrans**，或者直接配置：

```dotenv
ASR_PROVIDER=aliyun
ASR_BASE_URL=https://dashscope.aliyuncs.com/api/v1
ASR_MODEL=qwen-audio-3.1-asr-flash-filetrans
ASR_API_KEY=你的 DashScope API Key
ALIYUN_UPLOAD_BASE_URL=https://dashscope.aliyuncs.com/api/v1
ALIYUN_POLL_TIMEOUT=1800
ALIYUN_POLL_INTERVAL=3
```

适配器流程：

1. 用百炼临时文件上传接口上传音频，得到 `oss://` 临时地址
2. 提交 `qwen-audio-3.1-asr-flash-filetrans` 异步任务
3. 轮询任务，下载转写 JSON
4. 读取 `sentences[].begin_time/end_time/text` 生成 SRT

临时上传接口适合低并发使用，单文件上限 1GB、有效期 48 小时。官方不建议高并发生产使用；高并发时建议改成 OSS 固定 Bucket 上传。当前适配器按 20 分钟音频切片逐段提交。

如果使用新加坡区域，把 `ALIYUN_UPLOAD_BASE_URL` 改成：

```text
https://dashscope-intl.aliyuncs.com/api/v1
```

ASR Base URL 也要使用对应区域的 DashScope 地址。

## 备用翻译模型

主翻译模型遇到内容审核拒绝时，只对被拒绝的那一批字幕切换备用模型，其他批次继续用主模型。

```dotenv
LLM_FALLBACK_ENABLED=true
LLM_FALLBACK_BASE_URL=http://host.docker.internal:3000/v1
LLM_FALLBACK_API_KEY=
LLM_FALLBACK_MODEL=group/gemini
```

- 备用 Base URL 留空时使用主 LLM 地址
- 备用 API Key 留空时复用主 LLM Key
- 只有识别为“内容审核 / 拒绝翻译”时才切换；普通 JSON 格式错误仍按主模型重试
- 切换会写入日志，后续批次继续使用主模型

## LLM 断句与校正

设置页可开启：

- `LLM 断句重排`：只处理超过 `RESEGMENT_MAX_CHARS` 的长句，让模型拆成更适合屏幕阅读的短句
- `同时校正原文`：断句时顺带修正 ASR 错字、标点和人名

断句结果按字符比例分配原句时间范围；模型拒绝或失败时保留原始 ASR 句子，不会丢字幕。

## 预取下一集

`PREFETCH_NEXT=true` 时，当前视频抽出音频后，后台会同时抽取队列中下一集的音频。下一集进入 ASR 时优先使用预取结果。缓存放在 `STATE_DIR/prefetch`，24 小时后自动清理。

## ASR 缓存

`ASR_CACHE_ENABLED=true` 时，ASR 成功后会立即把合并后的字幕 cue 写入 `STATE_DIR/asr-cache`。

- 翻译失败后重试，直接复用 ASR 结果，不再调用阿里云或 Groq
- 源文件大小、修改时间、ASR 服务商、模型、语言、切片参数任一变化，会重新识别
- 默认保留 7 天，可通过 `ASR_CACHE_KEEP_DAYS` 调整

## 网盘文件（飞牛远程挂载）

115、阿里云盘、夸克等网盘的登录、鉴权、下载和缓存由飞牛 NAS 负责。本工具只做两件事：

1. 浏览 NAS 远程挂载到文件系统的网盘目录
2. 把选中的视频复制到 `WATCH_DIR`，之后自动进入“转写 → 翻译 → 生成字幕 → 删除本地视频”

在设置页填写：

```dotenv
# 飞牛“远程挂载”的父目录，挂到容器的 /cloud（只读）
HOST_CLOUD_MOUNT_DIR=/vol1/1000/远程挂载
CLOUD_MOUNT_ROOT=/cloud
```

`HOST_CLOUD_MOUNT_DIR` 必须包含你要访问的网盘挂载；Docker 只会看到这个目录，不会自动看到飞牛文件管理器里的所有远程挂载。

然后打开顶部“网盘文件”页面，选择目录和文件，点“下载并处理选中文件”。

注意：

- `CLOUD_MOUNT_ROOT` 必须是 Docker 容器内可见的挂载路径，通常保持 `/cloud`
- 工具不接触 115 Cookie、Token 或直链
- 复制由 NAS 的 115 挂载层执行，因此下载速度、缓存和 Range 策略由 NAS 决定
- 删源只会删除 `WATCH_DIR` 里的本地副本，不会删除网盘云端文件

## 关键配置

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `WEB_BIND_IP` | `127.0.0.1` | 宿主机监听地址；局域网直连改 `0.0.0.0` |
| `WEB_PORT` | `8787` | 宿主机端口；容器内固定 `8787` |
| `WEB_USERNAME` | `admin` | Web 登录用户名 |
| `WEB_PASSWORD` | 空 | 必填，否则 Web 拒绝启动 |
| `WEB_SECRET_KEY` | 空 | 建议固定填写，否则重启后会话失效 |
| `WEB_COOKIE_SECURE` | `false` | HTTPS 下必须设 `true` |
| `FS_BROWSE_ROOTS` | `/` | 目录浏览器可见的根路径，逗号分隔 |
| `ASR_PROVIDER` | `openai` | `openai` 或 `aliyun` |
| `ASR_CHUNK_SECONDS` | `1200` | 长音频切片秒数 |
| `ASR_MAX_CHUNK_MB` | `24` | 单切片上限，给 25MB 接口留余量 |
| `AUDIO_BITRATE_KBPS` | `64` | 抽音频码率 |
| `ALIYUN_UPLOAD_BASE_URL` | 北京 DashScope | 阿里云临时上传接口地址 |
| `ALIYUN_POLL_TIMEOUT` | `1800` | 阿里云任务最长等待秒数 |
| `ALIYUN_POLL_INTERVAL` | `3` | 阿里云任务轮询间隔 |
| `LLM_FALLBACK_ENABLED` | `true` | 是否启用内容审核拒绝时的备用模型 |
| `LLM_FALLBACK_BASE_URL` | 主 LLM 地址 | 备用 OpenAI 兼容地址 |
| `LLM_FALLBACK_MODEL` | 空 | 备用模型名，例如 `group/gemini` |
| `LLM_RESEGMENT` | `false` | 是否启用 LLM 断句重排 |
| `LLM_CORRECT_SOURCE` | `false` | 断句时是否同时校正原文 |
| `RESEGMENT_MAX_CHARS` | `80` | 超过该长度的 cue 才重排 |
| `PREFETCH_NEXT` | `true` | 是否预取下一集音频 |
| `ASR_CACHE_ENABLED` | `true` | 翻译失败重试时复用 ASR 结果 |
| `ASR_CACHE_KEEP_DAYS` | `7` | ASR 缓存保留天数 |
| `HOST_CLOUD_MOUNT_DIR` | `./data/cloud` | 宿主机远程挂载父目录，映射到容器 `/cloud` |
| `CLOUD_MOUNT_ROOT` | 空 | 容器内网盘挂载目录，Docker 示例为 `/cloud` |
| `OUTPUT_MODE` | `both` | `both`、`target_only`（仅译文）或 `bilingual` |
| `STABLE_SECONDS` | `120` | 文件稳定多久才处理 |
| `DELETE_SOURCE` | `false` | 成功写出并校验字幕后删除源视频 |
| `DELETE_MODE` | `delete` | `delete` 真删除；`trash` 移到 `.trash` |
| `PROCESS_EXISTING` | `true` | 启动时是否处理已有视频 |
| `FAILED_RETRY_SECONDS` | `3600` | 失败后多久重试 |
| `OUTPUT_TARGET_ONLY` | `true` | 是否额外输出纯译文 SRT |

目录也可以在 Web 设置页里改，不必每次改 `.env`。`.env` 里的 `HOST_DOWNLOAD_DIR` / `HOST_OUTPUT_DIR` 决定容器启动时挂载哪些宿主机目录。

## 安全与失败处理

- 只有双语 SRT 和纯译文 SRT 都通过解析校验后，才会删除源视频。
- ASR、翻译、写文件任何一步失败，源视频都会保留。
- 只删除 `WATCH_DIR` 内、扩展名属于 `VIDEO_EXTENSIONS` 的文件。
- Web 端有登录、CSRF、安全响应头和登录失败限速；但仍是单管理员模式，没有 2FA。
- 目录浏览器拥有管理员级文件系统可见性，务必使用强密码；外网必须 HTTPS 或 VPN，并通过 `FS_BROWSE_ROOTS` 限制可见根目录。
- API Key 在 `.env` 和 `STATE_DIR/web-settings.json` 中，都是服务端文件，请限制 NAS 文件权限。
- 处理中的临时文件在 `STATE_DIR/work`，成功后自动清理；`KEEP_WORKDIR=true` 可保留排查。
- 任务默认串行处理，避免低功耗 NAS 同时跑多个 ffmpeg/API 任务。

## 反向代理示例

Nginx：

```nginx
location / {
    proxy_pass http://127.0.0.1:8787;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
}
```

启用 HTTPS 后：

```dotenv
WEB_COOKIE_SECURE=true
```

## 手动测试

只处理一个文件：

```bash
docker compose run --rm subtitle-pipeline --file /watch/test.mp4
```

扫描一次已有文件：

```bash
docker compose run --rm subtitle-pipeline --once
```

检查配置：

```bash
docker compose run --rm subtitle-pipeline --check
```

查看 Web 健康检查：

```bash
curl http://127.0.0.1:8787/healthz
```

## 常见问题

**Web 打不开**

检查 `WEB_BIND_IP`、`WEB_PORT` 和防火墙。`WEB_BIND_IP=127.0.0.1` 时只能通过同机反向代理访问。

**登录后马上掉线**

`WEB_SECRET_KEY` 为空时每次重启都会重新生成，导致会话失效。填一个固定长字符串。

**HTTPS 下无法登录**

`WEB_COOKIE_SECURE=true` 只在 HTTPS 下有效；如果反代没传 `X-Forwarded-Proto`，请检查反代配置。

**ASR 报 413 / 文件太大**

降低 `ASR_MAX_CHUNK_MB` 或 `ASR_CHUNK_SECONDS`，例如 `20` 和 `900`。

**翻译很慢或 JSON 解析失败**

换指令遵循更好的模型，或把 `TRANSLATION_BATCH_CHARS` 降到 `1500`。默认启用 JSON mode，不支持时会自动重试普通模式。

如果错误提示里出现“内容审核 / 敏感内容 / 无法响应”，说明是该批字幕触发了模型的安全限制，不是 JSON 格式 bug。需要换一个允许该类内容的模型或服务商；单纯重试或调小批次不会解决。

**视频没有音轨**

任务会失败并保留源文件，日志里会有 ffmpeg 的 `Stream map '0:a:0' matches no streams` 提示。

**NAS 性能弱**

本服务不跑 AI 模型，CPU 主要用于 ffmpeg 抽音频和切片。可以把 `AUDIO_BITRATE_KBPS` 降到 `48`；任务默认串行。
