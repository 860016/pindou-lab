"""网格层的通用操作：空格标记与用量统计。

编辑器新增「橡皮」之后，图纸里会出现**不放豆的格子**。约定用 `EMPTY = -1`
表示空格，其余 ≥0 的值仍是色板下标。

为什么单独放一个模块：`render / export / evaluate / session` 四处都要
「数色号用量并跳过空格」，各自手写一遍必然漏一处（历史上漏过 bincount）。
"""
from __future__ import annotations

import numpy as np

EMPTY = -1


def bead_mask(grid: np.ndarray) -> np.ndarray:
    """True = 该格要放豆（非空格）。"""
    return np.asarray(grid) >= 0


def safe_index(grid: np.ndarray) -> np.ndarray:
    """把空格替换成 0，供 `pal.lab[idx]` 这类索引使用（避免 -1 取到末位色）。"""
    g = np.asarray(grid)
    return np.where(g >= 0, g, 0)


def color_counts(grid: np.ndarray, n_pal: int) -> tuple[np.ndarray, int]:
    """返回 (counts[P], empty_count)。空格不计入任何色号。"""
    g = np.asarray(grid)
    bead = g[g >= 0]
    if bead.size:
        counts = np.bincount(bead.astype(np.int64), minlength=n_pal)
        if counts.size > n_pal:
            counts = counts[:n_pal]
    else:
        counts = np.zeros(n_pal, dtype=np.int64)
    return counts, int((g < 0).sum())


def used_indices(counts: np.ndarray) -> list[int]:
    """按用量从多到少排序的已用色号下标。"""
    return [i for i in np.argsort(counts)[::-1] if counts[i] > 0]
