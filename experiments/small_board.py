"""小格数（真实拼豆板尺寸 29/40/58）下的效果提升实验。

前提：主流拼豆板是 29×29 标准方板，4 块拼成 58×58；2.6mm 细豆 58×58 只有 15cm。
所以目标格数被物理限制在 29~58，不能靠"加格数"提效果。

在小格数下，色差已经不是主要矛盾（每格颜色再多也只差几个色号），
结构、明暗层次、轮廓才是 —— 本实验验证哪些预处理真正有效。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core.pipeline import Params, generate
from app.core.render import contact_sheet, render_preview
from app.core.style import apply_style
from experiments.crop_bg import crop_subject, subject_mask

OUT = ROOT / "out" / "exp_small"
OUT.mkdir(parents=True, exist_ok=True)

BOARDS = (29, 40, 48, 58)
CASES = ("portrait_studio.png", "cat_fur.png", "sneaker.png", "logo_bestu.jpg")


def clahe_l(img: Image.Image, clip: float = 2.0) -> Image.Image:
    """只增强 L 通道的局部对比，不动色相，避免皮肤/毛发偏色。"""
    arr = np.asarray(img.convert("RGB"))
    lab = cv2.cvtColor(arr, cv2.COLOR_RGB2LAB)
    lab[:, :, 0] = cv2.createCLAHE(clipLimit=clip, tileGridSize=(8, 8)).apply(lab[:, :, 0])
    return Image.fromarray(cv2.cvtColor(lab, cv2.COLOR_LAB2RGB))


def unsharp(img: Image.Image, radius: float = 2.0, percent: float = 140) -> Image.Image:
    arr = np.asarray(img.convert("RGB")).astype(np.float32)
    blur = cv2.GaussianBlur(arr, (0, 0), radius)
    out = cv2.addWeighted(arr, 1 + percent / 100, blur, -percent / 100, 0)
    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8))


def area_pre(img: Image.Image, width: int, ss: int = 4) -> Image.Image:
    """预缩到 4× 网格尺寸，用 INTER_AREA 做真面积平均。

    管线内部是 LANCZOS：缩放比例大时会有 ringing 和过冲，小格数下反而脏。
    先压到 4× 再让管线缩 1/4，等效于面积平均 + 轻锐化。
    """
    gw = width
    gh = max(8, int(round(gw * img.height / img.width)))
    return img.resize((gw * ss, gh * ss), Image.BOX)


def run(img: Image.Image, width: int, colors: int = 24, variant: str = "R", style: str = "flat"):
    p = Params(target_width=width, brand="mard", max_colors=colors, lam=0.3,
               variant=variant, flatten=0.15, min_region=3, matting=False, style=style)
    return generate(img, p)


def subject_mae(res, mask: np.ndarray | None) -> float | None:
    """主体区域内的色差；mask 为原始图坐标，需重采样到网格。"""
    if mask is None:
        return None
    from app.core.color import ciede2000
    from app.core.gridops import safe_index

    m = np.asarray(Image.fromarray((mask * 255).astype(np.uint8))
                   .resize(res.grid.shape[::-1], Image.NEAREST)) > 127
    if m.sum() < 16:
        return None
    err = ciede2000(res.ideal_lab, res.palette.lab[safe_index(res.grid)])
    return round(float(err[m].mean()), 2)


def main():
    metrics: dict[str, list] = {"board": [], "preset": []}

    for name in CASES:
        path = ROOT / "data" / "samples" / name
        if not path.exists():
            print("skip missing", name)
            continue
        img = Image.open(path).convert("RGB")
        subj, engine = subject_mask(img)
        cropped, box = (crop_subject(img, subj) if subj is not None else (img, None))
        print(f"\n{name}  mask={engine}  box={box}  orig={img.size}  crop={cropped.size}")

        # ---------- A. 同一 48 格下比处理方案 ----------
        presets: list[tuple[str, Image.Image, dict]] = [
            ("原图直出", img, {}),
            ("裁紧+白底", cropped, {}),
            ("裁紧+CLAHE", clahe_l(cropped, 2.0), {}),
            ("裁紧+锐化", unsharp(cropped), {}),
            ("裁紧+AREA预缩", None, {"area": True}),  # 占位，下面按格数生成
            ("裁紧+CLAHE+锐化", unsharp(clahe_l(cropped, 2.0)), {}),
        ]
        items = []
        for label, src, opt in presets:
            if opt.get("area"):
                continue
            r = run(src, 48) if src is not None else None
            if r is None:
                continue
            sm = subject_mae(r, subj if src is img else None)
            items.append((f"{label}", render_preview(r.grid, r.palette, cell=14)))
            metrics["preset"].append({"case": name, "preset": label, "width": 48,
                                      "cell_mae": r.stats["cell_mae"],
                                      "subject_mae": sm,
                                      "colors": r.stats["colors"],
                                      "isolated": r.stats["isolated"],
                                      "beads": r.stats["beads"]})
            print(f"  {label:16s} mae={r.stats['cell_mae']:5.2f} subj={sm} "
                  f"colors={r.stats['colors']:3d} iso={r.stats['isolated']:.2f}")

        # AREA 预缩版本
        r = run(area_pre(cropped, 48), 48)
        items.insert(4, ("裁紧+AREA预缩", render_preview(r.grid, r.palette, cell=14)))
        metrics["preset"].append({"case": name, "preset": "裁紧+AREA预缩", "width": 48,
                                  "cell_mae": r.stats["cell_mae"], "subject_mae": None,
                                  "colors": r.stats["colors"], "isolated": r.stats["isolated"],
                                  "beads": r.stats["beads"]})
        print(f"  {'裁紧+AREA预缩':16s} mae={r.stats['cell_mae']:5.2f} "
              f"colors={r.stats['colors']:3d} iso={r.stats['isolated']:.2f}")

        contact_sheet(items).save(OUT / f"preset_{path.stem}.png")

        # ---------- B. 真实板子格数下的最佳方案 ----------
        items2 = []
        for w in BOARDS:
            r0 = run(img, w)
            sm0 = subject_mae(r0, subj)
            items2.append((f"原图 {w}", render_preview(r0.grid, r0.palette, cell=14)))
            metrics["board"].append({"case": name, "preset": "原图", "width": w,
                                     "cell_mae": r0.stats["cell_mae"], "subject_mae": sm0,
                                     "colors": r0.stats["colors"], "isolated": r0.stats["isolated"],
                                     "beads": r0.stats["beads"]})

            best = unsharp(clahe_l(cropped, 2.0))
            r1 = run(best, w)
            items2.append((f"裁+增强 {w}", render_preview(r1.grid, r1.palette, cell=14)))
            metrics["board"].append({"case": name, "preset": "裁+增强", "width": w,
                                     "cell_mae": r1.stats["cell_mae"], "subject_mae": None,
                                     "colors": r1.stats["colors"], "isolated": r1.stats["isolated"],
                                     "beads": r1.stats["beads"]})
            print(f"  w={w:3d} raw subj={sm0} colors={r0.stats['colors']:3d} | "
                  f"crop+enh colors={r1.stats['colors']:3d} iso={r1.stats['isolated']:.2f}")

        contact_sheet(items2).save(OUT / f"board_{path.stem}.png")

        # ---------- C. 29 格下的风格前置 ----------
        items3 = []
        for label, style, src in (
            ("原图 flat", "flat", img),
            ("裁紧 flat", "flat", cropped),
            ("裁紧 贴纸", "sticker", cropped),
            ("裁紧 线稿", "lineart", cropped),
            ("原图 贴纸", "sticker", img),
        ):
            r = run(src, 29, style=style)
            items3.append((label, render_preview(r.grid, r.palette, cell=18)))
        contact_sheet(items3).save(OUT / f"style29_{path.stem}.png")

    (OUT / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\nwrote", OUT)


if __name__ == "__main__":
    main()
