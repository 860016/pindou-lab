"""零依赖主体提取：抠图 + 主体裁紧。

为什么需要这个：区域管线（variant R）承诺「抠图分层」，但实现一直依赖 rembg/u2net，
而 requirements.txt 里从来没有 rembg —— 线上 `region_info.matting` 恒为
`unavailable`，实际只跑了色度分区，背景一直在抢色号和豆数。

这里给出不依赖任何模型的兜底：四角背景分割（复用 style 的成熟实现）→ GrabCut 精修。
两者都失败就返回 None，宁可不抠，也不能把主体误删。

实测收益（不改豆数，只是把有效分辨率还给主体）：
  48 格人像主体色差 2.64 → 2.04，猫 3.97 → 2.00，鞋 5.82 → 4.06；29 格更明显。
"""
from __future__ import annotations

import numpy as np
from PIL import Image

from .style import _background_mask, _main_subject

try:
    import cv2
except Exception:  # pragma: no cover
    cv2 = None


def _grabcut(img: Image.Image) -> np.ndarray | None:
    """GrabCut 兜底：四角判不准时（异色背景、渐变光晕）用矩形初始化再分割。"""
    if cv2 is None:
        return None
    w, h = img.size
    s = min(1.0, 640 / max(w, h))
    small = np.asarray(
        img.resize((max(16, round(w * s)), max(16, round(h * s))), Image.LANCZOS).convert("RGB")
    )
    hh, ww = small.shape[:2]
    mask = np.zeros((hh, ww), np.uint8)
    bgd, fgd = np.zeros((1, 65), np.float64), np.zeros((1, 65), np.float64)
    pad_x, pad_y = max(1, int(ww * 0.02)), max(1, int(hh * 0.02))
    rect = (pad_x, pad_y, ww - 2 * pad_x, hh - 2 * pad_y)
    try:
        cv2.grabCut(small, mask, rect, bgd, fgd, 5, cv2.GC_INIT_WITH_RECT)
    except Exception:
        return None
    subj = (mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD)
    frac = float(subj.mean())
    if not 0.08 < frac < 0.95:
        return None
    return cv2.resize(subj.astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST) > 0


def refine_mask(img: Image.Image, mask: np.ndarray, iters: int = 3) -> np.ndarray:
    """用 GrabCut 精修掩膜，把贴着主体的背景残留踢出去。

    四角分割只认「与画面边界连通」的背景，被主体包围的背景切片（猫耳右侧的
    暗角、手臂与身体之间的阴影）会被算成主体，裁紧后变成一块脏色豆。
    GrabCut 以现有掩膜作初始划分，按颜色连续性重判，能清掉这类残留。
    """
    if cv2 is None:
        return mask
    w, h = img.size
    s = min(1.0, 720 / max(w, h))
    sw, sh = max(16, round(w * s)), max(16, round(h * s))
    small = np.asarray(img.resize((sw, sh), Image.LANCZOS).convert("RGB"))
    m = cv2.resize(mask.astype(np.uint8), (sw, sh), interpolation=cv2.INTER_NEAREST) > 0

    gc = np.where(m, cv2.GC_PR_FGD, cv2.GC_PR_BGD).astype(np.uint8)
    # 画面最外圈一定是背景：给 GrabCut 一个确定的锚点，否则它会往边界外面扩
    edge = max(1, int(min(sw, sh) * 0.01))
    gc[:edge, :] = cv2.GC_BGD
    gc[-edge:, :] = cv2.GC_BGD
    gc[:, :edge] = cv2.GC_BGD
    gc[:, -edge:] = cv2.GC_BGD
    # 明确前景：掩膜内部腐蚀一圈，这些像素肯定是主体
    inner = cv2.erode(m.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    gc[inner] = cv2.GC_FGD

    bgd, fgd = np.zeros((1, 65), np.float64), np.zeros((1, 65), np.float64)
    try:
        cv2.grabCut(small, gc, None, bgd, fgd, int(iters), cv2.GC_INIT_WITH_MASK)
    except Exception:
        return mask
    out = (gc == cv2.GC_FGD) | (gc == cv2.GC_PR_FGD)
    frac = float(out.mean())
    if not 0.08 < frac < 0.95:
        return mask
    return cv2.resize(out.astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST) > 0


def _fragmented(subject: np.ndarray, threshold: float = 0.82) -> bool:
    """主体是否被切碎，无法安全去背。

    主体里有大块颜色接近背景（白猫的腹部、球鞋的白色中底、逆光时的高光边），
    分割会沿着那块颜色把主体切开，只剩最大的一块 —— 成品就是断成两截的动物。
    实测：人像 1.00、logo 0.89 安全；猫 0.67、球鞋 0.75、自行车 0.79 必须拒绝。
    """
    if cv2 is None:
        return False
    total = float(subject.sum())
    if total < 64:
        return True
    n, _lab, stats, _ = cv2.connectedComponentsWithStats(subject.astype(np.uint8), connectivity=8)
    if n <= 1:
        return True
    return float(stats[1:, cv2.CC_STAT_AREA].max()) / total < threshold


def subject_mask(img: Image.Image, refine: bool = False) -> tuple[np.ndarray | None, str]:
    """返回 (主体布尔图, 引擎名)。引擎为 `none` 时布尔图为 None。

    先走四角背景分割（快、对纯色/渐变背景准），判不准再用 GrabCut。

    `refine` 默认关：实测 GrabCut 精修对「主体与背景同色系」的题材是负收益 ——
    橘猫的毛色和棕色背景在 Lab 里几乎重合，精修直接把尾巴和下半身判成背景删掉。
    只在背景与主体色差明显（白底商品图、纯色棚拍）时才值得开。
    """
    rgb = np.asarray(img.convert("RGB"))
    bg = _background_mask(rgb)
    if bg is not None:
        raw = ~bg
        if _fragmented(raw):
            return None, "fragmented"
        subj = _main_subject(raw)
        frac = float(subj.mean())
        if 0.12 < frac < 0.93:
            if refine:
                subj = _main_subject(refine_mask(img, subj))
            return subj, "corner"
    subj = _grabcut(img)
    if subj is not None:
        subj = _main_subject(subj)
        return subj, "grabcut"
    return None, "none"


def _safety(mask: np.ndarray, w: int, h: int) -> str | None:
    """判断这块 mask 配不配自动裁切，返回拒绝原因（None = 通过）。

    反例来自实测：logo 的内部白色与外部白底从顶部开口连通，被正确判为背景，
    但「取最大连通域」会把带箭头的上沿与圆角框拆开，裁紧后右侧竖条丢失，
    29 格下直接变成半个字母。图形类题材本来就不该裁，这里再加一道几何拦截。
    """
    frac = float(mask.mean())
    if frac < 0.12:
        return "主体占比过小"
    if frac > 0.93:
        return "主体几乎铺满画面"
    ys, xs = np.where(mask)
    bw, bh = xs.max() - xs.min() + 1, ys.max() - ys.min() + 1
    if (bw * bh) / float(w * h) > 0.94:
        return "主体已撑满画幅，裁切无收益"
    # 主体横贯左右两边 = 地平线/天空这类分割错误
    if min(mask[:, 0].mean(), mask[:, -1].mean()) > 0.30:
        return "主体横贯画面，疑似分割错误"
    return None


def crop_to_subject(
    img: Image.Image,
    mask: np.ndarray,
    margin: float = 0.05,
    white_bg: bool = True,
) -> tuple[Image.Image, dict, np.ndarray | None]:
    """按主体外接框裁切，可选把背景刷白。

    返回 (新图, 信息字典, 裁切后的主体掩膜)。掩膜跟着裁切一起变换，
    调用方据此把背景格设成空格 —— 只刷白的话背景仍是一颗颗白豆，豆数一颗不少。
    """
    info: dict = {"applied": False, "engine": "subject"}
    reason = _safety(mask, img.width, img.height)
    if reason:
        info["reason"] = reason
        return img, info, mask

    ys, xs = np.where(mask)
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    pad = int(round(max(x1 - x0, y1 - y0) * margin))
    x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
    x1, y1 = min(img.width, x1 + pad), min(img.height, y1 + pad)

    src = img.convert("RGB")
    if white_bg:
        arr = np.asarray(src).copy()
        arr[~mask] = 255
        src = Image.fromarray(arr)

    out = src.crop((x0, y0, x1, y1))
    info.update(
        applied=True,
        box=[x0, y0, x1 - x0, y1 - y0],
        gain=round((x1 - x0) * (y1 - y0) / float(img.width * img.height), 3),
        subject_frac=round(float(mask.mean()), 3),
    )
    return out, info, mask[y0:y1, x0:x1]


def remove_background(img: Image.Image, mask: np.ndarray, fill=(255, 255, 255)) -> Image.Image:
    """只去背景不裁切：保留构图，把背景刷成纯色，省豆也省色号。"""
    arr = np.asarray(img.convert("RGB")).copy()
    arr[~mask] = fill
    return Image.fromarray(arr)
