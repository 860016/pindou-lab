"""区域管线 R vs 旧推荐档 G+卡通化：多场景验收集对比。

用法:  python bench_region.py [name ...]   # 不带参数跑全部样图
产物:  out/cmp_<name>.png   并排对比（ideal | G旧 | R新）
       out/region_<name>_flat.png  R 的中间色块图
       out/metrics_region.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from app.core.pipeline import Params, generate  # noqa: E402
from app.core.render import contact_sheet, render_preview  # noqa: E402

OUT = ROOT / "out"
SAMPLES = ROOT / "data" / "samples"

WIDTH = 110


def run_case(name: str, img: Image.Image) -> dict:
    graphic = name.startswith("logo")
    old = Params(
        target_width=WIDTH, brand="mard", max_colors=12 if graphic else 24,
        lam=0.5 if graphic else 0.3, variant="G",
        flatten=0.45 if graphic else 0.0,
        cartoon=0.0 if graphic else 0.55,
        min_region=0 if graphic else 3,
    )
    new = Params(
        target_width=WIDTH, brand="mard", max_colors=24,
        lam=0.3, variant="R", matting=True, min_region=3,
    )
    r_old = generate(img, old)
    r_new = generate(img, new)

    gw = WIDTH
    gh = int(round(gw * img.height / img.width))
    ideal = img.resize((gw, gh), Image.LANCZOS)

    prev_old = render_preview(r_old.grid, r_old.palette, cell=10)
    prev_new = render_preview(r_new.grid, r_new.palette, cell=10)
    cw, ch = prev_new.size
    sheet = contact_sheet([
        ("ideal (LANCZOS)", ideal.resize((cw, ch), Image.NEAREST)),
        (f"G old  isol={r_old.stats['isolated']}% colors={r_old.stats['colors']}", prev_old),
        (f"R new  isol={r_new.stats['isolated']}% colors={r_new.stats['colors']}", prev_new),
    ])
    sheet.save(OUT / f"cmp_{name}.png")
    if r_new.cartoon_img is not None:
        r_new.cartoon_img.save(OUT / f"region_{name}_flat.png")

    m = {"G": r_old.stats, "R": r_new.stats}
    print(f"{name:<18} G: isol={r_old.stats['isolated']:>5}% colors={r_old.stats['colors']:>2} edges={r_old.stats['edges']:>5} {r_old.stats['total_ms']:>5}ms | "
          f"R: isol={r_new.stats['isolated']:>5}% colors={r_new.stats['colors']:>2} edges={r_new.stats['edges']:>5} {r_new.stats['total_ms']:>5}ms "
          f"| matting={r_new.stats.get('region_info', {}).get('matting')}")
    return m


def main() -> None:
    names = sys.argv[1:]
    files = sorted(p for p in SAMPLES.iterdir() if p.suffix.lower() in (".jpg", ".png"))
    if names:
        files = [p for p in files if p.stem in names]
    metrics = {}
    for p in files:
        metrics[p.stem] = run_case(p.stem, Image.open(p).convert("RGB"))
    (OUT / "metrics_region.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    print("-> out/metrics_region.json")


if __name__ == "__main__":
    main()