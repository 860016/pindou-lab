"""
拼豆图纸生成服务（FastAPI）。

启动:  python -m uvicorn app.main:app --host 127.0.0.1 --port 8848
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import re
import time
import uuid
from pathlib import Path

# ARM 低配 NAS 防护：必须在 import numpy 之前设置。
# numpy/scipy 走 OpenBLAS、cv2 走 OpenMP；在 ARM 小核 + 有限内存的环境里，
# 默认开满线程会放大内存峰值并可能直接触发原生崩溃（Python try/except 抓不到，
# 表现为 uvicorn 进程退出、网关 502）。生成本身只有几十格，单线程足够。
for _thread_var in (
    "OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS", "VECLIB_MAXIMUM_THREADS",
):
    os.environ.setdefault(_thread_var, "1")

import numpy as np
from fastapi import FastAPI, File, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from . import auth, workspace
from .auth import AuthMiddleware

from .core.export import render_svg
from .core.gridops import color_counts, used_indices
from .core.palette import BRANDS, load_calibration, load_palette, save_calibration
from .core.pdf import render_csv, render_pdf, render_project
from .core.pipeline import Params, evaluate, evaluate_editable, generate, load_image
from .core.render import render_draft, render_preview
from .core.session import apply_edits, load_session, reset_session, save_session

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "out"
OUT.mkdir(exist_ok=True)

# 熨烫渲染逻辑的版本号：改动 core/iron.py 的绘制方式时加一，让服务端的基准图缓存失效
IRON_RENDER_VERSION = 2

# 应用版本号（页面底部展示）：优先 PINDou_VERSION 环境变量 → FPK 包内 manifest → 此处兜底
APP_VERSION = "1.2.19"


def app_version() -> str:
    env = (os.environ.get("PINDou_VERSION") or "").strip()
    if env:
        return env.lstrip("vV")
    for parent in Path(__file__).resolve().parents[1:4]:
        mf = parent / "manifest"
        if mf.is_file():
            try:
                for line in mf.read_text(encoding="utf-8").splitlines():
                    m = re.match(r"\s*version\s*[=:]\s*(\S+)", line)
                    if m:
                        return m.group(1).strip("\"'")
            except OSError:
                pass
    return APP_VERSION

# ---------- 统一网关进程：重 CPU 端点转发到本机端口进程 ----------
# 背景（ARM 审核 502 修复）：
#   启动脚本同时拉起两个 uvicorn：端口进程（PINDou_TRUST_GATEWAY=0，监听 0.0.0.0:PORT）
#   与网关进程（PINDou_TRUST_GATEWAY=1，监听 app.sock）。两者加载同一份 app。
#   飞牛桌面入口走网关进程，如果让网关进程直接跑 /api/generate，numpy/scipy/cv2
#   的原生库在 ARM 上的崩溃或内存峰值会直接杀掉网关进程 —— 网关进程一退出，
#   飞牛统一网关就返回 502，整个桌面入口不可用。
# 处理：给网关进程设置 PINDou_FORWARD_PORT 后，重 CPU 端点在本进程内直接转发到
#   127.0.0.1:PORT，由端口进程执行；网关进程本身不再触碰重计算，因此不会再因
#   生成而退出。端口进程未设置该变量，行为完全不变（局域网直连仍可直接生成）。
# 转发放在 AuthMiddleware 之后（内层）——前缀已剥离、会话已校验，路径是干净的
#   /api/xxx；cookie 与 X-Trim-* 头原样透传，端口进程靠共享 SQLite 识别同一用户。
class _HeavyTaskForwardMiddleware:
    # 会进入 numpy/scipy/cv2 原生代码的端点；其余（登录、静态、查询）仍本地处理
    HEAVY_PATHS = frozenset({
        "/api/generate", "/api/compare", "/api/analyze", "/api/iron",
        "/api/scan", "/api/import", "/api/palette/import", "/api/redraw",
    })

    def __init__(self, inner):
        self.inner = inner
        try:
            self.port = int(os.environ.get("PINDou_FORWARD_PORT", "0") or 0)
        except ValueError:
            self.port = 0

    async def __call__(self, scope, receive, send):
        if (scope.get("type") != "http" or not self.port
                or (scope.get("path") or "").rstrip("/") not in self.HEAVY_PATHS):
            await self.inner(scope, receive, send)
            return
        await self._forward(scope, receive, send)

    async def _forward(self, scope, receive, send):
        import http.client
        # 收集原始请求体（图片上传；一般几 MB）
        chunks: list[bytes] = []
        while True:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                return
            chunk = msg.get("body", b"")
            if chunk:
                chunks.append(chunk)
            if not msg.get("more_body", False):
                break
        body = b"".join(chunks)

        target = (scope.get("path") or "/") + (
            "?" + scope["query_string"].decode("latin-1") if scope.get("query_string") else ""
        )
        headers = {}
        for k, v in scope.get("headers") or []:
            key = k.decode("latin-1")
            if key.lower() in ("host", "content-length", "connection", "accept-encoding"):
                continue
            headers[key] = v.decode("latin-1")
        headers["Host"] = f"127.0.0.1:{self.port}"
        # 把网关前缀透传给端口进程：生成结果里的预览/导出 URL 需要带上
        # /app/top-bestu-pd 前缀，浏览器在统一网关路径下才取得到图。
        headers["X-Pindou-Base-Path"] = workspace.base_path()

        # 同步 HTTP 调用放到线程池，避免阻塞事件循环（不 import 重计算库）
        def do_forward():
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=300)
            try:
                conn.request(scope.get("method", "POST"), target, body=body, headers=headers)
                resp = conn.getresponse()
                payload = resp.read()
                out_headers = [
                    (k.encode("latin-1"), v.encode("latin-1"))
                    for k, v in resp.getheaders()
                    if k.lower() not in ("transfer-encoding", "connection", "content-length")
                ]
                return resp.status, out_headers, payload
            finally:
                conn.close()

        try:
            status, out_headers, payload = await asyncio.to_thread(do_forward)
        except Exception as exc:  # noqa: BLE001
            status = 503
            out_headers = [(b"content-type", b"application/json; charset=utf-8")]
            payload = json.dumps(
                {"error": "生成服务暂时不可用，请稍后重试", "detail": str(exc)[:200]}
            ).encode("utf-8")
        await send({"type": "http.response.start", "status": status, "headers": out_headers})
        await send({"type": "http.response.body", "body": payload})


app = FastAPI(title="1K拼豆图纸实验室")
# 内层中间件：网关进程把重 CPU 端点转发到端口进程（端口进程未设转发端口则直通）。
# Starlette 后 add 的中间件在最外层，因此先加转发、再加鉴权，确保转发看到的是
# 鉴权中间件已剥离网关前缀、已校验会话后的干净路径 /api/xxx。
app.add_middleware(_HeavyTaskForwardMiddleware)
# 最外层中间件：统一网关前缀剥离 + 登录校验（/out 下的用户文件也由它保护）
app.add_middleware(AuthMiddleware)
app.include_router(auth.router)
app.mount("/static", StaticFiles(directory=ROOT / "app" / "static"), name="static")

# ---------- 生成并发控制 ----------
# 生图是 CPU 密集任务（单次 2~7s），容器只有 0.5C。并发上限设为 1：
# 多开只会一起抢 CPU、把事件循环和 /health 都拖垮（实测并发时 health 返回 502）。
# 超出的请求在信号量上排队；to_thread 让 CPU 计算离开事件循环，等待期间健康检查和队列查询仍可响应。
GEN_CONCURRENCY = int(os.environ.get("GEN_CONCURRENCY", "1"))
gen_sem = asyncio.Semaphore(GEN_CONCURRENCY)

# 队列状态（进程内计数；单实例部署下准确）。waiting=排队中，running=计算中，served=累计完成。
_queue = {"waiting": 0, "running": 0, "served": 0}


@app.get("/api/queue_status")
async def queue_status():
    """前端轮询：返回当前排队/计算数量，用于在加载动画上显示「前面还有 N 人」。"""
    return {
        "waiting": _queue["waiting"],
        "running": _queue["running"],
        "served": _queue["served"],
        "concurrency": GEN_CONCURRENCY,
    }


async def run_cpu(fn, *args):
    """把所有重 CPU 端点统一纳入「排队 + 线程池」：限流、可观测、不阻塞事件循环。"""
    _queue["waiting"] += 1
    acquired = False
    try:
        async with gen_sem:
            acquired = True
            _queue["waiting"] -= 1
            _queue["running"] += 1
            try:
                return await asyncio.to_thread(fn, *args)
            finally:
                _queue["running"] -= 1
                _queue["served"] += 1
    finally:
        # 客户端取消/断连时，若还没拿到信号量就离开，需把 waiting 减回去，避免计数泄漏
        if not acquired:
            _queue["waiting"] -= 1


def _serve_html(filename: str) -> Response:
    """返回单页 HTML，并把当前访问前缀与版本号注入页面（直连端口为空，统一网关为 /app/top-bestu-pd）。"""
    html = (ROOT / "app" / "static" / filename).read_text(encoding="utf-8")
    base = workspace.base_path()
    inject = (f'<script>window.__BASE__ = {json.dumps(base)};'
              f'window.__VERSION__ = {json.dumps(app_version())};</script>')
    html = html.replace("<head>", "<head>\n" + inject, 1)
    if base:
        # 静态写死的站内链接同步补前缀（JS 里的地址由前端按 __BASE__ 拼接）
        html = html.replace('href="/out/bench.html"', f'href="{base}/out/bench.html"')
    return Response(
        content=html, media_type="text/html; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/")
def index():
    return _serve_html("index.html")


@app.get("/login")
def login_page():
    return _serve_html("login.html")


@app.get("/out/{rest:path}")
def serve_out(rest: str):
    """/out 访问：榜单素材公开；用户文件（users/<id>/<name>）只允许本人读取。"""
    rest = rest.replace("\\", "/")
    if rest == "bench.html" or (rest.startswith("bench_") and rest.endswith(".png")):
        base_dir = OUT.resolve()
        p = (base_dir / rest).resolve()
        if base_dir in p.parents and p.is_file():
            # 榜单素材很少变动，允许浏览器缓存，避免每次打开都重新下载 4MB+ 图片
            return FileResponse(p, headers={"Cache-Control": "public, max-age=86400"})
        return JSONResponse({"error": "文件不存在"}, status_code=404)

    if rest.startswith("users/"):
        parts = rest.split("/", 2)
        if len(parts) != 3:
            return JSONResponse({"error": "文件不存在"}, status_code=404)
        _, uid_s, name = parts
        cur = workspace.current_user()
        if not uid_s.isdigit() or not name or "/" in name or name.startswith("."):
            return JSONResponse({"error": "文件不存在"}, status_code=404)
        if cur is None or int(uid_s) != cur:
            return JSONResponse({"error": "文件不存在"}, status_code=404)
        ubase = workspace.user_dir(int(uid_s)).resolve()
        p = (ubase / name).resolve()
        if ubase in p.parents and p.is_file():
            return FileResponse(p)
        return JSONResponse({"error": "文件不存在"}, status_code=404)

    # 关闭鉴权（PINDou_AUTH_MODE=none）时兼容旧版根目录文件
    if workspace.current_user() is None and auth.AUTH_MODE == "none":
        dbase = workspace.DATA_ROOT.resolve()
        p = (dbase / rest).resolve()
        if dbase in p.parents and p.is_file():
            return FileResponse(p)
    return JSONResponse({"error": "文件不存在"}, status_code=404)


@app.get("/health")
def health():
    """云托管就绪探针：固定返回，不回显任何请求头 / 环境变量 / 平台上下文。"""
    return {"ok": True}


@app.get("/api/brands")
def brands():
    return {"brands": [{"key": k, "label": v} for k, v in BRANDS.items()]}


@app.get("/api/palette")
def api_palette(brand: str = "mard"):
    """品牌全色卡，供编辑器选色（含校准后的值）。"""
    if brand not in BRANDS:
        return JSONResponse({"error": f"未知品牌: {brand}"}, status_code=400)
    pal = load_palette(brand)
    return {
        "brand": brand,
        "label": pal.label,
        "colors": [
            {"code": pal.codes[i], "name": pal.names[i],
             "hex": "#%02X%02X%02X" % tuple(int(v) for v in pal.rgb[i])}
            for i in range(len(pal))
        ],
    }


@app.get("/api/calibration")
def api_calibration(brand: str = "mard"):
    if brand not in BRANDS:
        return JSONResponse({"error": f"未知品牌: {brand}"}, status_code=400)
    calib = load_calibration(brand)
    return {"brand": brand, "entries": [
        {"code": c, "r": v[0], "g": v[1], "b": v[2]} for c, v in sorted(calib.items())
    ]}


@app.post("/api/calibrate")
def api_calibrate(payload: dict):
    """写入实测校准值（code,r,g,b），覆盖社区近似值；clear=true 清空。"""
    brand = payload.get("brand", "mard")
    if brand not in BRANDS:
        return JSONResponse({"error": f"未知品牌: {brand}"}, status_code=400)
    if payload.get("clear"):
        save_calibration(brand, {})
        return {"ok": True, "count": 0}

    pal = load_palette(brand)
    valid = set(pal.codes)
    entries = load_calibration(brand)
    rows = payload.get("entries")
    if rows is None:
        rows = []
        for line in str(payload.get("csv", "")).splitlines():
            parts = [p.strip() for p in line.replace("，", ",").split(",")]
            if len(parts) >= 4 and parts[0]:
                rows.append({"code": parts[0], "r": parts[1], "g": parts[2], "b": parts[3]})
    bad = []
    for e in rows:
        code = str(e.get("code", "")).strip()
        try:
            r, g, b = int(e["r"]), int(e["g"]), int(e["b"])
        except (KeyError, TypeError, ValueError):
            bad.append(f"{code}: RGB 需为 0-255 整数")
            continue
        if code not in valid:
            bad.append(f"{code}: 不在色卡中")
            continue
        if not all(0 <= v <= 255 for v in (r, g, b)):
            bad.append(f"{code}: RGB 越界")
            continue
        entries[code] = (r, g, b)
    if bad:
        return JSONResponse({"error": "；".join(bad[:5])}, status_code=400)
    save_calibration(brand, entries)
    return {"ok": True, "count": len(entries)}


@app.get("/api/export")
def api_export(id: str, codes: int = 1, board: int = 0, fmt: str = Query("svg", alias="format")):
    """
    导出。format 取值：
      - svg  矢量图纸（网页预览 / 排版软件都能吃）
      - pdf  A4 分页图纸 + 采购清单（board>0 时一页一块板）
      - csv  用量表 + 逐行色号，Excel 直接打开
      - bom  纯采购清单（色号/名称/用量/建议购买/包数 + 尺寸与板数），只要采购表用这个
      - json 工程文件，可再导回来继续改
    """
    try:
        s = load_session(id)
    except (ValueError, FileNotFoundError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    grid, pal = s["grid"], s["pal"]
    board = max(0, min(60, board))
    brand = (s["brand"] or "mard")
    brand_ascii = brand.upper()
    title = f"Bead Pattern {grid.shape[1]} x {grid.shape[0]}"

    if fmt == "pdf":
        pdf = render_pdf(grid, pal, codes=bool(codes), board=board, title=title, brand=brand_ascii)
        (workspace.files_dir() / f"export_{id}.pdf").write_bytes(pdf)
        return Response(
            content=pdf, media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="bead_{id}.pdf"'},
        )

    if fmt == "bom":
        from .core.bom import bom_csv, build_bom

        text = bom_csv(build_bom(grid, pal), brand=brand_ascii)
        (workspace.files_dir() / f"bom_{id}.csv").write_text("\ufeff" + text, encoding="utf-8")
        return Response(
            content="\ufeff" + text, media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="bom_{id}.csv"'},
        )

    if fmt == "csv":
        from .core.bom import build_bom

        csv = render_csv(grid, pal, brand=brand_ascii, bom=build_bom(grid, pal))
        (workspace.files_dir() / f"export_{id}.csv").write_text("\ufeff" + csv, encoding="utf-8")
        return Response(
            content="\ufeff" + csv, media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="bead_{id}.csv"'},
        )

    if fmt == "json":
        proj = render_project(grid, pal, brand=brand, stats=s.get("stats") or {})
        body = json.dumps(proj, ensure_ascii=False, indent=1)
        (workspace.files_dir() / f"export_{id}.json").write_text(body, encoding="utf-8")
        return Response(
            content=body, media_type="application/json; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="bead_{id}.json"'},
        )

    svg = render_svg(grid, pal, codes=bool(codes), board=board, title=title)
    path = workspace.files_dir() / f"export_{id}.svg"
    path.write_text(svg, encoding="utf-8")
    return Response(
        content=svg, media_type="image/svg+xml",
        headers={"Content-Disposition": f'attachment; filename="bead_{id}.svg"'},
    )


@app.post("/api/scan")
async def api_scan(file: UploadFile = File(...), grid_w: int = Form(64), brand: str = Form("mard")):
    """从「纯网格预览图」反向识别成可编辑网格，不认带坐标尺/图例的打印图纸。

    只做取色映射，不做字形 OCR（色号在不同字体/字号/抗锯齿下形态差异太大，
    没有训练数据时认字就是猜）。识别结果带 match_de 自检色差，当场能看出准不准。
    """
    from .core.scan import scan_pattern

    t0 = time.perf_counter()
    if brand not in BRANDS:
        return JSONResponse({"error": f"未知品牌: {brand}"}, status_code=400)
    if not (4 <= grid_w <= 400):
        return JSONResponse({"error": "格数需在 4~400 之间"}, status_code=400)
    try:
        img = load_image(await file.read())
        found = scan_pattern(img, grid_w=grid_w, brand=brand)
    except Exception as exc:                       # noqa: BLE001
        return JSONResponse({"error": f"识别失败: {exc}"}, status_code=400)

    uid = uuid.uuid4().hex[:10]
    grid, pal = found["grid"], found["palette"]
    save_session(uid, grid, pal, None, brand)
    stats = evaluate_editable(grid, pal)
    stats["grid"] = f"{grid.shape[1]}×{grid.shape[0]}"
    stats["variant"] = "S"                         # 扫描识别
    stats["total_ms"] = round((time.perf_counter() - t0) * 1000)
    payload = _render_payload(uid, grid, pal, stats, t0)
    payload["scanned"] = True
    payload["scan"] = found["stats"]
    payload["scan_box"] = found["box"]
    return payload


@app.post("/api/palette/import")
async def api_palette_import(payload: dict):
    """导入一套自定义色卡（CSV: 色号,名称,R,G,B）。

    不做"内置 9 套"的假数据：COCO / 漫漫 / 盼盼 这些国产色卡没有可靠的公开色值，
    宁可让用户把自己那份 CSV 导进来，也不编一份错的。导入后立即出现在色卡下拉里。
    """
    from .core.palette import BRANDS, import_palette

    try:
        out = import_palette(
            str(payload.get("key") or ""),
            str(payload.get("csv") or ""),
            payload.get("label"),
        )
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return {**out, "brands": [{"key": k, "label": v} for k, v in BRANDS.items()]}


@app.delete("/api/palette/{key}")
def api_palette_delete(key: str):
    from .core.palette import BRANDS, delete_palette

    try:
        out = delete_palette(key)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return {**out, "brands": [{"key": k, "label": v} for k, v in BRANDS.items()]}


@app.get("/api/stock")
def api_stock(brand: str = "mard"):
    """豆仓：某品牌当前录了多少色、多少颗。"""
    from .core.stock import stock_summary

    return stock_summary(brand)


@app.post("/api/stock")
async def api_stock_save(payload: dict):
    """保存库存。支持两种入参：
      - {brand, text}   直接粘「H7 500」这样的清单，解析后保存
      - {brand, items}  {色号: 颗数} 结构
    text 里认不出的行会被跳过（宁可少记，不能记错——库存错了会直接缺料）。
    """
    from .core.stock import parse_stock_text, save_stock, stock_summary

    brand = str(payload.get("brand") or "mard")
    if "text" in payload:
        items = parse_stock_text(str(payload.get("text") or ""))
        skipped = [ln.strip() for ln in str(payload.get("text") or "").splitlines()
                   if ln.strip() and not ln.strip().startswith("#")
                   and ln.strip().replace(",", " ") not in ("",)]
        # 解析数与原行数不一致时前端要能提示"有 N 行没认出来"
        parsed_lines = len(items)
    else:
        raw = payload.get("items") or {}
        items = {}
        for k, v in raw.items():
            try:
                n = int(v)
            except (TypeError, ValueError):
                continue
            if n > 0:
                items[str(k)] = n
        skipped, parsed_lines = [], len(items)
    save_stock(brand, items)
    out = stock_summary(brand)
    out["parsed"] = parsed_lines
    out["unparsed"] = max(0, len(skipped) - parsed_lines) if "text" in payload else 0
    return out


@app.get("/api/bom")
def api_bom(id: str, sort: str = "count", waste: float = 0.10, pack: int = 0, bead_mm: float = 0.0):
    """采购清单。前端改排序 / 填每包颗数时只重算这一块，不重渲染图。

    waste 是备货损耗（默认 10%）；pack=0 表示不按包装取整——各品牌袋装颗数不同，
    硬编码一个"每包 1000 颗"会在采购时直接算错钱。
    """
    from .core.bom import build_bom

    try:
        s = load_session(id)
    except (ValueError, FileNotFoundError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return build_bom(
        s["grid"], s["pal"],
        bead_mm=(bead_mm or None),
        waste=waste, pack_size=pack, sort=sort,
    )


@app.post("/api/import")
async def api_import(payload: dict):
    """
    读回工程文件（/api/export?format=json 的产物），重建可编辑会话。

    只认色号不存像素：换机器、换色卡版本都能对上，缺色号就明确报错而不是悄悄变色。
    """
    t0 = time.perf_counter()
    schema = str(payload.get("schema") or "")
    if not schema.startswith("pindou-project/"):
        return JSONResponse({"error": "不是本工具导出的工程文件（缺少 schema 标记）"}, status_code=400)
    try:
        W, H = int(payload["width"]), int(payload["height"])
        cells = payload["cells"]
    except (KeyError, TypeError, ValueError):
        return JSONResponse({"error": "工程文件缺少 width / height / cells"}, status_code=400)
    if not (1 <= W <= 400 and 1 <= H <= 400):
        return JSONResponse({"error": "图纸尺寸超出范围（1~400）"}, status_code=400)
    if not isinstance(cells, list) or len(cells) != W * H:
        return JSONResponse({"error": f"cells 数量应为 {W * H}，实际 {len(cells) if isinstance(cells, list) else 0}"}, status_code=400)

    brand = str(payload.get("brand") or "mard")
    if brand not in BRANDS:
        return JSONResponse({"error": f"未知品牌: {brand}"}, status_code=400)
    full = load_palette(brand)
    idx = {c: i for i, c in enumerate(full.codes)}

    unknown = sorted({str(c) for c in cells if c and str(c) not in idx})
    if unknown:
        return JSONResponse(
            {"error": f"这些色号不在 {full.label} 色卡中：{', '.join(unknown[:6])}"}, status_code=400
        )

    flat = np.array([-1 if not c else idx[str(c)] for c in cells], dtype=np.int32)
    grid = flat.reshape(H, W)
    if not (grid >= 0).any():
        return JSONResponse({"error": "工程文件里一颗豆都没有"}, status_code=400)

    uid = uuid.uuid4().hex[:10]
    save_session(uid, grid, full, None, brand)
    stats = evaluate_editable(grid, full)
    stats["grid"] = f"{W}×{H}"
    stats["variant"] = "P"          # 导入的工程
    stats["total_ms"] = round((time.perf_counter() - t0) * 1000)

    out = _render_payload(uid, grid, full, stats, t0)
    out["palette"] = full.label
    out["cartoon"] = None
    out["imported"] = True
    return out


def suggest_mode(img) -> dict:
    """
    判断题材，并给出整套推荐参数。

    三类：
    - 图形 / Logo / 插画：平坦区极多（白底、纯色块），直接走图形流水线
    - 写实照片（产品图、实物照、人像）：细纹理多 → 必须先卡通化，
      否则量化结果是一片噪点（摩托车实测：逐格色差 3.97 但视觉上是雪花）
    - 其余照片：同样走卡通化，只是强度低一些

    判据用「平坦像素占比 - 强边缘占比」，比单看色数稳（低饱和照片量化后
    也只剩十几个唯一色，但它是照片）。
    """
    from .core.color import rgb_to_lab

    small = img.resize((128, int(round(128 * img.height / img.width))) or 128)
    rgb = np.asarray(small.convert("RGB"), dtype=np.uint8)
    lab = rgb_to_lab(rgb)

    dh = np.abs(np.diff(lab, axis=1)).sum(axis=2).ravel()
    dv = np.abs(np.diff(lab, axis=0)).sum(axis=2).ravel()
    steps = np.concatenate([dh, dv])

    flat = float((steps < 1.5).mean())     # 平坦区：图形/Logo 的白底与大色块
    exact = float((steps == 0).mean())      # 字节级纯色：矢量/平涂图形的硬证据
    edge = float((steps > 8).mean())       # 强边缘：轮廓
    detail = float((steps > 3).mean())     # 细纹理：材质、反光、机械结构
    score = flat - edge

    # 人脸是「照片」的强信号：素底人像平坦区占比也很高，会被下面的判据误判成
    # 图形（实测 studio 人像 score=0.48）。检测到脸就直接走照片区域管线。
    has_face = False
    try:
        import cv2

        fw = 320
        fh = int(round(fw * img.height / img.width))
        face_img = np.asarray(img.resize((fw, fh)).convert("RGB"), dtype=np.uint8)
        clf = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        if not clf.empty():
            gray = cv2.cvtColor(face_img, cv2.COLOR_RGB2GRAY)
            has_face = len(clf.detectMultiScale(gray, 1.1, 5, minSize=(40, 40))) > 0
    except Exception:
        pass

    # 图形判据要同时满足「平坦」和「字节级纯色」：产品照/素底人像也有大片平坦
    # 背景（score 高），但没有矢量图那种完全相同的纯色填充（exact 低）。
    if score > 0.22 and exact > 0.12 and not has_face:
        # 图形类：本身已是色块，不需要卡通化
        return {
            "mode": "G",
            "kind": "graphic",
            "flat_ratio": round(flat, 3),
            "exact_ratio": round(exact, 3),
            "edge_ratio": round(edge, 3),
            "detail_ratio": round(detail, 3),
            "score": round(score, 3),
            "confidence": round(min(1.0, abs(score - 0.22) / 0.22), 2),
            "suggest": {
                "width": 110, "colors": 12, "lam": 0.6, "flatten": 0.45,
                "cartoon": 0.0, "min_region": 0, "outline": 0,
            },
        }

    # 写实照片：区域管线（抠图 + 色度分区域 + 亮度分档）
    return {
        "mode": "R",
        "kind": "photo",
        "flat_ratio": round(flat, 3),
        "exact_ratio": round(exact, 3),
        "edge_ratio": round(edge, 3),
        "detail_ratio": round(detail, 3),
        "score": round(score, 3),
        "confidence": round(min(1.0, (0.22 - score) / 0.3), 2),
        "suggest": {
            "width": 110, "colors": 24, "lam": 0.3, "flatten": 0.15,
            "cartoon": 0.0, "min_region": 3, "outline": 0,
        },
    }


@app.get("/api/redraw_status")
def api_redraw_status():
    from .core.redraw import redraw_status

    return redraw_status()


@app.get("/api/ai_status")
def api_ai_status():
    """云端 AI 就绪自检（不回显任何凭证）。用于验证免密钥链路是否打通。"""
    from .core import cloud_ai

    status = {
        "credential_injected": cloud_ai.available(),
        "function": cloud_ai.FUNCTION_NAME,
        "env": cloud_ai.ENV_ID,
        # 仅返回变量名，不返回任何值，用于诊断容器凭证注入情况
        "credential_env_names": [
            k for k in os.environ
            if any(t in k.upper() for t in ("TCB", "TENCENT", "CLOUD", "CONTEXT", "TOKEN", "SECRET"))
        ],
    }
    if not cloud_ai.available():
        status["reachable"] = False
        return status
    try:
        # 用一次极小的真实调用验证云函数→混元模型全链路
        res = cloud_ai.chat("只回复两个字：就绪", model="hy4")
        status["reachable"] = bool(res.get("ok"))
        sample = (res.get("text") or "").strip()
        status["sample"] = sample[:40]
        status["usage"] = res.get("usage")
        status["error"] = res.get("error")
    except Exception as exc:  # noqa: BLE001
        status["reachable"] = False
        status["error"] = str(exc)[:300]
    return status


@app.post("/api/analyze")
async def api_analyze(file: UploadFile = File(...)):
    """上传后立即判断题材，前端据此自动选模式与参数。"""
    data = await file.read()
    try:
        return await run_cpu(_analyze_sync, data)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": f"图片解析失败: {exc}"}, status_code=400)


def _analyze_sync(data: bytes) -> dict:
    return suggest_mode(load_image(data))


STYLE_KEYS = {"flat", "sticker", "lineart", "chibi"}


def _mk_params(
    *,
    brand: str,
    width: int,
    colors: int,
    lam: float,
    variant: str,
    blend: bool,
    dither: bool,
    flatten: float,
    cartoon: float,
    min_region: float,
    outline: int,
    clahe: float,
    matting: bool,
    merge_de: float = 5.0,
    speck_area: int = 2,
    speck_de: float = 18.0,
    style: str = "flat",
    dither_method: str = "fs",
    stock_only: bool = False,
    remove_bg: bool = False,
    crop_subject: bool = False,
    sharpen: float = 0.0,
) -> Params:
    """把表单/接口入参收敛成一个 Params，generate 与 compare 共用，避免两处口径漂移。"""
    return Params(
        # 目标格数上限与前端滑杆 / grid_size 一致（200）：此前误收窄到 96，
        # 用户设 110 格会被悄悄截成 96 格，细节变糊。这里只防异常超大值。
        target_width=max(8, min(200, int(width))),
        brand=brand if brand in BRANDS else "mard",
        max_colors=max(4, min(60, colors)),
        lam=max(0.0, min(3.0, lam)),
        variant=variant,
        use_blend=blend,
        use_dither=dither,
        dither_method=dither_method,
        stock_only=stock_only,
        flatten=max(0.0, min(1.0, flatten)),
        cartoon=max(0.0, min(1.0, cartoon)),
        clahe=max(0.0, min(6.0, clahe)),
        min_region=max(0.0, min(40.0, min_region)),
        merge_de=max(0.0, min(20.0, merge_de)),
        speck_area=max(0, min(12, speck_area)),
        speck_de=max(0.0, min(60.0, speck_de)),
        outline=max(0, min(4, outline)),
        matting=matting,
        style=style if style in STYLE_KEYS else "flat",
        remove_bg=remove_bg,
        crop_subject=crop_subject,
        sharpen=max(0.0, min(2.0, sharpen)),
    )


# 并列对比的三档：只动"色数上限"这一个变量，这样三张图才真的可比
COMPARE_PRESETS = (
    {"key": "cheap", "label": "省色版", "ratio": 0.6, "desc": "色数压到 6 成，采购与施工最省"},
    {"key": "balanced", "label": "均衡版", "ratio": 1.0, "desc": "按当前色数设置，质量与成本折中"},
    {"key": "high", "label": "保真版", "ratio": 1.7, "desc": "色数加到 1.7 倍，逐格色差最小"},
)


def _recommend_plan(plans: list) -> dict:
    """
    推荐规则：先找色差最低的一档，把「与它相差 2% 以内」的都算视觉等价，
    在这批里挑用色最少的 —— 既不会推荐明显更差的省钱档，也不会推荐多花色的重复档。

    不能简单比较相邻两档：限色算法在图形题材上可能出现「色数多反而色差大」的
    非单调结果（实测 G 档 6 色 3.81 / 8 色 4.26 / 11 色 3.34），按单调假设写规则会算错。
    """
    if len(plans) == 1:
        return {
            "key": plans[0]["key"],
            "reason": "这个题材用色已到上限，抬色数也只是换成同一批色号 —— 直接按这一档做",
        }

    de = [float(p["stats"]["cell_mae"]) for p in plans]
    cs = [int(p["stats"]["colors"]) for p in plans]
    best = min(range(len(plans)), key=lambda i: de[i])
    near = [i for i in range(len(plans)) if de[i] <= de[best] * 1.02]
    pick = min(near, key=lambda i: cs[i])

    if pick == best:
        others = [i for i in range(len(plans)) if i != best]
        rival = min(others, key=lambda i: de[i])
        gap = (de[rival] - de[best]) / max(de[best], 1e-6)
        if gap < 0.03:
            reason = f"{cs[pick]} 色就把色差压到最低（{de[pick]:.2f}），再加颜色也换不来改善"
        elif cs[rival] > cs[pick]:
            # 更贵的档反而更差（限色算法的非单调），别再劝人加色
            reason = (
                f"{cs[pick]} 色就做到最低色差 {de[pick]:.2f}，"
                f"多备到 {cs[rival]} 色反而更差 {gap * 100:.0f}% —— 色号多没用，按这一档做"
            )
        else:
            # 更省的那档明显更差：这次是真的吃色，不能省
            reason = (
                f"{cs[pick]} 色是压住色差的下限：降到 {cs[rival]} 色就差 {gap * 100:.0f}%"
                f"（{de[pick]:.2f} → {de[rival]:.2f}），这个题材吃色，别省"
            )
    else:
        reason = (
            f"{cs[pick]} 色色差 {de[pick]:.2f}，与最低的 {cs[best]} 色（{de[best]:.2f}）"
            f"只差 {(de[pick] - de[best]) / max(de[best], 1e-6) * 100:.0f}%，"
            f"少备 {cs[best] - cs[pick]} 色，采购和换色都省"
        )
    return {"key": plans[pick]["key"], "reason": reason}


def _generate_sync(
    data: bytes, brand, width, colors, lam, variant, blend, dither, dither_method,
    stock_only, flatten, cartoon, min_region, outline, clahe, matting, merge_de,
    speck_area, speck_de, style, t0, remove_bg=False, crop_subject=False, sharpen=0.0,
) -> dict:
    """生图的 CPU 密集主体，跑在线程池里，不占用事件循环。"""
    try:
        img = load_image(data)
    except Exception as exc:  # noqa: BLE001
        return {"error": f"图片解析失败: {exc}"}

    if variant == "auto":
        variant = suggest_mode(img)["mode"]
    if variant not in ("A", "S", "B", "C", "D", "G", "R", "I"):
        variant = "C"

    p = _mk_params(
        brand=brand, width=width, colors=colors, lam=lam, variant=variant,
        blend=blend, dither=dither, flatten=flatten, cartoon=cartoon,
        min_region=min_region, outline=outline, clahe=clahe, matting=matting,
        merge_de=merge_de, speck_area=speck_area, speck_de=speck_de, style=style,
        dither_method=dither_method, stock_only=stock_only,
        remove_bg=remove_bg, crop_subject=crop_subject, sharpen=sharpen,
    )
    result = generate(img, p)

    uid = uuid.uuid4().hex[:10]
    save_session(uid, result.grid, result.palette, result.ideal_lab, p.brand)
    toon_url = None
    if result.cartoon_img is not None:
        toon_path = workspace.files_dir() / f"toon_{uid}.png"
        result.cartoon_img.save(toon_path)
        toon_url = workspace.public_url(f"toon_{uid}.png")

    payload = _render_payload(uid, result.grid, result.palette, result.stats, t0)
    payload["cartoon"] = toon_url
    payload["palette"] = result.palette.label

    # 风格化中间图：让用户先看一眼「贴纸化/线稿化之后长什么样」，
    # 抠图翻车（深色主体压深色背景）时能立刻发现并改回 flat，而不是等出图纸才发现。
    payload["style"] = p.style
    payload["style_info"] = result.style_info or None
    if result.style_img is not None:
        sp = workspace.files_dir() / f"style_{uid}.png"
        result.style_img.save(sp)
        payload["style_img"] = workspace.public_url(f"style_{uid}.png")
    return payload


@app.post("/api/generate")
async def api_generate(
    file: UploadFile = File(...),
    brand: str = Form("mard"),
    width: int = Form(64),
    colors: int = Form(28),
    lam: float = Form(0.9),
    variant: str = Form("C"),
    blend: bool = Form(True),
    dither: bool = Form(False),
    dither_method: str = Form("fs"),
    stock_only: bool = Form(False),
    flatten: float = Form(0.25),
    cartoon: float = Form(0.0),
    min_region: float = Form(4.0),
    outline: int = Form(0),
    clahe: float = Form(0.0),
    matting: bool = Form(True),
    merge_de: float = Form(5.0),
    speck_area: int = Form(2),
    speck_de: float = Form(18.0),
    style: str = Form("flat"),
    remove_bg: bool = Form(False),
    crop_subject: bool = Form(False),
    sharpen: float = Form(0.0),
):
    t0 = time.perf_counter()
    data = await file.read()

    # 排队 + 线程池计算：等待期间事件循环空闲，/health 与队列查询照常响应
    try:
        payload = await run_cpu(
            _generate_sync, data, brand, width, colors, lam, variant,
            blend, dither, dither_method, stock_only, flatten, cartoon,
            min_region, outline, clahe, matting, merge_de, speck_area,
            speck_de, style, t0, remove_bg, crop_subject, sharpen,
        )
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    if isinstance(payload, dict) and "error" in payload:
        return JSONResponse(payload, status_code=400)
    return payload


@app.post("/api/compare")
async def api_compare(
    file: UploadFile = File(...),
    brand: str = Form("mard"),
    width: int = Form(64),
    colors: int = Form(28),
    lam: float = Form(0.9),
    variant: str = Form("C"),
    blend: bool = Form(True),
    dither: bool = Form(False),
    dither_method: str = Form("fs"),
    stock_only: bool = Form(False),
    flatten: float = Form(0.25),
    cartoon: float = Form(0.0),
    min_region: float = Form(4.0),
    outline: int = Form(0),
    clahe: float = Form(0.0),
    matting: bool = Form(True),
    merge_de: float = Form(5.0),
    speck_area: int = Form(2),
    speck_de: float = Form(18.0),
    style: str = Form("flat"),
):
    """
    同一张图、同一套算法，只改色数上限，一次出 2~3 个方案并列对比。

    对比只动一个变量（色数），因为它是用户真正要权衡的成本项：
    色多 = 采购贵、换色频繁；色少 = 好拼但细节塌。其它参数三档完全一致。
    返回结构与 /api/generate 同构（每个 plan 都能直接进编辑器）。
    """
    t0 = time.perf_counter()
    data = await file.read()
    try:
        return await run_cpu(
            _compare_sync, data, brand, width, colors, lam, variant,
            blend, dither, dither_method, stock_only, flatten, cartoon,
            min_region, outline, clahe, matting, merge_de, speck_area,
            speck_de, style, t0,
        )
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)



def _compare_sync(data, brand, width, colors, lam, variant, blend, dither, dither_method, stock_only, flatten, cartoon, min_region, outline, clahe, matting, merge_de, speck_area, speck_de, style, t0):
    t0 = time.perf_counter()
    try:
        img = load_image(data)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": f"图片解析失败: {exc}"}, status_code=400)

    if variant == "auto":
        variant = suggest_mode(img)["mode"]
    if variant not in ("A", "S", "B", "C", "D", "G", "R", "I"):
        variant = "C"
    # A 档吃整张色卡、无视色数上限，B 与 S 同源：对比时统一落到 S，否则三档会一模一样
    if variant in ("A", "B"):
        variant = "S"
    # 三档对比只看色数差异，I 档会让每档各跑一次生图（3 次调用、1 分钟以上），
    # 换成同源的 G 档：风格化照做（本地规则实现），量化走图形后端
    ai_downgraded = variant == "I"
    if ai_downgraded:
        variant = "G"

    plans: list[dict] = []
    seen: set[frozenset] = set()
    for preset in COMPARE_PRESETS:
        req_colors = int(round(max(4, min(60, colors)) * preset["ratio"]))
        p = _mk_params(
            brand=brand, width=width, colors=req_colors, lam=lam, variant=variant,
            blend=blend, dither=dither, flatten=flatten, cartoon=cartoon,
            min_region=min_region, outline=outline, clahe=clahe, matting=matting,
            merge_de=merge_de, speck_area=speck_area, speck_de=speck_de, style=style,
            dither_method=dither_method,
            stock_only=stock_only,
        )
        pt0 = time.perf_counter()
        try:
            result = generate(img, p)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

        uid = uuid.uuid4().hex[:10]
        save_session(uid, result.grid, result.palette, result.ideal_lab, p.brand)
        payload = _render_payload(uid, result.grid, result.palette, result.stats, pt0)
        payload.update(
            key=preset["key"],
            label=preset["label"],
            desc=preset["desc"],
            requested_colors=req_colors,
            cartoon=None,
            palette=result.palette.label,
        )
        # 去重按「实际用到的色号集合」而不是像素：同一批色号就是同一份采购清单，
        # 只是 ICM 的平票顺序不同，对用户没有区别。
        sig = frozenset(c["code"] for c in payload["legend"])
        if sig in seen:
            continue
        seen.add(sig)
        plans.append(payload)

    rec = _recommend_plan(plans)
    base = plans[[p["key"] for p in plans].index(rec["key"])] if plans else None
    for pl in plans:
        pl["recommended"] = pl["key"] == rec["key"]
        pl["color_saving"] = (base["stats"]["colors"] - pl["stats"]["colors"]) if base else 0

    return {
        "plans": plans,
        "recommend": rec["key"],
        "reason": rec["reason"],
        "collapsed": len(COMPARE_PRESETS) - len(plans),   # 被合并掉的档数，前端据此提示
        "variant": variant,
        "style": style if style in STYLE_KEYS else "flat",
        "ai_downgraded": ai_downgraded,
        "elapsed": round((time.perf_counter() - t0) * 1000),
    }
@app.post("/api/iron")
async def api_iron(payload: dict):
    """
    成品熨烫模拟：按温度 / 时间 / 压力 / 单双面，算出「烫完长什么样」。

    与竞品的 3D 预览不是同一个思路：这里不渲染模型，而是把结构化网格上的
    孔洞保留、豆间缝隙、自由边外溢、邻色互渗、热黄变逐项算出来，
    顺带反推工艺参数（多少度、多少秒能到标准全融）。详见 core/iron.py 顶部说明。
    """
    return await run_cpu(_iron_sync, payload)


def _render_payload(uid: str, grid: np.ndarray, pal, stats: dict, t0: float) -> dict:
    """预览/图纸/图例/编辑器数据 —— 生成与编辑共用。"""
    prev_path = workspace.files_dir() / f"prev_{uid}.png"
    draft_path = workspace.files_dir() / f"draft_{uid}.png"
    render_preview(grid, pal, cell=16).save(prev_path)
    render_draft(
        grid, pal, cell=26,
        title="Bead Pattern  " + stats["grid"].replace("×", " x ") + "  |  " + pal.label.encode("ascii", "ignore").decode().strip(),
    ).save(draft_path)

    counts, _empty = color_counts(grid, len(pal))
    legend = [
        {
            "code": pal.codes[i],
            "name": pal.names[i],
            "hex": "#%02X%02X%02X" % tuple(int(v) for v in pal.rgb[i]),
            "count": int(counts[i]),
        }
        for i in used_indices(counts)
    ]
    H, W = grid.shape
    from .core.bom import build_bom
    from .core.stock import gap_vs_bom

    _bom = build_bom(grid, pal)
    return {
        "id": uid,
        "stats": stats,
        "legend": legend,
        "bom": _bom,
        # 库存够不够：只列缺口，采购单上不该出现"已经够用"的行
        "stock_gap": gap_vs_bom(_bom, pal.key),
        "preview": workspace.public_url(f"prev_{uid}.png"),
        "draft": workspace.public_url(f"draft_{uid}.png"),
        "elapsed": round((time.perf_counter() - t0) * 1000),
        "grid": stats["grid"],
        "editor": {
            "w": W, "h": H,
            "cells": grid.ravel().tolist(),
            "colors": [
                {"code": pal.codes[i],
                 "hex": "#%02X%02X%02X" % tuple(int(v) for v in pal.rgb[i])}
                for i in range(len(pal))
            ],
        },
    }



def _iron_sync(payload):
    from .core.iron import IronParams, cell_px, simulate_iron

    t0 = time.perf_counter()
    uid = str(payload.get("id", ""))
    try:
        s = load_session(uid)
    except (ValueError, FileNotFoundError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    grid, pal = s["grid"], s["pal"]
    H, W = grid.shape
    n = cell_px(H, W)          # 与 core.iron 同一口径，别在这里另写一套

    temp = float(payload.get("temp", 160))
    seconds = float(payload.get("seconds", 15))
    pressure = float(payload.get("pressure", 0.5))
    double_side = bool(payload.get("double_side", False))
    cloth = bool(payload.get("cloth", True))

    p = IronParams(
        temp=temp, seconds=seconds, pressure=pressure,
        double_side=double_side, cloth=cloth, cell=n,
    )

    # 未熨基准图只跟网格和每格像素数有关，换参数时不必重画。
    # 文件名带网格指纹：编辑器改过格子后 uid 不变，靠它让旧基准图自动失效。
    import hashlib
    sig = hashlib.md5(np.ascontiguousarray(grid, dtype=np.int16).tobytes()).hexdigest()[:8]
    base_path = workspace.files_dir() / f"ironbase_v{IRON_RENDER_VERSION}_{uid}_{n}_{sig}.png"
    # 渲染逻辑改版时抬这个号，旧基准图自动作废（它只按网格指纹命名，不认识代码版本）
    with_before = not base_path.exists()
    before, after, m = simulate_iron(grid, pal, p, with_before=with_before)
    if before is not None:
        before.save(base_path)

    tag = f"{int(round(temp))}_{int(round(seconds))}_{int(round(pressure * 100))}_{int(double_side)}{int(cloth)}"
    after_path = workspace.files_dir() / f"iron_{uid}_{tag}.png"
    after.save(after_path)

    m["params"] = {
        "temp": round(temp, 1), "seconds": round(seconds, 1),
        "pressure": round(pressure, 2), "double_side": double_side, "cloth": cloth,
    }
    return {
        "before": workspace.public_url(base_path.name),
        "after": workspace.public_url(after_path.name),
        "metrics": m,
        "size": [after.width, after.height],
        "elapsed": round((time.perf_counter() - t0) * 1000),
    }
@app.post("/api/edit")
async def api_edit(payload: dict):
    """
    批量改格：前端编辑器把改动 [[y,x,色号],...] 一次提交，
    服务端改网格、重算指标、重渲染预览与图纸。reset=true 恢复生成原稿。
    """
    t0 = time.perf_counter()
    uid = payload.get("id", "")
    try:
        if payload.get("reset"):
            s = reset_session(uid)
        else:
            cells = payload.get("cells") or []
            if not cells:
                return JSONResponse({"error": "没有改动"}, status_code=400)
            if len(cells) > 200000:
                return JSONResponse({"error": "改动过多"}, status_code=400)
            s = apply_edits(uid, cells)
    except (ValueError, FileNotFoundError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    grid, pal = s["grid"], s["pal"]
    stats = (
        evaluate(grid, s["ideal_lab"], pal) if s["ideal_lab"] is not None
        else evaluate_editable(grid, pal)          # 导入的工程没有参照原图，不算色差
    )
    stats["grid"] = f"{grid.shape[1]}×{grid.shape[0]}"
    stats["variant"] = "E"
    stats["edited"] = int((grid != s["orig"]).sum())
    stats["total_ms"] = round((time.perf_counter() - t0) * 1000)
    out = _render_payload(uid, grid, pal, stats, t0)
    out["palette"] = pal.label
    return out


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8848)
