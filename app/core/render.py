"""图纸渲染：屏幕预览（豆粒质感）与可打印图纸（坐标 + 图例 + 用量）。"""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from pathlib import Path

from .palette import Palette

_FONT_CACHE: dict[int, ImageFont.FreeTypeFont] = {}


def font(size: int):
    if size not in _FONT_CACHE:
        try:
            _FONT_CACHE[size] = ImageFont.load_default(size=size)
        except TypeError:  # 老版本 Pillow
            _FONT_CACHE[size] = ImageFont.load_default()
    return _FONT_CACHE[size]


# Pillow 自带的默认字体没有中文字形，写中文会变成豆腐块。图注里要写中文时走这里。
_CJK_CANDIDATES = [
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/System/Library/Fonts/PingFang.ttc",
]
_CJK_PATH: str | None | bool = False     # False = 还没找过
_CJK_CACHE: dict[int, ImageFont.FreeTypeFont] = {}


def font_cjk(size: int):
    """尽量取一款带中文字形的系统字体；找不到就退回默认字体（英文仍可读）。"""
    global _CJK_PATH
    if _CJK_PATH is False:
        _CJK_PATH = next((p for p in _CJK_CANDIDATES if Path(p).exists()), None)
    if _CJK_PATH is None:
        return font(size)
    if size not in _CJK_CACHE:
        try:
            _CJK_CACHE[size] = ImageFont.truetype(_CJK_PATH, size=size)
        except Exception:  # noqa: BLE001 - 字体损坏/权限问题都退回默认
            return font(size)
    return _CJK_CACHE[size]


def render_preview(grid: np.ndarray, pal: Palette, cell: int = 14, gap: int = 2, bg: tuple | None = None) -> Image.Image:
    """
    带一点豆粒感的屏幕预览，用于网页里即时看效果。

    底色跟着画面亮度走：白底作品（Logo、白底商品图）用浅色缝，
    否则深色缝会把整块白区压成灰，看起来"不干净"。
    空格（-1，编辑器擦出来的无豆格）留空，不画豆。
    """
    from .gridops import safe_index

    H, W = grid.shape
    safe = safe_index(grid)
    bead = grid >= 0
    if bg is None:
        # 有空格的图纸一律用浅底：空格在实物上就是「不放豆」，背景是白板/桌面。
        # 深色底 + 黑豆会让衣服和背景糊成一片，看不出主体边界。
        if (grid < 0).any():
            bg = (246, 247, 245)
        elif bead.any():
            mean_l = float(pal.lab[safe][..., 0][bead].mean())
            bg = (238, 240, 238) if mean_l > 78 else (18, 20, 22)
        else:
            bg = (238, 240, 238)

    w = W * cell + (W - 1) * gap + 24
    h = H * cell + (H - 1) * gap + 24
    img = Image.new("RGB", (w, h), bg)
    d = ImageDraw.Draw(img)
    step = cell + gap
    for y in range(H):
        for x in range(W):
            x0 = 12 + x * step
            y0 = 12 + y * step
            if grid[y, x] < 0:
                # 空格画一个小钉位，否则深色作品上完全看不出"这里没豆"
                r = max(1.5, cell * 0.12)
                cx, cy = x0 + cell / 2, y0 + cell / 2
                pin = (198, 202, 196) if sum(bg) > 380 else (122, 128, 122)
                d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=pin)
                continue
            c = tuple(int(v) for v in pal.rgb[safe[y, x]])
            # 豆色和底色太接近时必须描边：白豆画在浅色缝上会整片消失，
            # 用户会以为图纸缺了一块。只在对比度不足时描，干净作品不会被描成网格。
            near_bg = abs(c[0] - bg[0]) + abs(c[1] - bg[1]) + abs(c[2] - bg[2]) < 96
            if near_bg:
                shade = 0.82 if sum(bg) > 380 else 1.18
                edge = tuple(max(0, min(255, int(v * shade))) for v in c)
                d.rounded_rectangle([x0, y0, x0 + cell - 1, y0 + cell - 1],
                                    radius=max(2, cell // 4), fill=c, outline=edge, width=1)
            else:
                d.rounded_rectangle([x0, y0, x0 + cell - 1, y0 + cell - 1],
                                    radius=max(2, cell // 4), fill=c)
    return img


def render_draft(grid: np.ndarray, pal: Palette, cell: int = 26, title: str = "") -> Image.Image:
    """打印级图纸：单元格 + 坐标 + 5 格加粗网格 + 色号图例 + 用量统计。"""
    from .gridops import color_counts, safe_index, used_indices

    H, W = grid.shape
    left, top, right = 62, 108, 24
    grid_w, grid_h = W * cell, H * cell

    safe = safe_index(grid)
    counts, empty = color_counts(grid, len(pal))
    used = used_indices(counts)

    cols = 3
    row_h = 46
    rows_per_col = max(1, int(np.ceil(len(used) / cols)))
    legend_h = 56 + rows_per_col * row_h
    W_total = max(grid_w + left + right, 820)
    H_total = top + grid_h + legend_h + 28

    img = Image.new("RGB", (W_total, H_total), (255, 255, 255))
    d = ImageDraw.Draw(img)

    # 标题（只用 ASCII，避免默认字体缺字形渲染成方块）
    d.text((left, 24), title or "Bead Pattern", font=font(21), fill=(18, 24, 21))
    info = f"{W} x {H} beads   |   {len(used)} colors   |   {int(counts.sum())} pieces"
    if empty:
        info += f"   |   {empty} empty"
    d.text((left, 54), info, font=font(13), fill=(110, 118, 112))

    gx, gy = left, top

    # 单元格（空格保持白纸，不画色块）
    for y in range(H):
        for x in range(W):
            if grid[y, x] < 0:
                continue
            c = tuple(int(v) for v in pal.rgb[safe[y, x]])
            x0 = gx + x * cell
            y0 = gy + y * cell
            d.rectangle([x0, y0, x0 + cell - 1, y0 + cell - 1], fill=c)

    # 网格线：每 5 格加粗，方便数格
    for x in range(W + 1):
        px = gx + x * cell
        major = x % 5 == 0
        d.line([(px, gy), (px, gy + grid_h)], fill=(70, 76, 72) if major else (208, 213, 209), width=1)
    for y in range(H + 1):
        py = gy + y * cell
        major = y % 5 == 0
        d.line([(gx, py), (gx + grid_w, py)], fill=(70, 76, 72) if major else (208, 213, 209), width=1)

    # 坐标系
    for x in range(0, W, 5):
        d.text((gx + x * cell + 2, gy - 20), str(x + 1), font=font(11), fill=(120, 126, 120))
    for y in range(0, H, 5):
        lbl = str(y + 1)
        tw = d.textlength(lbl, font=font(11))
        d.text((gx - 10 - tw, gy + y * cell + cell // 2 - 7), lbl, font=font(11), fill=(120, 126, 120))

    # 图例
    ly = gy + grid_h + 46
    d.text((left, ly - 26), "Bead legend (code / pieces)", font=font(13), fill=(18, 24, 21))
    col_w = max(210, (W_total - left - right) // cols)
    for k, idx in enumerate(used):
        cx = left + (k // rows_per_col) * col_w
        cy = ly + (k % rows_per_col) * row_h
        d.rectangle([cx, cy + 6, cx + 20, cy + 26], fill=tuple(int(v) for v in pal.rgb[idx]),
                    outline=(140, 145, 140))
        d.text((cx + 28, cy + 1), str(pal.codes[idx]), font=font(13), fill=(18, 24, 21))
        d.text((cx + 28, cy + 25), f"{int(counts[idx])} pcs", font=font(11), fill=(120, 126, 120))

    return img


def contact_sheet(items: list[tuple[str, Image.Image]], pad: int = 14) -> Image.Image:
    """横向拼图，用于对比不同档位的输出。"""
    h = max(im.height for _, im in items)
    w = sum(im.width for _, im in items) + pad * (len(items) + 1)
    sheet = Image.new("RGB", (w, h + 46), (255, 255, 255))
    d = ImageDraw.Draw(sheet)
    x = pad
    for label, im in items:
        sheet.paste(im, (x, 34))
        d.text((x, 12), label, font=font(13), fill=(40, 44, 42))
        x += im.width + pad
    return sheet
