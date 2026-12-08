"""Serve the 18890 personal-assistant page on loopback for a management UI on a slave."""
import base64
import json
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ASSISTANT_UI_PATH = "/api/management/assistant-ui"
MAX_BODY = 24 * 1024


class AssistantBrowser:
    """Loopback page bridge for a management UI that cannot reach the host's 18890."""

    def __init__(self, client):
        self.client = client
        self.lock = threading.Lock()
        self.closed = False

    def open(self):
        with self.lock:
            if self.closed:
                return False
            if not hasattr(self, "server"):
                self.start()
            # The management channel is request/response; the page must poll
            # instead of opening SSE.
            url = self.origin + self.prefix + "?transport=poll"
        return webbrowser.open(url)

    def start(self):
        bridge = self
        client = self.client
        self.prefix = "/" + secrets.token_urlsafe(24) + "/"

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def proxy(self):
                self.connection.settimeout(12)
                site = self.headers.get("Sec-Fetch-Site")
                top_navigation = self.command == "GET" and (
                    self.path == bridge.prefix or self.path.startswith(bridge.prefix + "?"))
                if (self.headers.get("Host") != bridge.origin.removeprefix("http://")
                        or self.headers.get("Origin", bridge.origin) != bridge.origin
                        or (site not in (None, "none", "same-origin") and not top_navigation)
                        or not self.path.startswith(bridge.prefix)
                        or self.headers.get("Transfer-Encoding")):
                    return self.send_error(403)
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 <= length <= MAX_BODY:
                        return self.send_error(413)
                    raw = self.rfile.read(length)
                    if len(raw) != length:
                        return self.send_error(400)
                    result = client.request(ASSISTANT_UI_PATH, {
                        "method": self.command, "target": self.path[len(bridge.prefix) - 1:],
                        "body": raw.decode(),
                        "authorization": self.headers.get("Authorization", ""),
                        "consumer_id": self.headers.get("X-Consumer-Id", ""),
                        "consumer_epoch": self.headers.get("X-Consumer-Epoch", ""),
                    })
                    if not result.get("ok"):
                        status, mime = 503, "application/json; charset=utf-8"
                        data = json.dumps({"error": result.get("error", "管理界面未连接主机")},
                                          ensure_ascii=False).encode()
                    else:
                        status, mime = result["status"], result["mime"]
                        data = base64.b64decode(result["data_b64"], validate=True)
                except Exception:
                    status, mime = 502, "application/json; charset=utf-8"
                    data = '{"error":"个人助手请求失败，请确认云电脑主机和本机管理连接"}'.encode()
                if top_navigation and status != 200:
                    mime = "text/plain; charset=utf-8"
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", mime)
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Referrer-Policy", "no-referrer")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("X-Frame-Options", "DENY")
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

            do_GET = do_POST = proxy

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.1},
                         daemon=True, name="assistant-ui-loopback").start()

    def close(self):
        with self.lock:
            self.closed = True
            if hasattr(self, "server"):
                self.server.shutdown()
                self.server.server_close()
                del self.server
