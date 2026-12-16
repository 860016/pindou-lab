"""采购 / 物料清单：把网格换算成「买多少、多大、几块板」。

三件事，都是拼豆真正动手前必须知道的：

1. **成品尺寸**：格数 × 豆径。midi 豆径 5mm 是行业标准（Hama / Perler / MARD / Artkal 都是），
   mini 是 2.6mm。尺寸算错，做出来摆不进框。
2. **用板数**：多板拼接时板与板的柱子间距连续，所以不需要重叠，直接
   `ceil(W/29) × ceil(H/29)`。29×29 是通用大板（14×14 小板按 4 块抵 1 块算）。
3. **建议购买量**：用量 × (1 + 损耗)。**损耗不是拍脑袋**——拼豆真实的损耗来自
   掉豆、烫坏重做、按色号配货时凑整；社区普遍按 10% 备。这一项做成可调参数。

包装规格**故意不硬编码**：各品牌袋装颗数不同（500/1000/6000 都有），而且同一品牌不同渠道也不同。
编一个"每包 1000 颗"出来，采购时会直接算错钱。所以 `pack_size` 默认 0 = 不按包取整，
只给总颗数；用户填了自己品牌的每包颗数才取整，并且在结果里标明"按 N 颗/包取整"。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from .palette import Palette

# midi 标准豆径 5mm。mini（2.6mm）不在当前色卡里，留成参数以便后续支持。
BEAD_MM = {
    "mard": 5.0,
    "hama": 5.0,
    "perler": 5.0,
    "artkal_m": 5.0,
    "artkal_r": 5.0,
}
DEFAULT_BEAD_MM = 5.0
BOARD_CELLS = 29          # 通用大板 29×29
DEFAULT_WASTE = 0.10      # 备货损耗


def _natural_key(code: str) -> tuple:
    """色号自然排序：A1 < A2 < A10 < B1 < ZG2。

    直接字符串排序会把 A10 排到 A2 前面，照着货架找色号时很别扭。
    """
    letters = "".join(ch for ch in code if ch.isalpha())
    digits = "".join(ch for ch in code if ch.isdigit())
    return (letters, int(digits) if digits else 0, code)


@dataclass
class Bom:
    bead_mm: float
    waste: float
    pack_size: int
    width: int
    height: int
    beads: int
    colors: int
    items: list[dict] = field(default_factory=list)
    totals: dict = field(default_factory=dict)
    size: dict = field(default_factory=dict)
    boards: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "bead_mm": self.bead_mm,
            "waste": self.waste,
            "pack_size": self.pack_size,
            "width": self.width,
            "height": self.height,
            "beads": self.beads,
            "colors": self.colors,
            "items": self.items,
            "totals": self.totals,
            "size": self.size,
            "boards": self.boards,
            "notes": self.notes,
        }


def build_bom(
    grid: np.ndarray,
    pal: Palette,
    *,
    bead_mm: float | None = None,
    waste: float = DEFAULT_WASTE,
    pack_size: int = 0,
    sort: str = "count",
) -> dict:
    """网格 → 采购清单。返回可直接塞进 JSON 的 dict。"""
    grid = np.asarray(grid)
    H, W = grid.shape
    cell = float(bead_mm or BEAD_MM.get(pal.key, DEFAULT_BEAD_MM))
    waste = max(0.0, min(0.5, float(waste)))
    pack = max(0, int(pack_size))

    counts = np.bincount(np.maximum(grid, 0).ravel(), minlength=len(pal))
    used = [i for i in range(len(pal)) if counts[i] > 0]
    beads = int(counts.sum())

    items = []
    for i in used:
        n = int(counts[i])
        want = int(math.ceil(n * (1 + waste)))
        packs = 0
        if pack > 0:
            packs = int(math.ceil(want / pack))
            want = packs * pack
        items.append({
            "code": pal.codes[i],
            "name": pal.names[i],
            "hex": "#%02X%02X%02X" % tuple(int(v) for v in pal.rgb[i]),
            "count": n,
            "buy": want,
            "packs": packs,
            "share": round(n / max(beads, 1) * 100, 2),
        })

    if sort == "code":
        items.sort(key=lambda it: _natural_key(it["code"]))
    elif sort == "name":
        items.sort(key=lambda it: it["name"])
    else:                                   # 默认：用量降序，采购主力在前
        items.sort(key=lambda it: (-it["count"], it["code"]))

    total_buy = sum(it["buy"] for it in items)
    width_mm = W * cell
    height_mm = H * cell
    cols = math.ceil(W / BOARD_CELLS)
    rows = math.ceil(H / BOARD_CELLS)

    # 每块板实际要用多少豆：大图分批施工时，按板准备比一次摊开好
    per_board = []
    for by in range(rows):
        for bx in range(cols):
            sub = grid[by * BOARD_CELLS:(by + 1) * BOARD_CELLS,
                       bx * BOARD_CELLS:(bx + 1) * BOARD_CELLS]
            per_board.append({
                "col": bx + 1, "row": by + 1,
                "label": f"{chr(65 + bx)}{by + 1}",
                "beads": int((sub >= 0).sum()),
            })

    notes = [
        f"尺寸按豆径 {cell:g}mm 算；间距就是豆径本身，不含外框。",
        f"用板按 {BOARD_CELLS}×{BOARD_CELLS} 大方板算，板间不留重叠（柱子间距连续）。"
        f"若用手上的 14×14 小板，块数约 ×4。",
    ]
    if pack > 0:
        notes.append(f"已按 {pack} 颗/包向上取整，合计 {sum(it['packs'] for it in items)} 包。")
    else:
        notes.append("未按包装取整：各品牌袋装颗数不同，填「每包颗数」后才算需要买几包。")

    bom = Bom(
        bead_mm=cell, waste=waste, pack_size=pack,
        width=W, height=H, beads=beads, colors=len(used),
        items=items,
        totals={
            "beads": beads,
            "buy": total_buy,
            "extra": total_buy - beads,
            "packs": sum(it["packs"] for it in items),
            "empty": int((grid < 0).sum()),
        },
        size={
            "mm": [round(width_mm, 1), round(height_mm, 1)],
            "cm": [round(width_mm / 10, 1), round(height_mm / 10, 1)],
            "inch": [round(width_mm / 25.4, 1), round(height_mm / 25.4, 1)],
        },
        boards={
            "cells": BOARD_CELLS,
            "cols": cols, "rows": rows, "total": cols * rows,
            "per_board": per_board,
        },
        notes=notes,
    )
    return bom.as_dict()


def bom_csv(bom: dict, brand: str = "") -> str:
    """采购清单 CSV（带 BOM，Excel 双击直接开）。只含清单与合计，不含图纸。"""
    size = bom["size"]
    lines = [
        f"# pindou-lab BOM,{brand},{bom['width']} x {bom['height']} cells,"
        f"{size['cm'][0]} x {size['cm'][1]} cm,{bom['colors']} colors,{bom['beads']} beads",
        f"# bead {bom['bead_mm']:g}mm, waste {bom['waste'] * 100:.0f}%, "
        f"pack {bom['pack_size'] or 'n/a'}, boards {bom['boards']['cols']} x {bom['boards']['rows']}",
        "code,name,hex,count,buy,packs",
    ]
    for it in bom["items"]:
        lines.append(f"{it['code']},{it['name']},{it['hex']},{it['count']},{it['buy']},"
                     f"{it['packs'] or ''}")
    lines.append(f"TOTAL,,,{bom['totals']['beads']},{bom['totals']['buy']},"
                 f"{bom['totals']['packs'] or ''}")
    return "\n".join(lines) + "\n"
