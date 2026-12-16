"""生成式重绘前端：照片 → 风格化插画 → 现有确定性量化。

生成模型只负责「画成色块画」，色号仍由后端映射到真实色卡，管线可复现、色彩可控。

调用优先级：
1) 云端 AI（默认）：经 Event 云函数 ai-hunyuan 用 @cloudbase/node-sdk 调用
   混元图生图 hy-image-v3.5-preview，合规抵扣赠送的 10 万张生图额度。
   凭证由云托管容器自动注入，无需任何密钥。
2) OpenAI 兼容 /images/edits（回退）：当云端凭证缺失且配置了
   REDRAW_API_BASE / data/redraw.json 时走此路径。
3) **无任何生成模型时**：对确定性风格（flat/sticker/lineart）本地合成；
   只有 chibi 必须报错——它要改头身比、重画五官，规则算法做不出来。

风格（`style`）在这里的作用是选提示词；确定性风格的本地实现见 `style.py`。
"""
from __future__ import annotations

import base64
import io
import json
import os
import time
from dataclasses import replace
from pathlib import Path

from PIL import Image

CONFIG = Path(__file__).resolve().parents[2] / "data" / "redraw.json"

# 所有风格共用的硬约束：不出现渐变/噪点，色数收敛，构图与主体不变
_COMMON = (
    "Requirements: solid uniform color fills only — no gradients, no textures, no noise, no dithering; "
    "clean closed shapes with clear boundaries; simplified details; about 15-25 distinct colors; "
    "preserve the original composition, subject identity and pose exactly. "
)

STYLE_PROMPTS: dict[str, str] = {
    "flat": (
        "Redraw this image as a flat-color illustration optimized for a perler-bead craft pattern. "
        + _COMMON
        + "If the subject is a single object or person, place it on a pure white background."
    ),
    "chibi": (
        "Redraw this image as a chibi / super-deformed character illustration for a perler-bead pattern. "
        "Proportions: head roughly 1/2 of total height, small body, large expressive eyes, "
        "simplified facial features (dots for eyes are fine), no realistic skin shading. "
        + _COMMON
        + "Keep the person's hairstyle, clothing colors and recognizable accessories. "
        "Place the character on a pure white background, centered."
    ),
    "sticker": (
        "Redraw this image as a die-cut sticker for a perler-bead pattern. "
        "A bold uniform white outline (about 4% of the image width) must follow the subject silhouette; "
        "inside the outline the colors are flat and slightly simplified. "
        + _COMMON
        + "Remove the background completely and fill it with pure white."
    ),
    "lineart": (
        "Redraw this image as clean line-art with flat color fills, for a perler-bead pattern. "
        "Strong dark outlines on the main shapes, flat solid colors inside, "
        "no interior texture or shading. "
        + _COMMON
        + "Keep the background plain white."
    ),
}

DEFAULT_PROMPT = STYLE_PROMPTS["flat"]


def prompt_for(style: str) -> str:
    return STYLE_PROMPTS.get((style or "flat").strip(), DEFAULT_PROMPT)


def load_config() -> dict:
    cfg = {}
    if CONFIG.exists():
        cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    return {
        "api_base": os.environ.get("REDRAW_API_BASE") or cfg.get("api_base", ""),
        "api_key": os.environ.get("REDRAW_API_KEY") or cfg.get("api_key", ""),
        "model": os.environ.get("REDRAW_MODEL") or cfg.get("model", "gpt-image-1"),
        "prompt": cfg.get("prompt") or DEFAULT_PROMPT,
    }


def ai_ready() -> bool:
    """是否有任何可用的生成模型（云端或自建端点）。"""
    from . import cloud_ai

    if cloud_ai.available():
        return True
    return bool(load_config()["api_base"])


def redraw_status() -> dict:
    from .style import describe_styles

    from . import cloud_ai

    ok = ai_ready()
    if cloud_ai.available():
        backend, model = "cloudbase", "hy-image-v3.5-preview"
    elif ok:
        backend, model = "openai-compatible", load_config()["model"]
    else:
        backend, model = None, None

    return {
        "available": ok,
        "model": model,
        "backend": backend,
        "reason": None if ok else (
            "云端 AI 凭证未注入，且未配置本地重绘 API。在 CloudBase 云托管内运行即可自动启用混元生图；"
            "本地可用 flat / sticker / lineart（规则实现），Q 版需要生成模型。"
        ),
        "styles": describe_styles(ok),
    }


def redraw(img: Image.Image, style: str = "flat", prompt: str | None = None) -> Image.Image:
    from . import cloud_ai

    cfg = load_config()
    text = prompt or prompt_for(style)

    # 路径 1：云端混元生图（合规抵扣赠送生图额度）——优先
    if cloud_ai.available():
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG")
        result = cloud_ai.redraw_image(
            base64.b64encode(buf.getvalue()).decode("ascii"),
            text,
        )
        if not result.get("ok"):
            raise ValueError(f"混元生图失败: {result.get('error', '未知错误')}")
        return Image.open(io.BytesIO(base64.b64decode(result["image_b64"]))).convert("RGB")

    # 路径 2：OpenAI 兼容 /images/edits（本地开发回退）
    api_base = cfg["api_base"]
    if not api_base:
        raise ValueError(redraw_status()["reason"])

    import requests      # 懒加载：本地没装 requests 时不该让整个模块 import 失败

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    url = api_base.rstrip("/") + "/images/edits"
    try:
        r = requests.post(
            url,
            headers={"Authorization": f"Bearer {cfg['api_key']}"},
            files={"image": ("input.png", buf.getvalue(), "image/png")},
            data={"model": cfg["model"], "prompt": text, "size": "1024x1024", "n": "1"},
            timeout=180,
        )
    except Exception as exc:                      # noqa: BLE001
        raise ValueError(f"重绘 API 连接失败: {exc}") from exc
    if r.status_code != 200:
        raise ValueError(f"重绘 API 返回 {r.status_code}: {r.text[:200]}")

    item = r.json()["data"][0]
    if item.get("b64_json"):
        return Image.open(io.BytesIO(base64.b64decode(item["b64_json"]))).convert("RGB")
    if item.get("url"):
        rr = requests.get(item["url"], timeout=60)
        rr.raise_for_status()
        return Image.open(io.BytesIO(rr.content)).convert("RGB")
    raise ValueError("重绘 API 返回格式无法识别（无 b64_json / url）")


def generate_redraw(img: Image.Image, p):
    """I 档：风格化（AI 重绘或本地合成）后走图形后端。

    有生成模型 → 用对应风格的提示词重绘；
    没有生成模型 → 确定性风格本地合成（同样的量化管线），Q 版直接报错不糊弄。
    """
    from .graphic import generate_graphic
    from .style import STYLE_BY_KEY, apply_style

    style = (getattr(p, "style", "flat") or "flat").strip()
    st = STYLE_BY_KEY.get(style) or STYLE_BY_KEY["flat"]

    t0 = time.perf_counter()
    if ai_ready():
        flat = redraw(img, st.key)
        backend = "ai:" + (redraw_status()["backend"] or "model")
        info = {"style": st.key, "note": f"生成模型按「{st.label}」提示词重绘"}
    else:
        if st.needs_ai:
            raise ValueError(
                f"风格「{st.label}」需要生成模型：它要改头身比、重画五官，规则算法做不出来。"
                "在 CloudBase 云托管内运行即可启用混元生图；或改用「贴纸 / 线稿」。"
            )
        from .pipeline import grid_size

        gw = grid_size(img, max(8, int(p.target_width)))[0]
        flat, info = apply_style(img, st.key, gw, colors=int(p.max_colors))
        backend = "local:" + st.key
    redraw_ms = round((time.perf_counter() - t0) * 1000)

    sug = info.get("suggest") or {}
    p2 = replace(p, variant="G", cartoon=0.0, flatten=min(float(p.flatten), 0.2), **sug)
    result = generate_graphic(flat, p2)
    result.stats["variant"] = "I"
    result.stats["style"] = st.key
    result.stats["redraw_ms"] = redraw_ms
    result.stats["redraw_backend"] = backend
    result.cartoon_img = flat
    result.style_info = info
    result.style_img = flat
    return result
