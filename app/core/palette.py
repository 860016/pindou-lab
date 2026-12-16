"""色板加载：来自开源 beadcolors 数据集的真实厂商色卡（CSV）。"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .. import workspace
from .color import rgb_to_lab

PALETTE_DIR = Path(__file__).resolve().parents[2] / "data" / "palettes"

# 已知品牌的中文名。**不在这个表里的品牌也能用** —— 只要把 CSV 丢进 data/palettes/，
# 名字自动取文件名。这样补色卡不需要改代码（以前 BRANDS 是写死的字典，
# 加一套色卡要同时改 3 个文件，很容易漏）。
KNOWN_LABELS = {
    "mard": "MARD",
    "hama": "Hama Midi",
    "perler": "Perler",
    "artkal_m": "Artkal M",
    "artkal_r": "Artkal R 5mm",
    # 以下只是给常见品牌预置显示名；文件不在时不会出现在列表里
    "coco": "COCO",
    "manman": "漫漫",
    "panpan": "盼盼",
    "mixiaowo": "咪小窝",
    "nabbi": "Nabbi",
    "yant": "Yant",
}


def _count_rows(path: Path) -> int:
    """数一下 CSV 里有多少个有效色号（>=5 列）。"""
    n = 0
    try:
        with path.open("r", encoding="utf-8", newline="") as f:
            for row in csv.reader(f):
                if len(row) >= 5:
                    n += 1
    except OSError:
        return 0
    return n


def _scan_brands() -> dict[str, str]:
    out: dict[str, str] = {}
    if not PALETTE_DIR.exists():
        return out
    for path in sorted(PALETTE_DIR.glob("*.csv")):
        n = _count_rows(path)
        if n <= 0:
            continue
        name = KNOWN_LABELS.get(path.stem, path.stem.upper())
        out[path.stem] = f"{name} {n} 色"
    return out


BRANDS: dict[str, str] = _scan_brands()


def refresh_brands() -> dict[str, str]:
    """重新扫描色卡目录。**原地更新**，因为 main.py / session.py 都持有这个 dict 的引用。"""
    BRANDS.clear()
    BRANDS.update(_scan_brands())
    return BRANDS


@dataclass
class Palette:
    key: str
    label: str
    codes: list[str]          # 色号，如 A1
    names: list[str]
    rgb: np.ndarray           # (P,3) uint8
    lab: np.ndarray           # (P,3) float64

    def __len__(self) -> int:
        return len(self.codes)

    def subset(self, idx: np.ndarray) -> "Palette":
        idx = np.asarray(idx, dtype=int)
        return Palette(
            key=self.key,
            label=self.label,
            codes=[self.codes[i] for i in idx],
            names=[self.names[i] for i in idx],
            rgb=self.rgb[idx],
            lab=self.lab[idx],
        )


# 缓存按 (用户, 色卡) 隔离：校准值是每用户一份，不能把 A 的校准色串给 B
_CACHE: dict[tuple[int | None, str], Palette] = {}


def invalidate(key: str | None = None) -> None:
    if key is None:
        _CACHE.clear()
        return
    for ck in [k for k in _CACHE if k[1] == key]:
        _CACHE.pop(ck, None)


def load_calibration(key: str) -> dict[str, tuple[int, int, int]]:
    """实测校准覆盖层：code → (r,g,b)。社区 CSV 是近似值，实测值优先。"""
    path = workspace.calib_dir() / f"{key}.csv"
    if not path.exists():
        return {}
    out = {}
    with path.open("r", encoding="utf-8", newline="") as f:
        for row in csv.reader(f):
            if len(row) < 4:
                continue
            try:
                out[row[0].strip()] = (int(row[1]), int(row[2]), int(row[3]))
            except ValueError:
                continue
    return out


def save_calibration(key: str, entries: dict[str, tuple[int, int, int]]) -> None:
    path = workspace.calib_dir() / f"{key}.csv"
    if not entries:
        path.unlink(missing_ok=True)
    else:
        with path.open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            for code, (r, g, b) in sorted(entries.items()):
                w.writerow([code, r, g, b])
    invalidate(key)


def load_palette(key: str = "mard") -> Palette:
    ck = (workspace.current_user(), key)
    if ck in _CACHE:
        return _CACHE[ck]
    path = PALETTE_DIR / f"{key}.csv"
    if not path.exists():
        raise FileNotFoundError(f"色卡文件缺失: {path}")

    codes, names, rgbs = [], [], []
    with path.open("r", encoding="utf-8", newline="") as f:
        for row in csv.reader(f):
            if len(row) < 5:
                continue
            code, name = row[0].strip(), row[1].strip()
            try:
                r, g, b = int(row[2]), int(row[3]), int(row[4])
            except ValueError:
                continue
            codes.append(code)
            names.append(name)
            rgbs.append((r, g, b))

    rgb = np.array(rgbs, dtype=np.uint8)
    calib = load_calibration(key)
    for i, c in enumerate(codes):
        if c in calib:
            rgb[i] = calib[c]
    pal = Palette(
        key=key,
        label=BRANDS.get(key, key),
        codes=codes,
        names=names,
        rgb=rgb,
        lab=rgb_to_lab(rgb),
    )
    _CACHE[ck] = pal
    return pal


def import_palette(key: str, text: str, label: str | None = None) -> dict:
    """从 CSV 文本导入一套新色卡，落盘到 data/palettes/{key}.csv。

    校验从严（宁可不收，也不能收进一份脏色卡 —— 色卡错了整张图纸的色号都错）：
    - key 只允许 [a-z0-9_]，避免路径穿越
    - 至少 8 个色号，每行 >=5 列
    - 色号不能重复，RGB 必须在 0~255
    """
    import re

    k = re.sub(r"[^a-z0-9_]", "", (key or "").strip().lower())
    if not k:
        raise ValueError("色卡 key 只能用字母、数字、下划线")
    if len(k) > 24:
        raise ValueError("色卡 key 太长（≤24）")

    rows, seen = [], set()
    for i, row in enumerate(csv.reader(text.splitlines())):
        if not row or not "".join(row).strip():
            continue
        if len(row) < 5:
            raise ValueError(f"第 {i+1} 行不足 5 列（需要: 色号,名称,R,G,B）")
        code = row[0].strip()
        if not code:
            raise ValueError(f"第 {i+1} 行色号为空")
        if code in seen:
            raise ValueError(f"色号重复: {code}")
        try:
            r, g, b = int(row[2]), int(row[3]), int(row[4])
        except ValueError as exc:
            raise ValueError(f"第 {i+1} 行 RGB 不是整数") from exc
        if not all(0 <= v <= 255 for v in (r, g, b)):
            raise ValueError(f"第 {i+1} 行 RGB 超出 0~255")
        seen.add(code)
        rows.append([code, row[1].strip() or code, r, g, b])

    if len(rows) < 8:
        raise ValueError(f"只解析到 {len(rows)} 个色号，至少需要 8 个")

    if label:
        KNOWN_LABELS[k] = label.strip()[:24]
    PALETTE_DIR.mkdir(exist_ok=True)
    with (PALETTE_DIR / f"{k}.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        for r in rows:
            w.writerow(r)
    invalidate(k)
    refresh_brands()
    return {"key": k, "label": BRANDS.get(k, k), "colors": len(rows)}


def delete_palette(key: str) -> dict:
    """删掉导入的色卡。内置 5 套不允许删（删了默认品牌就没了）。"""
    k = (key or "").strip().lower()
    if k in {"mard", "hama", "perler", "artkal_m", "artkal_r"}:
        raise ValueError("内置色卡不能删除")
    path = PALETTE_DIR / f"{k}.csv"
    if not path.exists():
        raise ValueError("色卡不存在")
    path.unlink()
    invalidate(k)
    refresh_brands()
    return {"deleted": k}
