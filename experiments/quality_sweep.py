"""出图质量归因实验：分辨率 / 背景与风格前置 / 色数预算。

只调用现有 core 管线，不改产品代码。输出：
  out/exp_quality/*.png          单张预览
  out/exp_quality/sheet_*.png    同尺寸对照图
  out/exp_quality/metrics.json   指标
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core.pipeline import Params, generate
from app.core.render import contact_sheet, render_preview

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "data" / "samples"
OUT = ROOT / "out" / "exp_quality"
OUT.mkdir(parents=True, exist_ok=True)

CASES = {
    "portrait": ("portrait_studio.png", "R"),
    "cat": ("cat_fur.png", "R"),
    "logo": ("logo_bestu.jpg", "G"),
    "land": ("photo1.jpg", "R"),
}

BASE = dict(brand="mard", max_colors=24, lam=0.3, flatten=0.15, min_region=3)


def run(name: str, width: int, **over):
    file, variant = CASES[name]
    img = Image.open(SAMPLES / file).convert("RGB")
    p = Params(**{**BASE, "target_width": width, "variant": variant, **over})
    t0 = time.perf_counter()
    r = generate(img, p)
    ms = round((time.perf_counter() - t0) * 1000)
    s = dict(r.stats)
    s["exp_ms"] = ms
    s["width"] = width
    s["variant"] = s.get("variant", p.variant)
    return r, s


def save(r, name: str, tag: str):
    im = render_preview(r.grid, r.palette, cell=12, gap=2)
    im.save(OUT / f"{name}_{tag}.png")
    return im


def sheet(items, path: Path):
    """按同一高度缩放，避免大图天然占优。"""
    h = 380
    scaled = []
    for label, im in items:
        w = max(1, round(im.width * h / im.height))
        scaled.append((label, im.resize((w, h), Image.LANCZOS)))
    contact_sheet(scaled).save(path)


def main():
    out = {"resolution": [], "options": [], "colors": []}

    # A. 分辨率
    for name in CASES:
        items = []
        for w in (48, 64, 80, 110, 140):
            r, s = run(name, w)
            tag = f"res{w}"
            items.append((f"{name} {w}", save(r, name, tag)))
            out["resolution"].append({"case": name, **s})
            print("res", name, w, s["cell_mae"], s["perceived_mae"], s["colors"], s["isolated"], s["edges"])
        sheet(items, OUT / f"sheet_res_{name}.png")

    # B. 背景 / 风格前置（80 格）
    option_sets = {
        "R 默认（抠图+色度分区）": dict(variant="R"),
        "R 关抠图": dict(variant="R", matting=False),
        "G 卡通 0.35": dict(variant="G", cartoon=0.35, flatten=0.2, min_region=3),
        "G 卡通 0.55": dict(variant="G", cartoon=0.55, flatten=0.2, min_region=4),
        "G 卡通 0.75": dict(variant="G", cartoon=0.75, flatten=0.2, min_region=6),
        "G 贴纸前置": dict(variant="G", style="sticker", flatten=0.15, min_region=3),
        "C 卡通 0.5（旧照片）": dict(variant="C", cartoon=0.5, lam=0.9, flatten=0.15, min_region=0),
    }
    for name in ("portrait", "cat"):
        items = []
        for label, over in option_sets.items():
            r, s = run(name, 80, **over)
            tag = "opt_" + str(len(items))
            items.append((label, save(r, name, tag)))
            out["options"].append({"case": name, "label": label, **s})
            print("opt", name, label, s["cell_mae"], s["perceived_mae"], s["colors"], s["isolated"], s["edges"])
        sheet(items, OUT / f"sheet_opt_{name}.png")

    # C. 色数预算（80 格，R）
    for name in ("portrait", "cat"):
        items = []
        for c in (12, 16, 24, 32, 40):
            r, s = run(name, 80, max_colors=c)
            items.append((f"{name} {c}c", save(r, name, f"col{c}")))
            out["colors"].append({"case": name, "colors_req": c, **s})
            print("color", name, c, s["cell_mae"], s["perceived_mae"], s["colors"], s["isolated"], s["edges"])
        sheet(items, OUT / f"sheet_color_{name}.png")

    (OUT / "metrics.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("written", OUT / "metrics.json")


if __name__ == "__main__":
    main()
