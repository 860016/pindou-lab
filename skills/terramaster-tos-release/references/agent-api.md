# TDP Agent API 提交流程（铁威马开发者平台）

- Base URL：`https://api-developer.terra-master.com`，路径前缀 `/v1`
- 认证：`Authorization: Bearer ${TDP_API_TOKEN}`（只接受 API Token，不接受网页会话）
- Token 来源：`docs/token.txt` 的 `terra-master：` 一行（`tdp_` 开头）；文件已被 `.gitignore`，**不提交、不回显、不写进命令行参数**
- 官方文档：`https://github.com/terramaster-tos/tos-app-pkg-tools/blob/main/Developer/agent-api/README.md`

## 1. ID 与路径的坑

| 名称 | 是什么 | 用在哪 |
|---|---|---|
| 业务 `app_id` | `bestnav`（x86_64）/ `bestnav-arm64`（aarch64），与 `config.ini.id` 一致 | 仅用于显示 / 平台创建时 |
| App 实体 UUID | `GET /v1/apps` 返回项里的 `id`（例：x86 `5f6b804a-0114-4ad8-a823-1a501bae70df`，arm64 `9ebcfa50-0b8c-4b7f-bd00-91cfd8fe9ff7`，以 API 实测为准） | **路径参数 `{app_id}` 传这个 UUID** |
| Version 实体 UUID | 创建确认后返回的 `id` | `{version_id}` 路径参数；不是版本号 tag |
| `task_id` | `POST .../versions` 异步任务 | 轮询任务/结果/确认 |

`GET /v1/apps?kind=docker` 列表里的 `kind` 是展示值（如 `docker image`）；创建/更新请求里 `kind` 用 `docker`。

## 2. 端点速查

| 操作 | 方法 & 路径 | Scope | 说明 |
|---|---|---|---|
| 身份 | `GET /v1/whoami` | 任意有效 token | 返回 `developer.id/name`、`token.scopes` |
| 应用列表 | `GET /v1/apps` | `app:read` | 取实体 UUID `id`；可选 `kind=all\|deb\|docker` |
| 应用详情 | `GET /v1/apps/{app_uuid}` | `app:read` | |
| 创建应用 | `POST /v1/apps` | `app:write` | 体：`app_id`、`kind`(`docker`)、`platform`(`x86_64`/`aarch64`)、`repo`(HTTPS 仓库 URL)；`app_id` 全局唯一、每 App 平台固定，双架构需建两个 App（当前已建好） |
| 更新仓库 | `PUT /v1/apps/{app_uuid}/repo` | `app:write` | 体：`repo` |
| 列 Release | `GET /v1/apps/{app_uuid}/releases` | `app:read` | 返回 `items[].files[]`（`name`、`browser_download_url`）；缓存 5 分钟、`refresh=true` 每开发者每分钟 1 次；限流 429 `300801`/`340801` |
| 创建版本任务 | `POST /v1/apps/{app_uuid}/versions` | `version:write` | 体：`tag`（必填 ≤128）、`browser_download_url`（必填 ≤2048，https 绝对 URL，**host 必须与 App repo host 一致**）；202 返回 `{"task_id":...}`；**该 App 不得已有 `status=0` 审核中版本**（否则 409/400 `200201`）；每开发者同时只 1 个创建任务 |
| 轮询任务 | `GET /v1/apps/{app_uuid}/versions/tasks/{task_id}` | `version:read` | `all_status`：`0` 等待 / `1` 校验中 / `2` 通过 / `3` 失败；失败也是 200；约 2s 轮询 |
| 读结果 | `GET /v1/apps/{app_uuid}/versions/tasks/{task_id}/result` | `version:read` | 仅 `all_status==2` 可调；返回 `version_number`、`platform`、`file_size`、`file_hash`、`icon` 等；核对 `file_hash` 与本地包一致 |
| 确认版本 | `POST /v1/apps/{app_uuid}/versions/tasks/{task_id}/confirm` | `version:write` | 可选体：`comments`（≤500 字符，提交备注）、`attachment`（`name`+`url`，最多 1 个，先上传附件）；**confirm 后才创建 Version 实体**，状态 `0` 审核中；幂等 |
| 取消任务 | `POST /v1/apps/{app_uuid}/versions/tasks/{task_id}/cancel` | `version:write` | 204；只在未确认时可取消 |
| 上传附件 | `POST /v1/apps/{app_uuid}/versions/tasks/{task_id}/attachments` | `version:write` | multipart 字段 `file`；≤10 MiB；允许 pdf/doc/docx/xls/xlsx/ppt/pptx/txt/csv/md/zip/7z/rar/tar/gz/tgz/tar.gz；签名需匹配扩展名 |
| 撤回审核 | `POST /v1/apps/{app_uuid}/versions/{version_uuid}/withdraw` | `version:delete` | 200 `{"message":"withdrawn"}`；**实测需带 JSON body 且 `comments` 必填**：`{"comments":"..."}` |
| 列版本 | `GET /v1/apps/{app_uuid}/versions` | `version:read` | 返回 `id/version/status/created_at` |
| 版本详情 | `GET /v1/apps/{app_uuid}/versions/{version_uuid}` | `version:read` | |
| 审核时间线 | `GET /v1/apps/{app_uuid}/versions/{version_uuid}/reviews` | `version:read` | `node`、`comments`、`time`、`attachments` 等；节点含 `SubmitVersion`/`SubmitVersionReviewing`/`SubmitVersionSuspended`/`SubmitVersionRejected`/`SubmitVersionApproved`/`VersionPublished`/`WithdrawVersion` 等 |
| 请求下架 | `DELETE /v1/apps/{app_uuid}/versions/{version_uuid}` | `version:delete` | 已发布版本下架 |

任务保留期：通过但未 confirm 的任务保留 1 小时；失败或已确认任务 10 分钟。

## 3. 自动校验（10 项）硬阈值

- `config.ini`：合法 JSON 对象；10 必填：`id`、`icon`、`publisher`、`exec`(bool)、`version`、`low_version`、`category`(string[])、`platform`、`application_type`、`user`；`id` 必须与 App 登记一致；`platform` ∈ `x86_64`/`aarch64`；docker 应用 `application_type=docker`。
- `<app_id>.lang`：至少 14 个强制语言段（见 `package-spec.md`）；每段 `name/auth/descript` 非空。
- `<app_id>.svg`：合法 XML、≤50KB、开始标签 ≤50、无 `script`/`foreignObject`/`iframe`/`object`/`embed`、无 `on*`、href 禁危险协议（`data:` 允许）、无 `DOCTYPE`/`ENTITY`。
- 包：tar.gz；整包 ≤2GiB；3 个配置/语言/图标文件各 ≤1MiB。
- 任务 `steps` 错误标识：`package_download_failed`、`invalid_package_format`、`package_unzip_failed`、`missing_required_files`、`invalid_config_ini`、`app_id_mismatch`、`invalid_application_type`、`platform_mismatch`、`invalid_language_files`、`icon_validation_failed`。

## 4. Version 状态

| status | 含义 | 可做的破坏性操作 |
|---|---|---|
| 0 | 审核中 | 撤回 |
| 1 | 待发布 | 撤回 |
| 2 | 已发布 | 请求下架 |
| 3 | 已拒绝 | 无 |
| 4 | 已撤回 | 无 |
| 5 | 下架审核中 | 等管理员 |
| 6 | 已下架 | 无 |
| 7 | 强制下架 | 无 |
| 8 | 等待材料（暂停） | 可先补材料再撤回 |

常见错误码：`401 110301` 认证；`403 110401` scope 不足；`400 100101` JSON 错；`400 200201`/`300201` 输入校验；`404 300501` App / `310501` Version / `310502` Task；`409 300601` App 有阻塞版本；`409 300602/300603/300604` App ID/仓库冲突；`409 310601` 任务状态不允许；`429 310801` 并发容量。

## 5. 操作序列（Bash，token 不落日志）

```bash
# Token 只在进程内使用；不要 echo，不要写进命令行参数（会进历史/ps）
export TDP_API_TOKEN="$(awk -F'：' '/^terra-master/{print $2}' docs/token.txt | tr -d '\r\n ')"
API="https://api-developer.terra-master.com/v1"
H_AUTH="Authorization: Bearer ${TDP_API_TOKEN}"

# 1) 身份与 App 实体 UUID
curl -sS -H "$H_AUTH" "$API/whoami"
curl -sS -H "$H_AUTH" "$API/apps?kind=docker"          # 记下 x86 / arm64 两个应用条目的 id（实体 UUID）

# 2) 看 Release 里的包 URL（也可直接用已知 Release URL）
curl -sS -H "$H_AUTH" "$API/apps/<APP_UUID>/releases" | head -c 2000

# 3) 发起校验任务（tag 与 Release tag 对应；URL 必须在 github.com/860016/bestnav-tos7 下）
curl -sS -X POST "$API/apps/<APP_UUID>/versions" \
  -H "$H_AUTH" -H "Content-Type: application/json" \
  -d '{"tag":"v2.5.0","browser_download_url":"https://github.com/860016/bestnav-tos7/releases/download/v2.5.0/bestnav.tar.gz"}'
# → 202 {"task_id":"..."}

# 4) 轮询（0/1 继续，2 通过，3 失败看 steps[].message/advice）
curl -sS -H "$H_AUTH" "$API/apps/<APP_UUID>/versions/tasks/<TASK_ID>"

# 5) 通过后读结果并核对 file_hash 与本地 sha256
curl -sS -H "$H_AUTH" "$API/apps/<APP_UUID>/versions/tasks/<TASK_ID>/result"

# 6) 确认生成版本（备注 ≤500 字符；审核修复重提写 "Rectified per review comments"）
curl -sS -X POST "$API/apps/<APP_UUID>/versions/tasks/<TASK_ID>/confirm" \
  -H "$H_AUTH" -H "Content-Type: application/json" \
  -d '{"comments":"Rectified per review comments"}'
# → 200 Version 实体（id 即 version_uuid，status=0 审核中）

# 7) 撤回旧审核版本（实测 comments 必填）
curl -sS -X POST "$API/apps/<APP_UUID>/versions/<OLD_VERSION_UUID>/withdraw" \
  -H "$H_AUTH" -H "Content-Type: application/json" \
  -d '{"comments":"superseded by the rectified package"}'
```

> Windows Git Bash 下 `awk -F'：'` 可用全角冒号；若 `docs/token.txt` 用半角冒号请相应调整，先 `cut -d... -f2` 但不要把整行打印到日志。

## 6. 重提（审核修复）标准顺序

1. 本地修包 → 重新打 tar.gz → `sha256sum` → 覆盖 GitHub Release 同名资产（或新 tag）→ 公网回拉核对 sha。
2. `GET /v1/apps/{app_uuid}/versions` 查该 App 是否有 `status=0` 版本；有则先 `withdraw`（带 `comments`）。
3. 对同一 App `POST .../versions`（`tag` + 新 `browser_download_url`）→ 轮询 → `result.file_hash` 与本地一致 → `confirm`（备注写 `Rectified per review comments` + 具体修复项）。
4. 两个架构（x86_64 / aarch64）分别执行；记下新 version UUID、sha256、时间。
5. 平台界面提示「包内版本与 Release 标签不匹配（v2.5.0 vs 2.5.0）」只是 tag 前缀差异，不是错误；平台版本号只读 `config.ini.version`。
6. 审核通常 3–5 个工作日；若失败无详情，回复审核通知索要失败详情；`GET .../reviews` 可查审核时间线。

## 7. API 事实备忘（2026-12 实测）

- 待审核版本存在时新建任务会返回 `400 200201`（先撤回旧版本）。
- `confirm` 幂等；`withdraw` 的 JSON body/comments 必填。
- 任务→结果里 `file_hash` 与本地 tar.gz 的 sha256 一致（校验下载了正确包）。
- `GET /v1/apps` 里 x86 应用实体 UUID 与 arm64 不同，别混用；两应用对应不同 Release tag（`v<version>` 与 `v<version>-arm64`）。
- API 文档来源：官方仓库 `Developer/agent-api/README.md`（2026-12 拉取）。
