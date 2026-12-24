"""登录与账号体系：本地账号密码 + 飞牛统一网关一键登录。

设计要点：
- **零新增依赖**：sqlite3 / hashlib.scrypt / secrets / hmac 全部标准库，
  不增加 FPK 离线 wheel，也不影响云端/Docker 镜像依赖。
- **数据隔离**：会话、校准、豆仓按用户存到 workspace.user_dir(uid)。
- **飞牛一键登录**：只信任统一网关转发到 Unix Socket 的
  ``X-Trim-Userid / X-Trim-Username / X-Trim-Isadmin`` 头；端口进程
  （PINDou_TRUST_GATEWAY=0）完全忽略这些头，防止直连端口伪造身份。

环境变量：
- PINDou_DEPLOY         fnos（飞牛直装 FPK）| docker（Docker/云端/本地，默认）
                       只有 fnos 部署才会启用「飞牛账号一键登录」相关入口与接口
- PINDou_AUTH_MODE      local（默认）| none（关闭鉴权，仅可信内网）
- PINDou_TRUST_GATEWAY  1 时信任网关用户头（只给监听 app.sock 的进程开）
- PINDou_GATEWAY_PREFIX 统一网关前缀，默认 /app/top-bestu-pd
                       （飞牛会把包名 top.bestu.pd 的点号规范成连字符，网关入口是 /app/top-bestu-pd/）
- PINDou_SESSION_DAYS   会话有效期（天），默认 30
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from . import workspace

COOKIE_NAME = "pindou_session"
AUTH_MODE = (os.environ.get("PINDou_AUTH_MODE") or "local").strip().lower()
DEPLOY = (os.environ.get("PINDou_DEPLOY") or "docker").strip().lower()
if DEPLOY not in ("fnos", "docker"):
    DEPLOY = "docker"
TRUST_GATEWAY = os.environ.get("PINDou_TRUST_GATEWAY", "0") == "1"
GATEWAY_PREFIX = (os.environ.get("PINDou_GATEWAY_PREFIX") or "/app/top-bestu-pd").rstrip("/")


def _gateway_prefix_candidates() -> tuple[str, ...]:
    """统一网关前缀候选。

    飞牛网关把包名里的点号规范成连字符（top.bestu.pd → /app/top-bestu-pd），
    但不同版本/入口的写法可能有差异。这里把显式配置、按 TRIM_APPNAME 推导的
    连字符与点号写法都收进来，命中任意一个都能正确剥离前缀，避免 404。
    """
    cands = [GATEWAY_PREFIX]
    appname = (os.environ.get("TRIM_APPNAME") or "").strip()
    if appname:
        cands += [f"/app/{appname.replace('.', '-')}", f"/app/{appname}"]
    if DEPLOY == "fnos":
        cands += ["/app/top-bestu-pd", "/app/top.bestu.pd"]
    return tuple(dict.fromkeys(p.rstrip("/") for p in cands if p))


_GATEWAY_PREFIXES = _gateway_prefix_candidates()
try:
    SESSION_DAYS = max(1, int(os.environ.get("PINDou_SESSION_DAYS", "30") or 30))
except ValueError:
    SESSION_DAYS = 30
SESSION_TTL = SESSION_DAYS * 86400

_USERNAME_RE = re.compile(r"^[\w\-.@\u4e00-\u9fa5]{2,32}$")
MIN_PASSWORD = 6


# ---------- 数据库 ----------

def db_path():
    workspace.DATA_ROOT.mkdir(parents=True, exist_ok=True)
    return workspace.DATA_ROOT / "pindou.db"


@contextmanager
def _db():
    # busy_timeout 让并发写入等待锁释放而不是立刻抛 "database is locked"。
    # 飞牛启动脚本会并行拉起端口进程与网关进程，两者共享同一个 SQLite 文件。
    conn = sqlite3.connect(str(db_path()), timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _init_db_once() -> None:
    with _db() as c:
        # journal_mode 切换需要独占锁，两个进程同时切会互相冲突。
        # 先读当前模式：已经是 WAL 就跳过，避免无谓的独占锁申请。
        try:
            mode = c.execute("PRAGMA journal_mode").fetchone()[0]
        except Exception:  # noqa: BLE001
            mode = None
        if str(mode).lower() != "wal":
            try:
                c.execute("PRAGMA journal_mode=WAL")
            except sqlite3.OperationalError:
                # 另一个进程正在切换/占用：它完成后本库就是 WAL，忽略即可
                pass
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
              id            INTEGER PRIMARY KEY AUTOINCREMENT,
              source        TEXT NOT NULL CHECK(source IN ('local','fnos')),
              external_id   TEXT,
              username      TEXT NOT NULL,
              display_name  TEXT NOT NULL DEFAULT '',
              is_admin      INTEGER NOT NULL DEFAULT 0,
              password_hash TEXT,
              created_at    INTEGER NOT NULL,
              last_login_at INTEGER,
              UNIQUE(source, external_id),
              UNIQUE(source, username)
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS sessions (
              token_hash TEXT PRIMARY KEY,
              user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
              created_at INTEGER NOT NULL,
              expires_at INTEGER NOT NULL,
              user_agent TEXT DEFAULT '',
              ip         TEXT DEFAULT ''
            )
            """
        )
        c.execute("CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id)")


def init_db() -> None:
    """建表初始化。

    端口进程与网关进程并行启动时都会 import 本模块并调用 init_db；
    即便有 busy_timeout，极端情况下仍可能撞上锁。这里做有限重试，
    保证任一进程都不会因为初始化建表失败而直接退出（那正是 502 的根因）。
    """
    last_exc: Exception | None = None
    for attempt in range(10):
        try:
            _init_db_once()
            return
        except sqlite3.OperationalError as exc:
            last_exc = exc
            time.sleep(0.2 * (attempt + 1))
    # 重试仍失败：仅告警，不阻断进程启动。运行期 _db() 有 busy_timeout，
    # 表结构在任一进程成功后即存在，本进程后续请求仍可正常工作。
    print(f"[auth] 警告：init_db 未能完成（{last_exc}），将继续启动", flush=True)


init_db()


# ---------- 密码 ----------

def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    n, r, p = 16384, 8, 1
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32)
    return f"scrypt${n}${r}${p}${_b64(salt)}${_b64(dk)}"


def verify_password(password: str, stored: str | None) -> bool:
    if not stored:
        return False
    try:
        algo, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
        dk = hashlib.scrypt(
            password.encode("utf-8"), salt=salt,
            n=int(n), r=int(r), p=int(p), dklen=len(expected),
        )
        return hmac.compare_digest(dk, expected)
    except Exception:  # noqa: BLE001
        return False


# ---------- 用户 / 会话 ----------

def _user_dict(row) -> dict:
    return {
        "id": int(row["id"]),
        "username": row["username"],
        "display_name": row["display_name"] or row["username"],
        "is_admin": bool(row["is_admin"]),
        "source": row["source"],
    }


def _row_to_user(row) -> dict:
    return _user_dict(row)


def count_users() -> tuple[int, int]:
    """返回 (本地账号数, 全部账号数)。"""
    with _db() as c:
        n_local = c.execute("SELECT COUNT(*) FROM users WHERE source='local'").fetchone()[0]
        n_all = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    return int(n_local), int(n_all)


def create_session(user_id: int, user_agent: str = "", ip: str = "") -> str:
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    with _db() as c:
        c.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
        c.execute(
            "INSERT INTO sessions(token_hash, user_id, created_at, expires_at, user_agent, ip) "
            "VALUES(?,?,?,?,?,?)",
            (hashlib.sha256(token.encode()).hexdigest(), user_id, now, now + SESSION_TTL,
             (user_agent or "")[:200], (ip or "")[:64]),
        )
        c.execute("UPDATE users SET last_login_at=? WHERE id=?", (now, user_id))
    return token


def user_by_token(token: str | None) -> dict | None:
    if not token:
        return None
    th = hashlib.sha256(token.encode()).hexdigest()
    now = int(time.time())
    with _db() as c:
        row = c.execute(
            "SELECT u.*, s.expires_at AS sess_exp FROM sessions s JOIN users u ON u.id=s.user_id "
            "WHERE s.token_hash=?", (th,),
        ).fetchone()
        if not row:
            return None
        if int(row["sess_exp"]) < now:
            c.execute("DELETE FROM sessions WHERE token_hash=?", (th,))
            return None
        # 滑动续期：剩余不足一半时延长，避免用着用着被踢下线
        if int(row["sess_exp"]) - now < SESSION_TTL // 2:
            c.execute("UPDATE sessions SET expires_at=? WHERE token_hash=?", (now + SESSION_TTL, th))
        return _row_to_user(row)


def delete_session(token: str | None) -> None:
    if not token:
        return
    with _db() as c:
        c.execute("DELETE FROM sessions WHERE token_hash=?",
                  (hashlib.sha256(token.encode()).hexdigest(),))


def delete_user_sessions(user_id: int, keep_token: str | None = None) -> None:
    with _db() as c:
        if keep_token:
            c.execute("DELETE FROM sessions WHERE user_id=? AND token_hash<>?",
                      (user_id, hashlib.sha256(keep_token.encode()).hexdigest()))
        else:
            c.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))


def create_local_user(username: str, password: str, is_admin: bool = False) -> dict:
    username = (username or "").strip()
    if not _USERNAME_RE.match(username):
        raise ValueError("用户名需为 2-32 位，支持中英文、数字、下划线、短横线、点、@")
    if len(password or "") < MIN_PASSWORD:
        raise ValueError(f"密码至少 {MIN_PASSWORD} 位")
    now = int(time.time())
    with _db() as c:
        cur = c.execute(
            "INSERT INTO users(source, external_id, username, display_name, is_admin, password_hash, created_at) "
            "VALUES('local', NULL, ?, ?, ?, ?, ?)",
            (username, username, int(bool(is_admin)), hash_password(password), now),
        )
        row = c.execute("SELECT * FROM users WHERE id=?", (cur.lastrowid,)).fetchone()
    return _row_to_user(row)


def verify_local_user(username: str, password: str) -> dict | None:
    username = (username or "").strip()
    with _db() as c:
        row = c.execute("SELECT * FROM users WHERE source='local' AND username=?", (username,)).fetchone()
    if not row or not verify_password(password or "", row["password_hash"]):
        return None
    return _row_to_user(row)


def upsert_fnos_user(trim_uid: str, username: str, is_admin: bool) -> tuple[dict, bool]:
    """按 X-Trim-Userid 建号 / 更新资料；返回 (用户, 是否新建)。"""
    trim_uid = str(trim_uid).strip()
    base_name = (username or "").strip() or f"fnos_{trim_uid}"
    now = int(time.time())
    with _db() as c:
        row = c.execute(
            "SELECT * FROM users WHERE source='fnos' AND external_id=?", (trim_uid,),
        ).fetchone()
        if row:
            # 用户名可能被 fnOS 侧修改；若与别的账号冲突则保留原名，只更新显示名与管理员标记
            new_name = base_name
            clash = c.execute(
                "SELECT id FROM users WHERE source='fnos' AND username=? AND id<>?",
                (base_name, row["id"]),
            ).fetchone()
            if clash:
                new_name = row["username"]
            c.execute(
                "UPDATE users SET username=?, display_name=?, is_admin=? WHERE id=?",
                (new_name, base_name, int(bool(is_admin)), row["id"]),
            )
            row = c.execute("SELECT * FROM users WHERE id=?", (row["id"],)).fetchone()
            return _row_to_user(row), False
        name = base_name
        if c.execute("SELECT 1 FROM users WHERE source='fnos' AND username=?", (name,)).fetchone():
            name = f"{base_name}_{trim_uid}"
        cur = c.execute(
            "INSERT INTO users(source, external_id, username, display_name, is_admin, password_hash, created_at) "
            "VALUES('fnos', ?, ?, ?, ?, NULL, ?)",
            (trim_uid, name, base_name, int(bool(is_admin)), now),
        )
        row = c.execute("SELECT * FROM users WHERE id=?", (cur.lastrowid,)).fetchone()
    return _row_to_user(row), True


def set_password(user_id: int, new_password: str) -> None:
    if len(new_password or "") < MIN_PASSWORD:
        raise ValueError(f"密码至少 {MIN_PASSWORD} 位")
    with _db() as c:
        c.execute("UPDATE users SET password_hash=? WHERE id=? AND source='local'",
                  (hash_password(new_password), user_id))


# ---------- 飞牛网关身份 ----------

def gateway_identity(request: Request) -> dict | None:
    """只有飞牛直装 + 信任网关的进程（监听 Unix Socket）才读取用户头。"""
    if DEPLOY != "fnos" or not TRUST_GATEWAY:
        return None
    uid = (request.headers.get("x-trim-userid") or "").strip()
    if not uid:
        return None
    username = (request.headers.get("x-trim-username") or "").strip() or f"fnos_{uid}"
    is_admin = (request.headers.get("x-trim-isadmin") or "").strip().lower() == "true"
    return {"uid": uid, "username": username, "is_admin": is_admin}


# ---------- 中间件：前缀剥离 + 登录校验 ----------

_PUBLIC_EXACT = {"/health", "/login", "/favicon.ico", "/out/bench.html"}
_PUBLIC_PREFIX = ("/static/", "/api/auth/methods", "/api/auth/login",
                  "/api/auth/setup", "/api/auth/fnos")


def _is_public(path: str) -> bool:
    if path in _PUBLIC_EXACT:
        return True
    if path.startswith("/out/bench_") and path.endswith(".png"):
        return True
    for p in _PUBLIC_PREFIX:
        if path == p or path.startswith(p + "/") or (p.endswith("/") and path.startswith(p)):
            return True
    return False


def _parse_cookie(scope, name: str) -> str | None:
    raw = ""
    for k, v in scope.get("headers") or []:
        if k.lower() == b"cookie":
            raw = v.decode("latin-1")
            break
    if not raw:
        return None
    for part in raw.split(";"):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        if k.strip() == name:
            return v.strip()
    return None


class AuthMiddleware:
    """最外层 ASGI 中间件：先剥统一网关前缀，再做会话校验。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path") or "/"
        prefix = ""
        for cand in _GATEWAY_PREFIXES:
            if path == cand or path.startswith(cand + "/"):
                prefix = cand
                path = path[len(cand):] or "/"
                break
        if not prefix:
            # 网关进程把重任务转发到端口进程时，前缀已在网关层从 path 剥离，
            # 由内部头 X-Pindou-Base-Path 透传原始前缀；否则端口进程生成的
            # 预览/导出 URL 会缺少 /app/xxx 前缀，浏览器在网关路径下取不到图。
            for hk, hv in (scope.get("headers") or []):
                if hk.lower() == b"x-pindou-base-path":
                    hp = hv.decode("latin-1").strip().rstrip("/")
                    if hp.startswith("/app/"):
                        prefix = hp
                    break

        scope = dict(scope)
        scope["path"] = path
        scope["raw_path"] = path.encode("utf-8")
        # 注意：不要再设 scope["root_path"]。前缀已从 path 剥掉，若同时设 root_path，
        # Starlette 1.x 的 Mount（/static 静态目录）会按 root_path 再算一次路由而 404。
        # 需要前缀的地方（跳转地址、接口返回的图片 URL）统一走 workspace.base_path()。

        tok_base = workspace.set_base_path(prefix)
        tok_user = None
        try:
            if AUTH_MODE == "none":
                if path == "/login":
                    resp = RedirectResponse(prefix + "/", status_code=302)
                    await resp(scope, receive, send)
                    return
                await self.app(scope, receive, send)
                return

            token = _parse_cookie(scope, COOKIE_NAME)
            user = user_by_token(token)
            if user is not None:
                tok_user = workspace.set_user(user["id"])
                scope.setdefault("state", {})
                scope["state"]["user"] = user

            if path == "/login":
                if user is not None:
                    resp = RedirectResponse(prefix + "/", status_code=302)
                    await resp(scope, receive, send)
                    return
                await self.app(scope, receive, send)
                return

            if _is_public(path):
                await self.app(scope, receive, send)
                return

            if user is None:
                if path.startswith("/api/") or path.startswith("/out/"):
                    resp = JSONResponse(
                        {"error": "未登录", "login": prefix + "/login", "detail": "未登录"},
                        status_code=401,
                    )
                else:
                    target = prefix + "/login"
                    if path not in ("/", ""):
                        nxt = prefix + path
                        target += "?next=" + quote(nxt, safe="/")
                    resp = RedirectResponse(target, status_code=302)
                await resp(scope, receive, send)
                return

            await self.app(scope, receive, send)
        finally:
            if tok_user is not None:
                workspace.reset_user(tok_user)
            workspace.reset_base_path(tok_base)


# ---------- 接口 ----------

router = APIRouter()

_fails: dict[str, list[float]] = {}
_MAX_FAILS = 10
_FAIL_WINDOW = 600.0


def _client_ip(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else ""


def _is_loopback(request: Request) -> bool:
    host = (request.client.host if request.client else "") or ""
    return host in ("127.0.0.1", "::1", "localhost", "testclient")


def _setup_allowed(request: Request) -> bool:
    """是否允许创建首个本地管理员。

    - Docker / 云端 / 本地部署：首次访问即可创建（标准首次运行引导）。
    - 飞牛直装（fnos）：NAS 本身已有用户体系，局域网直连不携带飞牛身份，
      因此禁止匿名创建管理员，避免被同网段的人抢先注册 admin；
      只允许从 NAS 本机回环（端口进程）应急创建，或经飞牛桌面入口
      由「飞牛管理员」创建本地管理员；普通飞牛用户直接一键登录即可
      （首次登录会自动创建对应的飞牛账号）。
    """
    n_local, _n_all = count_users()
    if n_local > 0:
        return False
    if DEPLOY != "fnos":
        return True
    if TRUST_GATEWAY:
        ident = gateway_identity(request)
        return bool(ident and ident.get("is_admin"))
    return _is_loopback(request)


def _set_cookie(resp: Response, token: str, request: Request) -> None:
    secure = (
        request.url.scheme == "https"
        or (request.headers.get("x-forwarded-proto") or "").lower() == "https"
    )
    resp.set_cookie(
        COOKIE_NAME, token, max_age=SESSION_TTL, httponly=True,
        samesite="lax", path="/", secure=secure,
    )


def _login_response(user: dict, request: Request) -> JSONResponse:
    token = create_session(user["id"], request.headers.get("user-agent", ""), _client_ip(request))
    resp = JSONResponse({"ok": True, "user": user})
    _set_cookie(resp, token, request)
    return resp


@router.get("/api/auth/methods")
def auth_methods(request: Request):
    n_local, n_all = count_users()
    ident = gateway_identity(request)
    return {
        "mode": AUTH_MODE,
        "deploy": DEPLOY,
        "needs_setup": _setup_allowed(request),
        "has_local": n_local > 0,
        "has_users": n_all > 0,
        "min_password": MIN_PASSWORD,
        "gateway": {
            "enabled": DEPLOY == "fnos",
            "available": bool(ident),
            "username": ident["username"] if ident else None,
            "is_admin": bool(ident and ident["is_admin"]),
        },
    }


@router.get("/api/auth/me")
def auth_me(request: Request):
    user = getattr(request.state, "user", None)
    if not user:
        return JSONResponse({"error": "未登录", "detail": "未登录"}, status_code=401)
    return {"user": user}


@router.post("/api/auth/fnos")
def auth_fnos(request: Request):
    """飞牛统一网关一键登录：网关已校验 NAS 登录态并转发用户头，这里建号并签发会话。"""
    ident = gateway_identity(request)
    if not ident:
        return JSONResponse(
            {"error": "未检测到飞牛登录信息，请从飞牛桌面入口打开，或使用本地账号登录"},
            status_code=400,
        )
    _n_local, n_all = count_users()
    first = n_all == 0
    user, _created = upsert_fnos_user(ident["uid"], ident["username"], ident["is_admin"])
    if first:
        try:
            workspace.migrate_legacy(user["id"])
        except OSError:
            pass
    return _login_response(user, request)


@router.post("/api/auth/setup")
def auth_setup(payload: dict, request: Request):
    """首次运行：创建首个本地管理员账号并直接登录。"""
    n_local, n_all = count_users()
    if n_local > 0:
        return JSONResponse({"error": "已完成初始化，请直接登录"}, status_code=400)
    if not _setup_allowed(request):
        if DEPLOY == "fnos":
            if TRUST_GATEWAY:
                msg = "仅飞牛管理员可以创建首个本地管理员；普通飞牛用户请直接使用飞牛账号一键登录（首次登录会自动创建账号）"
            else:
                msg = "飞牛直装版请从飞牛桌面入口使用飞牛账号一键登录；局域网直连不支持创建管理员"
        else:
            msg = "当前部署不允许创建管理员"
        return JSONResponse({"error": msg}, status_code=403)
    username = str(payload.get("username") or "").strip()
    password = str(payload.get("password") or "")
    first = n_all == 0
    try:
        user = create_local_user(username, password, is_admin=True)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except sqlite3.IntegrityError:
        return JSONResponse({"error": "用户名已存在"}, status_code=400)
    if first:
        try:
            workspace.migrate_legacy(user["id"])
        except OSError:
            pass
    return _login_response(user, request)


@router.post("/api/auth/login")
def auth_login(payload: dict, request: Request):
    username = str(payload.get("username") or "").strip()
    password = str(payload.get("password") or "")
    key = f"{_client_ip(request)}|{username.lower()}"
    now = time.time()
    recent = [t for t in _fails.get(key, []) if now - t < _FAIL_WINDOW]
    if len(recent) >= _MAX_FAILS:
        _fails[key] = recent
        return JSONResponse({"error": "尝试次数过多，请 10 分钟后再试"}, status_code=429)
    user = verify_local_user(username, password)
    if not user:
        recent.append(now)
        _fails[key] = recent
        return JSONResponse({"error": "用户名或密码错误"}, status_code=401)
    _fails.pop(key, None)
    return _login_response(user, request)


@router.post("/api/auth/logout")
def auth_logout(request: Request):
    token = _parse_cookie(request.scope, COOKIE_NAME)
    delete_session(token)
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE_NAME, path="/")
    return resp


@router.post("/api/auth/password")
def auth_password(payload: dict, request: Request):
    user = getattr(request.state, "user", None)
    if not user:
        return JSONResponse({"error": "未登录"}, status_code=401)
    if user.get("source") != "local":
        return JSONResponse({"error": "飞牛账号请在飞牛系统中修改密码"}, status_code=400)
    old = str(payload.get("old") or "")
    new = str(payload.get("new") or "")
    if not verify_local_user(user["username"], old):
        return JSONResponse({"error": "原密码不正确"}, status_code=400)
    try:
        set_password(user["id"], new)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    token = _parse_cookie(request.scope, COOKIE_NAME)
    delete_user_sessions(user["id"], keep_token=token)
    return {"ok": True}
