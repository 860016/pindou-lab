"""
MRF / ICM 全局优化。

把图纸看成一个马尔可夫随机场：
    E = Σ_p D(p, label_p) + λ · Σ_(p,q) [label_p != label_q]

- D 是数据项：该格用这个颜色，与理想颜色的 CIEDE2000 色差
- 第二项是 Potts 平滑项：鼓励相邻格同色，从而消除孤立噪点、让色块连成片

逐像素独立映射只优化第一项；ICM 交替最小化整体能量，因此能在几乎不损失
色差的前提下大幅减少色块碎片 —— 这就是「可拼性」的来源。
"""
from __future__ import annotations

import numpy as np

from .color import ciede2000


def icm_optimize(
    target_lab: np.ndarray,
    pal_lab: np.ndarray,
    init_idx: np.ndarray,
    lam: float = 0.9,
    candidates: int = 4,
    sweeps: int = 8,
    intro_penalty: float = 1.2,
) -> np.ndarray:
    """
    target_lab: (H,W,3) 每格的理想色
    pal_lab:    (P,3) 可用色板
    init_idx:   (H,W) 初始标签（通常是模式池化结果）
    """
    H, W = init_idx.shape
    P = pal_lab.shape[0]

    # 1. 数据项：每格到每个颜色的色差
    D = ciede2000(target_lab[:, :, None, :], pal_lab[None, None, :, :])  # (H,W,P)

    # 2. 只保留每格最接近的 K 个候选，其余置为不可选（大幅提速且更稳）
    K = min(candidates, P)
    cand = np.argpartition(D, K - 1, axis=2)[:, :, :K]
    mask = np.zeros_like(D, dtype=bool)
    np.put_along_axis(mask, cand, True, axis=2)

    # 初始标签必须在候选集内，否则给个近邻替代
    init_in = np.take_along_axis(mask, init_idx[:, :, None], axis=2)[:, :, 0]
    if not init_in.all():
        best = D.argmin(axis=2)
        init_idx = np.where(init_in, init_idx, best)

    cost = np.where(mask, D, np.inf)

    # 3. 新颜色引入代价：让优化器倾向于复用已有颜色，而不是为了 0.5 的色差
    #    新增一个只用几颗的色号（那正是让图纸难拼的元凶）
    usage = np.bincount(init_idx.ravel(), minlength=P).astype(np.float64)
    cost = cost + (intro_penalty / (1.0 + usage))[None, None, :]

    lab = init_idx.copy()

    shifts = [(-1, 0), (1, 0), (0, -1), (0, 1)]
    ar = np.arange(H)[:, None]
    ac = np.arange(W)[None, :]

    for sweep in range(sweeps):
        changed = 0
        # 棋盘格顺序更新，避免扫描方向造成的偏置
        for parity in (0, 1):
            sel = ((ar + ac) % 2) == parity
            smooth = np.zeros((H, W, P), dtype=np.float64)
            for dy, dx in shifts:
                ny = np.clip(ar + dy, 0, H - 1)
                nx = np.clip(ac + dx, 0, W - 1)
                nb = lab[ny, nx]                        # (H,W) 邻居标签
                # 邻居标签相同的候选不加罚分
                eq = (np.arange(P)[None, None, :] == nb[:, :, None])
                smooth += (~eq).astype(np.float64)

            total = cost + lam * smooth
            new = total.argmin(axis=2)
            new = np.where(sel, new, lab)
            changed += int((new != lab).sum())
            lab = new

        if changed == 0:
            break

    return lab


def isolated_ratio(grid: np.ndarray) -> float:
    """孤立豆比例：四邻域里没有同色豆的格子占比。烫的时候最容易翻车的就是它们。

    空格（-1）不算豆，也不会给邻居"作陪"：一个四周全空的豆算孤立豆。
    """
    H, W = grid.shape
    if H < 3 or W < 3:
        return 0.0
    c = grid[1:-1, 1:-1]
    bead = c >= 0
    n_bead = int(bead.sum())
    if n_bead == 0:
        return 0.0
    same = np.zeros(c.shape, dtype=np.int16)
    for nb in (grid[:-2, 1:-1], grid[2:, 1:-1], grid[1:-1, :-2], grid[1:-1, 2:]):
        same += ((nb == c) & bead).astype(np.int16)
    return float((bead & (same == 0)).sum() / n_bead)


def edge_length(grid: np.ndarray) -> int:
    """异色相邻边界总长度，是可拼性的直接成本：每换一次色都要换一次手。

    空格与豆之间不算边界 —— 那里本来就不放豆，没有换色动作。
    """
    v = int(((grid[1:, :] != grid[:-1, :]) & (grid[1:, :] >= 0) & (grid[:-1, :] >= 0)).sum())
    h = int(((grid[:, 1:] != grid[:, :-1]) & (grid[:, 1:] >= 0) & (grid[:, :-1] >= 0)).sum())
    return v + h
