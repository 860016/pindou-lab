"""抖动（dithering）：用「混色错觉」换色数，但会付施工代价。

为什么拼豆要慎用抖动
--------------------
抖动的原理是让相邻像素取不同色号、靠眼睛在远处混成中间色。这在屏幕上有效，
但拼豆是**实物**：每颗豆都要手工插、每个色号都要单独买。抖出来的"中间色"
在图纸上就是一堆交错的不同色号 —— 孤立豆变多、换色次数暴涨。

所以这里不只提供几种算法，还要**把代价算出来给用户看**：每种抖动跑完后
用同一套指标（孤立豆 % / 异色边界 / 逐格色差）标注，由 `bench.py` 汇总。
竞品普遍只给"5 种抖动"的选项列表，不给施工代价 —— 这正是我们的差异点。

算法说明（都在网格级做，不是在图像级）
- `fs`       Floyd–Steinberg：经典 7/3/5/1，扩散最细，颗粒感最强
- `atkinson` Atkinson：每个邻居 1/8，合计只扩散 6/8，剩下 25% 误差留着 ——
             对比更硬、亮部更干净，是黑白 Mac 时代的经典
- `sierra`   Sierra lite：两行 5 个邻居，速度快、条纹比 FS 少
- `jjn`      Jarvis-Judice-Ninke：12 个邻居，最平滑，代价是慢且噪点更碎
- `bayer`    Bayer 4×4 有序抖动：规则网点，**不产生随机噪点**，
             但会形成可见的十字/条纹纹理；拼豆上表现为斜向网纹
"""
from __future__ import annotations

import numpy as np

from .color import ciede2000, rgb_to_lab
from .palette import Palette

# (dy, dx, weight) —— 与当前像素的相对位置
KERNELS: dict[str, list[tuple[int, int, float]]] = {
    "fs": [(0, 1, 7 / 16), (1, -1, 3 / 16), (1, 0, 5 / 16), (1, 1, 1 / 16)],
    # Atkinson 6×1/8 = 3/4：故意留下 1/4 误差，这是它对比硬的原因，不是 bug
    "atkinson": [(0, 1, 1 / 8), (0, 2, 1 / 8), (1, -1, 1 / 8),
                 (1, 0, 1 / 8), (1, 1, 1 / 8), (2, 0, 1 / 8)],
    "sierra": [(0, 1, 4 / 16), (0, 2, 3 / 16), (1, -1, 1 / 16),
               (1, 0, 2 / 16), (1, 1, 1 / 16)],
    "jjn": [(0, 1, 7 / 48), (0, 2, 5 / 48),
            (1, -2, 3 / 48), (1, -1, 5 / 48), (1, 0, 7 / 48), (1, 1, 5 / 48), (1, 2, 3 / 48),
            (2, -2, 1 / 48), (2, -1, 3 / 48), (2, 0, 5 / 48), (2, 1, 3 / 48), (2, 2, 1 / 48)],
}

BAYER4 = np.array([
    [0, 8, 2, 10],
    [12, 4, 14, 6],
    [3, 11, 1, 9],
    [15, 7, 13, 5],
], dtype=np.float64) / 16.0 - 0.5      # 归一到 [-0.5, 0.4375]

METHODS: dict[str, str] = {
    "none": "不抖动（色块最整、最好拼）",
    "fs": "Floyd–Steinberg · 扩散最细，颗粒最强",
    "atkinson": "Atkinson · 只扩散 3/4 误差，对比更硬",
    "sierra": "Sierra lite · 两行扩散，条纹少、速度快",
    "jjn": "Jarvis-Judice-Ninke · 12 邻域最平滑，最慢",
    "bayer": "Bayer 4×4 有序 · 规则网点，无随机噪点但有网纹",
}
DEFAULT_METHOD = "none"


def _nearest(lab: np.ndarray, pal_lab: np.ndarray) -> int:
    return int(ciede2000(lab[None, :], pal_lab).argmin())


def _diffuse(ideal_rgb: np.ndarray, pal: Palette, kernel: list[tuple[int, int, float]]) -> np.ndarray:
    """误差扩散的通用主体。各算法的差别只在内核表。"""
    H, W = ideal_rgb.shape[:2]
    buf = ideal_rgb.astype(np.float64).copy()
    out = np.zeros((H, W), dtype=np.int32)
    pal_lab = pal.lab
    for y in range(H):
        for x in range(W):
            # 误差扩散会把像素推离 [0,255]，不夹紧的话 rgb_to_lab 里
            # `((v+0.055)/1.055)**2.4` 对负数会算出 NaN（实测报 invalid value in power），
            # 后面 argmin 就变成随机行为。
            old = np.clip(buf[y, x], 0.0, 255.0)
            i = _nearest(rgb_to_lab(old), pal_lab)
            out[y, x] = i
            err = old - pal.rgb[i].astype(np.float64)
            for dy, dx, k in kernel:
                ny, nx = y + dy, x + dx
                if 0 <= ny < H and 0 <= nx < W:
                    buf[ny, nx] += err * k
            buf[y, x] = pal.rgb[i]
    return out


def _ordered(ideal_lab: np.ndarray, pal: Palette, spread: float = 7.0) -> np.ndarray:
    """Bayer 有序抖动：在 L* 上加一个规则阈值偏移，再取最近色。

    spread 控制扰动幅度（L* 单位）。太大 → 明暗跳变；太小 → 看不出混色。
    7 大约是浅色区相邻色号间距的一半。
    """
    H, W = ideal_lab.shape[:2]
    reps = (H // 4 + 1, W // 4 + 1)
    thr = np.tile(BAYER4, reps)[:H, :W] * spread
    lab = ideal_lab.copy()
    lab[..., 0] = np.clip(lab[..., 0] + thr, 0, 100)
    flat = lab.reshape(-1, 3)
    pal_lab = pal.lab
    idx = np.empty(len(flat), dtype=np.int32)
    step = 4096
    for s in range(0, len(flat), step):
        chunk = flat[s:s + step]
        idx[s:s + step] = ciede2000(chunk[:, None, :], pal_lab[None, :, :]).argmin(axis=1)
    return idx.reshape(H, W)


def dither_map(ideal_rgb: np.ndarray, pal: Palette, method: str = DEFAULT_METHOD) -> np.ndarray:
    """把「理想色图」抖成色板索引图。

    method 取 METHODS 的键；未知值退回 none（不报错，避免前端拼错就整单失败）。
    """
    m = (method or DEFAULT_METHOD).strip().lower()
    if m in ("", "none", "off", "false", "0"):
        lab = rgb_to_lab(ideal_rgb)
        flat = lab.reshape(-1, 3)
        idx = np.empty(len(flat), dtype=np.int32)
        step = 4096
        for s in range(0, len(flat), step):
            idx[s:s + step] = ciede2000(flat[s:s + step, None, :],
                                        pal.lab[None, :, :]).argmin(axis=1)
        return idx.reshape(ideal_rgb.shape[:2])
    if m == "bayer":
        return _ordered(rgb_to_lab(ideal_rgb), pal)
    if m in KERNELS:
        return _diffuse(ideal_rgb, pal, KERNELS[m])
    return dither_map(ideal_rgb, pal, DEFAULT_METHOD)


def dither_cost(grid: np.ndarray) -> dict:
    """抖动出来了，代价是多少？——用和主流程同一套口径算，别另立指标。"""
    from .icm import edge_length, isolated_ratio

    return {
        "isolated": round(float(isolated_ratio(grid)) * 100, 2),
        "edges": int(edge_length(grid)),
    }
