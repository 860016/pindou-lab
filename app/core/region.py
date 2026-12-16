"""
区域管线（variant R）：照片 → 语义色块图。

与 cartoon.py 的像素级启发式不同，这里按「人类设计师的图层思维」组织：

  抠图分层 → 色度定区域（这是什么材质/物体）→ 区域内亮度分档（体积与光影）
  → 小区域吞并 → 平涂色块图 → 交给 graphic 后端落到实体色号

核心原则：**阴影不是新颜色，是同一色相的亮度档。**
色度 (a,b) 聚类决定区域归属，区域内 L 分成 2~4 档表达明暗。
这样暗物体自然得到「黑 + 深灰 + 灰」的层次，而不是一个大黑块；
逆光人像的主体先被抠出、提亮，再按肤色区域分档，五官有 dedicated 档位。

组件全部借用成熟实现：rembg/u2net 抠图、cv2 Haar 人脸检测。
自研的只有编排：色度分区域 + 亮度分档 + 区域清理。
"""
from __future__ import annotations

import time
from dataclasses import replace

import numpy as np
from PIL import Image

from .color import ciede2000, lab_to_rgb, rgb_to_lab

try:
    import cv2
except Exception:  # pragma: no cover
    cv2 = None

_SESSION = None
_SESSION_FAILED = False


def _matting_session():
    global _SESSION, _SESSION_FAILED
    if _SESSION is None and not _SESSION_FAILED:
        try:
            from rembg import new_session

            _SESSION = new_session("u2net")
        except Exception:
            _SESSION_FAILED = True
    return _SESSION


def matte(img: Image.Image) -> tuple[Image.Image, np.ndarray | None, str]:
    """抠图并把背景换成纯白。返回 (合成图, 主体mask, 引擎说明)。

    主体占比 <18% 或 >95% 时判定抠图失败（风景照没有明确主体），
    退回原图——宁可保留背景，也不能把整张图误删。
    """
    session = _matting_session()
    if session is None:
        # 这里不做零依赖兜底。原因：matte() 收到的是**工作分辨率**的图
        # （grid_w×6，58 格时只有 278px 宽），四角背景分割在这个尺度上不可靠 ——
        # 实测猫图只切出 44% 宽度，右半身连尾巴一起被当成背景删掉；
        # 同一张图在原图 1024px 上分割是对的。
        # 去背统一由 pipeline._preprocess_subject 在原图分辨率上完成。
        return img, None, "unavailable"

    from rembg import remove

    rgba = remove(img, session=session)
    alpha = np.asarray(rgba, dtype=np.uint8)[..., 3]
    frac = float((alpha > 128).mean())
    # 主体占比异常就退回原图：风景照没有明确主体，u2net 要么返回空（<18%），
    # 要么只抠出画面里最显眼的一小块（树/塔）而删掉整片风景。
    # 下限取 18% 而非 5%：明确主体（人像/产品）通常占 20~75%，
    # 低于 18% 的「主体」更可能是显著性碎片，删背景的代价远大于保留。
    if frac < 0.18 or frac > 0.95:
        return img, None, f"rejected(subject={frac:.0%})"
    rgb = np.asarray(rgba.convert("RGB"), dtype=np.uint8)
    mask = alpha > 128
    out = rgb.copy()
    out[~mask] = 255
    return Image.fromarray(out), mask, "u2net"


def _kmeans_1d(x: np.ndarray, k: int, iters: int = 12) -> np.ndarray:
    """一维 k-means（亮度分档用），分位数初始化。"""
    x = np.asarray(x, dtype=np.float64)
    k = int(max(1, min(k, len(np.unique(x)))))
    if k == 1:
        return np.array([x.mean()])
    C = np.quantile(x, np.linspace(0.05, 0.95, k))
    for _ in range(iters):
        idx = np.abs(x[:, None] - C[None, :]).argmin(axis=1)
        newC = np.array([x[idx == j].mean() if (idx == j).any() else C[j] for j in range(k)])
        if np.allclose(newC, C, atol=1e-3):
            break
        C = newC
    return C


def _face_mask(gray: np.ndarray) -> np.ndarray | None:
    """Haar 正面人脸检测，输入 uint8 灰度（应已做过曝光归一化）。
    均衡化灰度优先、原始灰度兜底，再换 alt2 级联放宽邻居数——
    逆光脸在原始灰度上几乎必漏检。"""
    if cv2 is None:
        return None
    eq = cv2.equalizeHist(gray)
    faces = ()
    for xml in ("haarcascade_frontalface_default.xml", "haarcascade_frontalface_alt2.xml"):
        clf = cv2.CascadeClassifier(cv2.data.haarcascades + xml)
        if clf.empty():
            continue
        for g, nb, ms in ((eq, 4, 48), (gray, 4, 48), (eq, 3, 32)):
            faces = clf.detectMultiScale(g, scaleFactor=1.1, minNeighbors=nb, minSize=(ms, ms))
            if len(faces):
                break
        if len(faces):
            break
    if len(faces) == 0:
        return None
    mask = np.zeros(gray.shape[:2], dtype=bool)
    for x, y, w, h in faces:
        mask[y : y + h, x : x + w] = True
    return mask


def _skin_face(face, a, b):
    """Haar 会在车头/织物纹理上误报；脸盒内必须真有暖 hue 肤色色度才采信。"""
    if face is None:
        return None
    warm = (a > 2) & (b > 4) & (np.hypot(a, b) > 8)
    return face if float(warm[face].mean()) > 0.2 else None


def _snap_band(mean: np.ndarray, plab: np.ndarray) -> np.ndarray:
    """色块均值落到实体色号：距离接近的候选里优先 hue 一致者。
    色板有空洞时亮度可以让步、色相不能——皮肤阴影落到红码上看着像污渍，
    落到同 hue 的深棕上就还是阴影。中性色（chroma<12）不谈 hue，直接最近。"""
    d = ciede2000(mean, plab)
    i = int(d.argmin())
    if np.hypot(mean[1], mean[2]) < 12:
        return plab[i]
    h0 = np.arctan2(mean[2], mean[1])
    ok = np.where(d <= d[i] + 0.75)[0]
    hh = np.arctan2(plab[ok, 2], plab[ok, 1])
    err = np.abs(np.angle(np.exp(1j * (hh - h0))))
    err[np.hypot(plab[ok, 1], plab[ok, 2]) < 8] = np.pi
    j = int(err.argmin())
    return plab[ok[j]] if err[j] < np.pi else plab[i]


def regionize(
    img: Image.Image,
    grid_w: int = 110,
    matting: bool = True,
    min_region: float = 3.0,
    max_hues: int = 8,
    shadow_lift: bool = True,
    palette_lab: np.ndarray | None = None,
) -> tuple[Image.Image, dict]:
    """照片 → 平涂色块图。不改色板，只决定「什么算一块、一块几档」。"""
    t0 = time.perf_counter()
    info: dict = {}

    # 工作分辨率：目标网格 6 倍，与 cartoon 一致
    w, h = img.size
    W0 = int(max(64, min(900, grid_w * 6)))
    scale = min(1.0, W0 / max(w, h))
    ww, wh = max(16, round(w * scale)), max(16, round(h * scale))
    work = img.resize((ww, wh), Image.LANCZOS) if scale < 1.0 else img.copy()

    # ① 抠图分层
    subject = None
    if matting:
        work, subject, engine = matte(work)
        info["matting"] = engine
    else:
        info["matting"] = "off"

    rgb = np.asarray(work.convert("RGB"), dtype=np.uint8)
    lab = rgb_to_lab(rgb)
    L, a, b = lab[..., 0], lab[..., 1], lab[..., 2]
    chroma = np.hypot(a, b)

    # ② 曝光归一化：欠曝判定优先看脸（检测得到时），否则看主体 p70——
    #    黑衣服会把主体统计拉死，但脸曝光正常就不该提亮（提了反而放大织物噪声）。
    #    提亮用 CLAHE 局部直方图（与老照片管线同一成熟组件）：逆光脸按自己邻域
    #    的分布提亮，全局曲线做不到。clipLimit 限制噪声放大，后续分档再平均掉。
    #    提亮的同时恢复色度：Lab 里同一材质 chroma 随光照近似线性缩放，只提 L
    #    不提 a/b 皮肤仍是「泥棕」；但近黑像素的 chroma 是噪声，按原始 chroma
    #    置信度 taper，避免放大出假饱和色斑。
    face = _skin_face(_face_mask(np.clip(L * 2.55, 0, 255).astype(np.uint8)), a, b)
    if shadow_lift:
        ref = L[face] if face is not None else (L[subject] if subject is not None else L.ravel())
        p70 = float(np.percentile(ref, 70))
        if p70 < 50:
            if cv2 is not None:
                Lu = np.clip(L * 2.55, 0, 255).astype(np.uint8)
                Lc = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8)).apply(Lu).astype(np.float64) / 2.55
                # 有脸才全力提（脸的可读性优先）；无脸主体半强度，保留原片影调
                strength = 1.0 if face is not None else 0.5
                Ln = L + strength * (Lc - L)
                gain = np.clip(Ln / np.maximum(L, 1.0), 1.0, 1.7)
                conf = np.clip(chroma / 12.0, 0.0, 1.0)
                gc = 1.0 + (gain - 1.0) * conf
                L, a, b = Ln, a * gc, b * gc
                info["shadow_lift"] = {"p70_L": round(p70, 1), "clahe": 2.5, "strength": strength}
            else:
                dark = L < 40
                L = L.copy()
                L[dark] = L[dark] + 18.0 * (1.0 - L[dark] / 40.0)
                info["shadow_lift"] = {"p70_L": round(p70, 1), "boost": 18}
            lab = np.stack([L, a, b], axis=-1)
            chroma = np.hypot(a, b)
            # 检测框只用于分档/清理豁免，绝不用于改像素值——盒状像素编辑必留矩形接缝
            face = _skin_face(_face_mask(np.clip(L * 2.55, 0, 255).astype(np.uint8)), a, b)

    # ③ 色度定区域：彩色像素按 (a,b) 聚类，中性/极暗/极亮像素归中性族
    chromatic = (chroma > 10) & (L > 15) & (L < 97)
    if subject is not None:
        chromatic &= subject
    X = np.stack([a[chromatic], b[chromatic]], axis=-1)
    n_hues = 0
    if X.shape[0] >= 200:
        from .pipeline import kmeans_lab

        step = max(1, X.shape[0] // 20000)
        # kmeans_lab 是 3 维的，补一列 0 当二维用
        X3 = np.concatenate([X[::step], np.zeros((len(X[::step]), 1))], axis=1)
        k = int(min(max_hues, max(2, len(np.unique(np.round(X3[:, :2]), axis=0)))))
        centers = kmeans_lab(X3, k, iters=16)[:, :2]
        d = ((X[:, None, :] - centers[None, :, :]) ** 2).sum(axis=2)
        hue_idx = d.argmin(axis=1)
        n_hues = len(centers)
    else:
        hue_idx = np.zeros(0, dtype=np.int64)

    family = np.full(L.shape, n_hues, dtype=np.int32)  # 中性族 = n_hues
    family[chromatic] = hue_idx

    # ③b 碎族合并：几百像素以下的色度簇是阈值附近的抖动噪声，不是物体，
    #     并进 (a,b) 最近的族。嘴唇/尾灯这类识别色通常 >400px，不受影响。
    if n_hues > 1:
        counts = np.bincount(hue_idx, minlength=n_hues)
        alive = counts >= 150
        if not alive.all() and alive.any():
            remap = np.arange(n_hues)
            for f in np.where(~alive)[0]:
                d = ((centers - centers[f]) ** 2).sum(axis=1)
                d[~alive] = np.inf
                remap[f] = int(d.argmin())
            family[chromatic] = remap[hue_idx]
            n_hues = int(alive.sum())
            centers = centers[alive]
            family[chromatic] = np.searchsorted(np.where(alive)[0], family[chromatic])
            family[~chromatic] = n_hues

    # ③c 族标签空间中值滤波：色度阈值附近的像素会逐点抖动，先抹掉再分档
    from .graphic import median_labels

    family = median_labels(family, 3)

    # ③d 背景独立成族（抠图成功时）：白底不参与中性族的亮度统计与分档
    bg_id = -1
    n_families = n_hues + 1
    if subject is not None:
        bg_id = n_families
        family[~subject] = bg_id
        n_families += 1

    # ④ 人脸增强：不单独成族（避免矩形接缝），而是三件事——
    #    a) 脸内暗特征（眼睛/眉毛/鼻孔，L 低于脸中位 18 以上）独立成族给专档，
    #       否则 k-means 把档位全花在皮肤渐变上，五官被并进皮肤阴影档
    #    b) 脸所属的肤色族亮度档加到 5，皮肤过渡更平滑
    #    c) 脸内皮肤强制归一族：逆光下受光侧/阴影侧色度偏移会被聚类拆成两族，
    #       在脸上形成补丁；皮肤是一种材质，不该按光照拆族
    feature_id = -1
    boost_family = -1
    if face is not None:
        Lmed = float(np.median(L[face]))
        feat = face & (L < Lmed - 18.0)
        if feat.sum() > 30:
            feature_id = n_families
            family[feat] = feature_id
            n_families += 1
        skin = face & ~feat
        skin_px = family[skin]
        if skin_px.size:
            vals, cnts = np.unique(skin_px, return_counts=True)
            boost_family = int(vals[cnts.argmax()])
            family[skin] = boost_family
        info["face"] = True

    # ⑤ 区域内亮度分档：档数由 L 动态范围与面积自适应
    flat_lab = np.zeros_like(lab)
    labels = np.zeros(L.shape, dtype=np.int32)
    total_px = L.size
    band_stats = []
    for f in range(n_families):
        m = family == f
        n = int(m.sum())
        if n == 0:
            continue
        Lf = L[m]
        p3, p97 = np.percentile(Lf, [3, 97])
        if f == bg_id:
            k = 1
        elif f == feature_id:
            k = 2
        else:
            k = int(np.clip(round((p97 - p3) / 13.0), 1, 4))
            if n / total_px < 0.02:
                k = min(k, 2)
            if f == boost_family:
                k = 5
        centers = _kmeans_1d(Lf, k)
        band = np.abs(Lf[:, None] - centers[None, :]).argmin(axis=1)
        # 每档颜色 = 该档像素的平均 Lab（阴影档自然偏暗但同色相）
        for j in range(len(centers)):
            bm = band == j
            if not bm.any():
                continue
            sel = np.zeros_like(m)
            sel[m] = bm
            mean = lab[sel].mean(axis=0)
            if palette_lab is not None:
                mean = _snap_band(mean, palette_lab)
            flat_lab[sel] = mean
            labels[sel] = f * 10 + j
        band_stats.append({"family": f, "pixels": n, "levels": len(centers)})
    info["bands"] = band_stats

    # ⑥ 小区域吞并（高饱和识别色豁免），人脸区域恢复原档位
    bead_px = ww / max(1.0, float(grid_w))
    min_area = max(4, int(round(float(min_region) * bead_px * bead_px)))
    if cv2 is not None and min_area > 1:
        from .cartoon import clean_regions

        pre = labels.copy()
        # 标签 -> 平涂色 的映射在吞并前固定；吞并只改标签不改色，
        # 否则被吞像素的原色会混进新标签的均值里，把邻居色带偏
        uniq = np.unique(labels)
        color_of = {int(u): flat_lab[labels == u].mean(axis=0) for u in uniq}
        lut = np.zeros(int(labels.max()) + 1, dtype=np.float64)
        for u in uniq:
            lut[u] = np.hypot(color_of[int(u)][1], color_of[int(u)][2])
        labels, eaten = clean_regions(labels, min_area, passes=3, chroma=lut)
        if feature_id >= 0:
            # 只豁免五官小连通块；脸盒角落误归的皮肤碎块仍交给吞并清理
            fm = face & (pre // 10 == feature_id)
            labels[fm] = pre[fm]
        for u in np.unique(labels):
            flat_lab[labels == u] = color_of[int(u)]
        info["regions_eaten"] = int(eaten)

    out = lab_to_rgb(flat_lab).astype(np.uint8)
    info["colors"] = int(len(np.unique(labels)))
    info["work"] = f"{ww}x{wh}"
    info["ms"] = round((time.perf_counter() - t0) * 1000)
    return Image.fromarray(out), info


def generate_region(img: Image.Image, p) -> "object":
    """区域管线入口：regionize 前端 + graphic 后端（量化/ICM/清理/稀有色合并）。"""
    from .graphic import generate_graphic
    from .palette import load_palette

    flat, info = regionize(
        img,
        grid_w=p.target_width,
        matting=bool(getattr(p, "matting", True)),
        min_region=float(getattr(p, "min_region", 3.0) or 0),
        palette_lab=load_palette(p.brand).lab,
    )
    # 输入已是平涂色块，后端只做落色号：关掉卡通化，色阶压缩弱档保亮度档
    p2 = replace(p, variant="G", cartoon=0.0, flatten=min(float(p.flatten), 0.15))
    result = generate_graphic(flat, p2)
    result.stats["variant"] = "R"
    result.stats["region_info"] = info
    result.cartoon_img = flat
    return result