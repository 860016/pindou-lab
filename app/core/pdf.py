"""
矢量 PDF 图纸导出 —— 直接写 PDF 内容流，不引入 reportlab 之类的重依赖。

为什么不用「Pillow 拼图存 PDF」：位图 PDF 放大到 A4 之后格线会发虚，印刷厂排版
还要重新描边。这里每颗豆画成一个矩形、色号是真实文字（Helvetica），放大任意倍
都清晰，文件也只有几十 KB（内容流做了 Flate 压缩）。

版式：
  - 图纸页：坐标尺 + 5 格加粗线 + 分板边框；给了 board 就按板切页，一页一块板
  - 图例页：色号 / 色块 / 颗数 / 占比，采购照着这张表数就行
PDF 只写 ASCII 文字（Helvetica 无中文字形），中文标题由前端自己加，避免满屏豆腐块。
"""
from __future__ import annotations

import math
import zlib

import numpy as np

from .palette import Palette

# A4 纵向（pt）
PAGE_W, PAGE_H = 595.28, 841.89
M_LEFT = M_RIGHT = 26.0
M_TOP = 40.0          # 标题区
M_BOTTOM = 30.0       # 页脚
RULER = 17.0          # 左侧行号 / 顶部列号占位
MIN_CELL = 15.0       # 再小色号就印不清了（4pt 以下），宁可切页
PREF_CELL = 18.0      # 需要切页时的基准格宽（≈6.3mm，接近实体豆间距）
MAX_CELL = 22.0

# Helvetica 字宽（AFM，单位 1/1000 em），用于把色号在格子里居中
_HW = {
    32: 278, 33: 278, 34: 355, 35: 556, 36: 556, 37: 889, 38: 667, 39: 191,
    40: 333, 41: 333, 42: 389, 43: 584, 44: 278, 45: 333, 46: 278, 47: 278,
    58: 278, 59: 278, 60: 584, 61: 584, 62: 584, 63: 556, 64: 1015,
    65: 667, 66: 667, 67: 722, 68: 722, 69: 667, 70: 611, 71: 778, 72: 722,
    73: 278, 74: 500, 75: 667, 76: 556, 77: 833, 78: 722, 79: 778, 80: 667,
    81: 778, 82: 722, 83: 667, 84: 611, 85: 722, 86: 667, 87: 944, 88: 667,
    89: 667, 90: 611,
    91: 278, 92: 278, 93: 278, 94: 469, 95: 556, 96: 333,
    97: 556, 98: 556, 99: 500, 100: 556, 101: 556, 102: 278, 103: 556,
    104: 556, 105: 222, 106: 222, 107: 500, 108: 222, 109: 833, 110: 556,
    111: 556, 112: 556, 113: 556, 114: 333, 115: 500, 116: 278, 117: 556,
    118: 500, 119: 722, 120: 500, 121: 500, 122: 500,
    123: 334, 124: 260, 125: 334, 126: 584,
}
for _c in range(48, 58):      # 0-9 等宽 556
    _HW[_c] = 556


def text_width(s: str, size: float) -> float:
    """估算字符串排版宽度，只用于居中；非 ASCII 字符按 556 兜底。"""
    return sum(_HW.get(ord(ch), 556) for ch in s) * size / 1000.0


def _esc(s: str) -> str:
    return s.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")


def _f(x: float) -> str:
    """数字压缩：去掉多余小数位，减小内容流体积。"""
    return f"{x:.2f}".rstrip("0").rstrip(".")


def _gray(v: float) -> str:
    return _f(v)


class _Stream:
    """PDF 内容流构造器。对外用「左上角原点、y 向下」的坐标，写进流里再翻成 PDF 坐标。"""

    def __init__(self) -> None:
        self.buf: list[str] = []

    # ---- 基础绘制 ----
    def rect(self, x, y, w, h, rgb: tuple[float, float, float], on=True) -> None:
        r, g, b = rgb
        op = "f" if on else "S"
        self.buf.append(
            f"{_f(r)} {_f(g)} {_f(b)} rg {_f(r)} {_f(g)} {_f(b)} RG "
            f"{_f(x)} {_f(PAGE_H - y - h)} {_f(w)} {_f(h)} re {op}"
        )

    def stroke_rect(self, x, y, w, h, gray: float, width: float = 0.5) -> None:
        self.buf.append(
            f"{_gray(gray)} G {_f(width)} w {_f(x)} {_f(PAGE_H - y - h)} {_f(w)} {_f(h)} re S"
        )

    def line(self, x1, y1, x2, y2, gray: float, width: float = 0.5) -> None:
        self.buf.append(
            f"{_gray(gray)} G {_f(width)} w {_f(x1)} {_f(PAGE_H - y1)} m "
            f"{_f(x2)} {_f(PAGE_H - y2)} l S"
        )

    def text(self, x, y, s: str, size: float = 7, gray: float = 0, bold: bool = False,
             center: bool = False, max_w: float | None = None) -> None:
        """y 是文字顶端；center=True 时按估算宽度水平居中。"""
        if not s:
            return
        if max_w is not None:
            while size > 3 and text_width(s, size) > max_w:
                size -= 0.25
        if center:
            x -= text_width(s, size) / 2
        font = "F2" if bold else "F1"
        base = y + size * 0.82
        self.buf.append(
            f"BT /{font} {_f(size)} Tf {_gray(gray)} g 1 0 0 1 {_f(x)} {_f(PAGE_H - base)} Tm "
            f"({_esc(s)}) Tj ET"
        )

    def raw(self, s: str) -> None:
        self.buf.append(s)

    def data(self) -> bytes:
        return ("\n".join(self.buf)).encode("latin-1", "replace")


def _assemble(pages: list[bytes]) -> bytes:
    """把每页内容流组装成完整 PDF：catalog / pages / 两个字体 / 每页一个 page + 一个 content。"""
    n = len(pages)
    first = 5                      # 1 catalog, 2 pages, 3 F1, 4 F2
    kids = [first + 2 * i for i in range(n)]

    objs: list[bytes] = []
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objs.append(
        ("<< /Type /Pages /Count %d /Kids [%s] >>" % (n, " ".join(f"{k} 0 R" for k in kids))).encode()
    )
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")

    for i, stream in enumerate(pages):
        content_no = kids[i] + 1
        objs.append(
            (
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %s %s] "
                "/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents %d 0 R >>"
                % (_f(PAGE_W), _f(PAGE_H), content_no)
            ).encode()
        )
        packed = zlib.compress(stream, 9)
        objs.append(
            b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(packed)
            + packed
            + b"\nendstream"
        )

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"

    xref_at = len(out)
    out += b"xref\n0 %d\n" % (len(objs) + 1)
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref_at)
    return bytes(out)


def _luma(rgb_row) -> float:
    """感知亮度，决定色号用黑字还是白字（和 SVG 导出同一套阈值）。"""
    r, g, b = (float(v) for v in rgb_row)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _fit(grid: np.ndarray, board: int) -> tuple[float, int, int, int]:
    """
    算格子边长与每页格数。

    - 给了 board：一页一块板，格宽撑满但不超过 22pt
    - 没给 board：先试「整图缩进一页」，缩到 15pt 以下就改切页，
      切页时按 18pt 排（一行恰好 29 格左右，和实体板宽度接近）
    """
    H, W = grid.shape
    usable_w = PAGE_W - M_LEFT - M_RIGHT - RULER
    usable_h = PAGE_H - M_TOP - M_BOTTOM - RULER - 12

    if board and board > 0:
        tile = int(board)
        cell = min(MAX_CELL, usable_w / tile, usable_h / tile)
        return cell, tile, math.ceil(W / tile), math.ceil(H / tile)

    cell = min(MAX_CELL, usable_w / W, usable_h / H)
    if cell >= MIN_CELL:
        return cell, max(W, H), 1, 1

    cell = PREF_CELL
    tile = max(1, int(usable_w // cell))
    return cell, tile, math.ceil(W / tile), math.ceil(H / tile)


def _draw_grid_page(
    st: _Stream, grid: np.ndarray, pal: Palette, *, cell: float, tile: int,
    tx: int, ty: int, codes: bool, board: int, title: str, subtitle: str,
    page_no: int, page_total: int,
) -> None:
    H, W = grid.shape
    gx0 = M_LEFT + RULER
    gy0 = M_TOP + RULER
    x0, y0 = tx * tile, ty * tile
    x1, y1 = min(W, x0 + tile), min(H, y0 + tile)

    st.text(M_LEFT, M_TOP - 22, title, 12, 0.1, bold=True, max_w=PAGE_W - M_LEFT - M_RIGHT)
    st.text(M_LEFT, M_TOP - 8, subtitle, 7.5, 0.42)

    # 列号：每 5 格标一次（1 基），首尾必标
    for x in range(x0, x1):
        if (x + 1) % 5 == 0 or x in (x0, x1 - 1, W - 1):
            cx = gx0 + (x - x0 + 0.5) * cell
            st.text(cx, gy0 - 9, str(x + 1), 6, 0.45, center=True, max_w=cell * 1.6)
    # 行号
    for y in range(y0, y1):
        if (y + 1) % 5 == 0 or y in (y0, y1 - 1, H - 1):
            cy = gy0 + (y - y0 + 0.5) * cell
            label = str(y + 1)
            st.text(M_LEFT + RULER - 3 - text_width(label, 6), cy - 2.6, label, 6, 0.45, max_w=RULER - 2)

    # 单元格
    inset = 0.28
    fs = min(6.6, cell * 0.36)
    for y in range(y0, y1):
        for x in range(x0, x1):
            i = int(grid[y, x])
            px = gx0 + (x - x0) * cell
            py = gy0 + (y - y0) * cell
            if i < 0:                                  # 空格：浅灰底表示钉位，不放豆
                st.rect(px + inset, py + inset, cell - 2 * inset, cell - 2 * inset, (0.955, 0.965, 0.96))
                continue
            rgb = pal.rgb[i]
            c = (float(rgb[0]) / 255.0, float(rgb[1]) / 255.0, float(rgb[2]) / 255.0)
            st.rect(px + inset, py + inset, cell - 2 * inset, cell - 2 * inset, c)
            if codes and cell >= 10:
                st.text(px + cell / 2, py + (cell - fs) / 2 - 0.4, pal.codes[i], fs,
                        0.05 if _luma(rgb) > 140 else 0.95, center=True)

    # 5 格辅助线 + 板边框
    for x in range(x0, x1 + 1):
        if x % 5 == 0:
            st.line(gx0 + (x - x0) * cell, gy0, gx0 + (x - x0) * cell, gy0 + (y1 - y0) * cell, 0.55, 0.6)
    for y in range(y0, y1 + 1):
        if y % 5 == 0:
            st.line(gx0, gy0 + (y - y0) * cell, gx0 + (x1 - x0) * cell, gy0 + (y - y0) * cell, 0.55, 0.6)
    st.stroke_rect(gx0, gy0, (x1 - x0) * cell, (y1 - y0) * cell, 0.15, 1.2)

    # 页面下方还有地方就摆「本页用量」：分板打印时照着这一小块配豆，不用翻末页清单
    _draw_page_usage(st, grid, pal, x0, x1, y0, y1, top=gy0 + (y1 - y0) * cell + 8,
                     bottom=PAGE_H - M_BOTTOM - 6)

    st.line(M_LEFT, PAGE_H - M_BOTTOM + 6, PAGE_W - M_RIGHT, PAGE_H - M_BOTTOM + 6, 0.8, 0.4)
    st.text(M_LEFT, PAGE_H - M_BOTTOM + 10,
            f"pindou-lab  |  {W} x {H}  |  page {page_no} / {page_total}", 7, 0.45)
    tail = f"cols {x0 + 1}-{x1}  rows {y0 + 1}-{y1}"
    if board and board > 0:
        tail += f"  |  board {tx + 1},{ty + 1}"
    st.text(PAGE_W - M_RIGHT - text_width(tail, 7), PAGE_H - M_BOTTOM + 10, tail, 7, 0.45)


def _draw_page_usage(st: _Stream, grid, pal: Palette, x0: int, x1: int, y0: int, y1: int,
                     top: float, bottom: float) -> None:
    """本页用色小表：标题 + 3 列均衡排布；空间不够就只画能放下的，其余提示看末页清单。"""
    space = bottom - top
    row_h = 15.0
    rows = int((space - 30) // row_h)
    if rows < 1:
        return

    tile = grid[y0:y1, x0:x1]
    tile = tile[tile >= 0]
    if tile.size == 0:
        return
    counts = np.bincount(tile, minlength=len(pal))
    used = [int(i) for i in np.argsort(counts)[::-1] if counts[i] > 0]

    st.text(M_LEFT, top, f"this page  {int(counts.sum())} beads  {len(used)} colors", 8, 0.25, bold=True)
    st.line(M_LEFT, top + 10, PAGE_W - M_RIGHT, top + 10, 0.75, 0.4)

    shown = used[: rows * 3]
    per_col = max(1, math.ceil(len(shown) / 3.0))
    col_w = (PAGE_W - M_LEFT - M_RIGHT) / 3.0
    for n, i in enumerate(shown):
        col, row = divmod(n, per_col)
        px = M_LEFT + col * col_w
        py = top + 18 + row * row_h
        rgb = pal.rgb[i]
        st.rect(px, py, 9, 9, (float(rgb[0]) / 255, float(rgb[1]) / 255, float(rgb[2]) / 255))
        st.stroke_rect(px, py, 9, 9, 0.7, 0.3)
        st.text(px + 13, py + 0.6, f"{pal.codes[i]}  x{int(counts[i])}", 8, 0.2)
    if len(used) > len(shown):
        st.text(M_LEFT, top + 18 + per_col * row_h + 3,
                f"... and {len(used) - len(shown)} more colors (see bead list)", 7, 0.5)


def _draw_legend_pages(
    grid: np.ndarray, pal: Palette, *, brand: str, page_start: int, page_total: int,
) -> list[bytes]:
    """图例 / 采购清单：色号、色块、颗数、占比。一页放不下就续页。"""
    counts = np.bincount(grid.ravel().clip(min=0), minlength=len(pal))
    empty = int((grid < 0).sum())
    used = [i for i in np.argsort(counts)[::-1] if counts[i] > 0]
    total = int(counts.sum())

    per_page = 34
    chunks = [used[i:i + per_page] for i in range(0, len(used), per_page)] or [[]]
    out: list[bytes] = []

    for ci, chunk in enumerate(chunks):
        st = _Stream()
        head = "Bead list" if ci == 0 else "Bead list (cont.)"
        st.text(M_LEFT, M_TOP - 22, head, 12, 0.1, bold=True)
        st.text(M_LEFT, M_TOP - 8,
                f"{brand}  |  {len(used)} colors  |  {total} beads"
                + (f"  |  {empty} empty cells" if empty else ""),
                7.5, 0.42)

        col_x = [M_LEFT, M_LEFT + 92, M_LEFT + 158, M_LEFT + 246, M_LEFT + 330]
        heads = ["SWATCH", "CODE", "BEADS", "SHARE", "HEX"]
        top = M_TOP + 12
        for cx, h in zip(col_x, heads):
            st.text(cx, top, h, 7, 0.35, bold=True)
        st.line(M_LEFT, top + 11, PAGE_W - M_RIGHT, top + 11, 0.55, 0.6)

        row_h = 15.0
        for r, i in enumerate(chunk):
            y = top + 17 + r * row_h
            rgb = pal.rgb[i]
            c = (float(rgb[0]) / 255.0, float(rgb[1]) / 255.0, float(rgb[2]) / 255.0)
            st.rect(col_x[0], y, 10, 10, c)
            st.stroke_rect(col_x[0], y, 10, 10, 0.6, 0.4)
            st.text(col_x[1], y + 1.2, pal.codes[i], 8, 0.12, bold=True)
            st.text(col_x[2], y + 1.2, str(int(counts[i])), 8, 0.2)
            st.text(col_x[3], y + 1.2, f"{counts[i] / max(total, 1) * 100:.1f}%", 8, 0.2)
            st.text(col_x[4], y + 1.2, "#%02X%02X%02X" % (int(rgb[0]), int(rgb[1]), int(rgb[2])), 7.5, 0.45)

        st.line(M_LEFT, PAGE_H - M_BOTTOM + 6, PAGE_W - M_RIGHT, PAGE_H - M_BOTTOM + 6, 0.8, 0.4)
        st.text(M_LEFT, PAGE_H - M_BOTTOM + 10,
                f"pindou-lab  |  page {page_start + ci} / {page_total}", 7, 0.45)
        out.append(st.data())
    return out


def render_pdf(
    grid: np.ndarray,
    pal: Palette,
    *,
    codes: bool = True,
    board: int = 0,
    title: str = "Bead Pattern",
    brand: str = "MARD",
) -> bytes:
    """
    生成图纸 PDF（bytes）。board>0 时按板切页，一页一块板，方便逐板拼。
    title / brand 只允许 ASCII，中文会掉字形，前端自己在外层显示。
    """
    H, W = grid.shape
    cell, tile, nx, ny = _fit(grid, board)
    grid_pages = nx * ny

    subtitle = f"{brand}  |  grid {W} x {H}  |  cell {cell:.1f}pt"
    if board and board > 0:
        subtitle += f"  |  {board} x {board} per board ({nx} x {ny} pages)"
    else:
        subtitle += "  |  " + ("single page" if grid_pages == 1 else f"{nx} x {ny} pages")

    # 先算总页数：图纸页 + 图例页（图例页数取决于用色数）
    used_colors = int(len(np.unique(grid[grid >= 0])))
    legend_pages = max(1, math.ceil(used_colors / 34))
    page_total = grid_pages + legend_pages

    pages: list[bytes] = []
    for ty in range(ny):
        for tx in range(nx):
            st = _Stream()
            _draw_grid_page(
                st, grid, pal, cell=cell, tile=tile, tx=tx, ty=ty, codes=codes, board=board,
                title=title, subtitle=subtitle, page_no=len(pages) + 1, page_total=page_total,
            )
            pages.append(st.data())

    pages += _draw_legend_pages(
        grid, pal, brand=brand, page_start=len(pages) + 1, page_total=page_total,
    )
    return _assemble(pages)


def render_csv(grid: np.ndarray, pal: Palette, *, brand: str = "MARD",
               bom: dict | None = None) -> str:
    """
    带 BOM 的 CSV：上半是用量清单，空行分隔后是逐行色号（空格留空）。
    Excel / WPS 直接双击能打开，也方便自己做采购表。

    传了 bom 就在用量表末尾加一列「建议购买」（含损耗），不加列时与原格式兼容。
    """
    H, W = grid.shape
    counts = np.bincount(grid.ravel().clip(min=0), minlength=len(pal))
    empty = int((grid < 0).sum())
    used = [i for i in np.argsort(counts)[::-1] if counts[i] > 0]
    total = int(counts.sum())
    buy_by_code = {it["code"]: it["buy"] for it in (bom or {}).get("items", [])}

    lines = [
        f"# pindou-lab bead pattern,{brand},{W} x {H},{len(used)} colors,{total} beads,{empty} empty",
    ]
    if bom:
        sz = bom["size"]
        lines.append(
            f"# size {sz['cm'][0]} x {sz['cm'][1]} cm ({bom['bead_mm']:g}mm bead), "
            f"boards {bom['boards']['cols']} x {bom['boards']['rows']} "
            f"({bom['boards']['total']} pcs), buy {bom['totals']['buy']}"
        )
    lines.append("# section 1: bead list")
    lines.append("number,code,hex,count,share" + (",buy" if bom else ""))
    for n, i in enumerate(used, start=1):
        rgb = pal.rgb[i]
        hexc = "#%02X%02X%02X" % (int(rgb[0]), int(rgb[1]), int(rgb[2]))
        row = f"{n},{pal.codes[i]},{hexc},{int(counts[i])},{counts[i] / max(total, 1) * 100:.2f}"
        if bom:
            row += f",{buy_by_code.get(pal.codes[i], '')}"
        lines.append(row)
    lines += ["", "# section 2: chart (empty cell = blank)", ",," + ",".join(str(x + 1) for x in range(W))]
    for y in range(H):
        row = ["" if grid[y, x] < 0 else pal.codes[int(grid[y, x])] for x in range(W)]
        lines.append(f"{y + 1},," + ",".join(row))
    return "\n".join(lines) + "\n"


def render_project(grid: np.ndarray, pal: Palette, *, brand: str, stats: dict | None = None) -> dict:
    """
    可回读的工程文件：只存色号与元信息，不存像素。
    导入时按色号重建网格，所以换机器、换色卡版本都能对上（缺色号才报错）。
    """
    import datetime as _dt

    H, W = grid.shape
    cells = ["" if v < 0 else pal.codes[int(v)] for v in grid.ravel()]
    counts = np.bincount(grid.ravel().clip(min=0), minlength=len(pal))
    return {
        "schema": "pindou-project/1",
        "created": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "generator": "pindou-lab",
        "brand": brand,
        "palette": pal.label,
        "width": W,
        "height": H,
        "empty": int((grid < 0).sum()),
        "colors": [
            {
                "code": pal.codes[i],
                "hex": "#%02X%02X%02X" % tuple(int(v) for v in pal.rgb[i]),
                "count": int(counts[i]),
            }
            for i in used_order(counts)
        ],
        "cells": cells,
        "stats": stats or {},
    }


def used_order(counts: np.ndarray) -> list[int]:
    return [i for i in np.argsort(counts)[::-1] if counts[i] > 0]
