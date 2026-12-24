"""拼豆图纸生成主流水线 —— 四个可对比的档位。"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from io import BytesIO

import numpy as np
from PIL import Image, ImageOps

from .blend import apply_blend
from .color import ciede2000, rgb_to_lab
from .icm import edge_length, icm_optimize, isolated_ratio
from .palette import Palette, load_palette

SUPERSAMPLE = 4


@dataclass
class Params:
    target_width: int = 48
    brand: str = "mard"
    max_colors: int = 24
    lam: float = 0.9
    use_blend: bool = True
    use_dither: bool = False
    dither_method: str = "fs"   # 见 core/dither.py：none/fs/atkinson/sierra/jjn/bayer
    variant: str = "D"          # A / S / B / C / D / G(图形) / R(区域管线) / I(生成式重绘)
    matting: bool = True        # R 档：抠图换白底（主体占比异常时自动退回原图）
    supersample: int = 0        # 0 = 自动；图形模式默认 4×
    center_bias: int = 2        # 降采样时中心像素的投票权重倍数
    flatten: float = 0.6        # 图形模式色阶压缩强度 0~1（越高越"平涂"）
    cartoon: float = 0.0        # 卡通化强度 0~1（0 = 关闭）。写实照片必须先做，否则必然是噪点
    clahe: float = 0.0          # 局部对比度增强（0 = 关闭）。低对比题材可给 2.0 左右
    min_region: float = 4.0     # 小于多少个豆子的连通块并入邻居主色（0 = 关闭）
    merge_de: float = 5.0       # 色差小于此值的两个色号合并（0 = 关闭近色合并）
    speck_area: int = 2         # 面积不超过几颗的碎点并入邻色（0 = 关闭去斑）
    speck_de: float = 18.0      # 只吞与邻色色差小于此值的碎点，保住高对比笔画
    outline: int = 0            # 描线宽度（格），0 = 不描
    outline_contrast: float = 14.0   # 只描色差大于此值的边界（CIEDE2000），防止满屏黑网
    style: str = "flat"         # 风格化前置：flat / sticker / lineart / chibi（与档位正交）
    stock_only: bool = False    # 只用豆仓里有的色号（见 core/stock.py）

    # ---- 小格数增强：主流拼豆板只有 29×29 / 58×58，格数被物理限死，
    #      提效果只能从「把像素还给主体」入手，不能靠加格数 ----
    remove_bg: bool = False     # 只去背景不裁切（保留构图，省豆省色号）
    crop_subject: bool = False  # 主体裁紧 + 去背景（同格数下主体有效分辨率翻倍）
    sharpen: float = 0.0        # 轻锐化 0~2（0=关）。小格数下能救回明暗层次，实测孤立豆下降


@dataclass
class Result:
    grid: np.ndarray            # (H,W) 色板索引
    palette: Palette
    ideal_rgb: np.ndarray       # (H,W,3)
    ideal_lab: np.ndarray
    stats: dict = field(default_factory=dict)
    cartoon_img: Image.Image | None = None   # 卡通化后的中间图（未启用则为 None）
    style_info: dict = field(default_factory=dict)   # 风格化说明（未启用则为空）
    style_img: Image.Image | None = None             # 风格化后的中间图（供前端预览）


# ---------- 基础工具 ----------

def load_image(data: bytes) -> Image.Image:
    img = Image.open(BytesIO(data))
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGBA", img.size, (255, 255, 255, 255))
        img = Image.alpha_composite(bg, img)
    img = img.convert("RGB")

    # ARM 低配 NAS 防护：限制输入分辨率。
    # 成品最多几十格，长边 2400px 时每格仍有充足采样，画质无感损失；
    # 但可把 numpy/scipy/cv2 的中间数组与原生调用开销压低一个数量级，
    # 避免超大图把内存打满、触发 OOM killer 杀掉 uvicorn 进程（表现为 502）。
    max_side = 2400
    w, h = img.size
    if max(w, h) > max_side:
        scale = max_side / float(max(w, h))
        img = img.resize(
            (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
            Image.Resampling.LANCZOS,
        )
    return img


def _sharpen(img: Image.Image, amount: float) -> Image.Image:
    """轻锐化（unsharp mask）。只动边缘，不改色调。

    小格数下明暗过渡会被降采样平均成一整块，锐化能把边缘重新拉开；
    实测 48 格人像孤立豆 0.77% → 0.70%、猫 1.44% → 1.12%，脸部层次明显回来。
    注意局部对比增强（CLAHE）方向相反 —— 它会把连续色调拉散，实测孤立豆涨 20~50%，不要混用。
    """
    if amount <= 0:
        return img
    import cv2

    arr = np.asarray(img.convert("RGB")).astype(np.float32)
    blur = cv2.GaussianBlur(arr, (0, 0), 2.0)
    out = cv2.addWeighted(arr, 1 + float(amount), blur, -float(amount), 0)
    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8))


def _preprocess_subject(img: Image.Image, p: Params) -> tuple[Image.Image, dict, np.ndarray | None]:
    """去背景 / 主体裁紧 / 轻锐化。返回 (新图, 说明, 背景掩膜)。

    顺序有讲究：先裁切去背（此时背景还是纯净的，分割最准），再锐化。
    图形档（G）与 AI 重绘（I）跳过 —— 前者是矢量图形，没有"照片背景"这回事；
    后者由 AI 输出自带构图，本地再裁会二次破坏。
    背景掩膜交给调用方把格子设成空格，否则"去背"只是换成白豆，豆数一颗不少。
    """
    info: dict = {}
    bg_mask = None
    if (p.crop_subject or p.remove_bg) and p.variant not in ("G", "I"):
        from .subject import crop_to_subject, remove_background, subject_mask

        mask, engine = subject_mask(img)
        if mask is None:
            reason = ("主体与背景颜色接近，去背会把主体切碎（实测白猫、白鞋会断成两截），"
                      "已保留原图" if engine == "fragmented" else "未能可靠识别主体，已保留原图")
            info = {"applied": False, "engine": engine, "reason": reason}
        elif p.crop_subject:
            img, info, mask = crop_to_subject(img, mask, white_bg=True)
            info["engine"] = engine
        else:
            # 去背质量护栏：删掉大半画面、或主体横贯左右边界时，分割多半不可靠
            # （浅色主体被当背景吃掉只剩彩色边缘、复杂场景只剩主体悬在大片留白上）。
            # 宁可保留原图，也不输出「大面积白」的半成品。
            mh, mw = mask.shape
            subj_frac = float(mask.mean())
            left = float(mask[:, 0].mean()) if mw else 0.0
            right = float(mask[:, -1].mean()) if mw else 0.0
            if subj_frac < 0.45:
                info = {
                    "applied": False, "engine": engine,
                    "reason": "背景占比过大（会留空超过一半画面），已保留原图",
                }
            elif min(left, right) > 0.30:
                info = {
                    "applied": False, "engine": engine,
                    "reason": "主体横贯画面，疑似分割错误，已保留原图",
                }
            else:
                img = remove_background(img, mask)
                info = {"applied": True, "engine": engine, "mode": "remove_bg"}
        if info.get("applied") and mask is not None:
            bg_mask = ~mask

    if p.sharpen > 0 and p.variant != "I":
        img = _sharpen(img, p.sharpen)
        info["sharpen"] = round(float(p.sharpen), 2)
    return img, info, bg_mask


def _apply_bg_empties(res: Result, bg_mask: np.ndarray) -> None:
    """把主体之外的格子设成空格（-1），并重算统计。

    去背后背景若仍落成白豆，豆数一颗不少，"去背"只省了色号没省豆。
    设成空格才是真把豆子还给主体：29×29 一块板，少 200 颗背景豆，
    主体就能多分到 1~2 档明暗 —— 这是小格数下最便宜的清晰度来源。
    """
    from .gridops import EMPTY

    h, w = res.grid.shape
    m = np.asarray(
        Image.fromarray(bg_mask.astype(np.uint8) * 255).resize((w, h), Image.NEAREST)
    ) > 127
    if not m.any():
        return
    res.grid = np.where(m, EMPTY, res.grid)
    res.stats.update(evaluate(res.grid, res.ideal_lab, res.palette))


def grid_size(img: Image.Image, target_width: int) -> tuple[int, int]:
    w, h = img.size
    gw = max(8, min(200, int(target_width)))
    gh = max(8, min(200, int(round(gw * h / w))))
    return gw, gh


def nearest_map(pix_lab: np.ndarray, pal_lab: np.ndarray, chunk: int = 8192) -> np.ndarray:
    """逐像素在色板里找 CIEDE2000 最近的色号。"""
    flat = pix_lab.reshape(-1, 3)
    out = np.empty(flat.shape[0], dtype=np.int32)
    for i in range(0, flat.shape[0], chunk):
        part = flat[i : i + chunk]
        d = ciede2000(part[:, None, :], pal_lab[None, :, :])
        out[i : i + chunk] = d.argmin(axis=1)
    return out.reshape(pix_lab.shape[:2])


def kmeans_lab(pix_lab: np.ndarray, k: int, iters: int = 24, seed: int = 7, return_labels: bool = False):
    """在 Lab 空间做 k-means，得到「本图实际需要的颜色簇」而不是全色板。"""
    rng = np.random.default_rng(seed)
    X = pix_lab.reshape(-1, 3).astype(np.float64)
    n = X.shape[0]
    k = int(min(k, n))

    # k-means++ 初始化
    centers = [X[rng.integers(n)]]
    for _ in range(1, k):
        d2 = np.min(
            ((X[:, None, :] - np.array(centers)[None, :, :]) ** 2).sum(axis=2), axis=1
        )
        total = d2.sum()
        if total <= 1e-12:
            centers.append(X[rng.integers(n)])
            continue
        centers.append(X[rng.choice(n, p=d2 / total)])
    C = np.array(centers)
    lab_idx = np.zeros(n, dtype=np.int64)

    for _ in range(iters):
        dist = ((X[:, None, :] - C[None, :, :]) ** 2).sum(axis=2)
        lab_idx = dist.argmin(axis=1)
        newC = np.empty_like(C)
        for j in range(k):
            m = lab_idx == j
            if m.any():
                newC[j] = X[m].mean(axis=0)
            else:
                # 空簇重播种到误差最大的点，避免簇心重复、后续映射塌缩
                newC[j] = X[int(dist.min(axis=1).argmax())]
        if np.allclose(newC, C, atol=1e-3):
            C = newC
            break
        C = newC
    return (C, lab_idx) if return_labels else C


def select_subpalette(ideal_lab: np.ndarray, pal: Palette, max_colors: int) -> Palette:
    """
    关键一步：先用 k-means 找出图像真正需要的色簇，再「逐个占用」映射回实体色板。

    注意：不能简单地 argmin 后去重 —— 多个簇心会撞到同一个色号，导致用色数塌缩
    （实测 28 色会塌到 9 色）。这里按簇的像素占比从大到小贪心分配，已占用的色号
    跳过，保证最终拿到的就是 max_colors 个互不相同的实体色。
    """
    H, W = ideal_lab.shape[:2]
    step = max(1, int(round(max(H, W) / 96)))
    sample = ideal_lab[::step, ::step].reshape(-1, 3)
    if sample.shape[0] < max_colors:
        sample = ideal_lab.reshape(-1, 3)

    k = int(min(max_colors, len(pal), max(4, sample.shape[0])))
    centers, labels = kmeans_lab(sample, k, return_labels=True)
    weights = np.bincount(labels, minlength=centers.shape[0]).astype(np.float64)
    order = np.argsort(weights)[::-1]

    D = ciede2000(centers[:, None, :], pal.lab[None, :, :])   # (k,P)
    chosen: list[int] = []
    taken = np.zeros(len(pal), dtype=bool)
    for ci in order:
        row = np.where(taken, np.inf, D[ci])
        j = int(row.argmin())
        chosen.append(j)
        taken[j] = True
        if len(chosen) >= k:
            break
    return pal.subset(np.array(chosen))


def mode_pool(
    idx4: np.ndarray,
    ideal_lab: np.ndarray | None = None,
    pal_lab: np.ndarray | None = None,
    factor: int = SUPERSAMPLE,
) -> np.ndarray:
    """
    4×4 块降采样。

    纯多数投票有一个已知偏差：在高频纹理上，票数最高的颜色常常偏离块的真实均值
    （首轮实测 photo3 的逐格色差从 3.65 恶化到 6.21，就是这个原因）。
    这里做混合池化：多数投票结果 与「块均值最近色」二选一，取与块均值色差更小者。
    这样既保住边缘（投票有效），又不至于在高频区跑色。
    """
    H4, W4 = idx4.shape
    H, W = H4 // factor, W4 // factor
    blocks = idx4[: H * factor, : W * factor].reshape(H, factor, W, factor)
    blocks = blocks.transpose(0, 2, 1, 3).reshape(H * W, factor * factor)
    P = int(idx4.max()) + 1
    counts = np.zeros((H * W, P), dtype=np.int16)
    rows = np.repeat(np.arange(H * W), factor * factor)
    np.add.at(counts, (rows, blocks.ravel()), 1)
    mode = counts.argmax(axis=1)

    if ideal_lab is None or pal_lab is None:
        return mode.reshape(H, W)

    # ideal_lab 本身就在目标网格分辨率上，一格正好对应一个 4×4 块
    block_mean = ideal_lab[:H, :W].reshape(H * W, 3)
    alt = ciede2000(block_mean[:, None, :], pal_lab[None, :, :]).argmin(axis=1)

    err_mode = ciede2000(block_mean, pal_lab[mode])[np.arange(H * W),]
    err_alt = ciede2000(block_mean, pal_lab[alt])[np.arange(H * W),]
    best = np.where(err_alt < err_mode, alt, mode)
    return best.reshape(H, W)


def floyd_steinberg(ideal_rgb: np.ndarray, pal: Palette) -> np.ndarray:
    """标准 Floyd–Steinberg，在网格级别做。"""
    H, W = ideal_rgb.shape[:2]
    buf = ideal_rgb.astype(np.float64).copy()
    out = np.zeros((H, W), dtype=np.int32)
    pal_lab = pal.lab
    for y in range(H):
        for x in range(W):
            old = buf[y, x]
            lab = rgb_to_lab(old)
            i = int(ciede2000(lab[None, :], pal_lab).argmin())
            out[y, x] = i
            new = pal.rgb[i].astype(np.float64)
            err = old - new
            if x + 1 < W:
                buf[y, x + 1] += err * 7 / 16
            if y + 1 < H:
                if x > 0:
                    buf[y + 1, x - 1] += err * 3 / 16
                buf[y + 1, x] += err * 5 / 16
                if x + 1 < W:
                    buf[y + 1, x + 1] += err * 1 / 16
            buf[y, x] = new
    return out


# ---------- 指标 ----------

def evaluate(grid: np.ndarray, ideal_lab: np.ndarray, pal: Palette) -> dict:
    """逐格色差 + 感知色差（2×2 块平均，模拟正常观看距离）。

    空格（-1，编辑器擦除出来的无豆格）不参与任何分母：它们不是豆，
    没有"还原得好不好"这回事。感知色差里空格按零误差填充，
    所以空格很多时 perc 会偏低，看它时请同时看 beads 数。
    """
    from .gridops import color_counts, safe_index

    bead = grid >= 0
    safe = safe_index(grid)
    cell = ciede2000(ideal_lab, pal.lab[safe])
    cell_vals = cell[bead] if bead.any() else cell
    H, W = grid.shape

    bh, bw = H // 2, W // 2
    if bh > 0 and bw > 0:
        ih = ideal_lab[: bh * 2, : bw * 2].reshape(bh, 2, bw, 2, 3).mean(axis=(1, 3))
        rend = np.where(bead[..., None], pal.lab[safe], ideal_lab)
        rh = rend[: bh * 2, : bw * 2].reshape(bh, 2, bw, 2, 3).mean(axis=(1, 3))
        perc_mean = float(ciede2000(ih, rh).mean())
    else:
        perc_mean = float(cell_vals.mean())

    counts, empty = color_counts(grid, len(pal))
    return {
        "cell_mae": round(float(cell_vals.mean()), 2),
        "cell_p95": round(float(np.percentile(cell_vals, 95)), 2),
        "perceived_mae": round(perc_mean, 2),
        "colors": int((counts > 0).sum()),
        "beads": int(bead.sum()),
        "empty": empty,
        "isolated": round(isolated_ratio(grid) * 100, 2),
        "edges": edge_length(grid),
    }


# ---------- 主流程 ----------

def evaluate_editable(grid: np.ndarray, pal: Palette) -> dict:
    """
    没有原图时的指标：只算「能不能拼」，不算色差。

    导入的工程文件 / 手绘网格没有参照理想图，色差分母不存在。硬塞一个 0 会
    让人误以为还原完美，所以这里直接返回 None，前端据此隐藏色差格。
    """
    from .gridops import color_counts

    bead = grid >= 0
    counts, empty = color_counts(grid, len(pal))
    return {
        "cell_mae": None,
        "cell_p95": None,
        "perceived_mae": None,
        "colors": int((counts > 0).sum()),
        "beads": int(bead.sum()),
        "empty": empty,
        "isolated": round(isolated_ratio(grid) * 100, 2),
        "edges": edge_length(grid),
    }

def generate(img: Image.Image, p: Params) -> Result:
    """风格化前置 + 主流水线。

    style 与 variant 正交：任何档位都能叠一个风格化（例如 D 档 + 贴纸），
    只有 I 档例外——那里风格是用来选**生成提示词**的，由 redraw 自己处理，
    否则会「先本地贴纸化、再让 AI 重画」重复两遍。
    """
    style = (getattr(p, "style", "flat") or "flat").strip()

    # 小格数增强：把像素还给主体。主流拼豆板只有 29×29 / 58×58，格数加不上去，
    # 同格数下去掉背景 + 裁紧等于把主体有效分辨率提高 1.5~2 倍（实测主体色差 -23%~-48%）。
    img, subject_info, bg_mask = _preprocess_subject(img, p)
    if bg_mask is not None:
        # 外层已经去过背，R 档不必再抠一次（白底图会让它判成"背景 100%"而空跑）
        from dataclasses import replace as _rp

        p = _rp(p, matting=False)

    if style in ("", "flat") or p.variant == "I":
        res = _generate(img, p)
        if bg_mask is not None:
            _apply_bg_empties(res, bg_mask)
        res.stats["subject"] = subject_info
        return res

    from dataclasses import replace as _replace

    from .style import apply_style

    gw = grid_size(img, max(8, int(p.target_width)))[0]
    styled, info = apply_style(img, style, gw, colors=int(p.max_colors))

    # sticker / lineart 的产物已经是"平涂图"（白底 + 硬边色块），
    # 照片档（A/S/B/C/D）那套 k-means + 抖动的假设不再成立，会引入边缘噪点；
    # R 档的区域管线（色度分区 + 亮度分档）对平涂图也没有意义，还会把整片背景
    # 压成一个深色区（实测线稿列背景糊成黑块）。只有图形档「先硬分档、再保边降采样」
    # 适合它，而且只有它实现了 outline 描线。所以除 I 档外一律切过去，并在返回里说明。
    if style in ("sticker", "lineart") and p.variant != "G":
        info["variant_auto"] = "G"
        info["variant_from"] = p.variant
        p = _replace(p, variant="G")

    # 采用风格的建议参数（lineart 会建议描线），但只在参数仍为默认值时生效，
    # 用户显式设置过的不覆盖
    sug = info.get("suggest") or {}
    kw = {k: v for k, v in sug.items() if getattr(p, k, None) in (0, 0.0, None)}
    if kw:
        p = _replace(p, **kw)

    res = _generate(styled, p)
    if bg_mask is not None:
        _apply_bg_empties(res, bg_mask)
    res.style_info = info
    res.style_img = styled
    res.stats["subject"] = subject_info
    return res


def _generate(img: Image.Image, p: Params) -> Result:
    t0 = time.perf_counter()

    # 图形/Logo/插画走专用流水线（先硬分档，再保边降采样）
    if p.variant == "G":
        from .graphic import generate_graphic

        return generate_graphic(img, p)

    # 区域管线：抠图 + 色度分区域 + 亮度分档，照片类题材的推荐前端
    if p.variant == "R":
        from .region import generate_region

        return generate_region(img, p)

    # 生成式重绘：外部 API 把照片画成平涂插画，再走图形后端（可选，需配置）
    if p.variant == "I":
        from .redraw import generate_redraw

        return generate_redraw(img, p)

    # 照片档位也可以先卡通化（把连续色调压成色块），否则量化结果必然是噪点
    cartoon_info: dict = {}
    if getattr(p, "cartoon", 0.0) > 0:
        from .cartoon import abstract

        img, cartoon_info = abstract(img, p.cartoon, p.target_width, clahe=p.clahe)

    full = load_palette(p.brand)
    stock_info: dict = {}
    if getattr(p, "stock_only", False):
        from .stock import restrict_palette

        full, stock_info = restrict_palette(full, p.brand)
    gw, gh = grid_size(img, p.target_width)

    ideal_img = img.resize((gw, gh), Image.LANCZOS)
    ideal_rgb = np.asarray(ideal_img, dtype=np.uint8)
    ideal_lab = rgb_to_lab(ideal_rgb)

    timing = {}

    if p.variant == "A":
        # 基线：全色板 + 逐格最近色
        pal = full
        t = time.perf_counter()
        grid = nearest_map(ideal_lab, pal.lab)
        timing["quantize"] = round((time.perf_counter() - t) * 1000)

    else:
        # ① 子色板（k-means 限色 -> 映射回实体色号）
        t = time.perf_counter()
        sub = select_subpalette(ideal_lab, full, p.max_colors)
        timing["subpalette"] = round((time.perf_counter() - t) * 1000)
        pal = sub

        # ② 网格化：S 档直接在目标分辨率上映射（消融对照），B/C/D 走 4× 超采样
        t = time.perf_counter()
        if p.variant == "S":
            grid = nearest_map(ideal_lab, pal.lab)
        else:
            big = img.resize((gw * SUPERSAMPLE, gh * SUPERSAMPLE), Image.LANCZOS)
            big_lab = rgb_to_lab(np.asarray(big, dtype=np.uint8))
            big_idx = nearest_map(big_lab, pal.lab)
            grid = mode_pool(big_idx, ideal_lab, pal.lab)
        timing["quantize"] = round((time.perf_counter() - t) * 1000)

        if p.use_dither:
            from .dither import dither_map

            # method 名由 core/dither.py 统一解释；未知值退回 none，不让拼错的方法名整单失败
            grid = dither_map(ideal_rgb, pal, getattr(p, "dither_method", "fs"))

        # ③ MRF/ICM 全局优化
        if p.variant in ("C", "D"):
            t = time.perf_counter()
            grid = icm_optimize(ideal_lab, pal.lab, grid, lam=p.lam)
            timing["icm"] = round((time.perf_counter() - t) * 1000)

        # ④ 光学混色
        if p.variant == "D" and p.use_blend:
            t = time.perf_counter()
            grid, blend_stats = apply_blend(grid, ideal_lab, pal.lab)
            timing["blend"] = round((time.perf_counter() - t) * 1000)
            timing["blend_blocks"] = blend_stats["replaced"]
        elif p.variant == "D":
            timing["blend_blocks"] = 0

    # 网格层区域清理：只在启用卡通化时做（此时目标本来就是"色块画"，
    # 孤立小色块毫无意义）。不卡通化时保留原始语义，方便消融对比。
    min_cells = float(getattr(p, "min_region", 0) or 0)
    if cartoon_info and min_cells > 1:
        from .cartoon import clean_regions
        from .graphic import remap_palette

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

    stats = evaluate(grid, ideal_lab, pal)
    stats["timing_ms"] = timing
    stats["total_ms"] = round((time.perf_counter() - t0) * 1000)
    stats["grid"] = f"{gw}×{gh}"
    stats["variant"] = p.variant
    if stock_info:
        stats["stock"] = stock_info
    stats["cartoon"] = round(float(getattr(p, "cartoon", 0.0)), 2)
    stats["cartoon_info"] = cartoon_info

    return Result(
        grid=grid,
        palette=pal,
        ideal_rgb=ideal_rgb,
        ideal_lab=ideal_lab,
        stats=stats,
        cartoon_img=img if cartoon_info else None,
    )
