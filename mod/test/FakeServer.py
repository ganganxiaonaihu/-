"""假插件服务器：给 build.ps1 -Test 做离线冒烟，不依赖 KiraAI。"""

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 18766

STATE = {"ingest": [], "polls": 0, "state": None, "voice": 0}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/v1/ping", "/v1/health"):
            return self._json({"ok": True, "protocol": 1, "plugin": "fake"})
        if path == "/v1/poll":
            STATE["polls"] += 1
            messages = []
            if STATE["polls"] == 1:
                messages.append({
                    "id": 1, "text": "你好呀", "style": "kira",
                    "player": "", "ts": 0.0, "tts": False,
                })
            return self._json({"ok": True, "cursor": 1, "messages": messages})
        if path == "/v1/debug":
            return self._json(STATE)
        return self._json({"ok": False, "err": "not found"}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        body = self.rfile.read(length)
        path = self.path.split("?", 1)[0]
        if path == "/v1/ingest":
            try:
                STATE["ingest"].append(json.loads(body.decode("utf-8")))
            except Exception:
                return self._json({"ok": False, "err": "bad json"}, 400)
            return self._json({"ok": True}, 202)
        if path == "/v1/state":
            try:
                STATE["state"] = json.loads(body.decode("utf-8"))
            except Exception:
                STATE["state"] = None
            return self._json({"ok": True, "state": STATE["state"]})
        if path == "/v1/voice":
            if not body.startswith(b"RIFF"):
                return self._json({"ok": False, "err": "not a wav"}, 400)
            STATE["voice"] += 1
            return self._json({"ok": True, "text": "假识别"})
        return self._json({"ok": False, "err": "not found"}, 404)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"fake plugin listening on 127.0.0.1:{PORT}", flush=True)
    server.serve_forever()
