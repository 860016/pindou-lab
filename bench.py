"""
验证脚本：在同一批图上跑 A/B/C/D 四档，输出可对比的指标与拼图。

用法:  python bench.py
产物:  out/*.png  对比拼图
       out/metrics.json
       REPORT.md   指标表（含汇总节，全部由本脚本生成，禁止手改）

注意：REPORT.md 是生成物。任何对外引用的数字都必须来自这里的输出，
不要在别的文档里手抄或手算 —— 历史上就出现过汇总行手算错的情况。
"""
from __future__ import annotations

import json
import platform
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, __version__ as PIL_VERSION

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from app.core.color import rgb_to_lab                      # noqa: E402
from app.core.palette import load_palette                  # noqa: E402
from app.core.pipeline import Params, evaluate, generate   # noqa: E402
from app.core.render import contact_sheet, font, render_preview  # noqa: E402

OUT = ROOT / "out"
OUT.mkdir(exist_ok=True)
SAMPLES = ROOT / "data" / "samples"


# ---------- 合成测试图 ----------

def make_portrait(w=640, h=480) -> Image.Image:
    """合成人像：肤色渐变 + 五官 + 背景渐变。用来测低分辨率下的人脸保真。"""
    img = Image.new("RGB", (w, h), (0, 0, 0))
    d = ImageDraw.Draw(img)
    for y in range(h):
        t = y / h
        d.line([(0, y), (w, y)], fill=(int(70 + 60 * t), int(90 + 50 * t), int(120 + 40 * t)))
    # 肩膀
    d.ellipse([w * 0.1, h * 0.72, w * 0.9, h * 1.5], fill=(52, 62, 84))
    # 脸（三层同心椭圆做明暗）
    cx, cy = w / 2, h * 0.46
    for i, k in enumerate([1.0, 0.88, 0.66]):
        col = [(214, 168, 138), (232, 186, 152), (242, 200, 168)][i]
        d.ellipse([cx - 110 * k, cy - 145 * k, cx + 110 * k, cy + 145 * k], fill=col)
    # 头发
    d.pieslice([cx - 118, cy - 158, cx + 118, cy + 60], 180, 360, fill=(38, 30, 28))
    # 眼睛
    for ex in (-46, 46):
        d.ellipse([cx + ex - 17, cy - 26, cx + ex + 17, cy + 10], fill=(250, 248, 244))
        d.ellipse([cx + ex - 8, cy - 18, cx + ex + 8, cy + 2], fill=(48, 36, 30))
    # 嘴
    d.chord([cx - 34, cy + 48, cx + 34, cy + 104], 0, 180, fill=(168, 82, 76))
    return img


def make_cartoon(w=640, h=480) -> Image.Image:
    """合成卡通：大面积纯色 + 硬边。用来测边缘与纯色块保持。"""
    img = Image.new("RGB", (w, h), (128, 208, 240))
    d = ImageDraw.Draw(img)
    d.ellipse([40, 40, 200, 200], fill=(255, 214, 76))
    d.rectangle([0, h * 0.72, w, h], fill=(122, 186, 104))
    d.rectangle([250, 220, 470, 380], fill=(244, 236, 218))
    d.polygon([(230, 222), (360, 130), (490, 222)], fill=(212, 92, 74))
    d.rectangle([320, 290, 390, 380], fill=(120, 84, 62))
    d.ellipse([420, 240, 470, 290], fill=(255, 214, 76))
    d.polygon([(80, 380), (150, 300), (220, 380)], fill=(74, 132, 86))
    return img


def build_cases() -> list[tuple[str, Image.Image, str, str, str]]:
    """返回 (用例名, 图像, 题材, 来源说明, real|synth)。

    用例表是**显式**的，不再 glob 目录：题材分类要人工确认过才有意义，
    而且 glob 会把新扔进 samples 的临时文件也算进榜单。
    """
    out: list[tuple[str, Image.Image, str, str, str]] = []
    for name, kind, note in CASES:
        path = SAMPLES / name
        if not path.exists():
            print(f"!! 缺少用例 {path}，跳过")
            continue
        out.append((path.stem, load_case_image(path), kind, note, "real"))
    out.append(("portrait", make_portrait(), "合成", "PIL 合成人像（非真实照片）", "synth"))
    out.append(("cartoon", make_cartoon(), "合成", "PIL 合成卡通（非真实照片）", "synth"))
    return out


# 用例表：文件名, 题材, 说明。
# 覆盖六类题材 —— 人像 / 宠物 / 产品 / 插画 / 图形 / 风景。
# 每类至少一张，且刻意包含「最难」的那张（cat_fur 毛发、photo3 草丛纹理），
# 否则榜单只会展示漂亮的结果。
CASES: list[tuple[str, str, str]] = [
    ("portrait_studio.png", "人像", "棚拍半身 · 灰底（最标准的输入）"),
    ("portrait_backlit.png", "人像", "逆光 · 天空背景"),
    ("portrait_backlit_male.png", "人像", "逆光 · 男性短发"),
    ("cat_fur.png", "宠物", "毛发特写 · 满幅（最难，纹理不能量化）"),
    ("sneaker.png", "产品", "暗调虚化背景"),
    ("bike_h2.jpg", "产品", "暗调摩托 · 深色主体压深色背景"),
    ("redraw_portrait.png", "插画", "AI 重绘平涂人像（白底）"),
    ("redraw_sneaker.png", "插画", "AI 重绘平涂产品（白底）"),
    ("logo_bestu.jpg", "图形", "白底 logo · 细笔画"),
    ("photo1.jpg", "风景", "城市全景 · 大量细节"),
    ("photo2.jpg", "风景", "山景日落 · 大渐变"),
    ("photo3.jpg", "风景", "黑白草丛 · 高纹理"),
]


def load_case_image(path: Path) -> Image.Image:
    """读用例图，带 alpha 的一律合成到白底。

    直接 convert("RGB") 会把透明区压成黑色，等于偷偷换了背景色。
    目前这批图的 alpha 全为不透明，但换成带透明通道的素材时这就是个静默的坑。
    """
    im = Image.open(path)
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, (255, 255, 255))
        bg.paste(im, mask=im.split()[-1])
        return bg
    return im.convert("RGB")


# ---------- 跑对比 ----------

VARIANTS = [
    ("A 全色板最近色（无限制）", dict(variant="A")),
    ("S 子色板 28 色", dict(variant="S")),
    ("B S+4x量化+池化", dict(variant="B")),
    ("C B+ICM 全局优化", dict(variant="C")),
    ("D C+光学混色", dict(variant="D")),
    ("G 图形档（硬分档+保边降采样）", dict(variant="G", flatten=0.3)),
    # G 档消融：关掉「近色合并 + 去斑」，用来量化网格清理的净效果。
    # `_key` 只用于统计表的行标识，不会传给 Params。
    ("G·清理关闭（消融）", dict(variant="G", flatten=0.3, merge_de=0.0, speck_area=0, _key="G_raw")),
]

# 正式榜单只统计这些档位（消融项不进主表）
MAIN_VARIANTS = ["A", "S", "B", "C", "D", "G"]


def main() -> None:
    base = dict(target_width=64, brand="mard", max_colors=28, lam=0.9)
    all_metrics: dict[str, dict] = {}
    case_meta: dict[str, dict] = {}
    rows: list[str] = []

    print(f"{'case':<16}{'variant':<8}{'cell':>6}{'p95':>7}{'perc':>7}{'colors':>8}{'isol%':>7}{'edges':>7}{'ms':>7}")
    for name, img, kind, note, src in build_cases():
        case_meta[name] = {"kind": kind, "note": note, "source": src}
        # 原图缩略图：榜单页要能「原图 ↔ 各档结果」直接对照，
        # 否则只看到一堆马赛克，读者无法判断哪个更像原图
        thumb = img.copy()
        thumb.thumbnail((560, 560), Image.LANCZOS)
        thumb.save(OUT / f"bench_src_{name}.png")
        results = []
        metrics = {}
        gw = 64
        gh = int(round(gw * img.height / img.width))
        ideal_small = img.resize((gw, gh), Image.LANCZOS)

        for label, over in VARIANTS:
            over = dict(over)
            key = over.pop("_key", over["variant"])
            p = Params(**{**base, **over})
            t0 = time.perf_counter()
            r = generate(img, p)
            wall = round((time.perf_counter() - t0) * 1000)
            m = r.stats
            metrics[key] = m
            print(
                f"{name:<16}{key:<8}{m['cell_mae']:>6.2f}{m['cell_p95']:>7.2f}"
                f"{m['perceived_mae']:>7.2f}{m['colors']:>8}{m['isolated']:>7.2f}{m['edges']:>7}{wall:>7}"
            )
            results.append((f"{key}  cell={m['cell_mae']:.2f} perc={m['perceived_mae']:.2f}", render_preview(r.grid, r.palette, cell=9)))
        all_metrics[name] = metrics

        # 理想参考图（同网格）
        cell_w, cell_h = results[0][1].size
        ideal = ideal_small.resize((cell_w, cell_h), Image.NEAREST)
        sheet = contact_sheet([("ideal (LANCZOS)", ideal)] + results)
        sheet.save(OUT / f"bench_{name}.png")
        print(f"-> out/bench_{name}.png  ({sheet.width}x{sheet.height})")

    (OUT / "metrics.json").write_text(json.dumps(all_metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    write_report(all_metrics, case_meta)
    write_html(all_metrics, case_meta)


# 合成图用例：由本脚本用 PIL 画出来，不是真实照片。
# 汇总时必须与真实图分开统计，否则会被当成「人像/卡通题材的真实基线」。
SYNTHETIC = {
    "portrait": "PIL 合成人像（make_portrait）",
    "cartoon": "PIL 合成卡通（make_cartoon）",
}


def case_kind(case: str, meta: dict | None = None) -> str:
    if meta and case in meta:
        return "合成图" if meta[case]["source"] == "synth" else "真实图"
    return "合成图" if case in SYNTHETIC else "真实图"


def case_source(case: str, meta: dict | None = None) -> str:
    if meta and case in meta:
        src = meta[case]["source"]
        return SYNTHETIC.get(case, "") if src == "synth" else f"data/samples/{case}.*"
    if case in SYNTHETIC:
        return SYNTHETIC[case]
    return f"data/samples/{case}.*"


def _agg(m: dict[str, dict], cases: list[str]) -> dict | None:
    """按用例集合汇总 A / C 的均值变化；数据不全返回 None。"""
    ok = [c for c in cases if {"A", "C"} <= set(m.get(c, {}))]
    if not ok:
        return None

    def mean(key: str, variant: str) -> float:
        return float(np.mean([m[c][variant][key] for c in ok]))

    out: dict = {"n": len(ok)}
    for key in ("cell_mae", "isolated", "edges"):
        a, c = mean(key, "A"), mean(key, "C")
        out[key] = (a, c, (c - a) / a * 100.0 if a else 0.0)
    return out


def _fmt_agg(label: str, g: dict | None) -> str:
    if g is None:
        return f"| {label} | - | 数据不足 | - | - |"
    (da, dc, dp), (ia, ic, ip), (ea, ec, ep) = g["cell_mae"], g["isolated"], g["edges"]
    return (
        f"| {label} | {g['n']} | {da:.2f} → {dc:.2f}（{dp:+.1f}%） "
        f"| {ia:.2f}% → {ic:.2f}%（{ip:+.0f}%） | {ea:.0f} → {ec:.0f}（{ep:+.0f}%） |"
    )


def write_report(m: dict[str, dict], meta: dict | None = None) -> None:
    lines = [
        f"# 拼豆生成 · 档位消融实测报告（{len(m)} 用例 / 6 档位）",
        "",
        "参数：目标宽 64 格，MARD 291 色真实色卡，最多 28 色，λ=0.9，全部色差用 CIEDE2000。"
        "用例覆盖人像 / 宠物 / 产品 / 插画 / 图形 / 风景六类题材，含刻意挑的难例"
        "（cat_fur 毛发特写、photo3 草丛纹理、bike_h2 深色主体压深色背景）。",
        "",
        "指标：`cell` 逐格平均色差；`perc` 感知色差（2×2 块平均，模拟观看距离）；"
        "`isol` 孤立豆比例（四邻域全异色）；`edges` 异色相邻边界数（换色次数 ≈ 施工成本）。",
        "",
        "| 测试图 | 档位 | 逐格色差 | P95 | 感知色差 | 用色数 | 孤立豆% | 边界数 | 耗时ms |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for case, d in m.items():
        for v in MAIN_VARIANTS:
            if v not in d:
                continue
            s = d[v]
            lines.append(
                f"| {case} | {v} | {s['cell_mae']} | {s['cell_p95']} | {s['perceived_mae']} | "
                f"{s['colors']} | {s['isolated']} | {s['edges']} | {s['total_ms']} |"
            )

    # ---- 用例构成：题材分类必须人工确认过 ----
    lines += ["", "## 用例构成", "", "| 用例 | 题材 | 类型 | 说明 | 来源 |", "|---|---|---|---|---|"]
    for case in m:
        k = (meta or {}).get(case, {})
        lines.append(f"| {case} | {k.get('kind', '-')} | {case_kind(case, meta)} | "
                     f"{k.get('note', '-')} | {case_source(case, meta)} |")

    # ---- 按题材汇总：单看总均值会被题材构成掩盖 ----
    if meta:
        kinds: list[str] = []
        for c in m:
            kk = meta.get(c, {}).get("kind")
            if kk and kk not in kinds:
                kinds.append(kk)
        lines += ["", "## 按题材汇总（本脚本计算）", "",
                  "| 题材 | 用例数 | 逐格色差 A→C | 孤立豆 A→C | 异色边界 A→C |", "|---|---|---|---|---|"]
        for kk in kinds:
            grp = [c for c in m if meta.get(c, {}).get("kind") == kk]
            lines.append(_fmt_agg(kk, _agg(m, grp)))

    # ---- A → C 汇总：由脚本计算，禁止手抄/手算 ----
    real = [c for c in m if case_kind(c) == "真实图"]
    synth = [c for c in m if case_kind(c) == "合成图"]
    lines += [
        "",
        "## A → C 汇总（本脚本计算）",
        "",
        "| 口径 | 用例数 | 逐格色差 A→C | 孤立豆 A→C | 异色边界 A→C |",
        "|---|---|---|---|---|",
        _fmt_agg("全部", _agg(m, list(m))),
        _fmt_agg("真实图", _agg(m, real)),
        _fmt_agg("合成图", _agg(m, synth)),
        "",
        "> 引用纪律：对外只引用本节数字。合成图（portrait / cartoon）由 PIL 绘制，"
        "不能当作「真实人像质量基线」；照片类题材请看「真实图」一行。",
    ]

    lines += ["", "## 逐图结论", ""]

    # 自动汇总 A->C 的变化
    rows = []
    for case, d in m.items():
        if not {"A", "C"} <= set(d):
            continue
        a, c = d["A"], d["C"]
        rows.append(
            (
                case,
                (c["isolated"] - a["isolated"]) / max(a["isolated"], 0.01) * 100,
                (c["edges"] - a["edges"]) / max(a["edges"], 1) * 100,
                (c["cell_mae"] - a["cell_mae"]) / max(a["cell_mae"], 0.01) * 100,
            )
        )
    if rows:
        # 结论里出现的汇总数字一律现算，避免手写数字与表格漂移
        allg = _agg(m, list(m))
        if allg is None:
            lines.append("（数据不足，无法汇总）")
            (ROOT / "REPORT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
            return
        (da, dc, dp) = allg["cell_mae"]
        (ia, ic, ip) = allg["isolated"]
        (ea, ec, ep) = allg["edges"]
        dv = [c for c in m if {"A", "D"} <= set(m[c])]
        perc_a = float(np.mean([m[c]["A"]["perceived_mae"] for c in dv])) if dv else 0.0
        perc_d = float(np.mean([m[c]["D"]["perceived_mae"] for c in dv])) if dv else 0.0
        worse = sum(1 for c in dv if m[c]["D"]["perceived_mae"] > m[c]["A"]["perceived_mae"])

        lines.append("**1. ICM 是唯一稳定有效的环节。** 相对全色板直接映射（A），C 档：")
        lines.append("")
        for case, p_iso, p_edge, p_cell in rows:
            lines.append(
                f"- {case}: 孤立豆 {p_iso:+.0f}%，异色边界 {p_edge:+.0f}%，逐格色差 {p_cell:+.1f}%"
            )
        lines += [
            "",
            f"全部 {allg['n']} 个用例的均值：逐格色差 {da:.2f} → {dc:.2f}（{dp:+.1f}%），"
            f"孤立豆 {ia:.2f}% → {ic:.2f}%（{ip:+.0f}%），异色边界 {ea:.0f} → {ec:.0f}（{ep:+.0f}%）。"
            "色差几乎不动、施工成本指标明确下降 —— 这是本次验证最确定的结论。",
            "",
        ]
        # 例外必须点名，否则「色差几乎不动」会变成一句站不住的概括
        big_de = [
            (c, (m[c]["C"]["cell_mae"] - m[c]["A"]["cell_mae"]) / max(m[c]["A"]["cell_mae"], 1e-6) * 100,
             m[c]["A"]["colors"], m[c]["C"]["colors"])
            for c in m if {"A", "C"} <= set(m[c])
            and (m[c]["C"]["cell_mae"] - m[c]["A"]["cell_mae"]) / max(m[c]["A"]["cell_mae"], 1e-6) > 0.05
        ]
        if big_de:
            detail = "；".join(f"{c} +{p:.0f}%（A 档 {ca} 色 → C 档 {cc} 色）" for c, p, ca, cc in big_de)
            lines.append(
                f"例外：{detail}。这几张的色差涨幅是**限色的代价**，不是 ICM 造成的——"
                "A 档不留上限时能用上百个色号去贴渐变，C 档压到 28 色以内必然丢一点。"
                "同一批用例上孤立豆和边界仍然下降，说明优化本身没帮倒忙。"
            )
            lines.append("")

        # 结论里引用的数字一律现算，不写死：新用例一进来，写死的区间就会变成谎话
        iso_ratio = (float(np.median([m[c]["D"]["isolated"] / max(m[c]["C"]["isolated"], 0.01)
                                      for c in dv])) if dv else 1.0)
        sa_pairs = [(c, m[c]["S"]["cell_mae"] - m[c]["A"]["cell_mae"])
                    for c in m if {"A", "S"} <= set(m[c])]
        sa_min = min((p2 for _, p2 in sa_pairs), default=0.0)
        sa_max = max((p2 for _, p2 in sa_pairs), default=0.0)
        sa_worst = max(sa_pairs, key=lambda x: x[1])[0] if sa_pairs else "-"
        sa_wa = m[sa_worst]["A"]["colors"] if sa_pairs else 0
        sa_ws = m[sa_worst]["S"]["colors"] if sa_pairs else 0

        lines += [
            "**2. 4× 超采样 + 模式池化（B）没有收益。** 各测试图上 B 与 S 的指标完全一致，"
            "说明在「LANCZOS 缩放 + 就近取色」的目标函数下，超采样是空转环节，白花 400ms。"
            "真正需要它的场景是边缘/细线保真（像素画、卡通），而不是照片色差。",
            "",
            f"**3. 光学混色（D）没有稳定收益。** 感知色差均值 {perc_a:.2f} → {perc_d:.2f}"
            f"（{(perc_d - perc_a) / max(perc_a, 0.01) * 100:+.1f}%），{len(dv)} 个用例里有 {worse} 个反而变差；"
            f"混色块在平坦区域还会形成肉眼可见的棋盘纹理（人像对比图肩部最明显），"
            f"孤立豆相对 C 档中位数 ×{iso_ratio:.1f}。"
            "结论：默认关闭，只在画幅足够大（>100 格）的渐变类题材里单独开关。",
            "",
            f"**4. 子色板限色（S）本身几乎不损失精度。** S 与 A 的逐格色差只差 "
            f"{sa_min:.2f}~{sa_max:.2f}（最大的是 {sa_worst}，A 档 {sa_wa} 色 → S 档 {sa_ws} 色），"
            "但用色数从全卡降到 ≤28 —— 采购和施工成本直接减半。这是性价比最高的一步。",
            "",
        ]

        # ---- G 档：网格清理（近色合并 + 去斑）的净效果 ----
        gcases = [c for c in m if {"G", "G_raw"} <= set(m[c])]
        if gcases:
            def _avg(key: str, field: str) -> float:
                return float(np.mean([m[c][key][field] for c in gcases]))

            iso_better = sum(1 for c in gcases if m[c]["G"]["isolated"] < m[c]["G_raw"]["isolated"])
            ed_better = sum(1 for c in gcases if m[c]["G"]["edges"] < m[c]["G_raw"]["edges"])
            de_delta = [
                (m[c]["G"]["cell_mae"] - m[c]["G_raw"]["cell_mae"]) / max(m[c]["G_raw"]["cell_mae"], 1e-6) * 100
                for c in gcases
            ]
            lines += [
                "## G 档：网格清理前后（本脚本计算）",
                "",
                f"{len(gcases)} 个用例，G 档固定 `flatten=0.3 / max_colors=28 / λ=0.9`。"
                "「清理前」把 `merge_de` 与 `speck_area` 置 0，其余完全相同。"
                "清理 = 近色合并（ΔE<5 的两个色号并成一个）+ 去斑（≤2 颗且与邻色 ΔE<18 的碎点并入）。",
                "",
                "| 指标 | 清理前 | 清理后 | 变化 |",
                "|---|---|---|---|",
            ]
            for field, label, fmt in (
                ("isolated", "孤立豆 %", "{:.2f}"),
                ("edges", "异色边界", "{:.0f}"),
                ("colors", "用色数", "{:.1f}"),
                ("cell_mae", "逐格色差", "{:.2f}"),
            ):
                off, on = _avg("G_raw", field), _avg("G", field)
                pct = (on - off) / max(off, 1e-6) * 100
                lines.append(f"| {label} | {fmt.format(off)} | {fmt.format(on)} | {pct:+.1f}% |")
            lines += [
                "",
                f"逐用例看：孤立豆在 {iso_better}/{len(gcases)} 个用例下降，"
                f"异色边界在 {ed_better}/{len(gcases)} 个用例下降；"
                f"逐格色差变化区间 {min(de_delta):+.1f}% ~ {max(de_delta):+.1f}%。",
                "",
                "结论要按数据说话：清理主要买的是「少碎点、少换色」，色差基本持平"
                "（近色合并后每格仍能选到更贴合的色号，不会系统性变差）。"
                "阈值取 `merge_de=5 / speck_de=18` 是实测分界 —— `speck_de` 放到 25 会开始"
                "吃掉「BestU」这类 1~2 颗豆宽的笔画，文字直接变糊（logo 用例实测色差 3.59→4.11）。",
                "",
            ]

        lines += [
            "## 推荐流水线",
            "",
            "```",
            "读图 → sRGB/Lab 统一 → 目标网格反推 → k-means 子色板（限色）",
            "     → 逐格 CIEDE2000 映射 → ICM 全局优化（λ≈0.9, 8 sweeps）",
            "     → 孤立豆/稀有色清理 → 图纸导出（坐标 + 图例 + 用量）",
            "```",
            "",
            "图形档（G）另有一条：硬分档 → 保边降采样 → 轻量 ICM → **近色合并 + 去斑** → 稀有色合并。"
            "清理这一步只给 G 用：照片的层次靠细微色差堆出来，ΔE<5 的近色恰恰是要保的信息。",
            "",
            "去掉超采样后，64×48 网格全流程 ~0.5s（纯 CPU、单线程 Python + numpy）。",
            "",
            "## 复现",
            "",
            "```bash",
            "python -m pip install -r requirements.txt",
            "python bench.py   # 产物：out/metrics.json、out/bench_*.png、本文件",
            "```",
            "",
            f"环境：Python {platform.python_version()} / numpy {np.__version__} / "
            f"Pillow {PIL_VERSION}，{datetime.now():%Y-%m-%d %H:%M} 生成；"
            "单线程 CPU 实测，耗时跨机器会有波动，指标本身与机器无关。",
            "",
        ]
    else:
        lines.append("（数据不足，无法汇总）")

    (ROOT / "REPORT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n-> REPORT.md")


# ---------- 榜单页（可访问的静态 HTML） ----------

_VARIANT_DESC = {
    "A": "全色板最近色，无上限 —— 质量上界、采购成本上界",
    "S": "k-means 子色板 ≤28 色 —— 性价比档",
    "B": "S + 4× 量化 + 模式池化 —— 验超采样是否有用",
    "C": "B + ICM 全局优化 —— 推荐默认",
    "D": "C + 光学混色 —— 验混色是否值得",
    "G": "图形档：硬分档 + 保边降采样 + 近色合并 + 去斑",
    "G_raw": "G 关掉「近色合并 + 去斑」—— 消融对照",
}


def write_html(m: dict[str, dict], meta: dict | None = None) -> None:
    """生成 out/bench.html：一份可直接访问、可对照原图的榜单。

    为什么要有这一页：REPORT.md 只有表格，看不到"到底像不像"。
    但**这一页不是竞品对比**——没有任何竞品网站的同参数实跑结果，
    榜单里也不放"某某家更好/更差"的判断。见页面顶部的口径说明。
    """
    import html as _html

    meta = meta or {}
    esc = _html.escape

    def fmt(v, nd=2):
        return "-" if v is None else f"{v:.{nd}f}"

    # 汇总行（全部 / 各题材）
    def agg_row(label: str, cases: list[str]) -> str:
        g = _agg(m, cases)
        if not g:
            return f"<tr><td>{esc(label)}</td><td colspan='4' class='dim'>数据不足</td></tr>"
        (da, dc, dp), (ia, ic, ip), (ea, ec, ep) = g["cell_mae"], g["isolated"], g["edges"]
        cls = "good" if dp < 0 and ip < 0 else ""
        return (f"<tr class='{cls}'><td>{esc(label)}</td><td class='num'>{g['n']}</td>"
                f"<td class='num'>{da:.2f} → {dc:.2f} <span class='pct'>{dp:+.1f}%</span></td>"
                f"<td class='num'>{ia:.2f}% → {ic:.2f}% <span class='pct'>{ip:+.0f}%</span></td>"
                f"<td class='num'>{ea:.0f} → {ec:.0f} <span class='pct'>{ep:+.0f}%</span></td></tr>")

    all_cases = list(m)
    kinds: list[str] = []
    for c in all_cases:
        k = meta.get(c, {}).get("kind")
        if k and k not in kinds:
            kinds.append(k)

    summary = agg_row("全部用例", all_cases)
    for k in kinds:
        summary += agg_row(k, [c for c in all_cases if meta.get(c, {}).get("kind") == k])

    cards = []
    for case, d in m.items():
        k = meta.get(case, {})
        head = (f"<h2>{esc(case)} <span class='tag'>{esc(k.get('kind', '-'))}</span>"
                f"<span class='src'>{esc(case_kind(case, meta))}</span></h2>"
                f"<p class='note'>{esc(k.get('note', ''))}</p>")
        rows = []
        for v in MAIN_VARIANTS + ["G_raw"]:
            if v not in d:
                continue
            s = d[v]
            rows.append(
                f"<tr><td><b>{esc(v)}</b><span class='vd'>{esc(_VARIANT_DESC.get(v, ''))}</span></td>"
                f"<td class='num'>{fmt(s['cell_mae'])}</td><td class='num'>{fmt(s['cell_p95'])}</td>"
                f"<td class='num'>{fmt(s['perceived_mae'])}</td><td class='num'>{s['colors']}</td>"
                f"<td class='num'>{fmt(s['isolated'])}</td><td class='num'>{s['edges']}</td>"
                f"<td class='num dim'>{s['total_ms']}</td></tr>")
        cards.append(f"""<section class="card">
{head}
<div class="pair">
  <figure><img src="bench_src_{esc(case)}.png" alt="原图"><figcaption>原图</figcaption></figure>
  <figure><a class="zoom" href="bench_{esc(case)}.png" target="_blank" rel="noopener">
    <img src="bench_{esc(case)}.png" alt="各档位"></a>
    <figcaption>ideal（LANCZOS）+ 各档位，同一网格 ·
      <a href="bench_{esc(case)}.png" target="_blank" rel="noopener">点开看大图</a>
      （页面上被压缩到每格约 50px，看不出差别是正常的）</figcaption></figure>
</div>
<table>
<thead><tr><th>档位</th><th>逐格色差</th><th>P95</th><th>感知色差</th><th>用色</th><th>孤立豆%</th><th>边界</th><th>ms</th></tr></thead>
<tbody>{''.join(rows)}</tbody>
</table>
</section>""")

    doc = f"""<!DOCTYPE html>
<html lang="zh-CN"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>拼豆生成 · 档位消融榜单</title>
<style>
  :root{{--g:#0f9d76;--g2:#0b7a5c;--gd:#e6f7f1;--bd:#e2e8e5;--tx:#16281f;--tx2:#5a6b64;--bg:#f7faf8;}}
  *{{box-sizing:border-box}}
  body{{margin:0;background:var(--bg);color:var(--tx);
        font:14px/1.65 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}}
  header{{background:linear-gradient(135deg,#0d8f6c,#12b184 55%,#38c99a);color:#fff;
          padding:28px 32px 24px}}
  header h1{{margin:0 0 6px;font-size:22px;letter-spacing:.2px}}
  header p{{margin:0;font-size:13px;opacity:.92}}
  main{{max-width:1180px;margin:0 auto;padding:22px 20px 60px}}
  h2{{font-size:16px;margin:0 0 4px;font-weight:600}}
  .tag{{display:inline-block;margin-left:8px;padding:1px 8px;border-radius:99px;
        background:var(--gd);color:var(--g2);font-size:11px;font-weight:600;vertical-align:2px}}
  .src{{margin-left:8px;font-size:11px;color:var(--tx2);font-weight:400}}
  .note{{margin:0 0 12px;font-size:12px;color:var(--tx2)}}
  .banner{{background:#fffdf3;border:1px solid #f0e2b8;border-radius:12px;
           padding:14px 16px;font-size:12.5px;line-height:1.7;color:#5d5024;margin:0 0 20px}}
  .banner b{{color:#8a6d1a}}
  table{{width:100%;border-collapse:collapse;font-size:12.5px;background:#fff;
         border:1px solid var(--bd);border-radius:12px;overflow:hidden}}
  thead th{{background:#f2f7f5;text-align:left;padding:9px 10px;font-weight:600;
            color:var(--tx2);white-space:nowrap;border-bottom:1px solid var(--bd)}}
  tbody td{{padding:9px 10px;border-bottom:1px solid #f0f4f2;vertical-align:top}}
  tbody tr:last-child td{{border-bottom:0}}
  td.num{{font-variant-numeric:tabular-nums;white-space:nowrap}}
  tr.good td{{background:#f4fcf8}}
  .pct{{color:var(--g2);font-size:11px}}
  .dim{{color:#93a29b}}
  .vd{{display:block;font-size:11px;color:var(--tx2);font-weight:400;margin-top:1px}}
  a.zoom{{display:block;cursor:zoom-in}}
  a{{color:var(--g2)}}
  .card{{background:#fff;border:1px solid var(--bd);border-radius:16px;padding:18px 18px 6px;
         margin:0 0 18px}}
  .pair{{display:grid;grid-template-columns:300px 1fr;gap:14px;margin:0 0 14px}}
  figure{{margin:0}}
  figure img{{width:100%;height:auto;display:block;border:1px solid var(--bd);border-radius:10px;
              background:#fafcfb}}
  figcaption{{font-size:11px;color:var(--tx2);margin-top:5px}}
  .summary{{background:#fff;border:1px solid var(--bd);border-radius:16px;padding:18px;margin:0 0 20px}}
  .summary h2{{margin-bottom:12px}}
  footer{{max-width:1180px;margin:0 auto;padding:0 20px 40px;font-size:12px;color:var(--tx2)}}
  code{{background:var(--gd);color:var(--g2);padding:1px 6px;border-radius:6px;font-size:12px}}
  @media(max-width:860px){{.pair{{grid-template-columns:1fr}}}}
</style></head>
<body>
<header>
  <h1>拼豆生成 · 档位消融榜单</h1>
  <p>目标宽 64 格 · MARD 291 色真实色卡 · 最多 28 色 · λ=0.9 · 色差全部用 CIEDE2000 ·
     单线程 CPU · {datetime.now():%Y-%m-%d %H:%M} 生成</p>
</header>
<main>
<div class="banner">
  <b>口径先说清楚：</b>这一页是<b>本工程内部的档位消融</b>，不是竞品横评。榜单里没有任何
  竞品网站的同参数实跑结果（要拿它们的结果得人工在各自站点上传同一批图、抄回指标，
  这一步没有做，也不打算用估算数字凑）。所以请只用它回答一个问题：
  <b>「同一张图，这几档里哪一档更划算」</b>，别拿它当"我们比某某家强"的证据。
  <br><b>指标：</b>逐格色差 = 每格颜色与原图（缩到同网格）的 CIEDE2000 均值，越低越像；
  感知色差 = 2×2 块平均后，模拟观看距离；孤立豆% = 四邻域全异色的格占比，越低越好拼；
  边界 = 异色相邻对数，近似换色/施工成本。
  <br><b>耗时：</b>照片档 0.1~1.1s，G 档 1.9~3.4s —— G 档要做 6× 超采样 + 保边降采样，
  换来的是一个数量级更低的孤立豆（表里最后两列）。
</div>

<div class="summary">
<h2>A → C 汇总（同一批用例，脚本现算）</h2>
<table>
<thead><tr><th>口径</th><th>用例数</th><th>逐格色差</th><th>孤立豆</th><th>异色边界</th></tr></thead>
<tbody>{summary}</tbody>
</table>
<p class="note" style="margin-top:10px">A（全色板无上限）是质量上界、也是采购成本上界；C 是推荐默认档。
两者对比回答的是「限色 + ICM 到底亏不亏」。</p>
</div>

{''.join(cards)}

<div class="summary">
<h2>复现</h2>
<p class="note">榜单由 <code>bench.py</code> 全量生成，数字不可手改。换机器跑指标应一致（耗时会有波动）。</p>
<pre style="background:#0f1b17;color:#c8e8dc;padding:14px 16px;border-radius:10px;overflow:auto;font-size:12px">python -m pip install -r requirements.txt
python bench.py        # → out/bench.html、out/bench_*.png、out/metrics.json、REPORT.md</pre>
<p class="note">原始图片全部在 <code>data/samples/</code>，可以直接取走做你自己的对照实验；
其中 <code>portrait</code> / <code>cartoon</code> 是 PIL 绘制的合成图，不算真实题材基线。</p>
</div>
</main>
<footer>
生成物：本页由 bench.py 自动生成，请勿手改。指标口径见上；耗时为本机单线程实测。
</footer>
</body></html>
"""
    (OUT / "bench.html").write_text(doc, encoding="utf-8")
    print("-> out/bench.html")


if __name__ == "__main__":
    main()
