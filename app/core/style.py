"""风格化前置：把照片/插画整理成「更好转拼豆」的形态。

为什么需要它
------------
真人照片直接量化必然是碎的：皮肤的连续色调、发丝、光影都会变成一堆孤立豆。
竞品（Petrelic）的说法很准——"真人照片直接转会翻车，先转 chibi/娃娃/挂件再转"。
但风格化不能只是给生成模型换一句提示词，否则：

1. 本地没有生成模型就完全用不了（本机 `requests`/`rembg` 都没装，I 档直接 ImportError）；
2. 生成模型画的描边宽度是随机的，缩小到 48×48 网格后经常**整条消失**。

所以这里分两类：

- **确定性风格**（flat / sticker / lineart）：纯 numpy + cv2 实现，不依赖任何模型，离线可跑。
  它们的关键不是"好看"，而是**按目标网格反算描边宽度**——描边在网格上稳定占 0.8 格，
  缩到多小的图纸都还看得见。
- **生成式风格**（chibi）：只有图生图模型能做（要改头身比、重画五官），
  标记 `needs_ai=True`。没有 AI 时**明确报错**，不静默降级成别的风格骗人。
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from PIL import Image

try:
    import cv2
except Exception:          # 缺 cv2 时只能跑 flat
    cv2 = None


def _seed_kmeans() -> None:
    """固定 cv2.kmeans 的随机种子：KMEANS_PP_CENTERS 每次结果不同，
    同一张图重复生成会出现「有时去背正常、有时大片留白」的漂移。"""
    if cv2 is not None:
        try:
            cv2.setRNGSeed(12345)
        except Exception:
            pass


@dataclass(frozen=True)
class Style:
    key: str
    label: str
    desc: str
    needs_ai: bool = False
    deterministic: bool = True


STYLES: tuple[Style, ...] = (
    Style("flat", "平涂", "色阶压平，不描边。原图已经是插画/logo 时选它"),
    Style("sticker", "贴纸", "抠掉背景 + 白色描边 + 浅投影。主体更跳，背景不占豆"),
    Style("lineart", "线稿", "深色描线 + 平涂填色。五官轮廓不会被量化吃掉"),
    Style("chibi", "Q 版", "大头身比、五官简化，人像/宠物最稳（需生成模型）", needs_ai=True, deterministic=False),
)

STYLE_BY_KEY = {s.key: s for s in STYLES}
DEFAULT_STYLE = "flat"


def style_available(key: str, ai_ready: bool) -> bool:
    s = STYLE_BY_KEY.get(key)
    if s is None:
        return False
    return ai_ready if s.needs_ai else s.deterministic


def describe_styles(ai_ready: bool) -> list[dict]:
    """给前端用：每个风格当前能不能点、为什么不能点。"""
    out = []
    for s in STYLES:
        ok = style_available(s.key, ai_ready)
        if ok:
            reason = None
        elif s.needs_ai:
            reason = "需要生成模型：Q 版要改头身比、重画五官，规则算法做不出来"
        else:
            reason = "当前环境缺少 opencv-python-headless"
        out.append({"key": s.key, "label": s.label, "desc": s.desc,
                    "needs_ai": s.needs_ai, "available": ok, "reason": reason})
    return out


# ---------- 背景分割（不依赖 rembg） ----------

def _background_colors(rgb: np.ndarray, k: int = 5) -> list[np.ndarray]:
    """估背景色候选：**四角采样**。

    踩过两个坑：
    1. 在整张图上跑 floodFill——背景有噪声时浮动范围逐像素漂移、一路爬满全图
       （实测把 97% 的画面判成背景）。
    2. 用四条边带聚类——半身人像的黑衣服会占满底部边带、并顺着左右边向上延伸，
       覆盖三条边，于是「衣服」被判成背景，抠完只剩头和脖子。
       边带对"横向铺开的浅色主体"没有区分力。

    四角则几乎总是背景，衣服再宽也很难同时占住两个角。
    （试过再加一条"中心区域排除"，但居中人像的空间背景在 40% 中心框里也占一半以上，
    会把正确的背景一并误杀，所以不做。）
    """
    h, w = rgb.shape[:2]
    cw = max(3, int(round(min(h, w) * 0.12)))
    corners = [rgb[:cw, :cw], rgb[:cw, -cw:], rgb[-cw:, :cw], rgb[-cw:, -cw:]]

    parts, tags = [], []
    for i, band in enumerate(corners):
        flat = band.reshape(-1, 3)
        step = max(1, len(flat) // 6000)
        parts.append(flat[::step].astype(np.float32))
        tags.append(np.full(len(flat[::step]), i, np.int32))
    X, tag = np.concatenate(parts), np.concatenate(tags)

    crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 12, 0.5)
    _seed_kmeans()
    _, labels, centers = cv2.kmeans(X, k, None, crit, 3, cv2.KMEANS_PP_CENTERS)
    labels = labels.ravel()

    out = []
    for j in range(k):
        sel = labels == j
        if sel.sum() < len(X) * 0.04:           # 全局占比太小，是杂色
            continue
        per = []
        for i in range(4):
            side = tag == i
            per.append(float((sel & side).sum() / side.sum()) if side.any() else 0.0)
        covered = sum(1 for v in per if v >= 0.10)
        top_ok = per[0] >= 0.10 or per[1] >= 0.10
        # ① 至少两个角同色 ② 必须占住至少一个**顶角**。
        # 第②条是关键：半身人像的深色上衣会同时占满底部两个角，
        # 只靠①会把衣服当背景（实测抠完只剩头+脖子）；而衣服不会跑到画面顶部。
        if covered >= 2 and top_ok:
            out.append(centers[j])
    return out


def _background_mask(rgb: np.ndarray, tol: float = 9.0) -> np.ndarray | None:
    """返回 True=背景 的布尔图，判不准时返回 None。

    判不准时**原样返回原图**（不做任何压平）——如果连抠图都判不准，
    再叠一层色阶压缩只会让 sticker 档比 flat 还差（实测某张毛发图色差 11.9 → 35.6）。

    判不准的两种情形必须放弃，宁可保留背景也不能把主体误删：
    背景 <8%（满幅风景，没有主体）、背景 >92%（主体与背景同色，切不干净）。
    """
    if cv2 is None:
        return None
    from .color import rgb_to_lab

    h, w = rgb.shape[:2]
    bg_cols = _background_colors(rgb)
    if not bg_cols:
        return None

    small = cv2.resize(rgb, (max(64, w // 2), max(64, h // 2)), interpolation=cv2.INTER_AREA)
    lab = rgb_to_lab(small)
    cand = rgb_to_lab(np.array([[c for c in col] for col in bg_cols], dtype=np.uint8))

    def dist_to(c: np.ndarray) -> np.ndarray:
        return np.sqrt(((lab[None] - c[:, None, None, :]) ** 2).sum(-1)).min(axis=0)

    de = dist_to(cand)
    mask = (de < tol).astype(np.uint8)

    # 只保留与画面边界连通的区块：主体内部若有同色区域，不能算背景
    n, lab_cc = cv2.connectedComponents(mask, connectivity=4)
    if n <= 1:
        return None
    edge_ids = set(lab_cc[0, :]) | set(lab_cc[-1, :]) | set(lab_cc[:, 0]) | set(lab_cc[:, -1])
    edge_ids.discard(0)
    if not edge_ids:
        return None
    bg = np.isin(lab_cc, list(edge_ids))

    # 第二轮：用第一轮背景区域里的**真实像素**重新聚类。
    # 四角只有几个色点，遇到大面积渐变背景（鞋图那块黄绿光晕）覆盖不全，
    # 鞋上方会留一块抠不掉的背景。用已判为背景的像素再聚 8 类，色集就跟着渐变走。
    if bg.sum() > lab.shape[0] * lab.shape[1] * 0.05:
        px = lab[bg]
        step = max(1, len(px) // 30000)
        crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 14, 0.3)
        _seed_kmeans()
        _, _, c2 = cv2.kmeans(px[::step].astype(np.float32), 8, None, crit, 3,
                              cv2.KMEANS_PP_CENTERS)
        de2 = dist_to(c2)
        if (de2 < tol).mean() > bg.mean():       # 只在新色集确实更贴合时才采用
            de = de2
            mask = (de < tol).astype(np.uint8)
            n, lab_cc = cv2.connectedComponents(mask, connectivity=4)
            edge_ids = set(lab_cc[0, :]) | set(lab_cc[-1, :]) | set(lab_cc[:, 0]) | set(lab_cc[:, -1])
            edge_ids.discard(0)
            if not edge_ids:
                return None
            bg = np.isin(lab_cc, list(edge_ids))

    # 渐变背景的过渡带 ΔE 略高于阈值，会残留一圈。让它只在**色差仍然接近背景**的地方
    # 逐轮向内生长——这样能吃掉渐变，又不会越过分明的物体边缘。
    for _ in range(5):
        grow = cv2.dilate(bg.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
        stepm = grow & ~bg & (de < tol * 1.8)
        if not stepm.any():
            break
        bg = bg | stepm

    bg = cv2.morphologyEx(bg.astype(np.uint8), cv2.MORPH_CLOSE,
                          np.ones((5, 5), np.uint8), iterations=2) > 0

    frac = float(bg.mean())
    if frac < 0.08 or frac > 0.92:
        return None
    bg_full = cv2.resize(bg.astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST) > 0
    return bg_full


def _main_subject(subject: np.ndarray) -> np.ndarray:
    """取最大连通域，并只填**小**的内部空洞。

    不无条件填洞：手臂与身体之间的空隙、双腿之间的空隙本来就是背景，
    填掉会让贴纸多出一块白。只填面积小于 3% 的小洞（噪点、高光破洞）。
    """
    if cv2 is None:
        return subject
    n, lab, stats, _ = cv2.connectedComponentsWithStats(subject.astype(np.uint8), connectivity=8)
    if n <= 1:
        return subject
    idx = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    main = (lab == idx).astype(np.uint8)

    # 洞 = 不触达画面边界、也不属于主体的连通块
    holes = (main == 0).astype(np.uint8)
    nh, hl, hs, _ = cv2.connectedComponentsWithStats(holes, connectivity=4)
    total = max(1, int(main.sum()))
    out = main.astype(bool).copy()
    for i in range(1, nh):
        x, y, ww, hh, area = hs[i]
        touches = x == 0 or y == 0 or x + ww >= main.shape[1] or y + hh >= main.shape[0]
        if not touches and area < total * 0.03:
            out |= hl == i
    return out


def subject_quality(subject: np.ndarray) -> dict:
    """判断「切出来的这块东西配不配当贴纸主体」。

    只看背景占比不够：风景照会被切成"上头天空、下头地面"，
    背景占比 42~48% 完全在合理区间，但根本没有主体。

    这里只做**底线拦截**，不做「抠得好不好」的预测——试过用它区分
    城市天际线和横构图摩托车：bbox、长宽比、与背景的 ΔE 全都撞在一起，
    无监督几何判据分不开。所以宁可放过去 + 给 confidence 让用户看预览决定，
    也不要因为判据太严把正常产品图拒掉。
    """
    h, w = subject.shape
    n, lab, stats, _ = cv2.connectedComponentsWithStats(subject.astype(np.uint8), connectivity=8)
    if n <= 1:
        return {"ok": False, "reason": "empty"}
    areas = stats[1:, cv2.CC_STAT_AREA]
    idx = 1 + int(np.argmax(areas))
    x, y, bw, bh, area = stats[idx]
    total = int(subject.sum())
    q = {
        "main_frac": round(area / max(1, total), 2),      # 主体集中度：碎了说明切错
        "bbox_frac": round((bw * bh) / (w * h), 2),       # 外接框占比：铺满=风景
        "subject_frac": round(total / (w * h), 2),
        "aspect": round(bw / max(1, bh), 2),
        # 左右同时贴边 = 主体横贯画面，典型是地平线/天际线
        "spans": round(min(subject[:, 0].mean(), subject[:, -1].mean()), 2),
    }
    if q["bbox_frac"] > 0.92:
        q.update(ok=False, reason=f"主体几乎铺满画面（bbox {q['bbox_frac']:.0%}），抠不出干净边界")
    elif q["spans"] > 0.30:
        q.update(ok=False, reason="主体横贯画面左右两侧，更像风景而不是独立主体")
    elif q["main_frac"] < 0.45:
        q.update(ok=False, reason=f"主体不连续（最大块只占 {q['main_frac']:.0%}）")
    else:
        conf = "high" if (q["bbox_frac"] <= 0.65 and q["main_frac"] >= 0.9
                          and q["spans"] < 0.15) else "medium"
        q.update(ok=True, reason=None, confidence=conf)
    return q


# ---------- 确定性风格实现 ----------

def _flatten_colors(rgb: np.ndarray, strength: float = 0.5) -> np.ndarray:
    """轻量色阶压缩：双边滤波糊掉纹理，再把每通道量化到 12 级。

    比 cartoon.abstract 轻得多——sticker/lineart 不追求"卡通感"，
    只要把 JPEG 噪声和皮肤纹理压掉，好让量化阶段不产生碎豆。
    """
    if cv2 is None or strength <= 0:
        return rgb
    d = 9
    img = cv2.bilateralFilter(np.ascontiguousarray(rgb), d, 40 + 40 * strength, 12)
    levels = int(round(28 - 16 * strength))          # strength .5 → 20 级
    levels = max(6, levels)
    q = np.round(img.astype(np.float32) / 255.0 * (levels - 1))
    return np.clip(q / (levels - 1) * 255.0, 0, 255).astype(np.uint8)


def _bg_texture(rgb: np.ndarray, mask: np.ndarray) -> float:
    """被抠掉那部分画面的纹理强度（Laplacian 绝对均值，**统一缩放到长边 512 再算**）。

    真正的背景是"低信息量"的：纯色、渐变、虚化都行，纹理值个位数到十几。
    如果抠掉的区域纹理很强（毛发特写、城市天际线、山峦），说明那根本不是背景，
    而是主体被误判了。

    必须固定尺度：Laplacian 是局部二阶差分，同一张图放大一倍纹理值就翻倍，
    阈值会随原图分辨率漂移（实测同一只猫在 1024px 下算 44、在 640px 下算 31，
    跨过阈值导致判定结果不一致）。
    """
    h, w = rgb.shape[:2]
    long_side = max(h, w)
    if long_side != 512:
        s = 512.0 / long_side
        size = (max(8, int(round(w * s))), max(8, int(round(h * s))))
        rgb = cv2.resize(rgb, size, interpolation=cv2.INTER_AREA)
        mask = cv2.resize(mask.astype(np.uint8), size, interpolation=cv2.INTER_NEAREST) > 0
    g = cv2.cvtColor(np.ascontiguousarray(rgb), cv2.COLOR_RGB2GRAY).astype(np.float32)
    tex = np.abs(cv2.Laplacian(g, cv2.CV_32F, ksize=3))
    return float(tex[mask].mean()) if mask.any() else 0.0


def _sticker(rgb: np.ndarray, grid_w: int, shadow: bool = True) -> tuple[np.ndarray, dict]:
    """抠底 + 白色描边 + 浅投影。描边宽度按目标格宽反算。"""
    h, w = rgb.shape[:2]
    info = {"matte": "none", "ring_px": 0, "bg_frac": 0.0}

    bg = _background_mask(rgb)
    if bg is None:
        # 判不准就不抠：只做色阶压平，避免把风景照裁成一块
        info["matte"] = "rejected"
        info["reason"] = "背景占比异常（<8% 或 >92%），判不出主体"
        return rgb, info

    subject = _main_subject(~bg)
    q = subject_quality(subject)
    if not q["ok"]:
        # 判不准就不抠：原样返回，避免把风景照裁成一块
        info["matte"] = "rejected"
        info["reason"] = q["reason"]
        info["subject_frac"] = q.get("subject_frac", 0.0)
        return rgb, info

    # 纹理判据：抠掉的区域信息量太大 → 那其实是主体，不是背景
    tex = _bg_texture(rgb, bg)
    info["bg_texture"] = round(tex, 1)
    if tex > 30:
        info["matte"] = "rejected"
        info["reason"] = f"被抠掉的区域纹理丰富（{tex:.0f}），不像背景"
        return rgb, info
    frac = q["subject_frac"]
    if frac < 0.12:
        # 主体太小（典型：白底 logo 只占 8%），抠完画布基本是空的，贴纸没有意义
        info["matte"] = "rejected"
        info["reason"] = f"主体只占画面 {frac:.0%}，抠图后画布几乎全空"
        return rgb, info

    # 描边宽度：让它在图纸上稳定占 0.8 格。这是整套逻辑的核心——
    # 提示词管不了缩图，只有按 grid_w 反算，描边才不会在 48×48 时消失。
    cell = w / max(1, grid_w)
    ring = max(1, int(round(cell * 0.8)))
    info.update(matte="border-flood", ring_px=ring, bg_frac=round(1.0 - frac, 3),
                confidence=q.get("confidence", "medium"),
                bbox_frac=q.get("bbox_frac"), subject_frac=frac)

    canvas = np.full_like(rgb, 255)
    body = _flatten_colors(rgb, 0.5)

    if shadow:
        k = 2 * ring + 1
        sh = cv2.GaussianBlur(subject.astype(np.float32), (k, k), ring * 0.9)
        sh = np.roll(sh, ring * 2, axis=0)
        canvas = (canvas.astype(np.float32) * (1 - 0.28 * sh[..., None])).astype(np.uint8)

    kern = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * ring + 1, 2 * ring + 1))
    dil = cv2.dilate(subject.astype(np.uint8), kern) > 0
    ring_mask = dil & ~subject
    canvas[ring_mask] = 255                       # 白边
    canvas[subject] = body[subject]
    return canvas, info


def _lineart(rgb: np.ndarray, grid_w: int, colors: int = 10) -> tuple[np.ndarray, dict]:
    """线稿 = 色块化 + 交给管线的 outline 描线。

    为什么不在图像域画线：试过两种都不行。
    ① 对原图取 Sobel top-10%：皮肤纹理、发丝、褶皱全变线，整张脸糊成黑的。
    ② 量化后取色块边界再加粗：48 格上 10 色 k-means 本身就是碎块，
       线占比 33~56%，缩小后是一片黑网。
    项目里 `cartoon.outline_mask` 早解决了这件事——它只描**色差 >14 的真实物体边缘**，
    1 格精确，且注释里记着「所有边界都描会吃掉 26% 的豆」。
    所以这里只负责把画面压成硬边色块，描线通过 `suggest` 让管线开启。
    """
    if cv2 is None:
        return rgb, {"colors": 0}
    h, w = rgb.shape[:2]
    from .color import lab_to_rgb, rgb_to_lab

    gw = max(8, int(grid_w))
    gh = max(1, int(round(h * gw / w)))
    # 网格分辨率上聚类：色块边界天然对齐到格，不会出现半格宽的碎线
    small = cv2.resize(rgb, (gw, gh), interpolation=cv2.INTER_AREA)
    X = rgb_to_lab(small).reshape(-1, 3).astype(np.float32)
    K = int(np.clip(round(colors), 4, 24))
    crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.2)
    _seed_kmeans()
    _, lab, cen = cv2.kmeans(X, K, None, crit, 4, cv2.KMEANS_PP_CENTERS)
    labmap = lab.ravel().reshape(gh, gw)

    bd = np.zeros((gh, gw), bool)
    bd[:, :-1] |= labmap[:, :-1] != labmap[:, 1:]
    bd[:-1, :] |= labmap[:-1, :] != labmap[1:, :]

    # cen 是 Lab 空间的重心，必须转回 RGB 才能当图像像素用
    cen_rgb = lab_to_rgb(cen)
    block = cen_rgb[labmap.ravel()].reshape(gh, gw, 3).astype(np.uint8)
    # 上采样用最近邻：保住硬边，别让插值引入过渡色（那正是要消掉的东西）
    up = cv2.resize(block, (w, h), interpolation=cv2.INTER_NEAREST)
    info = {"colors": K, "block_edge_frac": round(float(bd.mean()), 3),
            "grid": [gw, gh],
            "suggest": {"outline": 1, "outline_contrast": 14.0}}
    return up, info


def apply_style(img: Image.Image, style: str, grid_w: int, colors: int = 10) -> tuple[Image.Image, dict]:
    """对图像做确定性风格化。grid_w 是目标图纸宽度（格），用来反算描边/线宽。

    返回 (风格化图, 说明字典)。风格化只是前置，量化仍走确定性管线。
    """
    key = style or DEFAULT_STYLE
    s = STYLE_BY_KEY.get(key)
    if s is None:
        key = DEFAULT_STYLE
        s = STYLE_BY_KEY[key]
    if s.needs_ai:
        # 调用方应在入口就拦住，这里再兜一次，绝不静默换成别的风格
        raise ValueError(f"风格「{s.label}」需要生成模型，不能本地合成")

    img = img.convert("RGB")
    rgb = np.asarray(img, dtype=np.uint8)
    info: dict = {"style": key, "grid_w": int(grid_w), "suggest": {}}

    if key == "flat":
        out = _flatten_colors(rgb, 0.35)
        info["note"] = "仅色阶压平，未改构图"
    elif key == "sticker":
        out, extra = _sticker(rgb, grid_w)
        info.update(extra)
    elif key == "lineart":
        out, extra = _lineart(rgb, grid_w, colors)
        info.update(extra)
    else:                                          # 不应到达
        out = rgb

    return Image.fromarray(out), info


def describe_effect(info: dict) -> str:
    """一句话说清这步做了什么、代价是什么。数字都来自实际执行的参数。"""
    key = info.get("style")
    if key == "sticker":
        m = info.get("matte")
        if m == "border-flood":
            txt = (f"抠掉 {info.get('bg_frac', 0) * 100:.0f}% 背景，"
                   f"描边 {info.get('ring_px', 0)}px（≈0.8 格宽）")
            if info.get("confidence") != "high":
                txt += "；主体边界不够干净，建议先看预览"
            return txt
        return f"跳过抠图：{info.get('reason') or '背景判不准'}"
    if key == "lineart":
        gw, gh = info.get("grid", [0, 0])
        return (f"压成 {info.get('colors', 0)} 个硬边色块（{gw}×{gh} 网格上聚类），"
                f"边界占比 {info.get('block_edge_frac', 0) * 100:.0f}%，"
                f"再由管线按色差描 1 格线")
    return info.get("note") or "仅色阶压平"
