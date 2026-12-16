"""生成「原图 → 卡通化 → 拼豆」的最终四联对比图。"""
import sys
sys.path.insert(0, ".")
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from app.core.pipeline import load_image, Params, generate
from app.core.cartoon import abstract
from app.core.render import render_preview

SRC = sys.argv[1] if len(sys.argv) > 1 else "data/samples/bike_h2.jpg"
OUT = sys.argv[2] if len(sys.argv) > 2 else "out/final_compare.png"
GRID = 110
CW = 760  # 每格宽度


def cjk(size):
    for p in (r"C:/Windows/Fonts/msyh.ttc", r"C:/Windows/Fonts/msyhbd.ttc",
              r"C:/Windows/Fonts/simhei.ttf"):
        try:
            return ImageFont.truetype(p, size)
        except Exception:
            continue
    return ImageFont.load_default(size=size)


img = load_image(open(SRC, "rb").read())
cart, cinfo = abstract(img, 0.55, GRID)

old = generate(img, Params(target_width=GRID, max_colors=18, variant="G", lam=0.5,
                           flatten=0.15, cartoon=0.0, min_region=0, outline=0))
new = generate(img, Params(target_width=GRID, max_colors=24, variant="G", lam=0.3,
                           flatten=0.0, cartoon=0.55, min_region=3, outline=0))

print("旧：", {k: old.stats[k] for k in ("colors", "cell_mae", "isolated", "edges")})
print("新：", {k: new.stats[k] for k in ("colors", "cell_mae", "isolated", "edges")})


def fit(im, w):
    return im.resize((w, max(1, int(round(w * im.height / im.width)))), Image.LANCZOS)


panels = [
    (fit(img, CW), "① 原图（写实照片）", "连续色调 · 镜面反射 · 大量机械细节"),
    (fit(cart, CW), "② 卡通化后（中间表示）",
     f"sigma_s={cinfo['sigma_s']} 色块化，细节被重新定义为「区域」"),
    (fit(render_preview(old.grid, old.palette, cell=7), CW),
     "③ 直接转拼豆（旧）",
     f"{old.stats['colors']} 色 · 孤立豆 {old.stats['isolated']}% · 异色边界 {old.stats['edges']}"),
    (fit(render_preview(new.grid, new.palette, cell=7), CW),
     "④ 卡通化后转拼豆（新）",
     f"{new.stats['colors']} 色 · 孤立豆 {new.stats['isolated']}% · 异色边界 {new.stats['edges']}"),
]

PAD, GAP, HEAD = 22, 20, 52
col_h = max(p[0].height for p in panels) + HEAD
W = PAD * 2 + CW * 2 + GAP
H = PAD * 2 + col_h * 2 + GAP + 34
sheet = Image.new("RGB", (W, H), (255, 255, 255))
d = ImageDraw.Draw(sheet)
f_t, f_s = cjk(21), cjk(15)

for i, (im, title, sub) in enumerate(panels):
    x = PAD + (i % 2) * (CW + GAP)
    y = PAD + (i // 2) * (col_h + GAP)
    d.text((x, y), title, font=f_t, fill=(16, 22, 19))
    d.text((x, y + 27), sub, font=f_s, fill=(118, 128, 122))
    sheet.paste(im, (x, y + HEAD))

d.text((PAD, H - 30),
       "拼豆只能表达「色块」。照片直接量化 = 让每格独立做颜色决策 → 必然是噪点。"
       "中间必须插入卡通化（分割 + 拍平 + 小区吞并）。",
       font=cjk(16), fill=(90, 100, 94))

sheet.save(OUT)
print("saved", sheet.size, "->", OUT)
