"""CloudBase 云端 AI 客户端（拼豆项目专用）。

设计要点
--------
* 免费额度规则：小程序成长计划赠送的 10 亿 Token / 10 万张生图，
  **仅认「云开发服务端 SDK 调用」**（云函数 / 云托管内用 @cloudbase/node-sdk）。
  直接 HTTP 调 AI 接口不抵扣免费包。因此本项目把 AI 调用统一封装到
  Event 云函数 `ai-hunyuan`（内部用 Node SDK），本模块只负责「调用该云函数」。
* 鉴权：CloudRun 容器由平台自动注入临时凭证
  （TENCENTCLOUD_SECRETID / SECRETKEY / SESSIONTOKEN）。
  这里用标准 TC3-HMAC-SHA256 签名调 SCF InvokeFunction，无需落地任何密钥。
* 无凭证时（本地开发）返回 available=False，由调用方给出清晰提示。
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import hmac
import json
import os
import time
from typing import Any

try:                      # requests 只在真正发起调用时才需要
    import requests
except Exception:         # noqa: BLE001  —— 本地开发环境可能没装
    requests = None

SCF_HOST = "scf.tencentcloudapi.com"
SCF_ENDPOINT = "https://" + SCF_HOST
SCF_VERSION = "2018-04-16"
FUNCTION_NAME = os.environ.get("AI_FUNCTION_NAME", "ai-hunyuan")
REGION = os.environ.get("TENCENTCLOUD_REGION") or os.environ.get("TCB_REGION") or "ap-shanghai"
ENV_ID = os.environ.get("TCB_ENV") or ""


def _credential() -> tuple[str, str, str]:
    """读取容器注入的临时凭证（多候选变量名容错）。返回 (id, key, token)。"""
    sid = (
        os.environ.get("TENCENTCLOUD_SECRETID")
        or os.environ.get("TENCENTCLOUD_SECRET_ID")
        or ""
    )
    skey = (
        os.environ.get("TENCENTCLOUD_SECRETKEY")
        or os.environ.get("TENCENTCLOUD_SECRET_KEY")
        or ""
    )
    token = (
        os.environ.get("TENCENTCLOUD_SESSIONTOKEN")
        or os.environ.get("TENCENTCLOUD_TOKEN")
        or ""
    )
    return sid, skey, token


def _api_key() -> str:
    """云端 AI 鉴权：优先用注入的 CloudBase API Key。"""
    return os.environ.get("CLOUDBASE_APIKEY") or os.environ.get("CB_API_KEY") or ""


def available() -> bool:
    """是否具备云端 AI 调用条件（注入了 API Key 或临时凭证）。"""
    sid, skey, _ = _credential()
    return bool(_api_key() or (sid and skey))


def _tc3_headers(payload: str, action: str) -> dict[str, str]:
    """构造腾讯云 3.0 签名请求头。"""
    sid, skey, token = _credential()
    ts = int(time.time())
    date = _dt.datetime.utcfromtimestamp(ts).strftime("%Y-%m-%d")
    service = "scf"

    canonical_headers = f"content-type:application/json; charset=utf-8\nhost:{SCF_HOST}\n"
    signed_headers = "content-type;host"
    payload_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    canonical_request = "\n".join(
        ["POST", "/", "", canonical_headers, signed_headers, payload_hash]
    )
    scope = f"{date}/{service}/tc3_request"
    string_to_sign = "\n".join(
        [
            "TC3-HMAC-SHA256",
            str(ts),
            scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    sec_date = hmac.new(("TC3" + skey).encode(), date.encode(), hashlib.sha256).digest()
    sec_svc = hmac.new(sec_date, service.encode(), hashlib.sha256).digest()
    sec_sign = hmac.new(sec_svc, b"tc3_request", hashlib.sha256).digest()
    signature = hmac.new(sec_sign, string_to_sign.encode(), hashlib.sha256).hexdigest()

    headers = {
        "Authorization": (
            f"TC3-HMAC-SHA256 Credential={sid}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        ),
        "Content-Type": "application/json; charset=utf-8",
        "Host": SCF_HOST,
        "X-TC-Action": action,
        "X-TC-Timestamp": str(ts),
        "X-TC-Version": SCF_VERSION,
        "X-TC-Region": REGION,
    }
    if token:
        headers["X-TC-Token"] = token
    return headers


def invoke(event: dict[str, Any], timeout: int = 360) -> dict[str, Any]:
    """调用 ai-hunyuan 云函数，返回其 JSON 结果。失败抛 ValueError。

    路径 1（默认）：CloudBase HTTP API `POST /v1/functions/{name}`，
      用注入的 CLOUDBASE_APIKEY 作 Bearer token（容器型云托管不注入临时密钥）。
    路径 2（备用）：腾讯云 SCF InvokeFunction + TC3 签名（云函数环境注入临时密钥时）。
    """
    api_key = _api_key()
    if api_key:
        url = f"https://{ENV_ID}.api.tcloudbasegateway.com/v1/functions/{FUNCTION_NAME}"
        try:
            resp = requests.post(
                url,
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                data=json.dumps(event, ensure_ascii=False).encode("utf-8"),
                timeout=timeout,
            )
        except Exception as exc:      # noqa: BLE001
            raise ValueError(f"云端 AI 网络错误: {exc}") from exc
        if resp.status_code != 200:
            raise ValueError(f"云端 AI 网关返回 {resp.status_code}: {resp.text[:300]}")
        try:
            return resp.json()
        except ValueError:
            raise ValueError(f"云端 AI 返回非 JSON: {resp.text[:200]}")

    # 备用路径：SCF InvokeFunction
    sid, skey, _ = _credential()
    if not (sid and skey):
        raise ValueError(
            "云端 AI 未就绪：容器未注入 CLOUDBASE_APIKEY 或 TENCENTCLOUD_* 凭证"
        )
    client_context = json.dumps(event, ensure_ascii=False)
    body = json.dumps(
        {"FunctionName": FUNCTION_NAME, "ClientContext": client_context},
        ensure_ascii=False,
    )
    try:
        resp = requests.post(
            SCF_ENDPOINT, headers=_tc3_headers(body, "InvokeFunction"),
            data=body.encode("utf-8"), timeout=timeout,
        )
    except Exception as exc:      # noqa: BLE001
        raise ValueError(f"云端 AI 网络错误: {exc}") from exc

    try:
        outer = resp.json()
    except ValueError:
        raise ValueError(f"云端 AI 返回非 JSON（HTTP {resp.status_code}）: {resp.text[:200]}")

    err = outer.get("Response", {}).get("Error")
    if err:
        raise ValueError(f"云端 AI 调用失败: {err.get('Code')} {err.get('Message')}")

    ret_msg = outer.get("Response", {}).get("Result", {}).get("RetMsg", "")
    if not ret_msg:
        raise ValueError("云端 AI 返回空结果")
    try:
        return json.loads(ret_msg)
    except ValueError:
        raise ValueError(f"云端 AI 返回格式异常: {ret_msg[:200]}")


def chat(prompt: str, model: str | None = None) -> dict[str, Any]:
    """文本生成（走 hy4 等免费包覆盖模型）。"""
    return invoke({"action": "chat", "prompt": prompt, "model": model})


def redraw_image(image_b64: str, prompt: str, model: str | None = None) -> dict[str, Any]:
    """图生图重绘（走 hy-image-v3.5-preview，抵扣赠送生图额度）。"""
    return invoke(
        {"action": "redraw", "image_b64": image_b64, "prompt": prompt, "model": model}
    )
