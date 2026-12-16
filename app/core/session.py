"""生成会话存储：把网格+色板落盘，供格子编辑器逐格改色后重渲染。"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from .. import workspace
from .color import rgb_to_lab
from .gridops import EMPTY
from .palette import BRANDS, Palette, load_palette


def _path(uid: str) -> Path:
    if not uid or not uid.isalnum():
        raise ValueError("非法会话 id")
    # 按当前登录用户的工作区落盘（未登录/关闭鉴权时退回 DATA_ROOT）
    return workspace.files_dir() / f"sess_{uid}.npz"


def _ideal_arr(ideal_lab: np.ndarray | None) -> np.ndarray:
    """没有参照原图时（导入的工程文件）存一个空数组当哨兵，读回时还原成 None。"""
    if ideal_lab is None:
        return np.zeros((0, 0, 0), dtype=np.float32)
    return ideal_lab.astype(np.float32)


def save_session(uid: str, grid: np.ndarray, pal: Palette, ideal_lab: np.ndarray | None, brand: str) -> None:
    _path(uid).parent.mkdir(exist_ok=True)
    np.savez_compressed(
        _path(uid),
        grid=grid.astype(np.int32),
        orig=grid.astype(np.int32),
        rgb=pal.rgb.astype(np.uint8),
        codes=np.array(pal.codes),
        names=np.array(pal.names),
        ideal_lab=_ideal_arr(ideal_lab),
        brand=np.array(brand),
    )


def load_session(uid: str) -> dict:
    p = _path(uid)
    if not p.exists():
        raise FileNotFoundError("会话不存在或已过期，请重新生成")
    with np.load(p, allow_pickle=False) as z:
        rgb = z["rgb"].astype(np.uint8)
        pal = Palette(
            key=str(z["brand"]),
            label=BRANDS.get(str(z["brand"]), str(z["brand"])),
            codes=z["codes"].tolist(),
            names=z["names"].tolist(),
            rgb=rgb,
            lab=rgb_to_lab(rgb),
        )
        return {
            "grid": z["grid"].astype(np.int32),
            "orig": z["orig"].astype(np.int32),
            "pal": pal,
            "ideal_lab": z["ideal_lab"].astype(np.float64) if z["ideal_lab"].size else None,
            "brand": str(z["brand"]),
        }


def apply_edits(uid: str, cells: list) -> dict:
    """cells: [[y, x, 色号], ...]。色号不在当前色板里就从品牌全卡追加。

    色号传空字符串表示**擦成空格**（该格不放豆），对应 `gridops.EMPTY`。
    """
    s = load_session(uid)
    grid, pal = s["grid"], s["pal"]
    H, W = grid.shape
    full = load_palette(s["brand"])
    full_idx = {c: i for i, c in enumerate(full.codes)}
    cur_idx = {c: i for i, c in enumerate(pal.codes)}

    codes, names, rgbs = list(pal.codes), list(pal.names), list(pal.rgb)
    changed = 0
    for cell in cells:
        if len(cell) != 3:
            raise ValueError("单元格格式应为 [y, x, 色号]")
        y, x, code = int(cell[0]), int(cell[1]), str(cell[2]).strip()
        if not (0 <= y < H and 0 <= x < W):
            raise ValueError(f"坐标越界: {x},{y}")
        if code == "":                       # 橡皮：擦成空格
            if grid[y, x] != EMPTY:
                grid[y, x] = EMPTY
                changed += 1
            continue
        if code not in full_idx:
            raise ValueError(f"色号 {code} 不在 {full.label} 色卡中")
        if code not in cur_idx:
            fi = full_idx[code]
            cur_idx[code] = len(codes)
            codes.append(code)
            names.append(full.names[fi])
            rgbs.append(full.rgb[fi])
        idx = cur_idx[code]
        if grid[y, x] != idx:
            grid[y, x] = idx
            changed += 1

    rgb = np.array(rgbs, dtype=np.uint8)
    new_pal = Palette(
        key=pal.key, label=pal.label, codes=codes, names=names,
        rgb=rgb, lab=rgb_to_lab(rgb),
    )
    np.savez_compressed(
        _path(uid),
        grid=grid, orig=s["orig"], rgb=rgb,
        codes=np.array(codes), names=np.array(names),
        ideal_lab=_ideal_arr(s["ideal_lab"]), brand=np.array(s["brand"]),
    )
    s["grid"], s["pal"], s["changed"] = grid, new_pal, changed
    return s


def reset_session(uid: str) -> dict:
    s = load_session(uid)
    s["grid"] = s["orig"].copy()
    np.savez_compressed(
        _path(uid),
        grid=s["grid"], orig=s["orig"], rgb=s["pal"].rgb,
        codes=np.array(s["pal"].codes), names=np.array(s["pal"].names),
        ideal_lab=_ideal_arr(s["ideal_lab"]), brand=np.array(s["brand"]),
    )
    s["changed"] = 0
    return s