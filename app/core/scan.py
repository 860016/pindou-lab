"""图纸反向识别：把「拼好的图纸截图/图片」还原成可编辑网格。

用途：从别人分享的图纸、自己以前的截图、或者导出的 PNG 继续改图。

只做**色彩识别**，不做字形 OCR
------------------------------
色号文字（H7 / A12）在不同字体、字号、抗锯齿下形态差异太大，没有训练数据硬做
就是猜。而图纸上每格的颜色本身是确定的 —— 直接取色再映射回色卡，比认字更可靠，
也不需要模型。

前提与限制（必须让用户知道，否则会被当成万能）：
- 需要**正视图**：不能有透视/旋转/强烈光照不均
- 每格单色（不要混色纹理、不要半透明）
- 需要知道**格数**（大部分图纸 PDF 上印着坐标或分板线，看一眼就知道）
- 背景要能区分（白底、纯色底都行；照片墙纸背景不行）

识别后会给出「自检色差」：每格原色与匹配色号的 ΔE 均值。这个数字能当场说明
识别准不准 —— 而不是让用户自己数。
"""
from __future__ import annotations

import numpy as np
from PIL import Image

from .color import ciede2000, rgb_to_lab
from .palette import Palette, load_palette


def _content_bbox(rgb: np.ndarray, tol: float = 5.0) -> tuple[int, int, int, int] | None:
    """找「有内容」的包围盒：四角平均色当背景，与背景差得多的像素算内容。

    tol 取 5（不是 10）：白底图纸上的**白色豆**与背景只差 3~7 ΔE，
    阈值放到 10 会把白色豆一起当背景，bbox 直接被裁小（实测某张白鞋图
    从 35 行裁成 24 行，整张图错位）。

    定位用**行/列投影**而不是像素 min/max：孤立噪点不该决定边界，
    一行里至少 2% 的像素算内容，这一行才算有用。
    """
    h, w = rgb.shape[:2]
    k = max(2, min(h, w) // 40)
    corners = np.concatenate([
        rgb[:k, :k].reshape(-1, 3), rgb[:k, -k:].reshape(-1, 3),
        rgb[-k:, :k].reshape(-1, 3), rgb[-k:, -k:].reshape(-1, 3),
    ])
    bg = np.median(corners, axis=0)
    lab_bg = rgb_to_lab(np.array([bg], dtype=np.uint8))
    lab = rgb_to_lab(rgb)
    de = np.sqrt(((lab - lab_bg) ** 2).sum(-1))
    mask = de > tol
    if mask.mean() < 0.01:
        return None
    h_, w_ = mask.shape
    rows = np.where(mask.sum(1) > w_ * 0.02)[0]
    cols = np.where(mask.sum(0) > h_ * 0.02)[0]
    if len(rows) < 2 or len(cols) < 2:
        return None
    return int(cols[0]), int(rows[0]), int(cols[-1]) + 1, int(rows[-1]) + 1


def _cell_color(rgb: np.ndarray, x0: int, y0: int, x1: int, y1: int) -> np.ndarray:
    """取一格的代表色：中心 50% 区域的**逐通道中位数**。

    不用均值：格子里可能压到色号文字或描边，中位数不会被这些少数像素拉偏。
    也不用全格：边缘有缝隙和抗锯齿。
    """
    mx = max(1, (x1 - x0) // 4)
    my = max(1, (y1 - y0) // 4)
    patch = rgb[y0 + my:y1 - my, x0 + mx:x1 - mx]
    if patch.size == 0:
        patch = rgb[y0:y1, x0:x1]
    flat = patch.reshape(-1, 3)
    return np.median(flat, axis=0)


def scan_pattern(
    img: Image.Image,
    *,
    grid_w: int,
    grid_h: int | None = None,
    brand: str = "mard",
    pal: Palette | None = None,
    bbox: tuple[int, int, int, int] | None = None,
) -> dict:
    """把图纸识别成网格。返回 {grid, palette, stats, box}。

    grid_w 必填 —— 自动估格数在真实截图上很容易被图例/坐标带偏，
    与其给一个看起来能用、实际错位的图，不如让用户看一眼图纸自己填（PDF 上都印着）。
    """
    import cv2

    img = img.convert("RGB")
    rgb = np.asarray(img, dtype=np.uint8)
    H, W = rgb.shape[:2]

    box = bbox or _content_bbox(rgb)
    if box is None:
        raise ValueError("图里找不到内容区域（整张图颜色太单一）")
    bx0, by0, bx1, by1 = box
    if bx1 - bx0 < grid_w or by1 - by0 < 2:
        raise ValueError("内容区域太小，格数填多了？")

    gw = max(2, int(grid_w))
    cw = (bx1 - bx0) / gw
    if grid_h:
        gh = max(2, int(grid_h))
    else:
        # 拼豆格子物理上是正方形，所以用**格宽**推格高，比按内容区
        # 长宽比推算准（长宽比法实测会差 1 格，整张图就错位了）
        gh = max(2, int(round((by1 - by0) / max(1e-6, cw))))
    ch = (by1 - by0) / gh

    palette = pal or load_palette(brand)
    pal_lab = palette.lab
    grid = np.zeros((gh, gw), dtype=np.int32)
    de_sum = 0.0
    for j in range(gh):
        y0 = int(by0 + j * ch)
        y1 = int(by0 + (j + 1) * ch)
        for i in range(gw):
            x0 = int(bx0 + i * cw)
            x1 = int(bx0 + (i + 1) * cw)
            col = _cell_color(rgb, x0, y0, x1, y1)
            lab = rgb_to_lab(col[None, :].astype(np.uint8))
            d = ciede2000(lab, pal_lab)
            idx = int(d.argmin())
            grid[j, i] = idx
            de_sum += float(d[idx])

    cells = gw * gh
    return {
        "grid": grid,
        "palette": palette,
        "box": {"x": bx0, "y": by0, "w": bx1 - bx0, "h": by1 - by0},
        "stats": {
            "cells": cells,
            "colors": int(len(set(grid.ravel().tolist()))),
            # 自检色差：每格原色与其匹配色号的平均 ΔE。越低说明识别越可信
            "match_de": round(de_sum / max(cells, 1), 2),
            "cell_px": [round(cw, 1), round(ch, 1)],
        },
    }


def compare_to_truth(scan_grid: np.ndarray, truth: np.ndarray, pal: Palette) -> dict:
    """闭环验证用：识别结果与原网格逐格比对。

    两张网格可能来自不同色板索引，所以按**色号字符串**比对，不按索引。
    """
    if scan_grid.shape != truth.shape:
        return {"same_shape": False, "shape": [list(scan_grid.shape), list(truth.shape)]}
    a = scan_grid.ravel()
    b = truth.ravel()
    ok = 0
    for x, y in zip(a, b):
        if pal.codes[int(x)] == pal.codes[int(y)]:
            ok += 1
    return {"same_shape": True, "cells": int(len(a)), "exact": ok,
            "accuracy": round(ok / max(len(a), 1) * 100, 2)}
