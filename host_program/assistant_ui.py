"""Proxy the 18890 personal-assistant page over the authorized management channel.

The Android management WebView talks to a local loopback adapter that forwards
one buffered request/response at a time. The assistant page therefore uses the
long-poll endpoint (``/api/events/poll``) instead of SSE; everything else is a
plain HTTP exchange to the host-local 18890 service.
"""
import base64
import http.client
import json
import re
from urllib.parse import urlsplit

ASSISTANT_PORT = 18890
MAX_RESPONSE = 1024 * 1024
MAX_REQUEST = 24 * 1024
ROUTES = {
    "GET": r"/(?:|index\.html|api/(?:session|sessions|model|health|events/poll))",
    "POST": r"/api/(?:session/new|sessions|message|cancel|model)",
}


def reply(status, data, mime="application/json; charset=utf-8"):
    return {"ok": True, "status": status, "mime": mime,
            "data_b64": base64.b64encode(data).decode("ascii")}


def error(status, message):
    return reply(status, json.dumps({"error": message}, ensure_ascii=False).encode())


def request(body):
    method, target = body.get("method"), body.get("target")
    if method not in ("GET", "POST") or not isinstance(target, str) or len(target) > 4096:
        return error(400, "个人助手请求无效")
    if not target.startswith("/") or target.startswith("//") or not re.fullmatch(r"[!-~]+", target):
        return error(400, "个人助手路径无效")
    parsed = urlsplit(target)
    if parsed.scheme or parsed.netloc or parsed.fragment:
        return error(400, "个人助手路径无效")
    if not re.fullmatch(ROUTES.get(method, r"(?!)"), parsed.path, flags=re.ASCII):
        return error(404, "个人助手路径未找到")
    payload = None
    if method == "POST":
        raw = body.get("body", "")
        if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_REQUEST:
            return error(413, "个人助手请求过大")
        payload = raw.encode("utf-8")
    timeout = 15 if parsed.path == "/api/events/poll" else 8
    connection = http.client.HTTPConnection("127.0.0.1", ASSISTANT_PORT, timeout=timeout)
    try:
        headers = {"Content-Type": "application/json"} if payload is not None else {}
        connection.request(method, target, payload, headers)
        with connection.getresponse() as response:
            data = response.read(MAX_RESPONSE + 1)
            if len(data) > MAX_RESPONSE:
                return error(413, "个人助手响应过大")
            mime = response.getheader("Content-Type") or "application/json; charset=utf-8"
            return reply(response.status, data, mime)
    except ConnectionRefusedError:
        return error(503, "个人助手未启动，请先在主机运行 18890")
    except TimeoutError:
        return error(504, "个人助手响应超时")
    except (OSError, http.client.HTTPException):
        return error(502, "个人助手请求失败")
    finally:
        connection.close()
