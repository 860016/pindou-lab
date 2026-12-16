"""验证「主体裁紧 + 背景清理」对有效分辨率的提升。

不依赖 rembg：先用 style 的四角背景分割，失败再用 GrabCut。
只做实验，不改产品代码。
"""
from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core.pipeline import Params, generate
from app.core.render import contact_sheet, render_preview
from app.core.style import _background_mask, _main_subject

OUT = ROOT / "out" / "exp_quality"
OUT.mkdir(parents=True, exist_ok=True)


def grabcut_subject(img: Image.Image) -> np.ndarray | None:
    w, h = img.size
    s = min(1.0, 640 / max(w, h))
    small = np.asarray(img.resize((max(16, round(w * s)), max(16, round(h * s))), Image.LANCZOS).convert("RGB"))
    hh, ww = small.shape[:2]
    mask = np.zeros((hh, ww), np.uint8)
    bgd, fgd = np.zeros((1, 65), np.float64), np.zeros((1, 65), np.float64)
    rect = (max(1, int(ww * 0.02)), max(1, int(hh * 0.02)), ww - int(ww * 0.04), hh - int(hh * 0.04))
    try:
        cv2.grabCut(small, mask, rect, bgd, fgd, 5, cv2.GC_INIT_WITH_RECT)
    except Exception:
        return None
    subj = (mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD)
    if subj.mean() < 0.08:
        return None
    subj = _main_subject(subj)
    if subj.mean() < 0.08:
        return None
    return cv2.resize(subj.astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST) > 0


def subject_mask(img: Image.Image) -> tuple[np.ndarray | None, str]:
    rgb = np.asarray(img.convert("RGB"))
    bg = _background_mask(rgb)
    if bg is not None:
        subj = _main_subject(~bg)
        if subj.mean() > 0.15:
            return subj, "corner-flood"
    subj = grabcut_subject(img)
    if subj is not None and 0.15 < subj.mean() < 0.97:
        return subj, "grabcut"
    return None, "none"


def crop_subject(img: Image.Image, subject: np.ndarray, margin: float = 0.04, clean_bg: bool = True):
    ys, xs = np.where(subject)
    if len(xs) == 0:
        return img, (0, 0, 0, 0)
    x0, x1 = xs.min(), xs.max() + 1
    y0, y1 = ys.min(), ys.max() + 1
    pad = int(round(max(x1 - x0, y1 - y0) * margin))
    x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
    x1, y1 = min(img.width, x1 + pad), min(img.height, y1 + pad)
    rgb = np.asarray(img.convert("RGB")).copy()
    if clean_bg:
        rgb[~subject] = 255
    out = Image.fromarray(rgb).crop((x0, y0, x1, y1))
    return out, (x0, y0, x1 - x0, y1 - y0)


def run(img: Image.Image, width: int):
    p = Params(target_width=width, brand="mard", max_colors=24, lam=0.3,
               variant="R", flatten=0.15, min_region=3, matting=False)
    return generate(img, p)


def main():
    for name in ("portrait_studio.png", "cat_fur.png", "sneaker.png"):
        img = Image.open(ROOT / "data" / "samples" / name).convert("RGB")
        subj, engine = subject_mask(img)
        print(name, "mask", engine, None if subj is None else round(float(subj.mean()), 3))
        items = []
        for w in (48, 80):
            r = run(img, w); s = r.stats
            items.append((f"{name[:4]} {w} raw", render_preview(r.grid, r.palette, cell=12)))
            print("raw", w, s["cell_mae"], s["colors"], s["isolated"])
        if subj is not None:
            cropped, box = crop_subject(img, subj)
            print("  crop box", box, "size", cropped.size)
            for w in (48, 80):
                r = run(cropped, w); s = r.stats
                items.append((f"{name[:4]} {w} crop", render_preview(r.grid, r.palette, cell=12)))
                print("crop", w, s["cell_mae"], s["colors"], s["isolated"])
        h = 420
        scaled = [(lab, im.resize((max(1, round(im.width * h / im.height)), h), Image.LANCZOS)) for lab, im in items]
        contact_sheet(scaled).save(OUT / f"sheet_crop_{Path(name).stem}.png")


if __name__ == "__main__":
    main()
