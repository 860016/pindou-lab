---
name: terramaster-tos-release
description: BestNav 铁威马 TerraMaster TOS 7 应用中心打包与上架全流程——双架构（x86_64 bestnav / aarch64 bestnav-arm64）4 文件 tar.gz 包、config.ini/lang/svg/compose 合规规则、GitHub Release 发布源、TDP Agent API 校验/提交/撤回、审核拒因（C25 relation、G7 透明图标、C2/C8/C9/T1）。当用户要求“打铁威马/TOS 包”“上架铁威马应用中心”“提交/重提 TOS 审核”“TOS 审核反馈修复”或提及 TDP API、bestnav-tos7 时使用。
when_to_use: 任何 TerraMaster TOS 7 应用打包、发布、审核提交或审核意见修复。
argument-hint: "<package|validate|release|submit|fix-review|status>"
agent_created: true
---

# 铁威马 TOS 7 打包上架

## 核心事实

- 发布仓库：`https://github.com/860016/bestnav-tos7`（Public）。平台**只从 GitHub/Gitee Release 附件拉包**，不接受手动上传；审核会看仓库公开、README 完整。Release tag 只是标签，版本号读 `config.ini.version`。
- 双架构 = **两个应用条目**（app_id 全局唯一、每个 App 的 `platform` 固定）：
  - x86_64：`app_id=bestnav`（App 实体 UUID 例 `5f6b804a-0114-4ad8-a823-1a501bae70df`），包 `bestnav.tar.gz`，Release tag `v<VERSION>`。
  - aarch64：`app_id=bestnav-arm64`（例 `9ebcfa50-0b8c-4b7f-bd00-91cfd8fe9ff7`），包 `bestnav-arm64_aarch64.tar.gz`，Release tag `v<VERSION>-arm64`。
  - UUID 以 `GET /v1/apps` 实测为准；路径参数用实体 UUID，不是业务 app_id。
- 镜像：两包统一 `winchtester/bestnav:<VERSION>`（Docker Hub 公开多架构 manifest，amd64+arm64，TOS 自动选层；锁版本、禁 `:latest`）。**不要用 GHCR**（默认 private 匿名 401，平台拉不到）；私有仓库会被拒。
- 包：tar.gz 根目录**恰好 4 个文件**：`config.ini`、`<app_id>.lang`、`<app_id>.svg`、`docker-compose.yml`；UTF-8 无 BOM、建议 LF。
- 端口 `10788`（8000–19999 内）；容器非 root `1000:1000`、`cap_drop: ALL`、`no-new-privileges`、healthcheck、`/app/data` 持久卷。
- TOS 合规基线：**不挂 `/proc`、`/sys`、`/dev/sd*`、`docker.sock`** → 硬件 SMART 与 Docker 容器管理在 TOS 版不可用；不要为功能加回这些挂载。镜像仍是正式 release 镜像（真实 `.build-keys.json` 的 K 加密 `pro.enc`），**Pro 可用**，但受限功能 Pro 亦不解锁。compose 注入 `BESTNAV_HOST_PLATFORM=terramaster` 让授权后台识别宿主平台（2026-12-23 已加入源码，**已打 tar 尚未重打**，改源必重打）。
- 权威资料：`deploy/terramaster/上架指南-铁威马TOS7.md`（含完整实测记录，里面的 version id/hash 是历史值）、`docs/上架审核-四项非阻断问题整改方案-2026-12-18.md`、`docs/trivy-report-2.5.0-2026-12-18.json`。当前（2026-12-24）两包仍是 2.5.0、审核中；源码 `VERSION=2.5.1` 与包不一致是正常的未发版状态，**不要混发**。

## 标准流程

### 0. 定版本与镜像

- 确认 `VERSION`、两个 `config.ini.version`、compose `image:` tag 三者一致。
- 若代码/镜像有变：先按 `docker-release` skill / `release-docker.ps1` 用**当前源码 + 真实 K**（`.build-keys.json` 的 `pluginK`/`wrapKey`/`kVersion`，BuildKit secret 注入，禁随机 K）重编多架构镜像并推 Docker Hub；跑 `-tags release` 门禁。TOS 包只引用已发布镜像 tag，不要引用未推送的镜像。
- 授权服务器 `license-server` 必须有对应 `kVersion` 的 current key（见 `docker-release` / `workbench-license-ops`）。

### 1. 改包源文件

- x86 目录 `deploy/terramaster/bestnav/`；arm64 目录 `deploy/terramaster/bestnav-arm64/`。arm64 的 `id`/`icon`/`compose_project`/service/container_name 全带 `bestnav-arm64` 后缀，SVG/lang 文件改名。
- 必守项（详见 `references/package-spec.md`）：
  - `config.ini`：10 必填字段齐全；`relation: ["docker","DockerEngine"]`（C25）；`depend: ["DockerEngine"]`；`exec: true`、`open_path: true`、**不要 `type`**；`path: "http://${ip}:10788"`；`platform` 正确；`application_type: "docker"`；`low_version: "TOS7.0"`。
  - `<id>.lang`：26 段（TOS 7.0 至少 14 段 `zh-cn,zh-hk,en-us,fr-fr,de-de,it-it,es-es,hu-hu,ja-jp,ko-kr,pl-pl,ru-ru,tr-tr,pt-pt`）；每段 `name/auth/descript` 非空；**不要承诺 TOS 版不可用功能（C9）**；补 C8 外联披露。
  - `<id>.svg`：**透明背景**（G7）、≤50KB、开始标签 ≤50、有 viewBox、无 script/on*/危险 href/DOCTYPE。源图用项目正式图标 `fpk-project/best-nav/app/dist/favicon.svg` 的 BN 造型去背景（不要自绘玻璃/简约图标，用户不接受）。
  - `docker-compose.yml`：`image: winchtester/bestnav:<VERSION>`、`cap_drop: [ALL]`、`no-new-privileges:true`、`user: "1000:1000"`、healthcheck、`restart: unless-stopped`、数据卷 `:/app/data`、`x-app-meta.web.port` 与宿主机端口一致、`BESTNAV_HOST_PLATFORM=terramaster`；无 privileged / host network / `/proc` `/sys` `/dev` `docker.sock` 挂载。

### 2. 打包 + 本地门禁

```bash
# x86_64（在 deploy/terramaster/bestnav 内，只打 4 个文件到根）
sed -i 's/\r$//' config.ini bestnav.lang docker-compose.yml bestnav.svg
tar -czf bestnav.tar.gz config.ini bestnav.lang bestnav.svg docker-compose.yml
sha256sum bestnav.tar.gz > bestnav.tar.gz.sha256

# aarch64（在 deploy/terramaster/bestnav-arm64 内）
sed -i 's/\r$//' config.ini bestnav-arm64.lang docker-compose.yml bestnav-arm64.svg
tar -czf bestnav-arm64_aarch64.tar.gz config.ini bestnav-arm64.lang bestnav-arm64.svg docker-compose.yml
sha256sum bestnav-arm64_aarch64.tar.gz > bestnav-arm64_aarch64.tar.gz.sha256

# 本地校验（两包都必须 0 error；warning 逐条判断）
node skills/terramaster-tos-release/scripts/validate-tos-pkg.cjs deploy/terramaster/bestnav/bestnav.tar.gz
node skills/terramaster-tos-release/scripts/validate-tos-pkg.cjs deploy/terramaster/bestnav-arm64/bestnav-arm64_aarch64.tar.gz

# 确认 tar 内与源文件一致（避免「改了源没重打」）
diff <(tar -xOzf deploy/terramaster/bestnav/bestnav.tar.gz config.ini) deploy/terramaster/bestnav/config.ini
diff <(tar -xOzf deploy/terramaster/bestnav/bestnav.tar.gz docker-compose.yml) deploy/terramaster/bestnav/docker-compose.yml
```

- 本地运行：`bash deploy/terramaster/test-docker.sh`（x86 路径硬编码；验证 healthy、WebUI 200、`/api/health`、包结构+sha256）。arm64 在本机用 QEMU `DOCKER_DEFAULT_PLATFORM=linux/arm64` 或按指南 §13.2 实测。
- 官方 §13.2 十步（两架构）：DockerEngine 可用 → `docker compose config -q` → `up -d` → `docker ps` → `docker logs` 见 `BestNav Pro v<version>` → `docker stats` → `curl :10788/` 200 + `/api/health` → `down`/`up -d` 持久化 → `inspect` healthy → `down -v` 清理。
- 不可本地代验项（真机才验）：`x-app-meta`「打开」跳转、`/Volume1/...` 卷路径权限。

### 3. 发 GitHub Release 并公网复核

- 在 `860016/bestnav-tos7`：x86 Release tag `v<VERSION>` 上传 `bestnav.tar.gz` + `bestnav.tar.gz.sha256`；arm64 Release tag `v<VERSION>-arm64` 上传 `bestnav-arm64_aarch64.tar.gz` + `.sha256`。覆盖同名旧资产时注意平台缓存/Release 页面更新；不要把两个架构的包混到同一个 Release。
- 仓库根放 4 个源文件 + 包 + README（说明双架构；不写 token）。公网回拉核对：
```bash
curl -fsSL -o /tmp/bestnav.tar.gz "https://github.com/860016/bestnav-tos7/releases/download/v<VERSION>/bestnav.tar.gz"
sha256sum /tmp/bestnav.tar.gz   # 必须与本地 bestnav.tar.gz.sha256 一致
tar -tzf /tmp/bestnav.tar.gz    # 必须恰好 4 个文件
```

### 4. TDP Agent API 提交 / 重提

- Token：`docs/token.txt` 的 `terra-master：` 行（`tdp_…`），只通过环境变量 `TDP_API_TOKEN` 使用；**不入库、不打印、不发到对话**。完整 API 见 `references/agent-api.md`。
- 流程：`GET /v1/whoami` → `GET /v1/apps?kind=docker` 取实体 `id` → `POST /v1/apps/{uuid}/versions`（体：`tag` 如 `v2.5.0`、`browser_download_url` 必须是与该仓库同 host 的 https 绝对 URL）→ 2s 轮询 `GET .../versions/tasks/{task_id}` 到 `all_status=2` → `GET .../result` 核对 `file_hash` == 本地 sha256 → `POST .../confirm`（`comments` ≤500 字符）生成 `status=0` 审核中版本。
- 重提：该 App 有 `status=0` 版本时新任务会 `400 200201` → 先 `POST .../versions/{version_uuid}/withdraw`（实测 body 必填：`{"comments":"superseded by rectified package"}`）→ 再创建新任务；两个架构分别做。
- 每次修复重提的 `comments` 写：`Rectified per review comments` + 具体修复项（如 `C25 relation, G7 transparent icon`）；承诺后续版本处理的项目（C2/C8/C9/T1）也要写清。`result` 的 `file_hash` 与公网 Release 一致才算闭环。
- 版本号提示：Release tag `v2.5.0` 与包内 `2.5.0` 不一致的平台提示仅为显示差异，非失败（平台读 config.ini）。

### 5. 记录

- 更新 `deploy/terramaster/上架指南-铁威马TOS7.md` 的当前版本 id、sha256、状态、资产 URL；留 `docs/变更报告-日期-*.md` 记录改动文件；append `.workbuddy/memory/YYYY-MM-DD.md`。
- Git：只 `git add` 本次相关文件；**绝不提交 `docs/token.txt`、`.build-keys.json`、`*.key`**。先 `git status` 核对，再提交/推送。

## 审核拒因速查（完整复盘见 `references/review-and-rectification.md`）

| 代码 | 内容 | 阻断 | 修复要点 |
|---|---|---|---|
| C25 | `config.ini.relation` 未同时声明 `docker`+`DockerEngine` | 是 | 两包 `relation:["docker","DockerEngine"]`；`depend` 不能替代 |
| F1 | 安装失败 | 是 | 随 C25 修复；重打包重提 |
| G7 | 图标非透明背景 | 是 | 用正式 BN 图标透明化（保留 viewBox、≤50KB、≤50 标签）；透明后白字样可读性与用户确认 |
| C2 | 知识产权/许可证 | 否（后续版本） | `THIRD_PARTY_NOTICES` + 源集合许可（含 Iconify arcticons CC BY-SA 4.0 需移除/替换）+ CC BY 署名与 modified 标注 + 依赖许可 + 商标声明 + 应用内开源许可页；壁纸/素材来源立档 |
| C8 | 第三方 API 未披露 | 否 | 披露授权心跳/热榜/favicon 回退/IP 查询四类 + `important` 文案 + 应用内页 + 热榜/外部 favicon 开关 |
| C9 | 描述与功能不一致 | 否 | 只改 TOS 两包 `.lang` 26 段 `descript`/`important`：不承诺 SMART/网络流量统计；说明 Pro 可用但受限功能 Pro 也不解锁；设备指纹上报要说清 |
| T1 | 镜像 CVE（1 CRITICAL + 118 HIGH） | 否 | 用当前源码（Go 1.26 + 新 x/* 依赖）重编双架构镜像；runtime `apt-get upgrade -y`；Trivy 复扫 0 CRITICAL/HIGH；QEMU 实测；同步 compose tag 重打包重提 |

> 四项不阻断是「future version」不等于不用做；下一版（建议 2.5.1）一次清完。修复前不要重复提交旧包。

## 陷阱

- **平台只认 Release 附件**，不是仓库文件；仓库必须 public；私有镜像源/GHCR private 会被拒；TOS 支持 Docker Hub / ghcr.io public / quay.io。
- **改源没重打**：`BESTNAV_HOST_PLATFORM` 已在源码 compose 里但 12-18 打的 tar 还没有；每次发布前用 `tar -xOzf` 对比源文件，不要只看目录修改时间。
- **审核报告可能审的是旧包**：先核对报告里的提交时间/hash（x86 报告审 `2121a8dd…` 而不是当时审核中的 `bb8131a7…`）；别对已修项重复返工。
- **app_id 全局唯一、每 App 单 platform**：双架构必须两个 App（`bestnav` / `bestnav-arm64`）、两个 Release、两个包；路径用实体 UUID 而非业务 app_id。
- **SVG 图标**：开始标签 >50 会 `icon_validation_failed`（历史 53 个）；`data:` href 允许；`script`/`on*`/`foreignObject` 等禁止；透明背景是硬要求（G7）。用户明确不要自绘图标，用项目正式 `favicon.svg`。
- **TOS 合规红线**：不要加 `/proc`、`/sys`、`/dev/sd*`、`docker.sock`、privileged、host network、root 用户；会触发安全审核或功能被标记。
- **换行/BOM**：Windows `autocrlf` 让工作区 `.lang`/compose 变 CRLF（当前 2.5.0 包内实测有 CRLF，平台自动校验仍通过，但不是规范）；BOM 会被拒。下一版在 `.gitattributes` 精确白名单 TOS 文本文件并在打包前 `sed -i 's/\r$//'`。
- **镜像密钥**：正式镜像必须注入真实 `plugin_k` / `wrap_hmac_key`（BuildKit secret）+ 正确 `K_VERSION`；随机 K 只用于本地测试（Pro 全失效）。发版前确认授权服务器已有该 kVersion 的 current key。
- **TOS 版 Pro**：有 Pro 授权（走 `license.bestu.top`）；`DetectPlatform` 安装方式上报 `docker`，`host_platform` 由 `BESTNAV_HOST_PLATFORM=terramaster` 识别，不影响激活；SMART/容器管理不可用且 Pro 不解锁。
- **平台 API**：待审核版本存在时新建任务 `400 200201`；`withdraw` 需 `{"comments":"..."}`；`confirm` 幂等；任务轮询 `all_status` 0/1/2/3 且失败也返回 200；`GET .../result` 仅 `all_status=2` 可调；单开发者同时只有 1 个创建任务；注意多架构两次提交之间要串行等结果。
- **测试脚本范围**：`deploy/terramaster/test-docker.sh` 写死 x86 源目录与 compose 路径，不适用于 arm64 包；arm64 用 QEMU 按指南手工验证。`docker compose config` 对 `version:` 的 warning 无害。
- **凭据**：`docs/token.txt`（含 GitHub PAT + TDP Token）被 `.gitignore`，永不入库、不 echo、不放命令行参数（用环境变量 / curl config）。`docs/fnos.txt`、`.build-keys.json` 同理。
- **审核节奏**：通常 3–5 工作日；若拒绝无详情，回复通知索要失败详情；`GET .../reviews` 看审核时间线；状态 `0` 审核中、`1` 待发布、`2` 已发布、`3` 拒绝、`4` 撤回等。

## 参考

- 包规范/字段/模板：`references/package-spec.md`
- TDP Agent API 全端点与提交/重提序列：`references/agent-api.md`
- 审核拒因与 C2/C8/C9/T1 整改细节：`references/review-and-rectification.md`
- 本地校验脚本：`scripts/validate-tos-pkg.cjs`（`node ... <tar.gz|包目录>`，0 error 通过）
- 仓库权威文档：`deploy/terramaster/上架指南-铁威马TOS7.md`、`docs/上架审核-四项非阻断问题整改方案-2026-12-18.md`、`docs/trivy-report-2.5.0-2026-12-18.json`
- 相关技能：`docker-release`（镜像构建发布与 K 密钥）、`fpk-spk-release`（飞牛/群晖直装包，同一 K 体系）、`workbench-license-ops`（授权服务器）
