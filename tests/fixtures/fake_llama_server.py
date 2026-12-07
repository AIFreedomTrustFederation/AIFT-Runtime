"""TEST FIXTURE ONLY: a stand-in for llama.cpp's llama-server (no model, no inference).

Speaks the subset of the llama-server HTTP API the Aetherion bootstrap uses: /health, /v1/models,
/props, /v1/chat/completions (stream and non-stream, with llama.cpp-style ``timings``), and the
``--api-key-file`` bearer check. Started through fake-llama-server-launcher.c so that
/proc/<pid>/exe is the recorded binary, exactly like the real native server.
"""
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def opt(name, default=None):
    argv = sys.argv[1:]
    return argv[argv.index(name) + 1] if name in argv else default


PORT = int(opt("--port", "18080"))
CTX = int(opt("--ctx-size", "2048"))
KEY = open(opt("--api-key-file")).read().strip()


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def authed(self):
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            self.send(401, {"error": {"code": 401, "message": "Invalid API Key", "type": "authentication_error"}})
            return False
        return True

    def do_GET(self):
        if self.path == "/health":
            return self.send(200, {"status": "ok"})
        if not self.authed():
            return
        if self.path == "/v1/models":
            return self.send(200, {"object": "list", "data": [{"id": "aetherion", "object": "model"}]})
        if self.path == "/props":
            return self.send(200, {"default_generation_settings": {"n_ctx": CTX}, "total_slots": 1})
        self.send(404, {"error": {"code": 404, "message": "not found"}})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
        if not self.authed():
            return
        if self.path != "/v1/chat/completions":
            return self.send(404, {"error": {"code": 404, "message": "not found"}})
        last = str((body.get("messages") or [{}])[-1].get("content", ""))
        n = int(body.get("max_tokens") or 16)
        slow = last.startswith("Count") or "long" in last.lower()  # long replies stream slowly (Stop tests)
        words = [f" {i}" for i in range(1, n + 1)] if slow else \
            [w for w in " Fake reply from the test fixture .".split(" ") if w][:max(1, n)]
        timings = {"prompt_n": len(last.split()) + 8, "prompt_per_second": 120.0,
                   "predicted_n": len(words), "predicted_per_second": 25.0}
        if not body.get("stream"):
            return self.send(200, {"choices": [{"message": {"role": "assistant", "content": " ".join(words)}}],
                                   "usage": {"completion_tokens": len(words)}, "timings": timings})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            for w in words:
                chunk = {"choices": [{"delta": {"content": w + " "}}]}
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                self.wfile.flush()
                time.sleep(0.05 if slow else 0.01)
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        self.close_connection = True


ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
