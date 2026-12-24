"""按用户隔离的运行时目录与访问 URL。

两种运行形态共用同一套代码：

- 未登录 / 关闭鉴权（PINDou_AUTH_MODE=none）：会话、预览等直接落在 DATA_ROOT，
  与历史版本行为一致；
- 已登录：每个用户一个工作区 ``DATA_ROOT/users/<user_id>/``，会话文件、
  校准值（calibration/*.csv）与豆仓（stock.json）都在里面，互不可见。

DATA_ROOT 由环境变量 ``PINDou_DATA_DIR`` 指定：
- 飞牛 FPK：``${TRIM_PKGVAR}``（升级保留）；
- Docker：``/data``（挂卷）；
- 本地开发 / 云端未设置时：仓库的 ``out/`` 目录。

网关前缀（如 ``/app/top-bestu-pd``）通过 ``base_path`` 上下文变量传给 URL 生成函数，
这样接口返回的图片地址在直连端口和统一网关下都是可访问的。
"""
from __future__ import annotations

import os
import shutil
from contextvars import ContextVar
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEGACY_OUT = (ROOT / "out").resolve()
DATA_ROOT = Path(os.environ.get("PINDou_DATA_DIR") or LEGACY_OUT).resolve()

_user_id: ContextVar[int | None] = ContextVar("pindou_user_id", default=None)
_base_path: ContextVar[str] = ContextVar("pindou_base_path", default="")


# ---------- 上下文 ----------

def set_user(uid: int | None):
    return _user_id.set(uid)


def reset_user(token) -> None:
    _user_id.reset(token)


def current_user() -> int | None:
    return _user_id.get()


def set_base_path(prefix: str):
    return _base_path.set((prefix or "").rstrip("/"))


def reset_base_path(token) -> None:
    _base_path.reset(token)


def base_path() -> str:
    return _base_path.get()


# ---------- 目录 ----------

def user_dir(uid: int | None = None) -> Path:
    uid = _user_id.get() if uid is None else uid
    if uid is None:
        raise ValueError("缺少用户上下文")
    return DATA_ROOT / "users" / str(int(uid))


def files_dir() -> Path:
    """当前用户的会话 / 预览 / 导出目录；未登录（鉴权关闭）时退回 DATA_ROOT。"""
    uid = _user_id.get()
    d = (DATA_ROOT / "users" / str(uid)) if uid is not None else DATA_ROOT
    d.mkdir(parents=True, exist_ok=True)
    return d


def calib_dir() -> Path:
    uid = _user_id.get()
    if uid is None:
        # 关闭鉴权（如 TOS/Docker 版 PINDou_AUTH_MODE=none）时校准值同样应落在
        # DATA_ROOT（持久化卷）内，而不是镜像内只读的 ROOT/data/calibration
        d = DATA_ROOT / "calibration"
    else:
        d = DATA_ROOT / "users" / str(uid) / "calibration"
    d.mkdir(parents=True, exist_ok=True)
    return d


def stock_path() -> Path:
    uid = _user_id.get()
    if uid is None:
        return ROOT / "data" / "stock.json"
    return DATA_ROOT / "users" / str(uid) / "stock.json"


def public_url(filename: str) -> str:
    """工作区内文件 → 浏览器可访问的 URL（自动带网关前缀与用户隔离段）。"""
    name = str(filename).replace("\\", "/").lstrip("/")
    base = _base_path.get()
    uid = _user_id.get()
    if uid is None:
        return f"{base}/out/{name}"
    return f"{base}/out/users/{uid}/{name}"


# ---------- 旧版全局数据迁移 ----------

_LEGACY_PATTERNS = (
    "sess_*.npz", "prev_*.png", "draft_*.png", "toon_*.png", "style_*.png",
    "iron_*.png", "ironbase_*.png", "export_*", "bom_*",
)


def legacy_sources() -> list[Path]:
    """旧版全局数据可能所在的位置（升级前的 out/）。"""
    out: list[Path] = []
    if DATA_ROOT != LEGACY_OUT:
        out.append(LEGACY_OUT)
    out.append(DATA_ROOT)
    return out


def migrate_legacy(uid: int) -> int:
    """把旧版全局 out/、校准与豆仓复制给指定用户（只执行一次，不删旧文件）。"""
    dst = user_dir(uid)
    marker = dst / ".legacy_migrated"
    if marker.exists():
        return 0
    dst.mkdir(parents=True, exist_ok=True)
    moved = 0
    for src in legacy_sources():
        if not src.is_dir():
            continue
        for pat in _LEGACY_PATTERNS:
            for f in src.glob(pat):
                if not f.is_file():
                    continue
                target = dst / f.name
                if not target.exists():
                    try:
                        shutil.copy2(f, target)
                        moved += 1
                    except OSError:
                        pass
    cal_src = ROOT / "data" / "calibration"
    if cal_src.is_dir():
        cal_dst = dst / "calibration"
        cal_dst.mkdir(exist_ok=True)
        for f in cal_src.glob("*.csv"):
            target = cal_dst / f.name
            if not target.exists():
                try:
                    shutil.copy2(f, target)
                    moved += 1
                except OSError:
                    pass
    stock_src = ROOT / "data" / "stock.json"
    if stock_src.is_file() and not (dst / "stock.json").exists():
        try:
            shutil.copy2(stock_src, dst / "stock.json")
            moved += 1
        except OSError:
            pass
    try:
        marker.write_text("1", encoding="utf-8")
    except OSError:
        pass
    return moved
