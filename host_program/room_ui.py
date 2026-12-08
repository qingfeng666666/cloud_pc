"""Proxy the original 8800 player UI over the authorized management channel."""
import base64
import http.client
import json
import re
from urllib.parse import parse_qsl, urlencode, urlsplit

ROOM_PORT = 8800
MANAGER_PORT = 8817
BROWSER_TOKEN = "cloudpc-room-player"
ASSETS = {
    "/": ("text/html; charset=utf-8", "GET"),
    "/web/app.js": ("text/javascript; charset=utf-8", "GET"),
    "/web/style.css": ("text/css; charset=utf-8", "GET"),
}
ROOM_ROUTES = {
    "GET": r"/api/room/v2/(?:rooms|threads|history|deliveries|threads/[\w.:%-]+/members)",
    "POST": (r"/(?:api/room/v2/(?:submit|consumer/(?:lease|release)|inbox/(?:claim|ack)|"
             r"threads/[\w.:%-]+/members)|console/(?:create-thread|delete-thread|remove-member|cleanup))"),
}
MANAGER_ROUTES = {
    "GET": r"/manager/v1/(?:settings|adapters|sessions|runtime-configs|operations/[\w.:%-]+)",
    "POST": r"/manager/v1/adapters(?:/[\w.:%-]+/(?:start|stop))?",
    "PUT": r"/manager/v1/settings",
}
MAX_RESPONSE = 1024 * 1024
MOBILE_CSS = """
.cloudpc-room-menu { display: none; }
@media (max-width: 760px) {
  .cloudpc-room-menu { display: block; flex-shrink: 0; }
  .top { gap: 6px; padding: 0 6px; }
  .top .brand span { display: none; }
  .topcontrols input { max-width: 44px; }
  .room { height: calc(100dvh - 52px); padding: 6px; }
  .room .side.cloudpc-open { display: flex; position: fixed; inset: 52px auto 0 0;
    width: min(290px, 90vw); z-index: 50; box-shadow: 10px 0 24px #0008; overflow: auto; }
  .chatbar, .roombar { flex-wrap: wrap; gap: 6px; }
  .chatbar #sendTarget { width: 100%; }
  .inputwrap { min-width: 100px; }
  .msg { max-width: 92%; }
}
"""
APP_HEADER = """const fetch = (input, options) => {
  if (typeof input !== 'string' || !input.startsWith('/') || input.startsWith('//')) {
    return Promise.resolve(new Response('{}', {status: 404}));
  }
  return window.fetch(new URL(input.slice(1), window.location.href), options);
};
const cloudpcMenu = document.querySelector('.cloudpc-room-menu');
const cloudpcSidebar = document.querySelector('.side');
function cloudpcShowSidebar(show) {
  cloudpcSidebar.classList.toggle('cloudpc-open', show);
  cloudpcMenu.setAttribute('aria-expanded', String(show));
}
cloudpcMenu?.addEventListener('click', () => cloudpcShowSidebar(!cloudpcSidebar.classList.contains('cloudpc-open')));
document.getElementById('threads')?.addEventListener('click', event => {
  if (event.target.closest('.item')) cloudpcShowSidebar(false);
});
"""


class PlayerSessionUnavailable(Exception):
    pass


class ResponseTooLarge(Exception):
    pass


def upstream(port, method, target, payload=None, headers=None):
    with_response = http.client.HTTPConnection("127.0.0.1", port, timeout=8)
    try:
        with_response.request(method, target, payload, headers or {})
        with with_response.getresponse() as response:
            data = response.read(MAX_RESPONSE + 1)
            if len(data) > MAX_RESPONSE:
                raise ResponseTooLarge
            return response.status, data
    finally:
        with_response.close()


def error(status, message):
    return reply(status, json.dumps({"error": message}, ensure_ascii=False).encode())


def reply(status, data, mime="application/json; charset=utf-8"):
    return {"ok": True, "status": status, "mime": mime,
            "data_b64": base64.b64encode(data).decode("ascii")}


def player_token():
    # This is a host-generated localhost request after management authorization.
    # Fetch metadata comes from the bridge, never from the remote browser.
    status, raw = upstream(ROOM_PORT, "GET", "/web/session", headers={"Sec-Fetch-Site": "same-origin"})
    if status != 200:
        raise PlayerSessionUnavailable
    session = json.loads(raw)
    token = session.get("token")
    if not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,512}", token):
        raise ValueError("8800 玩家会话不可用")
    return token


def read_history(target, headers):
    parsed = urlsplit(target)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    try:
        limit = min(200, max(1, int(query.get("limit", "50"))))
    except ValueError:
        limit = 50
    while True:
        page = parsed._replace(query=urlencode({**query, "limit": limit})).geturl()
        try:
            return upstream(ROOM_PORT, "GET", page, None, headers)
        except ResponseTooLarge:
            if limit == 1:
                raise
            limit = max(1, limit // 2)


def request(body):
    method, target = body.get("method"), body.get("target")
    if method not in ("GET", "POST", "PUT") or not isinstance(target, str) or len(target) > 4096:
        return error(400, "8800 请求无效")
    if not target.startswith("/") or target.startswith("//") or not re.fullmatch(r"[!-~]+", target):
        return error(400, "8800 路径无效")
    parsed = urlsplit(target)
    if parsed.scheme or parsed.netloc or parsed.fragment:
        return error(400, "8800 路径无效")
    path = parsed.path
    try:
        if path in ASSETS and method == ASSETS[path][1]:
            status, data = upstream(ROOM_PORT, method, target)
            if status != 200:
                return error(502, "8800 页面资源不可用")
            if path == "/":
                data = data.replace(b'="/web/', b'="web/')
                button = ('<button type="button" class="ghost cloudpc-room-menu" '
                          'aria-expanded="false">会话</button>').encode()
                data = data.replace(b'<header class="top">', b'<header class="top">' + button, 1)
            elif path == "/web/app.js":
                data = (APP_HEADER.encode() + data
                        .replace(b"http://127.0.0.1:8817/manager/v1", b"/manager/v1")
                        .replace(b"force: true", b"force: false"))
            elif path == "/web/style.css":
                data += MOBILE_CSS.encode()
            return reply(status, data, ASSETS[path][0])
        if path == "/web/session" and method == "GET":
            player_token()
            return reply(200, json.dumps({"participant_id": "player", "token": BROWSER_TOKEN}).encode())
        routes = MANAGER_ROUTES if path.startswith("/manager/v1/") else ROOM_ROUTES
        if not re.fullmatch(routes.get(method, r"(?!)"), path, flags=re.ASCII):
            return error(404, "8800 页面接口未找到")
        if body.get("authorization") != "Bearer " + BROWSER_TOKEN:
            return error(401, "8800 页面会话无效")
        headers = {"Authorization": "Bearer " + player_token()}
        if routes is ROOM_ROUTES:
            consumer, epoch = body.get("consumer_id"), body.get("consumer_epoch")
            if isinstance(consumer, str) and re.fullmatch(r"[\w.:-]{1,160}", consumer, flags=re.ASCII):
                headers["X-Consumer-Id"] = consumer
            if isinstance(epoch, str) and re.fullmatch(r"[0-9]{1,20}", epoch):
                headers["X-Consumer-Epoch"] = epoch
        payload = None
        if method != "GET":
            raw = body.get("body", "")
            if not isinstance(raw, str) or len(raw.encode("utf-8")) > 24 * 1024:
                return error(413, "8800 请求过大")
            payload = raw.encode("utf-8")
            headers["Content-Type"] = "application/json"
        port = MANAGER_PORT if routes is MANAGER_ROUTES else ROOM_PORT
        if method == "GET" and path == "/api/room/v2/history":
            status, data = read_history(target, headers)
        else:
            status, data = upstream(port, method, target, payload, headers)
        if 300 <= status < 400:
            return error(502, "8800 接口返回了无法转发的响应")
        return reply(status, data)
    except PlayerSessionUnavailable:
        return error(502, "8800 玩家会话初始化失败，请检查主机上的玩家凭据")
    except ResponseTooLarge:
        return error(413, "8800 单次响应超过管理通道上限")
    except ConnectionRefusedError:
        return error(503, "主机上的 8800 页面服务或模型管理服务尚未启动")
    except TimeoutError:
        return error(504, "主机等待 8800 响应超时")
    except (OSError, http.client.HTTPException, ValueError):
        return error(502, "主机未能读取 8800 的有效响应")
