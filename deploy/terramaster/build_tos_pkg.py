#!/usr/bin/env python3
"""生成 1K拼豆图纸实验室 的 铁威马 TOS 7 双架构包（x86_64 / aarch64）。

用法：
    python deploy/terramaster/build_tos_pkg.py [VERSION]

产物：
    deploy/terramaster/pindou-lab/          (x86_64 源目录 + pindou-lab.tar.gz + .sha256)
    deploy/terramaster/pindou-lab-arm64/    (aarch64 源目录 + pindou-lab-arm64_aarch64.tar.gz + .sha256)

规范见 skills/terramaster-tos-release/SKILL.md 与 references/package-spec.md。
本地测试阶段镜像用 pindou-lab:<VERSION>；正式上架前把 compose 的 image 改为
公开可匿名拉取的 Docker Hub 多架构镜像并重新打包。
"""
from __future__ import annotations

import hashlib
import json
import sys
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
VERSION = sys.argv[1] if len(sys.argv) > 1 else "1.2.19"
PUBLISHER = "鲸鱼工作室"
PORT = 10789  # 位于 TOS 推荐区间 8000-19999，避开 BestNav 的 10788
LOCAL_IMAGE = f"pindou-lab:{VERSION}"

# ---------------------------------------------------------------------------
# 图标：项目正式 2×2 彩色拼豆造型（取自 app/static/index.html 的 favicon），
# 去掉不透明奶油底，四角透明（G7），纯 SVG 图元（14 个开始标签 ≤50，无内嵌 PNG）。
# ---------------------------------------------------------------------------
SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
  <g transform="rotate(-8 32 32)">
    <circle cx="22.5" cy="22.5" r="10.5" fill="#ff6b83"/>
    <circle cx="41.5" cy="22.5" r="10.5" fill="#ffc247"/>
    <circle cx="22.5" cy="41.5" r="10.5" fill="#1fb8a6"/>
    <circle cx="41.5" cy="41.5" r="10.5" fill="#8b7cf6"/>
    <circle cx="22.5" cy="22.5" r="3.1" fill="#f4e7dc"/>
    <circle cx="41.5" cy="22.5" r="3.1" fill="#f4e7dc"/>
    <circle cx="22.5" cy="41.5" r="3.1" fill="#f4e7dc"/>
    <circle cx="41.5" cy="41.5" r="3.1" fill="#f4e7dc"/>
    <circle cx="19.2" cy="18.8" r="1.9" fill="#fff" opacity=".7"/>
    <circle cx="38.2" cy="18.8" r="1.9" fill="#fff" opacity=".7"/>
    <circle cx="19.2" cy="37.8" r="1.9" fill="#fff" opacity=".7"/>
    <circle cx="38.2" cy="37.8" r="1.9" fill="#fff" opacity=".7"/>
  </g>
</svg>
"""

# ---------------------------------------------------------------------------
# 26 段语言包。name / auth / descript / important 均非空。
# C8：披露可选 AI 重绘（用户主动触发，上传图片到腾讯云函数 ai-hunyuan）。
# C9：只写 TOS 版实际可交付功能，不承诺 SMART / 宿主网络流量统计等。
# ---------------------------------------------------------------------------
LANG_TEXT = {
    "name": "1K拼豆图纸实验室",
    "auth": "鲸鱼工作室",
    "descript": "上传照片或图片，生成可施工的拼豆图纸：真实厂商色号（MARD / Hama / Perler / Artkal）、限定用色数、CIEDE2000 色差与全局优化、写实照片卡通化、熨烫效果模拟，支持带坐标可打印图纸及 SVG / PDF / CSV 导出与物料清单。数据保存在本机。",
    "important": "可选「AI 重绘」为联网功能：仅在您主动点击时把所选图片上传至腾讯云函数 ai-hunyuan 处理；不点击则不外传。其余生成、预览、导出均在本机容器内完成。",
}
LANG_EN = {
    "name": "1K Perler Bead Pattern Lab",
    "auth": "Whale Studio",
    "descript": "Turn photos or images into buildable perler bead patterns with real brand palettes (MARD / Hama / Perler / Artkal), color-count limits, CIEDE2000 matching and global optimization, cartoonization, ironing simulation, printable charts with coordinates, and SVG / PDF / CSV export with a parts list. Data stays on your NAS.",
    "important": "Optional AI Redraw is an online feature: only when you click it is the selected image sent to the Tencent Cloud function ai-hunyuan. Without clicking, nothing is uploaded. All other generation, preview and export run locally in the container.",
}

# 除中英外的 24 段：以英文填充（TOS 7.1+ 读取全部 26 段，未翻译段允许英文）
LOCALES = [
    "zh-cn", "zh-hk", "en-us", "ko-kr", "ja-jp", "de-de", "fr-fr", "it-it",
    "es-es", "hu-hu", "pl-pl", "ru-ru", "tr-tr", "pt-pt", "cs-cz", "da-dk",
    "nl-nl", "nb-no", "sv-se", "el-gr", "ro-ro", "th-th", "vi-vn", "id-id",
    "ar-sa", "he-il",
]


def build_lang(app_id: str) -> str:
    out = []
    for loc in LOCALES:
        d = LANG_TEXT if loc in ("zh-cn", "zh-hk") else LANG_EN
        out.append(f"[{loc}]")
        out.append(f'name = "{d["name"]}"')
        out.append(f'auth = "{d["auth"]}"')
        out.append(f'descript = "{d["descript"]}"')
        out.append(f'important = "{d["important"]}"')
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def build_config(app_id: str, platform: str) -> str:
    cfg = {
        "id": app_id,
        "icon": f"/images/icons/{app_id}.svg",
        "publisher": PUBLISHER,
        "path": f"http://${{ip}}:{PORT}",
        "exec": True,
        "open_path": True,
        "resize": True,
        "maxmin": True,
        "width": 0,
        "height": 0,
        "help": "https://pd.bestu.top/",
        "version": VERSION,
        "beta": False,
        "low_version": "TOS7.0",
        "category": ["Utilities"],
        "depend": ["DockerEngine"],
        "relation": ["docker", "DockerEngine"],
        "platform": platform,
        "official": "https://pd.bestu.top/",
        "application_type": "docker",
        "system_id": "",
        "package": "",
        "compose_project": app_id,
        "user": "pindou",
        "allow_open_in_mobile": False,
    }
    return json.dumps(cfg, ensure_ascii=False, indent=2) + "\n"


def build_compose(app_id: str, platform: str) -> str:
    host_data = (
        "/Volume1/DockerAppData/pindou-lab/data"
        if platform == "x86_64"
        else "./data"
    )
    return f"""version: "3.8"
services:
  {app_id}:
    image: {LOCAL_IMAGE}
    container_name: {app_id}
    hostname: {app_id}
    restart: unless-stopped
    cap_drop:
      - ALL
    security_opt:
      - no-new-privileges:true
    user: "1000:1000"
    ports:
      - "{PORT}:8080"
    volumes:
      - {host_data}:/app/data/runtime
    environment:
      - TZ=Asia/Shanghai
      - PYTHONUNBUFFERED=1
      - PORT=8080
      - PINDou_DEPLOY=docker
      - PINDou_DATA_DIR=/app/data/runtime
      - PINDou_AUTH_MODE=none
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=3)"]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 15s
x-app-meta:
  web:
    port: {PORT}
    protocol: http
"""


def write_lf(path: Path, text: str) -> None:
    path.write_bytes(text.replace("\r\n", "\n").encode("utf-8"))


def build_one(app_id: str, platform: str, tar_name: str) -> None:
    d = HERE / app_id
    d.mkdir(parents=True, exist_ok=True)
    files = {
        "config.ini": build_config(app_id, platform),
        f"{app_id}.lang": build_lang(app_id),
        f"{app_id}.svg": SVG,
        "docker-compose.yml": build_compose(app_id, platform),
    }
    for name, content in files.items():
        write_lf(d / name, content)

    tar_path = d / tar_name
    with tarfile.open(tar_path, "w:gz") as tf:
        for name in files:
            tf.add(d / name, arcname=name)
    digest = hashlib.sha256(tar_path.read_bytes()).hexdigest()
    (d / f"{tar_name}.sha256").write_text(f"{digest}  {tar_name}\n", encoding="ascii")
    print(f"[{platform}] {tar_path.name}  {tar_path.stat().st_size} B  sha256={digest}")


if __name__ == "__main__":
    build_one("pindou-lab", "x86_64", "pindou-lab.tar.gz")
    build_one("pindou-lab-arm64", "aarch64", "pindou-lab-arm64_aarch64.tar.gz")
