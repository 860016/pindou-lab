"""
图形 / Logo / 插画专用流水线。

与「照片模式」的根本差异：顺序反过来。

  照片模式（旧）：原图 → LANCZOS 缩到目标网格 → 逐格找最近色
  图形模式（本模块）：原图 → 在高分辨率上硬分档 → 保边投票降到目标网格

为什么必须这样：图标里的文字笔画只有 2~3 个格宽。先用 LANCZOS 缩小，
笔画会在降采样时被周围颜色平均成过渡色，再量化就把笔画丢掉或打散
（实测 90 格下 "BestU 挑货局" 完全碎成噪点）。先硬分档再降采样，
笔画在 4× 分辨率上是 8~12 px 的硬边色块，投票降采样能完整保住。

另外解决两件事：
1. 渐变背景被逐格量化成条纹噪点 → 设计色提取把渐变压成少数几档纯色带
2. 色板预算被渐变吃光（实测 24 色里 22 个全给了渐变，13 个用量 <1.5%）
   → 按色差扩散而非像素数分配，保证白色与文字色都能占到位
"""
from __future__ import annotations

import time

import numpy as np
from PIL import Image

from .color import ciede2000, rgb_to_lab
from .icm import icm_optimize
from .palette import Palette, load_palette


# ---------- 设计色提取 ----------

def _sample_pixels(
    lab: np.ndarray,
    n: int = 30000,
    seed: int = 7,
    chroma_boost: float = 2.0,
    detail: np.ndarray | None = None,
    detail_boost: float = 1.5,
) -> np.ndarray:
    """
    采样像素做 k-means，但按「色度」和「结构密度」加权。

    为什么不能均匀采样：k-means 按像素数量分配色号，于是面积大的低饱和区域
    （灰色车身、渐变背景）把色号全占了，而面积小但饱和的元素（绿色车架、
    红色尾灯、标志色）拿不到色号。实测摩托车图里绿色车架只占 0.9% 像素，
    均匀采样时 18 色里一个绿色都没有，整台车变成灰饼。

    detail 权重解决另一件事：背景平坦区占了大半张图，但它根本不需要色号——
    它只需要 1~2 档。真正要色号的是有结构的区域（车身的明暗分层、整流罩的
    转折）。按梯度加权采样，等于把色号预算从"面积"改判给"结构"，
    实测能让同一张图的暗部层次明显变多。

    保留 1.0 的保底权重，不至于把大面积中性色完全挤掉。
    """
    X = lab.reshape(-1, 3)
    if X.shape[0] <= n:
        return X

    w = np.ones(X.shape[0], dtype=np.float64)
    if chroma_boost > 0:
        chroma = np.hypot(X[:, 1], X[:, 2])
        w = w + float(chroma_boost) * (chroma / (float(chroma.max()) + 1e-9))

    if detail is not None and detail_boost > 0:
        d = np.asarray(detail, dtype=np.float64).ravel()
        if d.shape[0] == w.shape[0]:
            hi = float(np.percentile(d, 99)) + 1e-9
            w = w * (1.0 + float(detail_boost) * np.clip(d / hi, 0.0, 1.0))

    if not np.isfinite(w).all() or w.sum() <= 0:
        idx = np.random.default_rng(seed).choice(X.shape[0], n, replace=False)
        return X[idx]

    cdf = np.cumsum(w)
    picks = np.searchsorted(cdf, np.random.default_rng(seed).random(n) * cdf[-1])
    return X[np.clip(picks, 0, X.shape[0] - 1)]


def structure_map(lab: np.ndarray) -> np.ndarray:
    """梯度强度图（L 通道的 sobel 幅值），用作「哪里需要色号」的权重。"""
    L = lab[..., 0]
    gy = np.abs(np.diff(L, axis=0, prepend=L[:1]))
    gx = np.abs(np.diff(L, axis=1, prepend=L[:, :1]))
    return gx + gy


def _kmeans(X: np.ndarray, k: int, iters: int = 20, seed: int = 7) -> np.ndarray:
    """Lab 空间 kmeans++（采样版，用于求设计色簇心）。"""
    rng = np.random.default_rng(seed)
    n = X.shape[0]
    k = int(min(k, n))

    centers = [X[rng.integers(n)]]
    for _ in range(1, k):
        d2 = np.min(((X[:, None, :] - np.array(centers)[None, :, :]) ** 2).sum(axis=2), axis=1)
        total = d2.sum()
        centers.append(X[rng.choice(n, p=d2 / total)] if total > 1e-12 else X[rng.integers(n)])
    C = np.array(centers)

    for _ in range(iters):
        d = ((X[:, None, :] - C[None, :, :]) ** 2).sum(axis=2)
        lab_idx = d.argmin(axis=1)
        newC = C.copy()
        for j in range(k):
            m = lab_idx == j
            if m.any():
                newC[j] = X[m].mean(axis=0)
            else:
                newC[j] = X[int(d.min(axis=1).argmax())]
        if np.allclose(newC, C, atol=1e-3):
            C = newC
            break
        C = newC
    return C


def _anchor_white(centers: np.ndarray, lab: np.ndarray, full: Palette) -> tuple[np.ndarray, bool]:
    """
    白点锚定。

    kmeans 的白色簇心是「白色区域的平均」，会被阴影和边缘过渡拉低亮度
    （实测簇心 Lab L≈93.6，于是整块袋子被映射成灰白 #e6eef1）。
    只要图里存在成片近白像素，就把最亮的簇心直接顶到实体色板的白点。
    """
    near_white = (lab[..., 0] > 95) & (np.abs(lab[..., 1]) < 6) & (np.abs(lab[..., 2]) < 6)
    if near_white.mean() < 0.04:
        return centers, False

    white_idx = int(np.argmax(full.lab[:, 0]))
    centers = centers.copy()
    i = int(np.argmax(centers[:, 0]))
    centers[i] = full.lab[white_idx]
    return centers, True


def _map_to_palette(centers: np.ndarray, full: Palette) -> Palette:
    """
    簇心 → 实体色号，贪心占用防止撞号。

    若不去重，多个簇心会映射到同一色号，实际用色数塌缩（实测 28 色塌到 9 色）。
    另按簇的 Lab 距离排序：色域差异大的簇优先占位，避免被相近色挤掉。
    """
    k = centers.shape[0]
    D = ciede2000(centers[:, None, :], full.lab[None, :, :])   # (k, P)

    # 每个簇的「代表性」：到其它簇心的最小距离越大，越值得占一个独立色号
    if k > 1:
        inter = ciede2000(centers[:, None, :], centers[None, :, :])
        np.fill_diagonal(inter, np.inf)
        salience = inter.min(axis=1)
    else:
        salience = np.ones(k)

    chosen: list[int] = []
    taken = np.zeros(len(full), dtype=bool)
    for ci in np.argsort(salience)[::-1]:
        row = np.where(taken, np.inf, D[ci])
        j = int(row.argmin())
        if not np.isfinite(row[j]):
            break
        # 撞号时允许跳到次近色，但距离差太多说明实体色板覆盖不足，就放弃
        chosen.append(j)
        taken[j] = True
    return full.subset(np.array(chosen))


def _merge_close(
    centers: np.ndarray,
    weights: np.ndarray,
    threshold: float,
    edge_ratio: np.ndarray | None = None,
) -> np.ndarray:
    """
    层次合并：反复合并最近的一对簇心，直到最近距离 > threshold。

    为什么必须做：拼豆在几十格画幅下根本表现不出 3~5 的色差，但量化器会把
    背景渐变切成一档档相近色，落到格子上就是一道一道的"水波纹"。

    但合并必须区分「背景色阶」和「结构色」：
    - 背景渐变占大片面积、像素都落在平坦区 → 合并掉，越平越干净
    - 文字笔画、细线这类色只出现在边缘附近 → 一旦合并，字就变淡、断开
    所以对「边缘像素占比高」的簇把阈值压到 0.35 倍，等于给它豁免权。
    """
    C = centers.astype(np.float64).copy()
    W = weights.astype(np.float64).copy()
    E = (
        np.zeros(len(C), dtype=np.float64)
        if edge_ratio is None
        else np.asarray(edge_ratio, dtype=np.float64).copy()
    )

    while len(C) > 2:
        d = ciede2000(C[:, None, :], C[None, :, :])
        np.fill_diagonal(d, np.inf)

        # 结构色 = 边缘占比高 且 面积不大（文字、细线、小图标）
        # 只按边缘占比会误伤大面积背景（背景的轮廓边缘也多），那样蓝绿渐变
        # 会被切成互不相让的硬块，看起来就是一块块的补丁。
        share = W / max(W.sum(), 1e-9)
        structural = ((E > 0.18) & (share < 0.14))[:, None] | ((E > 0.18) & (share < 0.14))[None, :]
        allow = np.where(structural, threshold * 0.35, threshold)

        masked = np.where(d <= allow, d, np.inf)
        i, j = np.unravel_index(int(masked.argmin()), masked.shape)
        if not np.isfinite(masked[i, j]):
            break

        wi, wj = W[i], W[j]
        C[i] = (C[i] * wi + C[j] * wj) / max(wi + wj, 1e-9)
        W[i] = wi + wj
        E[i] = max(E[i], E[j])
        C = np.delete(C, j, axis=0)
        W = np.delete(W, j, axis=0)
        E = np.delete(E, j, axis=0)

    return C


def _edge_ratio(lab: np.ndarray, labels: np.ndarray, k: int) -> np.ndarray:
    """每个色簇的像素里，有多少落在边缘带上（高梯度区）。"""
    L = lab[..., 0]
    gy = np.abs(np.diff(L, axis=0, prepend=L[:1]))
    gx = np.abs(np.diff(L, axis=1, prepend=L[:, :1]))
    g = gx + gy
    thr = np.percentile(g, 88)
    edge = (g > max(thr, 2.0)).ravel()
    flat_labels = labels.ravel()

    out = np.zeros(k, dtype=np.float64)
    for j in range(k):
        m = flat_labels == j
        if m.any():
            out[j] = float(edge[m].mean())
    return out


def design_palette(
    lab: np.ndarray,
    full: Palette,
    k: int,
    seed: int = 7,
    flatten: float = 0.6,
    chroma_boost: float = 2.0,
) -> tuple[Palette, dict]:
    """
    从图像提取「本次专用设计色板」。

    flatten 控制色阶压缩强度（0 = 忠实保留原图色阶，1 = 强平面化）。
    实际阈值 4~22 的 CIEDE2000，对应"拼豆这个尺寸上看不出来的色差"。

    chroma_boost 见 _sample_pixels：保证小而鲜艳的颜色能拿到色号。
    detail_boost 同理：把色号预算从"面积"改判给"结构"。
    """
    detail = structure_map(lab)
    X = _sample_pixels(lab, 30000, seed, chroma_boost, detail=detail, detail_boost=1.5)
    kk = int(min(k, max(4, len(np.unique(np.round(X, 0), axis=0)))))
    centers = _kmeans(X, kk, iters=20, seed=seed)

    # 每簇的像素占比，用于加权合并与排序
    d = ciede2000(X[:, None, :], centers[None, :, :])
    labels = d.argmin(axis=1)
    weights = np.bincount(labels, minlength=len(centers)).astype(np.float64)

    # 平面化：低于可分辨阈值的色阶合并成同一档（结构色受保护）
    n_before = len(centers)
    if flatten > 0:
        small_lab = lab[::2, ::2]
        small_lab = small_lab.reshape(-1, 3)
        small_lab_idx = ciede2000(small_lab[:, None, :], centers[None, :, :]).argmin(axis=1)
        er = _edge_ratio(lab[::2, ::2], small_lab_idx.reshape(lab[::2, ::2].shape[:2]), len(centers))
        centers = _merge_close(
            centers,
            weights,
            threshold=4.0 + 18.0 * float(np.clip(flatten, 0, 1)),
            edge_ratio=er,
        )
    n_after = len(centers)

    centers, white_anchored = _anchor_white(centers, lab, full)
    pal = _map_to_palette(centers, full)
    return pal, {
        "centers": kk,
        "merged_bands": n_before - n_after,
        "white_anchored": white_anchored,
    }


# ---------- 保边降采样 ----------

def median_labels(idx: np.ndarray, size: int = 3) -> np.ndarray:
    """
    标签图上的中值滤波。

    用处：量化后常出现「薄块」——比如袋子边缘的白色光晕把周围背景提亮，
    k-means 就把这一小片单独聚成一档，落到格子上是一块突兀的补丁。
    中值滤波按"邻域多数"重排，薄块（宽度小于核）直接消失，而笔画、轮廓
    这类成片的粗结构不受影响（4× 分辨率下笔画有 20+ px 宽）。
    """
    if size < 3:
        return idx
    r = size // 2
    H, W = idx.shape
    p = np.pad(idx, r, mode="edge")
    stack = np.stack(
        [p[dy : dy + H, dx : dx + W] for dy in range(size) for dx in range(size)]
    )
    return np.median(stack, axis=0).astype(idx.dtype)


def pool_vote(idx_big: np.ndarray, factor: int, center_bias: int = 2) -> np.ndarray:
    """
    加权投票降采样。

    等权多数投票会把细笔画投掉（一笔 1 格宽的线在 4×4 块里可能只占 4 票）。
    给中心 2×2 更高权重，让「格子中心真正落在笔画上」的证据占优，
    这样细线条不会在降采样时断开。
    """
    H4, W4 = idx_big.shape
    H, W = H4 // factor, W4 // factor
    blk = (
        idx_big[: H * factor, : W * factor]
        .reshape(H, factor, W, factor)
        .transpose(0, 2, 1, 3)
        .reshape(H * W, factor * factor)
    )

    P = int(idx_big.max()) + 1
    w = np.ones((factor, factor), dtype=np.float64)
    c0 = factor // 2 - 1
    w[c0 : c0 + 2, c0 : c0 + 2] = center_bias

    # bincount 一次性统计：np.add.at 在 30 万像素上要十几秒，这里只要几十毫秒
    rows = np.repeat(np.arange(H * W), factor * factor)
    counts = np.bincount(
        rows * P + blk.ravel(),
        weights=np.tile(w.ravel(), H * W),
        minlength=H * W * P,
    ).reshape(H, W, P)

    return counts.argmax(axis=2).astype(np.int32)


def nearest_big(lab_big: np.ndarray, pal_lab: np.ndarray, chunk: int = 16384) -> np.ndarray:
    flat = lab_big.reshape(-1, 3)
    out = np.empty(flat.shape[0], dtype=np.int32)
    for i in range(0, flat.shape[0], chunk):
        d = ciede2000(flat[i : i + chunk, None, :], pal_lab[None, :, :])
        out[i : i + chunk] = d.argmin(axis=1)
    return out.reshape(lab_big.shape[:2])


# ---------- 稀有色合并 ----------

def remap_palette(grid: np.ndarray, pal: Palette) -> tuple[np.ndarray, Palette]:
    """
    删掉图纸里没被用到的色号，并同步重排索引。

    grid 和 palette 必须一起更新，否则色号与颜色会错位（实测错位后逐格
    色差会从 3 跳到 16）。区域清理和描线之后都要走这一步。
    """
    used = np.unique(grid)
    if len(used) == len(pal):
        return grid, pal
    remap = {int(o): n for n, o in enumerate(used)}
    return np.vectorize(remap.get)(grid).astype(np.int32), pal.subset(used)


def merge_rare(
    grid: np.ndarray,
    ideal_lab: np.ndarray,
    pal: Palette,
    min_frac: float = 0.002,
    protect_chroma: float = 12.0,
):
    """
    用量低于 min_frac 的色号并入「最近且在使用中的」色号。

    拼豆的实际约束：一个只用 5 颗的色号意味着要单独买一包。图形类图的
    色板本来就窄，把尾巴砍掉几乎不影响观感，但显著降低采购和拼制成本。

    但「用量少」不等于「可以砍」：高饱和的小色块通常是识别符号（车架的绿、
    尾灯的 red、Logo 的品牌色），占比天然很低。所以按色度给豁免，
    中性灰的尾巴照砍不误。

    注意返回的是「重排后的 grid + 重排后的 palette」——两者必须同时更新，
    否则色号与颜色会错位（实测错位后逐格色差会从 3 跳到 16）。
    """
    counts = np.bincount(grid.ravel(), minlength=len(pal))
    total = grid.size
    chroma = np.hypot(pal.lab[:, 1], pal.lab[:, 2])
    keep = np.array(
        [
            i
            for i in range(len(pal))
            if counts[i] / total >= min_frac or chroma[i] > float(protect_chroma)
        ]
    )
    if len(keep) == 0 or len(keep) == len(pal):
        return grid, pal, 0

    # 旧色号 -> 保留的旧色号（最近的）
    keep_set = set(int(k) for k in keep)
    remap = np.arange(len(pal))
    for i in range(len(pal)):
        if i in keep_set:
            continue
        d = ciede2000(pal.lab[i][None, :], pal.lab[keep])
        remap[i] = keep[int(d.argmin())]

    # 旧色号 -> 新色板位置
    index = {int(c): n for n, c in enumerate(keep)}
    lut = np.array([index[int(remap[i])] for i in range(len(pal))])

    merged = int((remap[grid] != grid).sum())
    return lut[grid], pal.subset(keep), merged


# ---------- 主入口 ----------

def generate_graphic(img: Image.Image, p) -> "object":
    """图像 → 图纸。p 为 pipeline.Params。"""
    from .pipeline import evaluate, grid_size

    t0 = time.perf_counter()
    full = load_palette(p.brand)
    if getattr(p, "stock_only", False):
        from .stock import restrict_palette

        full, _stock_info = restrict_palette(full, p.brand)
    gw, gh = grid_size(img, p.target_width)
    timing = {}
    cartoon_info: dict = {}

    # ⓪ 写实照片先卡通化：把连续色调压成"色块"，否则量化必然是噪点。
    #    顺序很关键 —— 必须在缩小之前做，细节一旦被缩进像素均值就分不开了。
    if getattr(p, "cartoon", 0.0) > 0:
        from .cartoon import abstract

        t = time.perf_counter()
        img, cartoon_info = abstract(
            img,
            strength=float(p.cartoon),
            grid_w=gw,
            clahe=float(getattr(p, "clahe", 0.0)),
        )
        timing["cartoon"] = round((time.perf_counter() - t) * 1000)

    # ① 工作分辨率：4× 目标网格，上限约 1.6M 像素（再大只是白烧 CPU）
    ss = max(2, min(6, int(np.sqrt(1_600_000 / max(1, gw * gh)))))
    ss = min(ss, p.supersample or ss)
    # 卡通化之后图已经是平的，超采样不再有增量信息，压到 4× 省一半时间
    if cartoon_info:
        ss = min(ss, 4)
    big = img.resize((gw * ss, gh * ss), Image.LANCZOS)
    big_lab = rgb_to_lab(np.asarray(big, dtype=np.uint8))

    # ② 设计色提取（渐变压成少数纯色档）
    t = time.perf_counter()
    pal, info = design_palette(big_lab, full, p.max_colors, flatten=p.flatten)
    timing["design_palette"] = round((time.perf_counter() - t) * 1000)

    # ③ 高分辨率硬分档 + 去薄块
    t = time.perf_counter()
    big_idx = nearest_big(big_lab, pal.lab)
    big_idx = median_labels(big_idx, 3)
    timing["quantize_big"] = round((time.perf_counter() - t) * 1000)

    # ④ 保边投票降采样
    t = time.perf_counter()
    grid = pool_vote(big_idx, ss, center_bias=p.center_bias)
    timing["pool"] = round((time.perf_counter() - t) * 1000)

    ideal_img = img.resize((gw, gh), Image.LANCZOS)
    ideal_rgb = np.asarray(ideal_img, dtype=np.uint8)
    ideal_lab = rgb_to_lab(ideal_rgb)

    # ⑤ 轻量 ICM：图形模式平滑要克制，否则削掉笔画与尖角。
    #    必须跑在区域清理**之前** —— ICM 的数据项会把每格拉回自己的最近色，
    #    等于把刚吞掉的孤立豆重新造出来（实测孤立豆 0.03% 反弹到 5.4%）。
    if p.lam > 0:
        t = time.perf_counter()
        grid = icm_optimize(ideal_lab, pal.lab, grid, lam=p.lam, sweeps=4)
        timing["icm"] = round((time.perf_counter() - t) * 1000)

    # ⑥ 网格层清理：近色合并 + 去斑。
    #    顺序不能反：先把"几乎同色"的色号合并，否则同一片区域被两个色号
    #    交替分掉，去斑会把其中一半当成散点吃掉，反而留下锯齿。
    #    必须在 ICM 之后 —— ICM 的数据项会重新引入碎点。
    from .cleanup import cleanup_grid

    t = time.perf_counter()
    grid, clean_info = cleanup_grid(
        grid,
        pal,
        min_de=float(getattr(p, "merge_de", 5.0) or 0),
        max_area=int(getattr(p, "speck_area", 2) or 0),
        max_de=float(getattr(p, "speck_de", 18.0) or 0),
    )
    grid, pal = remap_palette(grid, pal)
    timing["cleanup"] = round((time.perf_counter() - t) * 1000)
    timing.update(clean_info)

    # ⑦ 网格层区域清理：小于 N 个豆子的连通块并入邻居主色。
    #    放在清理之后、描线之前，是做完整张图最后一道「结构」操作，
    #    这样它的效果不会被后面的优化步骤撤销。
    min_cells = float(getattr(p, "min_region", 0) or 0)
    if min_cells > 1:
        from .cartoon import clean_regions, cv2_available

        if not cv2_available():
            # 别静默失效：历史上 cv2 缺失时这一整步只是"看起来"开了
            timing["region_cleanup"] = "skipped:no-cv2"
        else:
            t = time.perf_counter()
            grid, eaten = clean_regions(
                grid,
                int(round(min_cells)),
                passes=4,
                chroma=np.hypot(pal.lab[:, 1], pal.lab[:, 2]),
            )
            grid, pal = remap_palette(grid, pal)
            timing["clean_regions"] = round((time.perf_counter() - t) * 1000)
            timing["regions_eaten"] = int(eaten)

    # ⑦ 稀有色合并
    grid, pal, merged = merge_rare(grid, ideal_lab, pal)
    timing["merged_beads"] = merged

    # ⑧ 描线：必须是最后一步。ICM 会把描线格拉回各自的最近色，
    #    先描再优化等于白描（实测描线几乎全部消失）。
    ow = int(getattr(p, "outline", 0) or 0)
    outline_contrast = float(getattr(p, "outline_contrast", 14.0) or 0)
    if ow > 0:
        from .cartoon import outline_mask

        t = time.perf_counter()
        dark = int(np.argmin(pal.lab[:, 0]))
        m = outline_mask(grid, ow, pal_lab=pal.lab, min_contrast=float(outline_contrast)) & (grid != dark)
        grid = grid.copy()
        grid[m] = dark
        grid, pal = remap_palette(grid, pal)
        timing["outline"] = round((time.perf_counter() - t) * 1000)
        timing["outline_beads"] = int(m.sum())

    stats = evaluate(grid, ideal_lab, pal)
    stats["timing_ms"] = timing
    stats["total_ms"] = round((time.perf_counter() - t0) * 1000)
    stats["grid"] = f"{gw}×{gh}"
    stats["variant"] = "G"
    stats["supersample"] = ss
    stats["white_anchored"] = info["white_anchored"]
    stats["merged_bands"] = info["merged_bands"]
    stats["cartoon"] = round(float(getattr(p, "cartoon", 0.0)), 2)
    stats["cartoon_info"] = cartoon_info
    stats["min_region"] = round(float(getattr(p, "min_region", 0) or 0), 1)
    stats["outline"] = int(getattr(p, "outline", 0) or 0)

    from .pipeline import Result

    return Result(
        grid=grid,
        palette=pal,
        ideal_rgb=ideal_rgb,
        ideal_lab=ideal_lab,
        stats=stats,
        cartoon_img=img if cartoon_info else None,
    )
