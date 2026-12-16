"""网格层清理：近色合并 + 去斑。

这两步解决的是"图纸看起来脏"的两个不同来源，缺一不可：

- **近色合并**：色板设计阶段允许两个簇心落到实体色卡的相邻色号上
  （实测 logo 题图里 `R6` 与 `B19` 只差 ΔE 1.35、`R16` 与 `C15` 差 3.71），
  量化时同一片区域会在两者之间来回跳，于是本来该是纯色的地方变成"磨砂"质感。
  合并之后色号更少、换色更少，肉眼几乎看不出差别。
- **去斑**：面积 ≤2 颗的低对比散点并入周围主色。

## 为什么不能只靠 `clean_regions`

`clean_regions` 已经在做"小区块并入邻居"，但它有两处不适用于图形题图：

1. **它带色度豁免**（`protect_chroma≈16`）。豁免本来是为了保住车架、尾灯这类
   细窄的品牌色，但图形题图里的碎点恰好也常是"淡蓝/淡青"这种中低饱和色，
   于是全部逃过吞并 —— 实测 logo 题图开 `min_region=4` 只吃掉 14 块，
   孤立豆从 3.62% 只降到 3.33%。
2. **它依赖 OpenCV**。`opencv-python-headless` 虽然在 requirements 里，但本地/
   精简部署缺失时 `clean_regions` 会静默返回原图（历史坑：整条 `min_region`
   参数变成装饰）。这里改用 scipy.ndimage，不引新依赖。

## 去斑判据为什么要看色差，而不是只看面积

面积小 ≠ 该删。文字笔画、眼睛高光、logo 上的小圆点都是"1~2 颗豆"，
但它们是**高对比**的语义元素；而散点是与邻居**几乎同色**的量化噪声。

实测（`logo_bestu`，64×64，G 档）：

| max_area | max_de | 吃掉块数 | 孤立豆 | 异色边界 | 逐格色差 |
|---|---|---|---|---|---|
| — | — | 0 | 3.33% | 1520 | 3.59 |
| 2 | 18 | 48 | 2.45% | 1375 | 3.69 |
| 2 | 25 | 151 | 0.16% | 1148 | 4.11 |

`max_de=25` 看起来指标更漂亮，但被吞掉的块里相当一部分是「BestU」的笔画 ——
文字直接消失。18 是"清掉散点、留住笔画"的分界，所以默认取 18。
"""
from __future__ import annotations

import numpy as np
from scipy import ndimage

from .color import ciede2000
from .gridops import color_counts, used_indices
from .palette import Palette

# 4 邻域结构：斜对角不算相连。拼豆的物理相邻只有上下左右，
# 而且 `isolated_ratio` / `edge_length` 也用 4 邻域，口径必须一致。
_CROSS = ndimage.generate_binary_structure(2, 1)


def merge_close_colors(
    grid: np.ndarray,
    pal: Palette,
    min_de: float = 5.0,
) -> tuple[np.ndarray, int]:
    """
    把色差小于 min_de 的两个在用色号合成一个（保留用量大的那个）。

    贪心从"最像的一对"开始合，合完重新计算（合并会改变用量，可能让
    下一对的关系变化）。返回 (新网格, 合并掉的颜色数)。

    5.0 的依据：CIEDE2000 的 JND 约 2.3，5 已经"并排能看出不同"，
    但作为同一块布料上的两个豆子，肉眼分不出，纯粹是白多买一包色。
    """
    if len(pal) == 0:
        return grid, 0

    counts, _ = color_counts(grid, len(pal))
    alive = [int(i) for i in used_indices(counts)]
    if len(alive) < 2:
        return grid, 0

    lut = np.arange(len(pal))
    merged = 0
    while len(alive) > 1:
        d = ciede2000(pal.lab[alive][:, None, :], pal.lab[alive][None, :, :])
        np.fill_diagonal(d, np.inf)
        i, j = np.unravel_index(int(d.argmin()), d.shape)
        if float(d[i, j]) >= min_de:
            break
        a, b = alive[i], alive[j]
        keep, drop = (a, b) if counts[a] >= counts[b] else (b, a)
        lut[lut == drop] = keep          # 之前已并入 drop 的，一起改投 keep
        counts[keep] += counts[drop]
        counts[drop] = 0
        alive.remove(drop)
        merged += 1

    if merged == 0:
        return grid, 0
    g = lut[np.asarray(grid)]
    return g.astype(np.int32), merged


def _dominant_neighbor(grid: np.ndarray, comp: np.ndarray) -> int:
    """包裹该连通块的一圈里，出现次数最多的色号（空格不算候选）。"""
    ring = ndimage.binary_dilation(comp, structure=_CROSS) & ~comp
    nb = grid[ring]
    nb = nb[nb >= 0]
    if nb.size == 0:
        return -1
    vals, counts = np.unique(nb, return_counts=True)
    return int(vals[int(counts.argmax())])


def despeckle(
    grid: np.ndarray,
    pal: Palette,
    max_area: int = 2,
    max_de: float = 18.0,
    passes: int = 2,
) -> tuple[np.ndarray, int, int]:
    """
    把面积 ≤ max_area 且与包围主色 ΔE ≤ max_de 的连通块并入该主色。

    返回 (新网格, 被吞掉的连通块数, 被改写的格数)。
    空格（-1）既不作为源也不作为目标：擦出来的洞不会被填回去。
    """
    if max_area <= 0:
        return grid, 0, 0

    g = np.asarray(grid, dtype=np.int32).copy()
    removed_blocks = 0
    removed_cells = 0

    for _ in range(max(1, passes)):
        changed = 0
        for v in np.unique(g):
            if v < 0:
                continue
            labels, n = ndimage.label(g == v, structure=_CROSS)
            if n == 0:
                continue
            sizes = np.bincount(labels.ravel(), minlength=n + 1)
            for k in range(1, n + 1):
                if sizes[k] > max_area:
                    continue
                comp = labels == k
                tgt = _dominant_neighbor(g, comp)
                if tgt < 0 or tgt == v:
                    continue
                de = float(ciede2000(pal.lab[v][None, :], pal.lab[tgt][None, :])[0])
                if de > max_de:
                    continue
                g[comp] = tgt
                changed += int(sizes[k])
                removed_blocks += 1
        removed_cells += changed
        if changed == 0:
            break

    return g, removed_blocks, removed_cells


def cleanup_grid(
    grid: np.ndarray,
    pal: Palette,
    min_de: float = 5.0,
    max_area: int = 2,
    max_de: float = 18.0,
) -> tuple[np.ndarray, dict]:
    """近色合并 → 去斑。返回 (新网格, 统计)。"""
    g, merged = merge_close_colors(grid, pal, min_de=min_de)
    g, blocks, cells = despeckle(g, pal, max_area=max_area, max_de=max_de)
    return g, {"colors_merged": merged, "specks_removed": blocks, "speck_cells": cells}
