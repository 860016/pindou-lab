"""矢量导出：SVG 图纸（坐标 + 可选色号标注 + 分板线 + 图例），印刷不限分辨率。"""
from __future__ import annotations

import numpy as np

from .gridops import color_counts, safe_index, used_indices
from .palette import Palette


def _text_color(lab_l: float) -> str:
    return "#111111" if lab_l > 55 else "#ffffff"


def render_svg(
    grid: np.ndarray,
    pal: Palette,
    cell: int = 24,
    codes: bool = True,
    board: int = 0,
    title: str = "Bead Pattern",
) -> str:
    H, W = grid.shape
    left, top = 44, 56
    gw, gh = W * cell, H * cell
    safe = safe_index(grid)
    counts, empty = color_counts(grid, len(pal))
    used = used_indices(counts)

    cols = 4
    row_h = 26
    rows_per_col = max(1, int(np.ceil(len(used) / cols)))
    legend_h = 40 + rows_per_col * row_h
    total_w = max(gw + left + 20, 760)
    total_h = top + gh + legend_h + 16

    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{total_w}" height="{total_h}" '
        f'viewBox="0 0 {total_w} {total_h}" font-family="sans-serif">',
        f'<rect width="{total_w}" height="{total_h}" fill="#ffffff"/>',
        f'<text x="{left}" y="24" font-size="16" font-weight="bold" fill="#111">{title}</text>',
        f'<text x="{left}" y="42" font-size="11" fill="#666">{W} x {H} beads | {len(used)} colors | {int(counts.sum())} pieces'
        + (f' | {empty} empty' if empty else "")
        + "</text>",
    ]

    # 单元格（空格不画：那里不放豆）
    for y in range(H):
        for x in range(W):
            if grid[y, x] < 0:
                continue
            i = int(safe[y, x])
            hexc = "#%02X%02X%02X" % tuple(int(v) for v in pal.rgb[i])
            px, py = left + x * cell, top + y * cell
            out.append(f'<rect x="{px}" y="{py}" width="{cell}" height="{cell}" fill="{hexc}"/>')
            if codes:
                out.append(
                    f'<text x="{px + cell / 2}" y="{py + cell / 2 + cell * 0.13}" '
                    f'font-size="{cell * 0.36:.1f}" text-anchor="middle" '
                    f'fill="{_text_color(float(pal.lab[i, 0]))}">{pal.codes[i]}</text>'
                )

    # 网格线
    for x in range(W + 1):
        major = x % 5 == 0
        px = left + x * cell
        out.append(f'<line x1="{px}" y1="{top}" x2="{px}" y2="{top + gh}" '
                   f'stroke="{"#555" if major else "#bbb"}" stroke-width="{1 if major else 0.4}"/>')
    for y in range(H + 1):
        major = y % 5 == 0
        py = top + y * cell
        out.append(f'<line x1="{left}" y1="{py}" x2="{left + gw}" y2="{py}" '
                   f'stroke="{"#555" if major else "#bbb"}" stroke-width="{1 if major else 0.4}"/>')

    # 坐标
    for x in range(0, W, 5):
        out.append(f'<text x="{left + x * cell + 2}" y="{top - 6}" font-size="9" fill="#888">{x + 1}</text>')
    for y in range(0, H, 5):
        out.append(f'<text x="{left - 6}" y="{top + y * cell + cell / 2 + 3}" font-size="9" fill="#888" text-anchor="end">{y + 1}</text>')

    # 分板线（标准拼豆板 29×29）
    if board > 0:
        bx = 0
        while bx < W:
            by = 0
            while by < H:
                bw, bh = min(board, W - bx), min(board, H - by)
                out.append(
                    f'<rect x="{left + bx * cell}" y="{top + by * cell}" width="{bw * cell}" height="{bh * cell}" '
                    f'fill="none" stroke="#cc2222" stroke-width="2" stroke-dasharray="6,4"/>'
                )
                out.append(
                    f'<text x="{left + bx * cell + 4}" y="{top + by * cell + 14}" font-size="11" '
                    f'font-weight="bold" fill="#cc2222">{chr(65 + bx // board)}{by // board + 1}</text>'
                )
                by += board
            bx += board

    # 图例
    ly = top + gh + 30
    out.append(f'<text x="{left}" y="{ly - 10}" font-size="12" font-weight="bold" fill="#111">Legend (code / pieces)</text>')
    col_w = max(170, (total_w - left - 20) // cols)
    for k, i in enumerate(used):
        cx = left + (k // rows_per_col) * col_w
        cy = ly + (k % rows_per_col) * row_h
        hexc = "#%02X%02X%02X" % tuple(int(v) for v in pal.rgb[i])
        out.append(f'<rect x="{cx}" y="{cy}" width="16" height="16" fill="{hexc}" stroke="#999" stroke-width="0.5"/>')
        out.append(f'<text x="{cx + 22}" y="{cy + 12}" font-size="11" fill="#111">{pal.codes[i]}  ({int(counts[i])})</text>')

    out.append("</svg>")
    return "\n".join(out)