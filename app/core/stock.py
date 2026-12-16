"""豆仓：手上有多少颗、还差多少、要不要只用库存色出图。

为什么值得单独做
----------------
拼豆玩家几乎都有一堆散装余豆。生成器如果无视库存，给出来的采购单里会有
「买 3 颗 H23」这种荒诞条目 —— 为一颗豆下单一次运费。所以这里做两件事：

1. **库存优先**：开了 `stock_only` 就把色板收窄到「有库存的色号」，
   出来的图纸只用你手上真有的色，采购单立刻变短。
2. **缺口核算**：没开也能用 —— 拿 BOM 的「建议购买量」对库存逐色相减，
   告诉你哪几色不够、还差多少颗。

库存存在 `data/stock.json`，按品牌分组（MARD 的 H7 和 Hama 的 H7 不是一回事）。
格式故意用最朴素的 `{品牌: {色号: 颗数}}`：能手改、能进版本库、坏了也不难修。
"""
from __future__ import annotations

import json
from pathlib import Path

from .. import workspace
from .palette import Palette


def load_stock() -> dict:
    stock_path = workspace.stock_path()
    if not stock_path.exists():
        return {}
    try:
        data = json.loads(stock_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    # 只接受 {brand: {code: int}}，脏数据直接丢掉而不是让整份库存失效
    out: dict[str, dict[str, int]] = {}
    for brand, items in data.items():
        if not isinstance(items, dict):
            continue
        clean = {}
        for code, n in items.items():
            try:
                v = int(n)
            except (TypeError, ValueError):
                continue
            if v > 0:
                clean[str(code)] = v
        if clean:
            out[str(brand)] = clean
    return out


def save_stock(brand: str, items: dict[str, int]) -> dict:
    data = load_stock()
    clean = {str(k): int(v) for k, v in items.items() if int(v) > 0}
    if clean:
        data[brand] = clean
    else:
        data.pop(brand, None)
    stock_path = workspace.stock_path()
    stock_path.parent.mkdir(parents=True, exist_ok=True)
    stock_path.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True),
                          encoding="utf-8")
    return data


def parse_stock_text(text: str) -> dict[str, int]:
    """解析用户粘贴的库存。容忍多种写法：

        H7 500        H7,500       H7:500       H7 x500
        H7 500 颗     500 H7
    认不出的行直接跳过（宁可少记，不要记错 —— 库存记错会直接导致缺料）。
    """
    out: dict[str, int] = {}
    for raw in (text or "").splitlines():
        line = raw.strip().replace("，", ",").replace("：", ":")
        if not line or line.startswith("#"):
            continue
        code = num = None
        for tok in line.replace(",", " ").replace(":", " ").replace("x", " ").split():
            t = tok.strip()
            if not t:
                continue
            if t.isdigit():
                num = int(t)
            elif any(ch.isalpha() for ch in t) and any(ch.isdigit() for ch in t):
                code = t.upper()
            elif t.isalpha() and code is None:
                # 只有字母的色号（少数品牌这样），先记着，等数字出现
                code = t.upper()
        # 「500 H7」这种顺序也认
        if code and num is None:
            for tok in line.replace(",", " ").replace(":", " ").split():
                if tok.strip().isdigit():
                    num = int(tok.strip())
        if code and num and num > 0:
            out[code] = out.get(code, 0) + num
    return out


def restrict_palette(pal: Palette, brand: str) -> tuple[Palette, dict]:
    """把色板收窄到库存里有的色号。

    库存为空 / 可用色少于 4 时不收窄 —— 只有两三个色的图纸没法看，
    与其出一张废图，不如退回完整色板并在说明里讲清楚。
    """
    stock = load_stock().get(brand, {})
    if not stock:
        return pal, {"applied": False, "reason": "该品牌还没有录入库存", "stock_colors": 0}

    idx = [i for i, c in enumerate(pal.codes) if stock.get(c, 0) > 0]
    if len(idx) < 4:
        return pal, {
            "applied": False,
            "reason": f"库存里只有 {len(idx)} 个色号，太少（<4），已退回完整色板",
            "stock_colors": len(idx),
        }
    import numpy as np

    return pal.subset(np.array(idx, dtype=int)), {
        "applied": True, "reason": None, "stock_colors": len(idx),
        "palette_colors": len(pal),
    }


def gap_vs_bom(bom: dict, brand: str) -> list[dict]:
    """BOM 的建议购买量 对 库存，逐色算缺口。

    `need` 用 BOM 的 buy（含损耗），`have` 是库存，`short` 为还差多少。
    只有 short > 0 的才值得列出来 —— 采购单上不该出现"够用"的行。
    """
    stock = load_stock().get(brand, {})
    if not stock:
        return []
    rows = []
    for it in bom.get("items", []):
        have = int(stock.get(it["code"], 0))
        short = int(it["buy"]) - have
        if short > 0:
            rows.append({
                "code": it["code"], "name": it["name"], "hex": it["hex"],
                "need": int(it["buy"]), "have": have, "short": short,
            })
    rows.sort(key=lambda r: -r["short"])
    return rows


def stock_summary(brand: str) -> dict:
    stock = load_stock().get(brand, {})
    return {
        "brand": brand,
        "colors": len(stock),
        "beads": int(sum(stock.values())),
        "items": dict(sorted(stock.items())),
    }
