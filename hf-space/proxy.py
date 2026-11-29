import http.client
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = os.environ.get("OLLAMA_PROXY_TOKEN", "")
UPSTREAM_HOST = "127.0.0.1"
UPSTREAM_PORT = int(os.environ.get("UPSTREAM_PORT", "11434"))
PORT = int(os.environ.get("PORT", "7860"))

if not TOKEN:
    print("[fatal] 缺少 OLLAMA_PROXY_TOKEN 环境变量（在 HF Space Secrets 中设置）", file=sys.stderr)
    sys.exit(1)


class Proxy(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, fmt, *args):
        sys.stdout.write("[proxy] " + fmt % args + "\n")

    def _authorized(self) -> bool:
        return self.headers.get("Authorization", "") == f"Bearer {TOKEN}"

    def _deny(self):
        body = json.dumps({"error": "unauthorized"}).encode()
        self.send_response(401)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _forward(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        body = self.rfile.read(length) if length else None
        conn = http.client.HTTPConnection(UPSTREAM_HOST, UPSTREAM_PORT, timeout=600)
        try:
            headers = {"Content-Type": self.headers.get("Content-Type", "application/json")}
            conn.request(self.command, self.path, body=body, headers=headers)
            resp = conn.getresponse()
            self.send_response(resp.status)
            ctype = resp.getheader("Content-Type", "application/json")
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            while True:
                chunk = resp.read(4096)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except Exception as exc:
            try:
                err = json.dumps({"error": f"upstream: {exc}"}).encode()
                self.send_response(502)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(err)))
                self.end_headers()
                self.wfile.write(err)
            except Exception:
                pass
        finally:
            conn.close()

    def do_GET(self):
        if self.path == "/":
            body = json.dumps({"ok": True, "service": "keyan-ollama-proxy"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if not self._authorized():
            self._deny()
            return
        self._forward()

    def do_POST(self):
        if not self._authorized():
            self._deny()
            return
        self._forward()


if __name__ == "__main__":
    print(f"[proxy] listening on 0.0.0.0:{PORT} -> {UPSTREAM_HOST}:{UPSTREAM_PORT}")
    ThreadingHTTPServer(("0.0.0.0", PORT), Proxy).serve_forever()