# TOS 7 包规范与模板（BestNav 双架构）

> 以当前 `deploy/terramaster/bestnav/` 与 `bestnav-arm64/` 为基线；平台规则摘要来自官方 Agent API 文档与 2026-12 实测。

## 1. 目录与文件命名

```
deploy/terramaster/
├── bestnav/                     # x86_64 包源目录
│   ├── config.ini               # 纯 JSON；app id = bestnav
│   ├── bestnav.lang             # 26 语言段；文件名 = <id>.lang
│   ├── bestnav.svg              # 透明背景图标；文件名 = <id>.svg；config.icon = /images/icons/bestnav.svg
│   ├── docker-compose.yml
│   ├── README.md                # GitHub 仓库展示用，不进 tar.gz
│   ├── bestnav.tar.gz           # 上传 GitHub Release 的包（根目录恰好 4 文件）
│   └── bestnav.tar.gz.sha256
├── bestnav-arm64/               # aarch64 包源目录
│   ├── config.ini               # app id = bestnav-arm64；icon = /images/icons/bestnav-arm64.svg
│   ├── bestnav-arm64.lang
│   ├── bestnav-arm64.svg
│   ├── docker-compose.yml       # 服务/容器名 = bestnav-arm64；compose_project = bestnav-arm64
│   ├── bestnav-arm64_aarch64.tar.gz
│   └── bestnav-arm64_aarch64.tar.gz.sha256
└── build/                       # arm64 交叉编译/镜像构建辅助 Dockerfile 与脚本（历史用）
```

硬规则：
- **一个 tar.gz 根目录恰好 4 个常规文件**：`config.ini`、`<app_id>.lang`、`<app_id>.svg`、`docker-compose.yml`；不要目录前缀、不要 README、不要 `.DS_Store`。
- `<app_id>` 必须与 `config.ini.id`、平台应用条目 `app_id` 完全一致。
- 平台包限制：整包 ≤ 2 GiB、成员 ≤ 2 GiB，读取的 3 个文本文件各 ≤ 1 MiB。
- 文本统一 UTF-8 无 BOM、LF；Windows `core.autocrlf=true` 会让工作区 `.lang` / compose 变成 CRLF（当前仓库 `deploy/terramaster` 未在 `.gitattributes` 白名单，实测 2.5.0 包内 `.lang` 186 行、compose 50 行带 CRLF，平台自动校验仍通过）。下一版建议在仓库 `.gitattributes` 精确加白名单（只加 `.ini/.lang/.yml/.svg/.sha256` 文本，勿碰 tar.gz/sha 二进制以外的文件）并在打包前 `sed -i 's/\r$//'` 归一化。

## 2. config.ini 字段

官方必填 10 项：`id`、`icon`、`publisher`、`exec`（布尔）、`version`、`low_version`、`category`（非空字符串数组）、`platform`、`application_type`、`user`。

| 字段 | 当前值 / 规则 |
|---|---|
| `id` | `bestnav` / `bestnav-arm64`；与平台 app_id 一致 |
| `icon` | `/images/icons/bestnav.svg` 或 `/images/icons/bestnav-arm64.svg`，与包内 SVG 文件名一致 |
| `publisher` | `鲸鱼信息技术工作室`（与开发者平台主体一致） |
| `path` | `http://${ip}:10788`；不要硬编码 IP/域名 |
| `exec` | `true` |
| `open_path` | `true`；**不要同时放 `type` 字段** |
| `resize` / `maxmin` | `true` / `true` |
| `width` / `height` | `0`（交给应用自适应） |
| `version` | 如 `2.5.0`；平台读这里决定版本号，与 Release tag 无关 |
| `beta` | `false` |
| `low_version` | `TOS7.0` |
| `category` | `["Utilities"]` |
| `depend` | `["DockerEngine"]` |
| `relation` | **`["docker","DockerEngine"]`（C25，缺了安装失败）** |
| `platform` | `x86_64` 或 `aarch64`（每个 App 条目固定一个） |
| `official` | `https://nav.bestu.top` |
| `application_type` | `docker` |
| `compose_project` | 与 app id 相同（`bestnav` / `bestnav-arm64`） |
| `user` | `bestnav`（非 root） |
| `allow_open_in_mobile` | `false` |

当前完整示例（x86_64）：

```json
{
  "id": "bestnav",
  "icon": "/images/icons/bestnav.svg",
  "publisher": "鲸鱼信息技术工作室",
  "path": "http://${ip}:10788",
  "exec": true,
  "open_path": true,
  "resize": true,
  "maxmin": true,
  "width": 0,
  "height": 0,
  "help": "https://nav.bestu.top/docs/install",
  "version": "2.5.0",
  "beta": false,
  "low_version": "TOS7.0",
  "category": ["Utilities"],
  "depend": ["DockerEngine"],
  "relation": ["docker", "DockerEngine"],
  "platform": "x86_64",
  "official": "https://nav.bestu.top",
  "application_type": "docker",
  "system_id": "",
  "package": "",
  "compose_project": "bestnav",
  "user": "bestnav",
  "allow_open_in_mobile": false
}
```

arm64 差异：`id` / `icon` / `compose_project` 全部带 `-arm64`，`platform` 改 `aarch64`。

## 3. `<id>.lang`

- 格式：`[zh-cn]` 等节 + `key = "value"`；26 段：`zh-cn`, `zh-hk`, `en-us`, `ko-kr`, `ja-jp`, `de-de`, `fr-fr`, `it-it`, `es-es`, `hu-hu`, `pl-pl`, `tr-tr`, `ru-ru`, `pt-pt`, `cs-cz`, `da-dk`, `nl-nl`, `nb-no`, `sv-se`, `el-gr`, `ro-ro`, `th-th`, `vi-vn`, `id-id`, `ar-sa`, `he-il`。
- TOS 7.0 强制 14 段：`zh-cn`, `zh-hk`, `en-us`, `fr-fr`, `de-de`, `it-it`, `es-es`, `hu-hu`, `ja-jp`, `ko-kr`, `pl-pl`, `ru-ru`, `tr-tr`, `pt-pt`；每段 `name` / `auth` / `descript` 非空；`release_note` 可选；建议带 `important`。
- TOS 7.1+ 读取全部 26 段，未翻译段可先用英文填充。
- UTF-8 无 BOM、LF。BOM 会被审核视为格式问题。
- **C9 口径**：TOS 合规版不可用的功能（硬件 SMART、Docker 容器管理、宿主网络流量统计）不能写进 `descript` 承诺；`important` 可如实写「硬件 SMART 监控与 Docker 容器管理在本版本不可用」。Pro 可写「支持 Pro 授权激活」，但要注明受限功能 Pro 亦不解锁。
- **C8 口径**：授权校验（`license.bestu.top` 上报设备指纹）、热榜（微博/抖音/百度/头条）、网站图标回退（favicon.im / DuckDuckGo / gstatic / favicon.cccyun.cc / icon.horse）、用户触发的 IP 查询 API 应在应用内披露；`important` 字段可放披露摘要。
- **C2 口径**：第三方图标/依赖许可证与商标声明应在 notices 中注明，不放进 `descript` 主体。

## 4. `<id>.svg` 图标

硬阈值（Agent API / 审核）：
- 合法 XML，单个 `<svg>`；≤ 50 KB；**开始标签 ≤ 50 个**（历史 53 个 → `icon_validation_failed`）；必须具备 `viewBox`。
- 禁止：`script`、`foreignObject`、`iframe`、`object`、`embed`、任何 `on*` 属性、`DOCTYPE`/`ENTITY`、非法处理指令。
- `href` / `xlink:href` 禁止 `javascript:` / `vbscript:` / `file:` / `ftp:` / `about:` / `blob:`；`data:` 明确允许。
- **G7：必须透明背景**。现状：项目正式图标源为 `fpk-project/best-nav/app/dist/favicon.svg`（米白立体 BN + 不透明绿底）；不能直接用原图，也不要用自绘玻璃/简洁图标。做法：把绿底去掉，保留 BN 造型（当前实现是内嵌透明 PNG 的 `<image href="data:image/png;base64,...">`，10,898 B、2 个开始标签、PNG colorType=6 含 alpha）；或 SVG path 透明底导出。两架构包 SVG 字节必须一致但文件名分别 `<id>.svg`，`config.ini.icon` 指向对应文件名。
- G7 验证：在白色/黑色背景下渲染看四角（alpha=0）；`validate-tos-pkg.cjs` 仅能对 data:image/png 做 colorType 检查，不能证明所有像素透明，仍需目检或 Playwright 截图。
- 注意：透明后白色 BN 在白底可能看不清，平台要求与可读性冲突时需让用户拍板（可选：保留 BN 造型 + 增加描边/绿色 BN，或浅色底但不透明会再次违反 G7）。

## 5. docker-compose.yml 合规基线

x86_64（`deploy/terramaster/bestnav/docker-compose.yml`）核心片段：

```yaml
version: "3.8"
services:
  bestnav:
    image: winchtester/bestnav:<VERSION>    # Docker Hub 公开多架构镜像，锁版本，禁 :latest
    container_name: bestnav
    hostname: bestnav
    restart: unless-stopped
    cap_drop:
      - ALL
    security_opt:
      - no-new-privileges:true
    user: "1000:1000"
    ports:
      - "10788:3000"
    volumes:
      - /Volume1/DockerAppData/bestnav/data:/app/data
    environment:
      - TZ=Asia/Shanghai
      - NODE_ENV=production
      - PORT=3000
      - DATA_DIR=/app/data
      - DIST_DIR=/app/web/dist
      - BESTNAV_HOST_PLATFORM=terramaster   # 2026-12-23 起源码已加；改了 compose 必须重打包
      - GOMEMLIMIT=100MiB
      - GOGC=30
    healthcheck:
      test: ["CMD-SHELL", "curl -fsS http://127.0.0.1:$${PORT:-3000}/api/health || exit 1"]
      interval: 60s
      timeout: 5s
      retries: 3
      start_period: 15s
x-app-meta:
  web:
    port: 10788
    protocol: http
```

arm64 差异：service/container/hostname = `bestnav-arm64`，数据卷写 `./data:/app/data`（TOS 解析到 `/Volume<N>/DockerAppData/bestnav-arm64/data`）；镜像仍是同一 tag `winchtester/bestnav:<VERSION>`（Docker Hub 多架构 manifest 自动选 arm64 层）。

合规硬约束（TOS 审核会标记）：
- 禁 `privileged: true`、`network_mode: host`、`pid/ipc/uts: host`、root 用户。
- **禁挂载 `/proc`、`/sys`、`/dev/sd*` 等宿主磁盘、`docker.sock`**（因此 SMART 与容器管理在 TOS 版本不可用；不要为了功能去加回这些挂载）。
- 必须有 `cap_drop: [ALL]`、`security_opt: no-new-privileges:true`、非 root `user`、`healthcheck`、`/app/data` 持久化卷。
- 宿主端口在 8000–19999（当前 10788），避开系统保留端口（22/80/443/445/3306/5050/5432/6379/8181/8443）；`config.ini.path` 与 `x-app-meta.web.port` 必须与宿主端口一致。
- 镜像必须公开可匿名拉取：**Docker Hub `winchtester/bestnav:<VERSION>` 是默认选择**；私有仓库/需鉴权源会被拒。GHCR `ghcr.io/860016/bestnav:*` 默认 private（匿名 401）且 GitHub 无 API 改 visibility，不要用；若未来切 GHCR 必须先网页改 Public 并验证匿名 pull 成功。

## 6. 打包与校验命令

在源文件已按上表改好、且与镜像版本对齐后执行：

```bash
# x86_64
cd deploy/terramaster/bestnav
sed -i 's/\r$//' config.ini bestnav.lang docker-compose.yml bestnav.svg
tar -czf bestnav.tar.gz config.ini bestnav.lang bestnav.svg docker-compose.yml
sha256sum bestnav.tar.gz > bestnav.tar.gz.sha256

# aarch64
cd ../bestnav-arm64
sed -i 's/\r$//' config.ini bestnav-arm64.lang docker-compose.yml bestnav-arm64.svg
tar -czf bestnav-arm64_aarch64.tar.gz config.ini bestnav-arm64.lang bestnav-arm64.svg docker-compose.yml
sha256sum bestnav-arm64_aarch64.tar.gz > bestnav-arm64_aarch64.tar.gz.sha256

# 本地门禁（两包都要过；warning 里的 C9 文案/CRLF/HOST_PLATFORM 应在下一版处理）
node ../../../skills/terramaster-tos-release/scripts/validate-tos-pkg.cjs bestnav.tar.gz
node ../../../skills/terramaster-tos-release/scripts/validate-tos-pkg.cjs ../bestnav-arm64/bestnav-arm64_aarch64.tar.gz

# 确认源目录与 tar 内一致（防止改了源没重打）
diff <(tar -xOzf bestnav.tar.gz config.ini) config.ini
diff <(tar -xOzf bestnav.tar.gz docker-compose.yml) docker-compose.yml
```

本地运行实测：
- x86：`bash deploy/terramaster/test-docker.sh`（注意脚本按 x86 路径硬编码，验证：容器启动 → healthy → WebUI 200 → `/api/health` → tar 4 文件 + sha256）。
- arm64：x86 机上 QEMU `DOCKER_DEFAULT_PLATFORM=linux/arm64` 或参考上架指南 §13.2；需验证 `BestNav Pro v2.5.0` 日志、`uname -m=aarch64`、`/api/health`、数据卷持久化。
- TOS 专有不可本地代验：`x-app-meta` 打开按钮、`/Volume1` 卷路径在真机的行为。

官方 §13.2 验收 10 步（两架构都要跑）：DockerEngine 可用 → `docker compose config -q` → `up -d` → `docker ps` → `docker logs` 见 `BestNav Pro v<version>` → `docker stats` → `curl :10788/` 200 + `/api/health` JSON → `down`/`up -d` 重启与数据持久化 → `docker inspect` healthy → `down -v` 清理。
