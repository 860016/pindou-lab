"""
写实照片 → 平面色块（卡通化）预处理。

## 为什么必须有这一步

拼豆图纸本质上是「分段常数函数」——每个格子只有一个色号。照片是连续光场
的采样，一张 1920×1200 的摩托车照片里有几十万个不同的 RGB 值。把后者直接
投影到前者，等于让每个格子独立做颜色决策：相邻格各自扑向自己"最近"的色号，
结果必然是噪声。

实测 Kawasaki H2 那张图：逐格色差只有 3.97（指标看着很好），但画面上整台车
碎成灰白雪花。这暴露了一个更根本的问题——**逐格色差是错的评价函数**。它奖励
"平均色对"，而拼豆的可读性来自"区域成片"。车身上每一格的灰度都接近原图，
但格子之间互不相关，所以是雪花屏而不是一台车。

正确的中介表示不是"低分辨率照片"，而是"分割后的色块图"，也就是卡通化。

## 三步

1. **抽象（abstract）**：边缘保持的平面化滤波。抹掉材质纹理、镜面反射条纹、
   细小机械结构，但保住物体轮廓。这一步决定了"能不能看出这是一台车"。
2. **区域清理（clean_regions）**：小于 N 个豆子的连通域并进邻居主色。
   这一步决定了"干不干净"。辐条、链条、螺栓、高光条在网格上都只有 1~3 个
   豆子宽，任何滤波都只能把它们变淡、不能变没（保边滤波会忠实保留高对比
   结构）。但换个角度——不看像素看连通域，一个只有 40 像素的孤立亮块在
   目标尺度上根本不是"一个东西"，直接归并。这才是卡通化真正在做的事：
   **不是模糊，而是重新定义什么算一个物体**。
3. **描线（outline）**：给区域边界一圈深色，补上卡通轮廓，也让图纸更好拼。

三步都不改颜色，只改"什么算一块"，所以色号仍然全部来自真实色板。

## 与图形模式的关系

卡通化之后的图本质上已经是"图形"，可以直接交给 graphic.py 的图形流水线。
两者是串联的：cartoon 负责"把照片变成色块图"，graphic 负责"把色块图变成图纸"。
"""
from __future__ import annotations

import time

import numpy as np
from PIL import Image
from scipy.ndimage import gaussian_filter, uniform_filter

from .color import ciede2000, lab_to_rgb, rgb_to_lab

try:  # 连通域与形态学用 cv2，比自写并查集快一个数量级
    import cv2
except Exception:  # pragma: no cover
    cv2 = None


def cv2_available() -> bool:
    """OpenCV 是否可用。缺失时 clean_regions 会静默跳过，调用方应据此告知用户。"""
    return cv2 is not None


# ---------- 基础滤波 ----------

def _box(a: np.ndarray, r: int) -> np.ndarray:
    """盒式均值滤波。三通道时只在空间两个轴上滤波，不跨通道混合。"""
    size = (2 * r + 1, 2 * r + 1, 1) if a.ndim == 3 else (2 * r + 1, 2 * r + 1)
    return uniform_filter(a, size=size, mode="nearest")


def guided_filter(I: np.ndarray, p: np.ndarray, r: int, eps: float) -> np.ndarray:
    """
    导向滤波（He et al. 2010）。O(n)，天然保边：方差大的地方 a→0，
    输出退化为局部均值，不会跨边混色。
    """
    mI = _box(I, r)
    mp = _box(p, r)
    varI = _box(I * I, r) - mI * mI
    covIp = _box(I * p, r) - mI * mp
    a = covIp / (varI + eps)
    b = mp - a * mI
    return _box(a, r) * I + _box(b, r)


def _norm(lab: np.ndarray) -> np.ndarray:
    out = np.empty(lab.shape, dtype=np.float64)
    out[..., 0] = lab[..., 0] / 100.0
    out[..., 1] = (lab[..., 1] + 128.0) / 255.0
    out[..., 2] = (lab[..., 2] + 128.0) / 255.0
    return out


def _denorm(n: np.ndarray) -> np.ndarray:
    out = np.empty(n.shape, dtype=np.float64)
    out[..., 0] = n[..., 0] * 100.0
    out[..., 1] = n[..., 1] * 255.0 - 128.0
    out[..., 2] = n[..., 2] * 255.0 - 128.0
    return out


def rolling_guidance(lab: np.ndarray, sigma_s: float, sigma_r: float, iters: int = 3) -> np.ndarray:
    """
    滚动导向滤波（Zhang et al. 2014）。迭代「原图当引导、上轮结果当输入」，
    小结构逐轮被抹掉，大边缘自我强化。cv2 不可用时的后备抽象算子。
    """
    N = _norm(lab)
    G = gaussian_filter(N, sigma=(sigma_s, sigma_s, 0.0), mode="nearest")
    eps = float(sigma_r) ** 2
    r = max(1, int(round(sigma_s)))
    for _ in range(max(1, iters)):
        G = guided_filter(N, G, r, eps)
    return _denorm(G)


# ---------- ① 抽象 ----------

def work_size(gw: int, gh: int, mul: int = 6, cap: int = 900) -> int:
    """抽象阶段的工作分辨率：目标网格的 mul 倍，但不超过 cap（再大只是白烧 CPU）。"""
    return int(max(64, min(cap, gw * mul)))


def abstract(
    img: Image.Image,
    strength: float = 0.5,
    grid_w: int = 110,
    clahe: float = 0.0,
    mul: int = 6,
    keep_chroma: bool = True,
) -> tuple[Image.Image, dict]:
    """
    照片 → 平面色块图（只做抽象，不做量化，不改色板）。

    strength 0~1：
      0.0   几乎不动，只轻微去噪（等于直接转）
      0.35  轻度，保留较多质感，适合本来就不太写实的图
      0.55  中度，机械/建筑/产品的通用档
      0.8   重度，只留大色块，适合图形感很强的题材

    keep_chroma（默认开）：只对**亮度**做平面化，色度从原图保留。

    为什么必须分开处理：cv2.stylization 在 RGB 上做，细窄的彩色元素会被
    周围的暗色平均掉。实测绿色车架（原图工作分辨率下 1800 个绿像素）
    无论把 sigma_s 调到 8 还是 30、sigma_r 调到 0.05 还是 0.3，都只剩
    54~155 个，也就是 92~97% 被吃掉——整车变成灰饼，识别符号没了。

    改成「L 通道 stylize + a/b 只做轻高斯」之后，绿像素保留 1962 个（100%），
    同时亮度照样被拍平成色块。这正是卡通画师的做法：**明度分层，色相保留**。

    为什么在工作分辨率上做、而不是在目标网格上做：
    细节必须在它还没被压进像素值之前抹掉。一旦先缩小，纹理就已经混进
    相邻像素的平均值里，再滤波也分不离开了。
    """
    t0 = time.perf_counter()
    s = float(np.clip(strength, 0.0, 1.0))
    w, h = img.size
    W0 = work_size(grid_w, h and int(round(grid_w * h / w)), mul=mul)
    scale = min(1.0, W0 / max(w, h))
    ww, wh = max(16, int(round(w * scale))), max(16, int(round(h * scale)))
    small = img.resize((ww, wh), Image.LANCZOS) if scale < 1.0 else img.copy()
    rgb = np.asarray(small.convert("RGB"), dtype=np.uint8)

    if s <= 0.001:
        return small, {"engine": "none", "sigma_s": 0, "sigma_r": 0}

    # 关键：sigma_s 必须按「豆子」为单位换算，不能用固定像素值。
    # 固定 60px 在 110 格（豆子 6px）上等于把十颗豆子那么宽的东西抹平，
    # 60 格和 200 格的行为也完全不一致。
    bead_px = ww / max(1.0, float(grid_w))
    sigma_s = float(np.clip(bead_px * float(np.interp(s, [0.0, 1.0], [0.45, 4.0])), 1.0, 160.0))
    sigma_r = float(np.interp(s, [0.0, 1.0], [0.26, 0.52]))

    if cv2 is None:  # 后备：滚动导向滤波（纯 numpy/scipy）
        sigma_s = float(np.interp(s, [0.0, 1.0], [2.0, 14.0]))
        sigma_r = float(np.interp(s, [0.0, 1.0], [0.05, 0.18]))
        out = lab_to_rgb(rolling_guidance(rgb_to_lab(rgb), sigma_s, sigma_r, iters=3))
        engine = "rolling-guidance"
    elif keep_chroma:
        lab = rgb_to_lab(rgb)
        L8 = np.clip(lab[..., 0] * 2.55, 0, 255).astype(np.uint8)
        L3 = np.repeat(L8[..., None], 3, axis=2)
        L_st = cv2.stylization(L3, sigma_s=sigma_s, sigma_r=sigma_r)[..., 0].astype(np.float64) / 2.55
        ab = cv2.GaussianBlur(
            lab[..., 1:3].astype(np.float32),
            (0, 0),
            max(0.6, bead_px * 0.25),
        )
        out = lab_to_rgb(np.stack([L_st, ab[..., 0], ab[..., 1]], axis=-1))
        engine = "stylization-L + keep-chroma"
    else:
        out = cv2.stylization(rgb, sigma_s=sigma_s, sigma_r=sigma_r)
        engine = "cv2.stylization"

    if clahe > 0:
        lab = cv2.cvtColor(out.astype(np.uint8), cv2.COLOR_RGB2LAB)
        lab[:, :, 0] = cv2.createCLAHE(clipLimit=float(clahe), tileGridSize=(8, 8)).apply(lab[:, :, 0])
        out = cv2.cvtColor(lab, cv2.COLOR_LAB2RGB)

    info = {
        "engine": engine,
        "sigma_s": round(sigma_s, 1),
        "sigma_r": round(sigma_r, 3),
        "work": f"{ww}x{wh}",
        "ms": round((time.perf_counter() - t0) * 1000),
    }
    return Image.fromarray(out.astype(np.uint8)), info


# ---------- ② 区域清理 ----------

def clean_regions(
    idx: np.ndarray,
    min_area: int,
    passes: int = 4,
    chroma: np.ndarray | None = None,
    protect_chroma: float = 16.0,
) -> tuple[np.ndarray, int]:
    """
    把面积小于 min_area 的连通域并入「接触边界上占比最大的邻居色」。

    作用在任意整数标签图上——既可以在高分辨率色阶图上做，也可以直接在
    拼豆网格上做。后者更有意义：我们真正关心的是"多少个豆子"，不是"多少像素"。

    protect_chroma：色度高于这个值的色号豁免吞并。

    为什么需要豁免：小碎块分成两类。镜面反射、螺栓、链条这类是**中性灰**的
    噪声，吞掉纯赚；而绿色车架、红色尾灯、品牌色这类是**高饱和**的识别符号，
    它们往往本身就是细窄的线，一旦按面积吞掉，整张图就失去辨识度。
    实测摩托车图不豁免时绿色车架（76 颗豆）被吃干净，整车变灰饼。

    返回 (清理后的标签图, 被吞掉的连通域个数)。
    """
    if cv2 is None or min_area <= 1:
        return idx, 0

    L = idx.astype(np.int32).copy()
    eaten = 0
    kernel = np.ones((3, 3), np.uint8)

    keep_color = (
        np.zeros(int(idx.max()) + 1, dtype=bool)
        if chroma is None
        else (np.asarray(chroma, dtype=np.float64) > float(protect_chroma))
    )

    for _ in range(max(1, passes)):
        changed = 0
        for v in np.unique(L):
            if v < len(keep_color) and keep_color[v]:
                continue
            n, labels, stats, _ = cv2.connectedComponentsWithStats(
                (L == v).astype(np.uint8), connectivity=4
            )
            for k in range(1, n):
                if stats[k, cv2.CC_STAT_AREA] >= min_area:
                    continue
                comp = labels == k
                ring = (cv2.dilate(comp.astype(np.uint8), kernel) > 0) & ~comp
                nb = L[ring]
                if nb.size == 0:
                    continue
                vals, counts = np.unique(nb, return_counts=True)
                tgt = int(vals[int(counts.argmax())])
                if tgt == v:
                    continue
                L[comp] = tgt
                changed += 1
                eaten += 1
        if changed == 0:
            break

    return L, eaten


def compact(idx: np.ndarray, max_label: int) -> np.ndarray:
    """把标签压成 0..n-1 连续整数（删色号后必须做，否则会和色板错位）。"""
    used = np.unique(idx)
    remap = {int(o): n for n, o in enumerate(used)}
    return np.vectorize(remap.get)(idx).astype(np.int32), used


# ---------- ③ 描线 ----------

def outline_mask(
    idx: np.ndarray,
    width: int = 1,
    pal_lab: np.ndarray | None = None,
    min_contrast: float = 14.0,
) -> np.ndarray:
    """
    区域边界（四邻域有异色即为边界），可加粗。

    卡通感一半来自色块、一半来自线。对拼豆也实用：轮廓线让图纸在熨烫前后
    都更容易辨认，而且深色轮廓是最容易买到的色号。

    但必须**只描色差显著的边界**（pal_lab + min_contrast）。给所有边界描线，
    一张 110×69 的图会被描掉 2000 颗豆（占 26%），画面变成一张黑网，
    逐格色差从 3.7 飙到 11。真正需要线的是「物体边缘」，不是「明暗过渡」。

    返回布尔掩码（True = 该格属于线）。
    """
    if cv2 is None or width <= 0:
        return np.zeros(idx.shape, dtype=bool)

    def boundary(ya, xa, yb, xb) -> np.ndarray:
        """两片相邻区域之间「色差显著」的那一段边界。"""
        la, lb = idx[ya, xa], idx[yb, xb]
        d = la != lb
        if pal_lab is not None and d.any():
            strong = np.zeros(d.shape, dtype=bool)
            strong[d] = ciede2000(pal_lab[la[d]], pal_lab[lb[d]]) > float(min_contrast)
            return strong
        return d

    diff = np.zeros(idx.shape, dtype=bool)

    # 水平相邻：左右两格
    m = boundary(slice(None), slice(None, -1), slice(None), slice(1, None))
    diff[:, :-1] |= m
    diff[:, 1:] |= m

    # 垂直相邻：上下两格
    m = boundary(slice(None, -1), slice(None), slice(1, None), slice(None))
    diff[:-1, :] |= m
    diff[1:, :] |= m

    if width > 1:
        diff = cv2.dilate(diff.astype(np.uint8), np.ones((width, width), np.uint8)) > 0
    return diff


# ---------- 独立入口（离线批量/实验用） ----------

def cartoonize(
    img: Image.Image,
    grid_w: int = 110,
    strength: float = 0.55,
    levels: int = 12,
    min_region_cells: float = 4.0,
    draw_outline: int = 1,
    clahe: float = 0.0,
    seed: int = 7,
) -> tuple[Image.Image, dict]:
    """
    照片 → 干净色块图（抽象 + 色阶量化 + 区域清理 + 描线）。

    流水线里不用这个入口——那里是把 abstract / clean_regions / outline_mask
    分别接进 graphic.py，在网格层做清理更准也更快。这个入口给离线批处理
    和对比实验用。
    """
    t0 = time.perf_counter()
    cart, info = abstract(img, strength, grid_w, clahe=clahe)
    lab = rgb_to_lab(np.asarray(cart, dtype=np.uint8))

    from .pipeline import kmeans_lab

    flat = lab.reshape(-1, 3)
    step = max(1, int(round(flat.shape[0] / 60000)))
    C = kmeans_lab(flat[::step], int(min(levels, 32)), iters=18, seed=seed)
    idx = np.empty(flat.shape[0], dtype=np.int32)
    for i in range(0, flat.shape[0], 16384):
        d = ciede2000(flat[i : i + 16384, None, :], C[None, :, :])
        idx[i : i + 16384] = d.argmin(axis=1)
    idx = idx.reshape(lab.shape[:2])

    # 区域面积按"豆子"折算：cartoon 宽 ≈ grid_w * 6，豆子边长 = 宽 / grid_w
    bead_px = cart.width / max(1, grid_w)
    idx, eaten = clean_regions(idx, max(4, int(round(min_region_cells * bead_px * bead_px))))
    idx, used = compact(idx, len(C))
    C = C[used]

    if draw_outline > 0:
        dark = int(np.argmin(C[:, 0]))
        m = outline_mask(idx, draw_outline) & (idx != dark)
        idx = idx.copy()
        idx[m] = dark
        if len(np.unique(idx)) < len(C):
            idx, used = compact(idx, len(C))
            C = C[used]

    n_colors = int(len(np.unique(idx)))

    info.update(
        {
            "colors": n_colors,
            "regions_eaten": int(eaten),
            "total_ms": round((time.perf_counter() - t0) * 1000),
        }
    )
    return Image.fromarray(lab_to_rgb(C[idx])), info
