# 铁威马 TOS 7 审核拒因与整改手册

> 基线：2026-12 审核反馈（x86_64 报告 7 项 + aarch64 报告 C25/安装失败）。
> 结论分档：**必修（阻断）** C25 / F1 / G7；**不阻断但必须后续版本处理** C2 / C8 / C9 / T1（报告原文 "in a future version"）。

## 1. 快速索引

| 项 | 问题 | 是否阻断 | 修复落点 | 当前状态（2026-12-24） |
|---|---|---|---|---|
| C25 | `config.ini` 缺 `relation` → TOS 不安装依赖 | 是 | 两包 `config.ini`：`"relation":["docker","DockerEngine"]`、`depend:["DockerEngine"]` | 已修并重提 |
| F1 | 安装失败（C25 的连带表现） | 是 | 随 C25 修复 | 已修 |
| G7 | 图标必须透明背景 SVG | 是 | `deploy/terramaster/*/<id>.svg` | 已改透明 BN 图标并重提 |
| C2 | 知识产权/许可证合规 | 否 | 第三方 notices、署名、依赖许可、商标声明、应用内页面 | **未落地**（方案已写：`docs/上架审核-四项非阻断问题整改方案-2026-12-18.md`） |
| C8 | 第三方 API 披露 | 否 | 披露文档 + 语言包 `important` + 应用内页 + 关闭开关 | 未落地 |
| C9 | 描述与实际功能不一致 | 否 | 仅 TOS 两包 `.lang` 26 段 `descript`/`important` | 未落地 |
| T1 | CVE 高危/严重 | 否 | 用当前源码重编多架构镜像 + Debian apt upgrade + Trivy 复扫 | 未落地（仅有 Trivy 基线 `docs/trivy-report-2.5.0-2026-12-18.json`） |

## 2. 阻断项复盘

### C25 + F1：relation 缺失

- 现象：aarch64 审核 On Hold，核心为 C25 —— Docker 应用必须在 `config.ini.relation` 同时声明 `docker` 与 `DockerEngine`；`depend:["DockerEngine"]` **不能替代** `relation`。缺少 → TOS 安装失败（F1）。
- 修复：两个 `config.ini` 都写 `"relation": ["docker", "DockerEngine"]`；重打包、重提（备注 `Rectified per review comments`）。

### G7：图标透明背景

- 审核要求：应用图标必须是**透明背景** SVG；原项目正式图标 `fpk-project/best-nav/app/dist/favicon.svg` 为不透明绿底（不合规），之前自绘的玻璃风 / 简单图形也不被接受——用户明确要求使用项目正式图标。
- 做法：以 `favicon.svg` 的 BN 造型为源，用 headless Chrome canvas 把整幅绿色背景的 alpha 置 0（或等价方式导出透明 SVG），保留 `viewBox="0 0 128 128"` 与米白 BN。现产物：10,898 B、2 个开始标签、RGBA 四角 alpha=0、内嵌 PNG `colorType=6`；平台缓存图标与文件逐字节一致。
- 注意：1) 开始标签 ≤50（旧包 53 标签触发过 `icon_validation_failed`）；2) `data:` href 允许；3) 透明后白 BN 在白底可读性问题仍未最终解决（用户曾质疑「bestnav 图标乱改」），**改图标前先与用户确认**；4) 两架构 SVG 用同一透明文件，但文件名分别 `bestnav.svg` / `bestnav-arm64.svg`。

### 审核报告的版本对不上（重要教训）

x86_64 报告审的是 **00:12 提交的旧包 `2121a8dd…`**，而不是当时正在审核中的新包 `bb8131a7…`。收到报告先核对报告里的**提交时间 / 包 hash** 是否就是当前版本；不是同一版时，不要对已修项重复修，重点看报告里仍未修的真问题（G7）。

## 3. C2 知识产权（纠正 + 完整方案）

### 已核实事实（2026-12-24）

- 图标：`public/icons` **6,379 个文件**（6,133 svg、126 png、104 webp、11 ico + 4 份 LICENSE + 1 md）。
- 4 份许可证文件：`LICENSE-dashboard-icons.txt`（Apache-2.0）、`LICENSE-gilbarbara.txt`（CC0 1.0）、`LICENSE-selfhst*.txt`（CC BY 4.0）、`LICENSE-simple-icons.md`（CC0 1.0）。
- **纠正旧方案的错误说法**：Vite 会把 `public/` 整体复制进 `dist/`，`dist/icons/` 实测已带这 4 份 LICENSE，镜像 `COPY /app/dist` → **许可证确实进了镜像**。缺口不是「不在镜像内」，而是：notices 不可读、署名不完整、集合枚举不全、没有商标声明。
- **许可证枚举不全**：抓取脚本 `scripts/fetch-brand-icons{,2,3}.cjs` 实际还调用了 Iconify 集合：`logos`、`file-icons`（ISC）、`arcticons`（**CC BY-SA 4.0**，ShareAlike）、`pixelarticons-ext`（MIT）、`simple-icons`（CC0）。只列 4 家漏了这些。
- **CC BY 4.0（selfhst）**需要：署名作者、来源链接、许可证链接、注明是否修改（项目脚本有改色/重绘 → 必须写 modified）。
- **商标不归版权许可证管**：CC0/Apache 只授权 SVG 表达的版权，不授权品牌商标。6,133 个图标含 Apple/Microsoft/微信/QQ/Docker/Netflix 等 logo，随镜像整包分发属指示性使用（识别用户书签/服务）。要单独用商标声明 + 使用边界管理（不暗示背书/合作，不作产品自有标识，提供替换/移除渠道）。
- 其它素材：`public/mist/wallpaper-dawn.jpg`、`wallpaper-dusk.jpg` 无来源记录（需确认原创/AI 生成并立档）；`template-previews/` 为自家界面截图；`logo.png`/`app-icons` 自有；字体为系统字体栈（未打包字体）；前端 14 runtime 依赖 + Go `go.mod`（MIT/Apache/BSD）需随附许可声明。

### 落地清单（建议 2.5.1）

1. `THIRD_PARTY_NOTICES.md`：图标四来源 + Iconify 各集合许可、前端/Go 依赖清单与许可文本、修改说明；随镜像放 `/app/web/dist/THIRD_PARTY_NOTICES.txt`，应用内「设置 → 关于 → 开源许可」可读。
2. `TRADEMARKS.md`（中英）：指示性使用、无关联/无背书、权利人可要求移除。
3. 图标来源台账（脚本按抓取映射生成）并**剔除 arcticons（CC BY-SA 4.0）** 等 ShareAlike 图标；CC BY 4.0 具名署名 + modified 标注。
4. `public/mist` 壁纸、`logo.png`、promo 视频等素材来源声明。
5. 依赖许可自动化（`go-licenses` / 前端 license 扫描）。
6. 提交备注：`C2: third-party licence notices and attributions added`。

## 4. C8 第三方 API 披露

应用主动外联（必须披露）：

| 用途 | 端点 | 发送数据 | 目的地 |
|---|---|---|---|
| 授权/心跳/版本 | `license.bestu.top`、`nav.bestu.top/version.json` | 设备指纹、机器码、client_version、os、platform（**不含书签内容**） | 自建（境内） |
| 热榜聚合 | 微博/抖音/百度/头条官方公开接口 | 仅 GET，无用户数据上行 | 微博/抖音/百度/头条 |
| favicon 回退 | `favicon.im`、`icons.duckduckgo.com`、`t2.gstatic.com`、`favicon.cccyun.cc`、`icon.horse`（经本机 `/api/icon` 代理） | 用户配置的书签域名 | 第三方（境外为主） |
| IP 查询（用户主动触发） | `ip-api.com`、`ipinfo.io`、`ifconfig.me`、`icanhazip.com`、`cip.cc`、`ip.useragentinfo.com` | 仅出口 IP | 第三方 |

不需要披露：用户自配的 NAS 服务地址（Docker/Immich/Jellyfin 等）——不是应用固定外联。另 `BESTNAV_HOST_PLATFORM=terramaster` 只影响上报的宿主平台字段，仍属授权心跳披露范围。

落地清单：`docs/THIRD_PARTY_APIS.md` 或应用内「隐私与第三方服务」页；两包 `.lang` 的 `important` 中英披露句（26 段）；热榜 / 外链 favicon 的**可关闭开关**（当前代码无 `disableHotlist` / `disableExternalFavicon` 设置项，需新建后端设置 + 前端开关 + 测试）；提交备注 `C8: ...`。

## 5. C9 描述一致性

现状问题：两包 `.lang` 26 段 `descript` 仍声称「系统与服务健康监控、**网络流量统计**…**数据 100% 本地存储，不上传云端**」；但 TOS 合规版：
- 未挂 `/proc`、`/sys`、`/dev`、`docker.sock` → **硬件 SMART 健康、Docker 容器管理不可用**；网络流量统计依赖宿主读数，也不应承诺。
- 授权心跳会上报设备指纹（非业务数据），所以「数据 100% 本地」需更精确表述。
- Pro 仍然存在：镜像是正式 release 镜像（真实 K 加密 `pro.enc`），支持授权激活；**Pro 也只解锁常规能力，SMART/容器管理因合规基线不可用**（不是付费项）。`descript`/`important` 要写清「支持 Pro 授权激活；硬件 SMART 与容器管理在 TOS 版不可用（Pro 亦不解锁）」。

落地清单（只改 `deploy/terramaster/bestnav/bestnav.lang` 与 `bestnav-arm64/bestnav-arm64.lang`，**不动主项目 i18n**）：26 段 `descript` + `important` 同步中英；重打包重提；`validate-tos-pkg.cjs` 的 C9 启发式告警应清零。

## 6. T1 CVE

- 实测命令（2026-12-18）：Trivy 扫镜像 `winchtester/bestnav:2.5.0`（与 `ccr.ccs.tencentyun.com/bestnav/bestnav:2.5.0` 同 manifest digest 337681716066）：**1 CRITICAL + 118 HIGH**；原始报告 `docs/trivy-report-2.5.0-2026-12-18.json`。
- 分布：`app/bestnav` Go stdlib 8 条（Go 1.25.14 编译）；`golang.org/x/net` 9 条（v0.54.0）；`x/crypto` 1（v0.52.0）；`x/image` 1（v0.44.0）；`x/text` 1（v0.40.0）；Debian 12 系统库 98 条（krb5 60、curl 10、glibc 2、zlib 2、util-linux 5、pam 4、ncurses 3 等）。
- 根因：线上镜像是旧构建，源码 `go.mod` 已是 `go 1.26.0`、`x/net v0.64.0`、`x/crypto v0.60.0`、`x/image v0.45.0`、`x/text v0.44.0`；`Dockerfile` 是 `FROM golang:1.26-bookworm`，但 runtime 只 `apt-get install` 没有 `apt-get upgrade`。
- 整改：用当前 Dockerfile 重编 **amd64 + arm64** 多架构镜像（BuildKit secret 注入真实 `plugin_k` / `wrap_hmac_key` + `K_VERSION`，禁随机 K；`docker-release` skill/`release-docker.ps1`）；runtime 阶段 `apt-get update && apt-get upgrade -y` 后清 lists；Trivy 复扫至 **0 CRITICAL / 0 HIGH**（保存报告）；两架构 QEMU/Docker 实测（health/WebUI/API/Pro 激活）；Docker Hub 推送并确认匿名可拉；更新 compose 镜像 tag、重打包重提。
- 风险：升级 Debian 基础库可能改变 curl/openssl 行为（healthcheck 依赖 curl）；Go 小版本升级需重跑 `-tags release` build/vet/test；镜像一旦重编，必须同步更新 Docker Hub 与 GitHub Release 的 `docker-compose.yml` 镜像 tag。

## 7. 审核流程里的操作纪律

- 提交备注（confirm `comments` ≤500）写清修复项与承诺项，例：`Rectified per review comments: C25 relation, G7 transparent icon. C2/C8/C9/T1 addressed in next release.`
- 每次修包：重打 tar.gz → 更新 `.sha256` → 覆盖发布资产 → 公网回拉 sha 核对 → 平台 withdraw 旧版本（带 `comments`）→ 新 task → `all_status=2` → `result.file_hash` 对上 → `confirm`。
- 不在未实测前重提；本地必须过 `validate-tos-pkg.cjs` + `test-docker.sh`（或 QEMU 等价验证）。
- 审核 3–5 工作日；报告可能针对旧 hash（先核对）；`reviews` 时间线可查补充材料节点。
