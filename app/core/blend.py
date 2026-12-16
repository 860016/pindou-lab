"""
光学混色（Optical Blending）—— 拼豆品类的空白能力。

原理：两颗不同颜色的豆按棋盘格排列，在正常观看距离下会被眼睛平均成中间色。
十字绣的 blended colors、提花织物的混色组织都是这个思路，而拼豆工具几乎都没做。

与抖动的区别：
- 抖动是伪随机噪点，人工几乎无法照着排，拼错一颗就破坏整体
- 棋盘混色是规则图案，可以机械地照着排，效果可预期、可复现

代价：单颗豆的色差会变大（每颗都不是"正确"颜色），只有退到观看距离才变好。
因此必须严格设限：只在平坦区域、只在收益显著时、且总占比封顶，否则图纸会
变成无法施工的噪点图 —— 这是首轮实验里踩到的坑（孤立豆一度冲到 64%）。
"""
from __future__ import annotations

import numpy as np

from .color import ciede2000


def apply_blend(
    grid: np.ndarray,
    ideal_lab: np.ndarray,
    pal_lab: np.ndarray,
    min_gain: float = 1.5,
    flat_threshold: float = 6.0,
    min_cur_err: float = 4.0,
    max_fraction: float = 0.08,
    max_new_colors: int = 2,
) -> tuple[np.ndarray, dict]:
    """把平坦且色差偏大的 2×2 块替换成棋盘混色对。全程向量化。"""
    H, W = grid.shape
    bh, bw = H // 2, W // 2
    if bh < 1 or bw < 1:
        return grid, {"blocks": 0, "replaced": 0, "gain": 0.0}

    out = grid.copy()
    P = pal_lab.shape[0]

    ideal_blocks = ideal_lab[: bh * 2, : bw * 2].reshape(bh, 2, bw, 2, 3).transpose(0, 2, 1, 3, 4)
    ideal_blocks = ideal_blocks.reshape(bh, bw, 4, 3)
    mean_ideal = ideal_blocks.mean(axis=2)                                  # (bh,bw,3)

    # 平坦度：块内 4 格相对块均值的最大色差
    flatness = ciede2000(ideal_blocks, mean_ideal[:, :, None, :]).max(axis=2)

    # 当前渲染后眼睛看到的颜色（2×2 平均）
    cur_blocks = pal_lab[grid[: bh * 2, : bw * 2]].reshape(bh, 2, bw, 2, 3).transpose(0, 2, 1, 3, 4)
    cur_render = cur_blocks.reshape(bh, bw, 4, 3).mean(axis=2)
    cur_err = ciede2000(mean_ideal, cur_render)

    # 所有可能的两色组合
    ai, bi = np.triu_indices(P, 1)
    mixes = (pal_lab[ai] + pal_lab[bi]) / 2.0                                # (M,3)
    pair_err = ciede2000(mean_ideal[:, :, None, :], mixes[None, None, :, :])
    best = pair_err.argmin(axis=2)
    best_err = np.take_along_axis(pair_err, best[:, :, None], axis=2)[:, :, 0]

    gain = cur_err - best_err
    eligible = (flatness < flat_threshold) & (gain > min_gain) & (cur_err > min_cur_err)
    if not eligible.any():
        return out, {"blocks": int(bh * bw), "replaced": 0, "gain": 0.0}

    ys, xs = np.nonzero(eligible)
    order = np.argsort(gain[ys, xs])[::-1]

    budget = max(1, int(bh * bw * max_fraction))
    used = set(np.unique(grid).tolist())
    new_left = max_new_colors
    replaced = 0
    gains: list[float] = []

    for k in order:
        if replaced >= budget:
            break
        y, x = int(ys[k]), int(xs[k])
        a = int(ai[best[y, x]])
        b = int(bi[best[y, x]])
        # 混色对自身要相近，否则看起来是花点而不是混色
        if float(np.linalg.norm(pal_lab[a] - pal_lab[b])) > 24.0:
            continue
        added = {a, b} - used
        if len(added) > new_left:
            continue
        new_left -= len(added)
        used |= {a, b}

        out[y * 2 : y * 2 + 2, x * 2 : x * 2 + 2] = np.array([[a, b], [b, a]])
        replaced += 1
        gains.append(float(gain[y, x]))

    return out, {
        "blocks": int(bh * bw),
        "replaced": replaced,
        "gain": round(float(np.mean(gains)) if gains else 0.0, 2),
    }
