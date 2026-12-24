#!/usr/bin/env node
/**
 * 铁威马 TOS 7 应用包本地校验器（BestNav 上架前门禁）
 *
 * 用法：
 *   node validate-tos-pkg.cjs <bestnav.tar.gz | 包源目录>
 *   node validate-tos-pkg.cjs deploy/terramaster/bestnav/bestnav.tar.gz
 *   node validate-tos-pkg.cjs deploy/terramaster/bestnav-arm64
 *
 * 校验内容：
 *   1. tar.gz 根目录恰好 4 个文件：config.ini / <id>.lang / <id>.svg / docker-compose.yml；
 *      同目录 .sha256 若存在必须与包一致。
 *   2. config.ini：合法 JSON + 10 个必填字段 + platform/application_type + C25 relation/depend。
 *   3. <id>.lang：UTF-8 无 BOM、LF、14 个必填语言段齐全、name/auth/descript 非空；
 *      启发式告警 C9（descript 承诺 SMART / 网络流量统计等 TOS 合规版交付不了的功能）。
 *   4. <id>.svg：≤50KB、开始标签 ≤50、禁 script/on 事件属性/危险 href/DOCTYPE、有 viewBox；
 *      G7 透明背景启发式提示（内嵌 PNG 是否有 alpha 通道、是否有铺底 rect）。
 *   5. docker-compose.yml：非 root、cap_drop ALL、no-new-privileges、healthcheck、
 *      锁版本镜像（禁 :latest）、无特权/host 网络、无 /proc /sys /dev /docker.sock 挂载。
 *
 * 退出码：0 = 通过（允许 warning）；1 = 存在 error；2 = 用法错误。
 */
"use strict";

const fs = require("fs");
const os = require("os");
const path = require("path");
const crypto = require("crypto");
const { execFileSync } = require("child_process");

const REQUIRED_LANGS = [
  "zh-cn", "zh-hk", "en-us", "fr-fr", "de-de", "it-it", "es-es",
  "hu-hu", "ja-jp", "ko-kr", "pl-pl", "ru-ru", "tr-tr", "pt-pt",
];
const SVG_MAX_BYTES = 50 * 1024;
const SVG_MAX_START_TAGS = 50;

const errors = [];
const warnings = [];
const infos = [];

function err(msg) { errors.push(msg); }
function warn(msg) { warnings.push(msg); }
function info(msg) { infos.push(msg); }

function sha256File(file) {
  return crypto.createHash("sha256").update(fs.readFileSync(file)).digest("hex");
}

function hasOwn(obj, key) {
  return Object.prototype.hasOwnProperty.call(obj, key);
}

/* ------------------------------------------------------------------ */
/* 读取输入：tar.gz 或源目录                                            */
/* ------------------------------------------------------------------ */
function loadFromTar(tarPath) {
  // 在包所在目录内用裸文件名调用 tar，避免 Windows 盘符（E://）被 GNU tar 当作远程主机；
  // 直接 -xOzf 读单文件到 stdout，避免 -C 传 Windows 临时目录时被 msys 转义破坏。
  const tarDir = path.dirname(tarPath);
  const tarBase = path.basename(tarPath);
  const list = execFileSync("tar", ["-tzf", tarBase], {
    cwd: tarDir,
    encoding: "utf8",
    env: { ...process.env, LC_ALL: "C" },
  })
    .split(/\r?\n/)
    .map((s) => s.trim())
    .filter(Boolean);

  const entries = list.map((e) => e.replace(/^\.\//, "").replace(/\/+$/, ""));
  if (entries.length !== 4) {
    err(`tar.gz 根目录必须恰好 4 个文件，实际 ${entries.length} 个：${entries.join(", ")}`);
  }
  for (const e of entries) {
    if (e.includes("/")) err(`tar.gz 内文件必须位于根目录（不能带目录前缀）：${e}`);
  }
  if (!entries.includes("config.ini")) err("tar.gz 缺少 config.ini");
  if (!entries.includes("docker-compose.yml")) err("tar.gz 缺少 docker-compose.yml");

  const files = {};
  for (const e of entries) {
    if (e.includes("/") || !e) continue;
    try {
      files[e] = execFileSync("tar", ["-xOzf", tarBase, e], {
        cwd: tarDir,
        env: { ...process.env, LC_ALL: "C" },
        maxBuffer: 64 * 1024 * 1024,
      });
    } catch (ex) {
      err(`tar.gz 无法读取成员 ${e}：${String(ex.message).split("\n")[0]}`);
    }
  }
  return { files, entries };
}

function loadFromDir(dir) {
  const wanted = ["config.ini", "docker-compose.yml"];
  const entries = fs.readdirSync(dir).filter((f) => {
    const full = path.join(dir, f);
    return fs.statSync(full).isFile() &&
      (wanted.includes(f) || /\.(lang|svg)$/i.test(f));
  });
  const files = {};
  for (const f of entries) files[f] = fs.readFileSync(path.join(dir, f));
  if (!files["config.ini"]) err("目录缺少 config.ini");
  if (!files["docker-compose.yml"]) err("目录缺少 docker-compose.yml");
  return { files, entries };
}

/* ------------------------------------------------------------------ */
/* config.ini                                                          */
/* ------------------------------------------------------------------ */
function validateConfig(raw) {
  let cfg;
  try {
    cfg = JSON.parse(raw.toString("utf8"));
  } catch (e) {
    err(`config.ini 不是合法 JSON：${e.message}`);
    return null;
  }
  if (!cfg || typeof cfg !== "object" || Array.isArray(cfg)) {
    err("config.ini 顶层必须是 JSON 对象");
    return null;
  }

  const requiredStrings = ["id", "icon", "publisher", "version", "low_version", "platform", "application_type", "user"];
  for (const key of requiredStrings) {
    if (!hasOwn(cfg, key)) err(`config.ini 缺少必填字段：${key}`);
    else if (typeof cfg[key] !== "string" || !cfg[key].trim()) err(`config.ini 字段 ${key} 必须是非空字符串`);
  }
  if (!hasOwn(cfg, "exec")) err("config.ini 缺少必填字段：exec");
  else if (typeof cfg.exec !== "boolean") err("config.ini 字段 exec 必须是布尔值");
  if (!hasOwn(cfg, "category")) err("config.ini 缺少必填字段：category");
  else if (!Array.isArray(cfg.category) || !cfg.category.length ||
           cfg.category.some((c) => typeof c !== "string" || !c.trim())) {
    err("config.ini 字段 category 必须是非空字符串数组");
  }

  if (cfg.platform && !["x86_64", "aarch64"].includes(cfg.platform)) {
    err(`config.ini platform 只能是 x86_64 或 aarch64，实际：${cfg.platform}`);
  }
  if (cfg.application_type && cfg.application_type !== "docker") {
    err(`config.ini application_type 必须是 docker，实际：${cfg.application_type}`);
  }
  if (cfg.version && !/^\d+\.\d+\.\d+/.test(cfg.version)) {
    warn(`config.ini version 不是语义化版本：${cfg.version}`);
  }
  if (cfg.low_version && !/^TOS7/.test(cfg.low_version)) {
    err(`config.ini low_version 应为 TOS7.x，实际：${cfg.low_version}`);
  }
  if (typeof cfg.id === "string" && !/^[a-z0-9][a-z0-9-]*$/.test(cfg.id)) {
    warn(`config.ini id 含非常规字符：${cfg.id}`);
  }
  if (typeof cfg.icon === "string" && !/^\/images\/icons\/[^/]+\.svg$/.test(cfg.icon)) {
    warn(`config.ini icon 建议形如 /images/icons/<id>.svg，实际：${cfg.icon}`);
  }
  if (typeof cfg.path === "string") {
    if (!/\$\{ip\}/.test(cfg.path)) err(`config.ini path 应使用 \${ip} 而非硬编码地址：${cfg.path}`);
  } else if (!hasOwn(cfg, "path")) {
    warn("config.ini 缺少 path（Docker WebUI 需要 open_path + path）");
  }
  if (hasOwn(cfg, "type")) {
    warn("config.ini 出现 type 字段：TOS 审核口径用 open_path + path，不要同时放 type");
  }
  if (cfg.open_path !== true) warn("config.ini 建议 open_path: true（否则 TOS 应用中心无法打开 WebUI）");

  // C25：Docker 应用必须在 relation 同时声明 docker + DockerEngine；depend 不能替代
  if (!Array.isArray(cfg.relation) ||
      !cfg.relation.includes("docker") || !cfg.relation.includes("DockerEngine")) {
    err('C25：config.ini relation 必须为 ["docker", "DockerEngine"]（depend 不能替代，缺了 TOS 安装失败）');
  }
  if (!Array.isArray(cfg.depend) || !cfg.depend.includes("DockerEngine")) {
    err('config.ini depend 必须包含 "DockerEngine"');
  }
  if (cfg.user === "root" || /^0(:|$)/.test(cfg.user || "")) {
    err(`config.ini user 不能是 root：${cfg.user}`);
  }
  if (!cfg.compose_project) warn("config.ini 建议填 compose_project（与 app id 一致，TOS 用它管理 compose 项目）");
  if (!/^[\x20-\x7e]+$/.test(cfg.id || "") || (cfg.publisher || "").length === 0) {
    // no-op：仅防止空 publisher 漏检
  }
  info(`config: id=${cfg.id} platform=${cfg.platform} version=${cfg.version} image? user=${cfg.user}`);
  return cfg;
}

/* ------------------------------------------------------------------ */
/* .lang                                                               */
/* ------------------------------------------------------------------ */
function validateLang(raw, cfg) {
  const buf = raw;
  if (buf.length >= 3 && buf[0] === 0xef && buf[1] === 0xbb && buf[2] === 0xbf) {
    err(".lang 带 UTF-8 BOM（TOS 审核会拒），必须 UTF-8 无 BOM");
  }
  const text = buf.toString("utf8");
  if (text.includes("\r")) warn(".lang 含 CRLF 行尾（平台自动校验实测可通过，但规范应统一为 LF；Windows autocrlf 会引入 CRLF）");
  if (!text.endsWith("\n")) warn(".lang 末尾缺少换行");

  const sections = {};
  let cur = null;
  let currentKey = "";
  for (const line of text.split("\n")) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith("#")) continue;
    const sec = /^\[([A-Za-z0-9_-]+)\]$/.exec(trimmed);
    if (sec) {
      cur = sec[1].toLowerCase();
      if (sections[cur]) err(`.lang 语言段重复：[${cur}]`);
      sections[cur] = {};
      currentKey = "";
      continue;
    }
    if (!cur) {
      err(`.lang 在第一个 [section] 之前出现内容：${trimmed.slice(0, 40)}`);
      continue;
    }
    const eq = line.indexOf("=");
    if (eq < 0) {
      if (currentKey === "descript" || currentKey === "important") continue; // 多行描述
      err(`.lang [${cur}] 行无法解析（缺 =）：${trimmed.slice(0, 40)}`);
      continue;
    }
    const key = line.slice(0, eq).trim();
    let val = line.slice(eq + 1).trim();
    if (val.startsWith('"') && val.endsWith('"') && val.length >= 2) val = val.slice(1, -1);
    sections[cur][key] = val;
    currentKey = key;
  }

  const langs = Object.keys(sections);
  info(`lang: ${langs.length} 个语言段`);
  if (langs.length < 26) warn(`.lang 只有 ${langs.length} 段（建议 26 段，TOS 7.1+ 会读全部）`);
  for (const need of REQUIRED_LANGS) {
    if (!sections[need]) err(`.lang 缺少 TOS 7.0 必填语言段：[${need}]`);
  }
  for (const lang of langs) {
    for (const field of ["name", "auth", "descript"]) {
      if (!sections[lang][field] || !sections[lang][field].trim()) {
        err(`.lang [${lang}] 字段 ${field} 缺失或为空`);
      }
    }
    if (!sections[lang].important) warn(`.lang [${lang}] 缺少 important 字段`);
    // C9：描述承诺了 TOS 合规基线交付不了的功能（不阻断本地校验，但审核会提）
    const desc = sections[lang].descript || "";
    if (/\bSMART\b|网络流量统计|網路流量統計|network\s+(traffic|stats?)/i.test(desc)) {
      warn(`C9：[${lang}] descript 仍承诺 SMART / 网络流量统计等 TOS 合规版不可用功能，请改为实际可交付口径`);
    }
  }
  return sections;
}

/* ------------------------------------------------------------------ */
/* .svg                                                                */
/* ------------------------------------------------------------------ */
function validateSvg(raw, cfg, expectedName) {
  const bytes = raw.length;
  if (bytes > SVG_MAX_BYTES) err(`.svg 超过 50KB 上限（${bytes} B）`);
  const text = raw.toString("utf8").trim();
  if (!/^\s*<svg[\s>]/i.test(text)) err(".svg 必须以 <svg 根元素开头");
  if (!/<svg[^>]*\bviewBox\s*=\s*["'][^"']+["']/i.test(text)) err(".svg 缺少 viewBox");
  if (/<!DOCTYPE/i.test(text)) err(".svg 禁止 DOCTYPE");
  if (/<!ENTITY/i.test(text)) err(".svg 禁止 ENTITY");
  if (/<\?(?!xml\b)[^?]*\?>/i.test(text)) err(".svg 含非法处理指令");
  const bannedTags = text.match(/<\s*(script|foreignObject|iframe|object|embed)\b/gi);
  if (bannedTags) err(`.svg 含禁用标签：${[...new Set(bannedTags.map((t) => t.trim().toLowerCase()))].join(", ")}`);
  if (/<[^>]+\son[a-z][a-z0-9_-]*\s*=/i.test(text)) err(".svg 含 on* 事件属性");
  for (const m of text.matchAll(/(?:xlink:)?href\s*=\s*["']([^"']+)["']/gi)) {
    const href = m[1].trim();
    if (/^(javascript|vbscript|file|ftp|about|blob):/i.test(href)) {
      err(`.svg href 使用禁用协议：${href.slice(0, 40)}`);
    }
  }
  const startTags = text.match(/<[A-Za-z][A-Za-z0-9:._-]*(?=[\s/>])/g) || [];
  if (startTags.length > SVG_MAX_START_TAGS) {
    err(`.svg 开始标签 ${startTags.length} 个，超过 TOS 上限 ${SVG_MAX_START_TAGS}（真实案例：53 个 → icon_validation_failed）`);
  }

  if (cfg && cfg.icon && expectedName && path.basename(cfg.icon) !== expectedName) {
    err(`config.ini icon (${cfg.icon}) 与包内 SVG 文件名 (${expectedName}) 不一致`);
  }

  // G7：透明背景启发式
  const png = /data:image\/png;base64,([A-Za-z0-9+/=\s]+)/i.exec(text);
  if (png) {
    try {
      const buf = Buffer.from(png[1].replace(/\s+/g, ""), "base64");
      const sig = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
      if (buf.length > 26 && buf.subarray(0, 8).equals(sig)) {
        const colorType = buf[25]; // PNG IHDR color type：4=灰度+alpha，6=RGBA
        const hasAlpha = colorType === 4 || colorType === 6;
        info(`svg: ${bytes} B / ${startTags.length} 个开始标签 / 内嵌 PNG colorType=${colorType}${hasAlpha ? "（含 alpha 通道）" : "（无 alpha 通道）"}`);
        if (!hasAlpha) warn("G7：内嵌 PNG 无 alpha 通道，图标很可能是非透明背景（TOS 要求透明背景）");
      }
    } catch (_) {
      /* ignore decode errors */
    }
  } else {
    info(`svg: ${bytes} B / ${startTags.length} 个开始标签`);
  }
  // 铺底满幅矩形提示
  for (const m of text.matchAll(/<rect\b[^>]*>/gi)) {
    const rect = m[0];
    const full = /(width|height)\s*=\s*["'](100%|128|1024|\d{3,4})["']/i.test(rect) &&
      /(width|height)/i.test(rect);
    const clear = /fill\s*=\s*["'](none|transparent)["']|fill-opacity\s*=\s*["']0(?:\.0+)?["']|opacity\s*=\s*["']0["']/i.test(rect);
    if (full && !clear) {
      warn("G7：SVG 含满幅不透明 rect，请确认图标四角透明（TOS 要求透明背景）");
      break;
    }
  }
  if (/\bbackground\s*:/i.test(text) && /<svg[^>]*style=/i.test(text)) {
    warn("G7：<svg> 上存在内联 style background，请确认不是非透明底色");
  }
}

/* ------------------------------------------------------------------ */
/* docker-compose.yml                                                  */
/* ------------------------------------------------------------------ */
function validateCompose(raw, cfg) {
  const text = raw.toString("utf8");
  if (text.includes("\r")) warn("docker-compose.yml 含 CRLF（建议 LF 保持一致）");
  const active = text.split(/\r?\n/).filter((l) => !/^\s*#/.test(l)).join("\n");

  const images = [...active.matchAll(/^\s*image:\s*["']?([^\s"'#]+)["']?/gm)].map((m) => m[1]);
  if (!images.length) err("docker-compose.yml 未找到 image:");
  for (const img of images) {
    if (!/:[^/]+$/.test(img)) err(`镜像未锁定版本（缺 tag）：${img}`);
    if (/:latest$/i.test(img)) err(`镜像禁止使用 :latest：${img}`);
  }
  if (cfg && cfg.version && images.length && !images.some((i) => i.endsWith(":" + cfg.version))) {
    warn(`镜像 tag 与 config.ini.version (${cfg.version}) 不一致：${images.join(", ")}（应同版本发布）`);
  }

  if (/\bprivileged:\s*true/i.test(active)) err("compose 禁止 privileged: true");
  if (/\bnetwork_mode:\s*["']?host/i.test(active)) err("compose 禁止 network_mode: host");
  if (/\b(pid|ipc|uts):\s*["']?host/i.test(active)) err("compose 禁止 host namespace（pid/ipc/uts）");

  // TOS 合规基线：不挂 /proc /sys 宿主盘设备 / docker.sock
  const dangerous = [
    [/\/proc\b/, "/proc 挂载"],
    [/\/sys\b/, "/sys 挂载"],
    [/docker\.sock/, "docker.sock 挂载"],
    [/\/dev\/(?:sd|nvme|disk|mapper|usb)/i, "宿主磁盘设备挂载"],
  ];
  for (const [re, label] of dangerous) {
    if (re.test(active)) err(`compose 出现 ${label}：超出 TOS 合规基线（审核会标记，SMART/容器管理应保持禁用）`);
  }

  if (!/cap_drop:\s*(?:\[[^\]]*ALL|(?:\r?\n\s*-\s*["']?ALL))/i.test(active)) {
    err("compose 缺少 cap_drop: [ALL]（TOS 安全基线要求）");
  }
  if (!/no-new-privileges\s*:\s*true/i.test(active)) {
    err("compose 缺少 security_opt: no-new-privileges:true");
  }
  const userMatch = /^\s*user:\s*["']?([^\s"'#]+)/m.exec(active);
  if (!userMatch) err("compose 缺少非 root user: 配置");
  else if (/^(0|root)(:|$)/.test(userMatch[1])) err(`compose user 不能是 root：${userMatch[1]}`);
  if (!/^\s*healthcheck:\s*$/m.test(active)) err("compose 缺少 healthcheck");
  if (!/:\/app\/data\b/.test(active)) err("compose 缺少 /app/data 数据卷挂载（数据持久化）");
  if (!/^\s*restart:\s*/m.test(active)) warn("compose 建议设置 restart: unless-stopped");

  // 端口：10788 在 TOS 推荐区间 8000-19999 内，并与 config.path 对齐
  const portMatch = /^\s*-\s*["']?(?:\d+\.\d+\.\d+\.\d+:)?(\d+):(\d+)["']?/m.exec(active);
  let hostPort = null;
  if (!portMatch) warn("compose 未找到显式 ports 映射（默认 10788:3000）");
  else {
    hostPort = Number(portMatch[1]);
    if (hostPort < 8000 || hostPort > 19999) {
      warn(`宿主端口 ${hostPort} 不在 TOS 推荐区间 8000-19999`);
    }
    if (cfg && cfg.path) {
      const pathPort = /:(\d+)\b/.exec(cfg.path);
      if (pathPort && Number(pathPort[1]) !== hostPort) {
        err(`config.ini path 端口 (${pathPort[1]}) 与 compose 宿主端口 (${hostPort}) 不一致`);
      }
    }
  }
  const meta = /x-app-meta:[\s\S]*?web:[\s\S]*?port:\s*(\d+)/.exec(active);
  if (!meta) warn("compose 缺少 x-app-meta.web.port");
  else if (hostPort && Number(meta[1]) !== hostPort) {
    err(`x-app-meta.web.port (${meta[1]}) 与宿主端口 (${hostPort}) 不一致`);
  }

  const cname = /^\s*container_name:\s*["']?([^\s"'#]+)/m.exec(active);
  if (!cname) warn("compose 建议显式 container_name");
  else if (cfg && cname[1] !== cfg.id) warn(`container_name (${cname[1]}) 与 app id (${cfg.id}) 不一致`);
  if (!/BESTNAV_HOST_PLATFORM\s*=\s*terramaster/i.test(active)) {
    warn("compose 建议注入 BESTNAV_HOST_PLATFORM=terramaster（授权后台识别宿主平台）");
  }
  info(`compose: image=${images.join(",") || "?"} ports=${hostPort || "?"}`);
}

/* ------------------------------------------------------------------ */
/* main                                                                */
/* ------------------------------------------------------------------ */
function main() {
  const target = process.argv[2];
  if (!target) {
    console.error("用法：node validate-tos-pkg.cjs <bestnav.tar.gz | 包源目录>");
    process.exit(2);
  }
  const abs = path.resolve(target);
  if (!fs.existsSync(abs)) {
    console.error(`找不到目标：${abs}`);
    process.exit(2);
  }
  const stat = fs.statSync(abs);
  let files = {};
  let shaCheck = null;

  if (stat.isDirectory()) {
    ({ files } = loadFromDir(abs));
  } else {
    const tarPath = abs;
    const shaPath = tarPath + ".sha256";
    if (fs.existsSync(shaPath)) {
      const expected = fs.readFileSync(shaPath, "utf8").trim().split(/\s+/)[0].toLowerCase();
      const actual = sha256File(tarPath);
      if (expected === actual) {
        info(`sha256 一致：${actual}`);
        shaCheck = true;
      } else {
        err(`sha256 不一致：.sha256=${expected} 实际=${actual}`);
        shaCheck = false;
      }
    } else {
      warn(`缺少同名校验文件：${path.basename(shaPath)}`);
    }
    ({ files } = loadFromTar(tarPath));
  }

  const cfgRaw = files["config.ini"];
  const cfg = cfgRaw ? validateConfig(cfgRaw) : null;

  const names = Object.keys(files);
  if (cfg && cfg.id) {
    const langName = `${cfg.id}.lang`;
    const svgName = `${cfg.id}.svg`;
    if (!files[langName]) {
      const alt = names.find((n) => /\.lang$/.test(n));
      err(`缺少 ${langName}${alt ? `（发现 ${alt}，文件名必须与 config.ini 的 id 一致）` : ""}`);
    } else {
      validateLang(files[langName], cfg);
    }
    if (!files[svgName]) {
      const alt = names.find((n) => /\.svg$/i.test(n));
      err(`缺少 ${svgName}${alt ? `（发现 ${alt}，文件名必须与 config.ini 的 id 一致）` : ""}`);
    } else {
      validateSvg(files[svgName], cfg, svgName);
    }
  } else {
    // 无法读 id 时仍尽量校验发现的 svg/lang
    for (const n of names) {
      if (/\.lang$/.test(n)) validateLang(files[n], null);
      if (/\.svg$/i.test(n)) validateSvg(files[n], null, n);
    }
  }

  if (files["docker-compose.yml"]) {
    validateCompose(files["docker-compose.yml"], cfg);
  } else {
    err("缺少 docker-compose.yml");
  }

  console.log(`== TOS 7 包校验：${path.basename(abs)} ==`);
  for (const i of infos) console.log(`  info  ${i}`);
  for (const w of warnings) console.log(`  WARN  ${w}`);
  for (const e of errors) console.log(`  FAIL  ${e}`);
  console.log("");
  if (errors.length) {
    console.log(`结果：未通过（${errors.length} error，${warnings.length} warning）`);
    process.exit(1);
  }
  console.log(`结果：通过（0 error，${warnings.length} warning）`);
}

main();
