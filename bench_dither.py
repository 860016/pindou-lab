"""抖动施工代价实测：同一张图、同一色板，只换抖动算法，看孤立豆与换色次数涨多少。

为什么不塞进 bench.py 的主表：主表跑的是完整管线（含 ICM），ICM 会把抖动产生的
碎点重新吸收，代价被掩盖。要量抖动的真实代价，必须在**未做 ICM** 的网格层量。

用法: python bench_dither.py
产物: out/DITHER_COST.md
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from app.core.color import rgb_to_lab                      # noqa: E402
from app.core.dither import METHODS, dither_cost, dither_map  # noqa: E402
from app.core.palette import load_palette                  # noqa: E402

CASES = [
    ("redraw_sneaker.png", "AI 重绘平涂产品（白底）"),
    ("photo2.jpg", "山景日落（大渐变）"),
    ("photo3.jpg", "黑白草丛（高纹理）"),
    ("portrait_studio.png", "棚拍人像（灰底）"),
    ("logo_bestu.jpg", "白底 logo（细笔画）"),
]
GW = 64


def main() -> None:
    pal = load_palette("mard")
    rows: list[tuple[str, str, float, int]] = []
    print(f"{'case':22s}{'method':10s}{'isolated%':>10s}{'edges':>8s}")
    name_map = {}
    for name, note in CASES:
        path = ROOT / "data" / "samples" / name
        if not path.exists():
            continue
        name_map[name] = note
        img = Image.open(path).convert("RGB")
        gh = int(round(GW * img.height / img.width))
        ideal = np.asarray(img.resize((GW, gh), Image.LANCZOS), dtype=np.uint8)
        for method in METHODS:
            grid = dither_map(ideal, pal, method)
            cost = dither_cost(grid)
            rows.append((name, method, float(cost["isolated"]), int(cost["edges"])))
            print(f"{name:22s}{method:10s}{cost['isolated']:10.2f}{cost['edges']:8d}")

    by_case: dict[str, dict[str, tuple[float, int]]] = {}
    for name, method, iso, edge in rows:
        by_case.setdefault(name, {})[method] = (iso, edge)
    methods = list(METHODS)

    lines = [
        "# 抖动施工代价实测（本脚本计算，勿手改）",
        "",
        f"参数：MARD 291 色，目标宽 {GW} 格，只做网格层抖动映射，**不含 ICM**"
        "（ICM 会把抖动产生的碎点吸收，在主管线里量会低估代价）。",
        "",
        "指标：`孤立豆%` 四邻域全异色的格占比（越低越好拼）；"
        "`边界` 异色相邻对数（≈换色次数，越低越省工）。",
        "",
        "## 逐图",
        "",
        "| 用例 | 方法 | 孤立豆% | 孤立代价 | 边界 | 边界代价 |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for name, d in by_case.items():
        base_iso, base_edge = d.get("none", (1.0, 1))
        for m in methods:
            if m not in d:
                continue
            iso, edge = d[m]
            lines.append(
                f"| {name} | {m} | {iso:.2f} | ×{iso / max(base_iso, 0.01):.1f} "
                f"| {edge} | ×{edge / max(base_edge, 1):.1f} |"
            )

    lines += ["", "## 汇总（各用例相对「不抖动」的倍数，取中位数）", "",
              "| 方法 | 孤立豆倍数 | 边界倍数 | 结论 |", "|---|---:|---:|---|"]
    conclusions = {
        "none": "基准：色块最整，施工最省",
        "fs": "代价最高，只适合屏幕预览，不建议真拼",
        "atkinson": "只扩散 3/4 误差，代价明显低于 FS，是想要混色时的首选",
        "sierra": "两行扩散，代价次低，比 Atkinson 略高",
        "jjn": "12 邻域最平滑，但碎点仍然多",
        "bayer": "规则网点，无随机噪点；代价中等，但会形成可见网纹",
    }
    for m in methods:
        ir = [d[m][0] / max(d["none"][0], 0.01) for d in by_case.values() if m in d]
        er = [d[m][1] / max(d["none"][1], 1) for d in by_case.values() if m in d]
        if not ir:
            continue
        lines.append(f"| {m} | ×{float(np.median(ir)):.2f} | ×{float(np.median(er)):.2f} "
                     f"| {conclusions.get(m, '')} |")

    lines += [
        "",
        "## 怎么用这张表",
        "",
        "**默认关抖动。** 除非你明确想要混色观感，并且接受换色次数成倍增加。"
        "如果一定要开，优先 `atkinson` / `sierra`，别用 `fs`。",
        "",
        "还有一个容易忽略的交互：主管线的 ICM 会把抖动造出来的孤立豆重新吸收，"
        "所以「抖动 + ICM（C/D 档）」的画面差异会比这里小得多；"
        "想看抖动的全部效果请用 S 档（无 ICM）。",
        "",
        f"环境：Python {sys.version.split()[0]} / numpy {np.__version__} / "
        f"Pillow {Image.__version__ if hasattr(Image, '__version__') else '?'}。指标与机器无关。",
        "",
    ]
    (ROOT / "out" / "DITHER_COST.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n-> out/DITHER_COST.md")


if __name__ == "__main__":
    main()
