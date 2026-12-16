"""成品熨烫模拟：把图纸算成「烫完之后的样子」，并反推工艺参数。

为什么不用「高斯模糊一张图」了事
--------------------------------
竞品（webfem 的 3D 熨烫、wery.ai 的烫后图、开源 Hon-Wong）都能出烫后效果，
但那是让模型/滤镜去*画*一张像烫过的图，改温度不会改结果，也给不出工艺建议。
我们手里是结构化网格 + 品牌色卡真值，所以每一处变化都挂在可算的物理量上：

    温度 T × 时间 t → 等效热量 H → 熔化进度 melt → 压扁进度 flat
    flat → 孔洞半径 / 豆间缝隙 / 自由边外溢 / 邻色互渗 / 热黄变

四个参数（温度、时间、压力、单双面）就是用户手上真实能调的东西，
所以接口不做「轻烫 / 全融」这种含糊档位，让用户自己拧到想烫的程度。

标定说明（PE 拼豆，5mm 标准豆）
--------------------------------
- 软化温度取 118℃：低于此温度怎么熨都不变形（PE 维卡软化点 90~110℃，
  加上豆壁导热损耗，实操中 120℃ 以下基本无变化）。
- 基准点：160℃ × 15s × 中压(0.5) 正好是「标准全融」（flat = 1.0）。
  由此反解出 H_REF = (160-118) × 15 = 630 ℃·s。
- 未熨时豆孔半径约为豆半径的 0.48（2.4mm 孔 / 5mm 豆径）。
- 自由边外溢量在中压全融时约 0.5mm：钉柱间距固定 5mm，内部豆被邻居与钉柱
  挡住不会横向膨胀，只有靠外的自由边能把熔体挤到空处 —— 所以这里只膨胀外轮廓，
  这也正是实物「边缘从直角变圆润、内部尺寸不变」的原因。
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from PIL import Image
from scipy.ndimage import binary_dilation, distance_transform_edt, gaussian_filter

from .color import ciede2000
from .gridops import safe_index
from .palette import Palette

# ---------- 材料 / 工艺常数 ----------
T_SOFT = 118.0        # 软化温度 ℃
H_REF = 630.0         # 「160℃ × 15s × 中压」对应的等效热量 ℃·s
P_HOLE = 0.48         # 未熨时豆孔半径 / 豆半径（2.4mm 孔 / 5mm 豆径）
BEAD_MM = 5.0         # 标准豆直径（Hama Midi / MARD 主流规格）
PAD_RGB = np.array([236, 231, 222], dtype=np.float32)   # 熨烫垫布 / 烘焙纸

# 邻色互渗的判定门限：CIEDE2000 小于此值的两色，熔接后基本分不出边界
DE_BLEND_EDGE = 10.0

# 档位按「压扁进度 flat」分。区间刻意留得宽：160~170℃ / 10~20s 这种常见操作
# 都应该落在「标准全融」里，不能一过基准点就报警。
LEVELS = (
    (0.00, 0.50, "raw", "未融合", "豆子还是散的，一掰就掉"),
    (0.50, 0.85, "light", "轻烫", "孔洞明显保留，需要两面都烫才够牢"),
    (0.85, 1.35, "standard", "标准全融", "豆孔基本闭合，单面即可成片"),
    (1.35, 1.70, "over", "过熨", "孔全闭、边缘外溢，颜色开始发闷"),
    (1.70, 9.99, "burn", "熨糊", "塑料流动过度，薄处透光易裂"),
)


def _clamp(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else hi if x > hi else x


def _sstep(a: float, b: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - a) / max(b - a, 1e-6), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _disk(radius: int) -> np.ndarray:
    r = max(1, int(radius))
    y, x = np.mgrid[-r : r + 1, -r : r + 1]
    return (x * x + y * y) <= (r + 0.35) ** 2


# ---------- 参数与热学状态 ----------
@dataclass
class IronParams:
    temp: float = 160.0       # 熨斗温度 ℃
    seconds: float = 15.0     # 单面停留时间 s
    pressure: float = 0.5     # 0 = 仅自重, 1 = 全力压
    double_side: bool = False # 双面各熨一次
    cloth: bool = True        # 垫布（烘焙纸 / 毛巾）：隔热，表面留织纹
    cell: int = 0             # 每格像素，0 = 自动（按总像素预算）


@dataclass
class Thermal:
    """一次熨烫算出来的、后续渲染与指标要用的全部中间量。"""
    melt: float = 0.0         # 等效热量 / 基准，1.0 = 刚够全融
    flat: float = 0.0         # 压扁进度，含压力因子，1.0 = 标准全融
    hole_r: float = P_HOLE    # 当前豆孔半径（相对豆半径）
    gap_vis: float = 1.0      # 豆间缝隙可见度 0~1
    bulge_r: float = 0.0      # 自由边外溢宽度（相对豆半径）
    bleed: float = 0.0        # 邻色互渗强度 0~1
    yellow: float = 0.0       # 热黄变强度
    gloss: float = 0.05       # 表面镜面反射强度
    heat: float = 0.0         # 等效热量 ℃·s


def thermal_state(p: IronParams) -> Thermal:
    """把四个可调参数折算成熔化 / 压扁进度。"""
    temp = _clamp(p.temp, 80.0, 260.0)
    secs = _clamp(p.seconds, 1.0, 120.0)
    press = _clamp(p.pressure, 0.0, 1.0)

    heat = max(0.0, temp - T_SOFT) * secs
    if not p.cloth:
        heat *= 1.15          # 不垫布直接熨：烙铁面直触豆顶，导热更快
    if p.double_side:
        heat *= 1.55          # 第二面从余温起步，等效叠加小于 2 倍

    melt = heat / H_REF
    flat = _clamp(melt * (0.65 + 0.70 * press), 0.0, 1.8)

    # 孔洞：半径随压扁进度非线性收缩；全融后会留一圈浅凹痕，不会绝对平整
    hole_r = P_HOLE * max(0.0, 1.0 - flat) ** 0.6 + (
        0.035 * float(np.exp(-max(0.0, flat - 1.0) * 1.2)) * min(1.0, flat * 2.0)
    )
    # 缝隙：塑料流动先填缝再填孔，所以缝比孔消失得早
    gap_vis = _clamp(1.0 - flat * 1.35, 0.0, 1.0)
    # 外溢：只有自由边能把熔体挤出去，没熔化就没有外溢
    bulge_r = (0.13 * min(flat, 1.4) + 0.05 * min(flat, 1.0) * press) * 0.9
    # 互渗：熔化越透渗得越多；垫布吸走一部分熔体，渗得少些
    bleed = 0.20 * min(flat, 1.0) * (0.72 if p.cloth else 1.0)
    # 黄变：超温或过热才发生
    yellow = max(0.0, (temp - 178.0) / 40.0) * 0.6 + max(0.0, melt - 1.05) * 0.7
    gloss = 0.04 + 0.065 * min(flat, 1.2)

    return Thermal(
        melt=melt, flat=flat, hole_r=hole_r, gap_vis=gap_vis, bulge_r=bulge_r,
        bleed=bleed, yellow=min(yellow, 1.2), gloss=gloss, heat=heat,
    )


# ---------- 光栅化 ----------
def _rasterize(grid: np.ndarray, pal: Palette, th: Thermal, n: int, p: IronParams) -> Image.Image:
    """把网格画成 n 像素/格的实物图。th 决定熔化到什么程度。"""
    H, W = grid.shape
    pad = max(4, int(round(n * 0.28)))
    safe = safe_index(grid)
    bead = np.asarray(grid) >= 0

    # 每格铺满本色（不 mask），用于取「最近豆的颜色」给外溢带
    flat_col = np.repeat(np.repeat(pal.rgb[safe].astype(np.float32), n, 0), n, 1)
    flat_col = np.pad(flat_col, ((pad, pad), (pad, pad), (0, 0)), mode="edge")

    bead_px = np.pad(np.repeat(np.repeat(bead, n, 0), n, 1), pad, constant_values=False)

    # 每格的局部坐标：u,v ∈ [-0.5, 0.5]；R2 = 2·|r|，1 落在格边中点、1.414 在角上
    yy, xx = np.mgrid[0:n, 0:n].astype(np.float32)
    u = (xx + 0.5) / n - 0.5
    v = (yy + 0.5) / n - 0.5
    r2 = 2.0 * np.hypot(u, v)
    dedge = 0.5 - np.maximum(np.abs(u), np.abs(v))       # 到最近格边的距离

    def tile(a: np.ndarray, fill: float) -> np.ndarray:
        return np.pad(np.tile(a, (H, W)), pad, constant_values=fill)

    R2, U, V, DE = tile(r2, 9.0), tile(u, 0.0), tile(v, 0.0), tile(dedge, 0.5)

    # ① 豆形：没熨是独立的圆盘，熨透熔成方块连成一片 —— 这是熨烫最直观的变化。
    #    半径从 1.0（格内切圆，豆与豆之间留弧形缝）长到 1.45（盖满四角，缝被熔体填平）。
    disc_r = 1.0 + 0.45 * min(th.flat, 1.0)
    inside = bead_px & (R2 <= disc_r)

    base = np.broadcast_to(PAD_RGB, flat_col.shape).copy()
    base[inside] = flat_col[inside]

    # 圆豆落在垫布上的接触阴影（熨平后消失）
    if th.flat < 0.95:
        ao = np.exp(-(((R2 - disc_r) / 0.16) ** 2)) * (0.30 * (1.0 - min(th.flat, 1.0)))
        base = base * (1.0 - ao[..., None] * 0.45)

    # ② 邻色互渗：熔体在接缝处互相溶解，只在色差小的两色之间看得出
    if th.bleed > 0.01:
        sig = max(0.8, n * 0.035)
        blur = gaussian_filter(base, sigma=(sig, sig, 0), mode="nearest")
        a = th.bleed
        base = np.where(inside[..., None], base * (1 - a) + blur * a, base)

    # ③ 豆孔：未熨时孔底是透出来的垫布（浅），开熔后熔体流进孔里，孔底变成暗凹坑；
    #    孔沿始终是塑料内壁（暗环）。
    if th.hole_r > 0.01:
        hole = inside & (R2 < th.hole_r)
        t = np.clip(R2 / max(th.hole_r, 1e-3), 0.0, 1.0)
        wall = _sstep(0.72, 0.98, t)[..., None]             # 靠孔沿 → 1
        fill = min(1.0, th.flat)
        floor = PAD_RGB[None, None, :] * 0.97 * (1 - fill) + flat_col * 0.80 * fill
        col = floor * (1 - wall) + flat_col * 0.40 * wall
        base[hole] = col[hole]

    # ④ 表面明暗：未熨是圆柱（外缘直壁背光变暗、方向光明显）；熨透后塑料流平成一片，
    #    明暗几乎拉平，只剩格与格交界处一条窄的熔接沟 —— 它沿格边界走，不是圆环。
    solid = 1.0 - min(th.flat, 1.0)
    bevel = _sstep(disc_r * 0.86, disc_r, R2)
    dirv = np.clip(-(U * 0.65 + V * 0.65) * 2.0, -1.0, 1.0)
    seam_w = max(0.05, 0.085 - 0.03 * min(th.flat, 1.0))
    seam = np.exp(-((DE / seam_w) ** 2))
    shade = 1.0 - 0.24 * solid * bevel
    shade = shade + 0.06 * solid * dirv * np.clip(R2, 0, 1.0)
    shade = shade - 0.028 * min(th.flat, 1.2) * seam      # 熔接沟是凹的，正面光下看到暗线
    base = np.where(inside[..., None], base * shade[..., None], base)

    # ⑤ 镜面高光：每格左上一小点，塑料熔平后更亮。位置逐格微抖，否则会排出整齐的白点阵
    rng = np.random.default_rng(3)
    jitter = rng.uniform(-0.10, 0.10, (H, W)).astype(np.float32)
    gstrength = rng.uniform(0.20, 1.0, (H, W)).astype(np.float32)

    def per_cell(a: np.ndarray) -> np.ndarray:
        return np.pad(np.repeat(np.repeat(a, n, 0), n, 1), pad, constant_values=1.0)

    jt, gs = per_cell(jitter), per_cell(gstrength)
    gloss = np.exp(-(((U + 0.15 + jt) / 0.17) ** 2 + ((V + 0.15 - jt) / 0.17) ** 2))
    spec = th.gloss * gloss * gs * (R2 > max(th.hole_r, 0.05) * 1.15) * (R2 < disc_r * 0.97)
    base = np.where(inside[..., None], base + (255.0 - base) * spec[..., None], base)

    # ⑥ 垫布织纹（毛巾烫 / 烘焙纸会把这层纹印到豆面上）
    if p.cloth:
        weave_l = 0.5 + 0.5 * np.sin(xx * 2.6) * np.sin(yy * 2.6)
        tint = 1.0 - 0.015 * min(th.flat, 1.2) * tile(weave_l, 0.5)
        base = np.where(inside[..., None], base * tint[..., None], base)

    # ⑦ 自由边外溢：外轮廓膨胀，颜色取最近豆色，越靠外越淡（圆润过渡）。
    #    alpha 只在「有豆的格子」与外溢带上为 1：豆与豆之间的空隙露出的是垫布（不透明），
    #    图纸外的空白与擦除出来的空格才是透明的 —— 否则拼豆作品会浮在棋盘格底上。
    alpha = bead_px.astype(np.float32)
    bulge_px = int(round(th.bulge_r * n * 0.5))
    if bulge_px >= 1 and inside.any():
        dil = binary_dilation(inside, _disk(bulge_px))
        ring = dil & ~inside
        if ring.any():
            dist, (iy, ix) = distance_transform_edt(~inside, return_indices=True)
            src = flat_col[iy, ix]
            dd = dist[ring].astype(np.float32)
            a = (np.clip(1.0 - (dd - 0.5) / bulge_px, 0.0, 1.0) ** 0.75)[:, None]
            col = src[ring] * (0.84 + 0.16 * a)
            base[ring] = base[ring] * (1 - a) + col * a
            alpha[ring] = a.ravel()

    # ⑧ 热黄变（b* 上升 / L* 略降的 RGB 近似）
    if th.yellow > 0.01:
        dy = th.yellow
        tint = np.array([1.0 + 0.030 * dy, 1.0 + 0.004 * dy, 1.0 - 0.085 * dy], np.float32)
        base = np.where(inside[..., None], base * tint[None, None, :], base)

    # ⑨ 过熨：颜色发闷（对比度下降）
    if th.flat > 1.15:
        gray = base.mean(axis=2, keepdims=True)
        k = min(0.18, (th.flat - 1.15) * 0.25)
        base = np.where(inside[..., None], base * (1 - k) + gray * k, base)

    # ⑩ 极轻柔化：抹掉圆盘边缘与外溢带的像素锯齿（alpha 一起糊，才有抗锯齿的边）
    base = gaussian_filter(np.clip(base, 0, 255), sigma=(0.45, 0.45, 0), mode="nearest")
    alpha = gaussian_filter(alpha, sigma=0.45, mode="nearest")
    out = np.dstack([np.clip(base, 0, 255), np.clip(alpha, 0, 1) * 255.0])
    return Image.fromarray(out.astype(np.uint8), "RGBA")


# ---------- 指标与建议 ----------
def _neighbor_diff_pairs(grid: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """所有「两格都有豆且色号不同」的相邻对（4 邻域）。"""
    g = np.asarray(grid)
    sides = ((g[:, :-1], g[:, 1:]), (g[:-1, :], g[1:, :]))
    acc = []
    for a, b in sides:
        m = (a >= 0) & (b >= 0) & (a != b)
        if m.any():
            acc.append((a[m], b[m]))
    if not acc:
        return np.zeros(0, np.int64), np.zeros(0, np.int64)
    return (
        np.concatenate([x[0] for x in acc]).astype(np.int64),
        np.concatenate([x[1] for x in acc]).astype(np.int64),
    )


def _level(flat: float) -> tuple[str, str, str]:
    for lo, hi, key, label, note in LEVELS:
        if lo <= flat < hi:
            return key, label, note
    return "burn", "熨糊", "塑料流动过度"


def _plan_advice(p: IronParams, th: Thermal, mixed: int, min_de: float) -> list[str]:
    """反解工艺：用户想要「标准全融」或「轻烫留孔」时，温度和时间该怎么配。"""
    out: list[str] = []
    press = _clamp(p.pressure, 0.0, 1.0)
    temp = _clamp(p.temp, 80, 260)
    secs = max(1.0, _clamp(p.seconds, 1.0, 120.0))
    pf = 0.65 + 0.70 * press
    k = (1.15 if not p.cloth else 1.0) * (1.55 if p.double_side else 1.0)
    dt = temp - T_SOFT

    key, label, note = _level(th.flat)

    # 温度没过软化点：加多久都没用，必须先升温，不然算出来的时间会是几百秒
    if dt <= 2.0:
        t_at_150 = H_REF * 1.0 / (pf * k * 32.0)
        out.append(
            f"{temp:.0f}℃ 还在软化温度（{T_SOFT:.0f}℃）以下，延长时间也不会融合 —— "
            f"先把温度提到 150℃ 以上，再按 {t_at_150:.0f} 秒左右起步。"
        )
    elif key in ("raw", "light"):
        t_need = H_REF * 1.0 / (pf * k * dt)
        t_need = min(t_need, 120.0)
        if t_need <= 75:
            out.append(f"按当前 {temp:.0f}℃：熨到 {t_need:.0f} 秒（现在 {secs:.0f} 秒）才能熔接成片。")
        else:
            t_new = T_SOFT + H_REF * 1.0 / (pf * k * 40.0)
            out.append(
                f"{temp:.0f}℃ 单靠加时间要到 {t_need:.0f} 秒，豆边会先焦 —— "
                f"把温度提到 {t_new:.0f}℃、熨 40 秒更稳。"
            )
    elif key in ("over", "burn"):
        t_ok = min(120.0, H_REF * 1.0 / (pf * k * dt))
        out.append(
            f"热量超标：退回到 {t_ok:.0f} 秒以内，否则边缘继续外溢、颜色发闷"
            f"（当前孔已全闭，互渗 {th.bleed * 100:.0f}%）。"
        )
    else:
        out.append("热量刚好：孔洞闭合、边缘只轻微圆润，是最常见的成品状态。")

    # 想保留豆孔（很多人就喜欢「有孔的手工感」）
    if key != "light" and dt > 2.0:
        t_light = min(90.0, H_REF * 0.55 / (pf * k * dt))
        if t_light >= 3:
            out.append(
                f"想保留豆孔：{temp:.0f}℃ 下只熨 {t_light:.0f} 秒（轻烫），"
                f"但必须双面各烫一次，否则一掰就散。"
            )

    if mixed > 0 and th.flat > 0.5:
        out.append(
            f"有 {mixed} 对相邻豆色差过小（最近 ΔE {min_de:.1f}），熔接后会糊成一片 —— "
            f"这几处要么把色号换开，要么降到轻烫、靠物理缝分色。"
        )
    return out


def _metrics(grid: np.ndarray, pal: Palette, p: IronParams, th: Thermal) -> dict:
    H, W = grid.shape
    bead = np.asarray(grid) >= 0
    ia, ib = _neighbor_diff_pairs(grid)
    if ia.size:
        de = ciede2000(pal.lab[ia], pal.lab[ib])
        mixed = int((de < DE_BLEND_EDGE).sum())
        min_de = float(de.min())
        mean_de = float(de.mean())
    else:
        mixed, min_de, mean_de = 0, 0.0, 0.0

    key, label, note = _level(th.flat)
    return {
        "level": key,
        "level_label": label,
        "level_note": note,
        "melt": round(th.melt, 2),
        "flat": round(th.flat, 2),
        "heat": int(round(th.heat)),
        "hole_retention": round((th.hole_r / P_HOLE) ** 2 * 100),        # 孔面积保留 %
        "fusion": round(min(1.0, th.flat / 0.9) * 100),                    # 熔接强度 %
        "seam": round(th.gap_vis * 100),                                   # 残余缝隙 %
        "bulge_mm": round(th.bulge_r * BEAD_MM, 2),                        # 自由边外溢 mm
        "bleed": round(th.bleed * 100),                                    # 互渗强度 %
        "yellow": round(th.yellow, 2),
        "mixed_pairs": mixed,
        "pairs": int(ia.size),
        "min_de": round(min_de, 1),
        "mean_de": round(mean_de, 1),
        "beads": int(bead.sum()),
        "size_mm": [round(W * BEAD_MM, 1), round(H * BEAD_MM, 1)],
        "advice": _plan_advice(p, th, mixed, min_de),
    }


# ---------- 对外入口 ----------
def cell_px(h: int, w: int) -> int:
    """每格渲染多少像素。服务端缓存基准图时也要用同一口径，所以单独暴露出来。"""
    return int(np.clip(round(1520 / max(h, w)), 8, 36))


def simulate_iron(
    grid: np.ndarray, pal: Palette, p: IronParams | None = None, with_before: bool = True
) -> tuple[Image.Image | None, Image.Image, dict]:
    """返回 (未熨基准图, 熨后图, 指标)。两图同尺寸同坐标系，前端可以叠起来拉分割线对比。

    基准图只跟网格和每格像素数有关、跟熨烫参数无关，反复调滑杆时服务端会缓存它，
    那种情况下传 with_before=False 少渲染一张。
    """
    p = p or IronParams()
    H, W = np.asarray(grid).shape
    # 像素预算：单边约 1600px（含外溢留白）。熨烫预览要看的是「孔还在不在、缝填平没有」，
    # 每格低于 8px 这两个特征就糊没了，所以下限比普通预览高。
    n = int(p.cell) if p.cell else cell_px(H, W)

    before = _rasterize(grid, pal, Thermal(), n, p) if with_before else None
    th = thermal_state(p)
    after = _rasterize(grid, pal, th, n, p)
    return before, after, _metrics(grid, pal, p, th)
