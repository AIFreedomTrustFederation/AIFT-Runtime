"""Local Aetherion gateway: the only browser-facing endpoint.

* Binds 127.0.0.1 only (refuses anything else).
* Exact-match Origin allowlist; never "*", never reflected for unknown origins.
* Answers Private Network Access preflights (Access-Control-Allow-Private-Network)
  only for allowlisted origins.
* Host header must be a loopback name (DNS-rebinding defence).
* Bearer token required for model access: either the owner token in
  run/gateway-token (CLI / native shell) or a per-origin session token obtained
  through a user-confirmed pairing code.
* Proxies a small OpenAI-compatible subset to the loopback llama-server, with
  streaming pass-through, a request body cap, a max_tokens cap and adaptive
  first-token / idle timeouts.
"""

from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import re
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__
from .service import LOOPBACK, generation_timeouts

MAX_BODY = 1024 * 1024
PAIR_CODE_TTL = 120
PAIR_MAX_ATTEMPTS = 5
SESSION_TTL = 30 * 24 * 3600
MAX_PENDING_PAIRS = 64
MAX_ACTIVE_SESSIONS = 128
PAIR_REQUEST_INTERVAL = 2
PROXIED = {("GET", "/v1/models"), ("POST", "/v1/chat/completions")}
PROTOCOL = "aetherion-gateway/1"
# Suffixes shared by many unrelated owners: a pattern must name the project label in front of them.
SHARED_SUFFIXES = ("pages.dev", "workers.dev", "github.io", "netlify.app", "vercel.app", "web.app", "firebaseapp.com")
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_LABEL_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789-"
PATTERN_RE = re.compile(rf"^https://\*\.((?:{_LABEL}\.)+[a-z]{{2,63}})$")


class OriginPattern:
    """An explicitly configured preview pattern ``https://*.<suffix>``: exactly one DNS label, https, no port."""

    def __init__(self, pattern: str):
        m = PATTERN_RE.fullmatch(pattern) if isinstance(pattern, str) else None
        if not m:
            raise ValueError(f"origin pattern must look like https://*.<project>.pages.dev: {pattern!r}")
        suffix = m.group(1)
        if suffix in SHARED_SUFFIXES or suffix.count(".") < 1:
            raise ValueError(f"origin pattern too broad (shared suffix): {pattern!r}")
        self.pattern = pattern
        self.suffix = suffix
        self._re = re.compile(rf"^https://({_LABEL})\.{re.escape(suffix)}$")

    def match(self, origin: str) -> str | None:
        """Return a canonical copy of ``origin`` if it matches, rebuilt from constant characters."""
        m = self._re.fullmatch(origin)
        if not m:
            return None
        label = "".join(_LABEL_CHARS[_LABEL_CHARS.index(c)] for c in m.group(1))
        return f"https://{label}.{self.suffix}"


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class GatewayState:
    def __init__(self, *, port: int, upstream_port: int | None, upstream_key: str | None, owner_token: str,
                 allowed_origins: list[str], max_tokens_cap: int = 1024, tokens_per_second: float | None = None,
                 announce=None, acceptance: dict | None = None, allowed_origin_patterns: list[str] | None = None):
        for origin in allowed_origins:
            if (not isinstance(origin, str) or "*" in origin or origin.endswith("/")
                    or not origin.startswith(("https://", "http://127.0.0.1", "http://localhost"))):
                raise ValueError(f"origin not allowed in allowlist: {origin!r}")
        # Wildcards exist only as explicitly configured OriginPattern objects (none by default).
        self.patterns = [OriginPattern(p) for p in (allowed_origin_patterns or [])]
        self.port = port
        self.upstream_port = upstream_port
        self.upstream_key = upstream_key
        self.owner_hash = _h(owner_token)
        self.allowed = set(allowed_origins)
        # Canonical header values come from this map, never from the request (no header injection).
        self.allowed_map = {o: o for o in allowed_origins}
        # Acceptance evidence recorded at startup: verified model digest + real generation.
        self.acceptance = acceptance or {}
        self.max_tokens_cap = max_tokens_cap
        self.tps = tokens_per_second
        self.sessions: dict[str, dict] = {}
        self.pending: dict[str, dict] = {}
        self.last_pair_request: dict[str, float] = {}
        self.lock = threading.Lock()
        self.announce = announce or (lambda msg: print(msg, file=sys.stderr, flush=True))

    def canonical_origin(self, origin: str | None) -> str | None:
        """The allowlisted spelling of ``origin`` (exact entry or explicit pattern match), else None."""
        if not origin:
            return None
        exact = self.allowed_map.get(origin)
        if exact:
            return exact
        for pattern in self.patterns:
            canonical = pattern.match(origin)
            if canonical:
                return canonical
        return None

    # --- auth -------------------------------------------------------------
    def authorized(self, token: str | None, origin: str | None) -> bool:
        if not token:
            return False
        digest = _h(token)
        if hmac.compare_digest(digest, self.owner_hash):
            return True
        with self.lock:
            sess = self.sessions.get(digest)
            if not sess or sess["expires"] < time.time():
                return False
            return sess["origin"] == origin

    def revoke_session(self, token: str | None, origin: str | None) -> bool:
        if not token or not origin:
            return False
        with self.lock:
            digest = _h(token)
            session = self.sessions.get(digest)
            if not session or session['origin'] != origin or session['expires'] <= time.time():
                return False
            del self.sessions[digest]
            return True

    def start_pairing(self, origin: str) -> dict | None:
        code = f"{secrets.randbelow(10 ** 6):06d}"
        pairing_id = secrets.token_urlsafe(12)
        with self.lock:
            now = time.time()
            self.pending = {k: v for k, v in self.pending.items() if v["expires"] > now}
            self.last_pair_request = {k: v for k, v in self.last_pair_request.items() if now - v < PAIR_REQUEST_INTERVAL}
            if origin in self.last_pair_request or len(self.pending) >= MAX_PENDING_PAIRS:
                return None
            self.last_pair_request[origin] = now
            self.pending[pairing_id] = {"code": code, "origin": origin, "expires": now + PAIR_CODE_TTL,
                                        "attempts": 0}
        self.announce(f"[aetherion] Pairing request from {origin}. Code: {code} (valid {PAIR_CODE_TTL}s). "
                      "Enter it only if you started this pairing yourself.")
        return {"pairing_id": pairing_id, "expires_in": PAIR_CODE_TTL}

    def complete_pairing(self, origin: str, pairing_id: str, code: str) -> str | None:
        with self.lock:
            rec = self.pending.get(pairing_id)
            if not rec or rec["origin"] != origin or rec["expires"] < time.time():
                self.pending.pop(pairing_id, None)
                return None
            rec["attempts"] += 1
            if rec["attempts"] > PAIR_MAX_ATTEMPTS:
                self.pending.pop(pairing_id, None)
                return None
            if len(code) != 6 or not code.isascii() or not code.isdecimal() or not hmac.compare_digest(rec["code"], code):
                return None
            self.pending.pop(pairing_id, None)
            self.sessions = {k: v for k, v in self.sessions.items() if v["expires"] > time.time()}
            if len(self.sessions) >= MAX_ACTIVE_SESSIONS:
                return None
            token = secrets.token_urlsafe(32)
            self.sessions[_h(token)] = {"origin": origin, "expires": time.time() + SESSION_TTL}
            return token


def make_handler(state: GatewayState):
    allowed_hosts = {f"{LOOPBACK}:{state.port}", f"localhost:{state.port}"}

    class Handler(BaseHTTPRequestHandler):
        server_version = f"aetherion-gateway/{__version__}"
        sys_version = ""
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # quiet by default; never log tokens
            return

        # --- helpers ------------------------------------------------------
        def _origin(self):
            return self.headers.get("Origin")

        def _cors(self, origin):
            canonical = state.canonical_origin(origin)
            if canonical:
                self.send_header("Access-Control-Allow-Origin", canonical)
                self.send_header("Vary", "Origin")

        def _send(self, status, payload, origin=None, extra=None):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self._cors(origin)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _gate(self):
            """Return (ok, origin). Rejects bad Host and non-allowlisted origins."""
            if self.headers.get("Host", "") not in allowed_hosts:
                self.close_connection = True
                self._send(421, {"error": "host not allowed", "code": "host_not_allowed"})
                return False, None
            origin = self._origin()
            if origin is not None and state.canonical_origin(origin) is None:
                self.close_connection = True
                self._send(403, {"error": "origin not allowed", "code": "origin_not_allowed"})
                return False, None
            return True, (state.canonical_origin(origin) if origin is not None else None)

        def _token(self):
            auth = self.headers.get("Authorization", "")
            return auth[7:].strip() if auth.startswith("Bearer ") else None

        def _read_body(self):
            lengths = self.headers.get_all("Content-Length") or []
            if self.headers.get("Transfer-Encoding") is not None or len(lengths) != 1:
                raise ValueError("exactly one Content-Length is required; transfer encoding is unsupported")
            value = lengths[0]
            if not value.isascii() or not value.isdecimal() or len(value) > 10:
                raise ValueError("invalid Content-Length")
            length = int(value)
            if length > MAX_BODY:
                raise ValueError("request body too large")
            raw = self.rfile.read(length) if length else b""
            if len(raw) != length:
                raise ValueError("incomplete body")
            body = json.loads(raw or b"{}")
            if not isinstance(body, dict):
                raise ValueError("JSON object required")
            return body

        # --- verbs --------------------------------------------------------
        def do_OPTIONS(self):
            ok, origin = self._gate()
            if not ok:
                return
            self.send_response(204)
            self._cors(origin)
            if origin:
                self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
                self.send_header("Access-Control-Max-Age", "600")
                if self.headers.get("Access-Control-Request-Private-Network", "").lower() == "true":
                    self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            ok, origin = self._gate()
            if not ok:
                return
            if self.path == "/aetherion/v1/status":
                live = self._upstream_ready()
                acc = state.acceptance
                accepted = bool(acc.get("model_verified") and acc.get("self_test_passed"))
                # "ready" requires live health AND startup acceptance (verified model bytes,
                # authenticated model listing, one real generation); health alone is only "live".
                st = "ready" if (live and accepted) else ("live" if live else "offline")
                return self._send(200, {"service": "aetherion-gateway", "protocol": PROTOCOL,
                                        "version": __version__, "state": st, "health": live,
                                        "accepted": accepted, "edition": acc.get("edition"),
                                        "authorized": state.authorized(self._token(), origin),
                                        "pairing": "code-confirmation"}, origin)
            return self._authed_proxy("GET", origin)

        def do_POST(self):
            ok, origin = self._gate()
            if not ok:
                return
            try:
                body = self._read_body()
            except (ValueError, UnicodeError):
                self.close_connection = True
                return self._send(400, {"error": "invalid request body", "code": "invalid_request"}, origin)
            if self.path == "/aetherion/v1/pair/start":
                if not origin:
                    return self._send(400, {"error": "pairing is for browser origins", "code": "origin_required"}, origin)
                pairing = state.start_pairing(origin)
                if pairing is None:
                    return self._send(429, {"error": "pairing temporarily limited", "code": "pairing_rate_limited"}, origin, {"Retry-After": str(PAIR_REQUEST_INTERVAL)})
                return self._send(200, pairing, origin)
            if self.path == "/aetherion/v1/pair/complete":
                token = state.complete_pairing(origin or "", str(body.get("pairing_id", "")), str(body.get("code", "")))
                if not token:
                    return self._send(403, {"error": "pairing failed", "code": "pairing_failed"}, origin)
                return self._send(200, {"token": token, "expires_in": SESSION_TTL}, origin)
            return self._authed_proxy("POST", origin, body)

        def do_DELETE(self):
            ok, origin = self._gate()
            if not ok:
                return
            self.close_connection = True
            if self.path != "/aetherion/v1/pair":
                return self._send(404, {"error": "not found", "code": "not_found"}, origin)
            if not state.revoke_session(self._token(), origin):
                return self._send(401, {"error": "unauthorized", "code": "unauthorized"}, origin)
            self.send_response(204)
            self._cors(origin)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

        # --- proxy --------------------------------------------------------
        def _upstream_ready(self):
            if not state.upstream_port:
                return False
            try:
                conn = http.client.HTTPConnection(LOOPBACK, state.upstream_port, timeout=2)
                conn.request("GET", "/health")
                resp = conn.getresponse()
                resp.read(4096)
                return resp.status == 200
            except OSError:
                return False

        def _authed_proxy(self, method, origin, body=None):
            if (method, self.path) not in PROXIED:
                return self._send(404, {"error": "not found", "code": "not_found"}, origin)
            if not state.authorized(self._token(), origin):
                return self._send(401, {"error": "unauthorized", "code": "unauthorized"}, origin, {"WWW-Authenticate": "Bearer"})
            if not state.upstream_port:
                return self._send(503, {"error": "aetherion runtime offline", "code": "runtime_offline"}, origin)
            payload = None
            max_tokens = state.max_tokens_cap
            stream = False
            if body is not None:
                requested = body.get("max_tokens", body.get("max_completion_tokens", state.max_tokens_cap))
                if type(requested) is not int or requested <= 0 or type(body.get("stream", False)) is not bool:
                    return self._send(400, {"error": "invalid generation options", "code": "invalid_generation_options"}, origin)
                max_tokens = min(requested, state.max_tokens_cap)
                body["max_tokens"] = max_tokens
                body.pop("max_completion_tokens", None)
                stream = bool(body.get("stream"))
                payload = json.dumps(body).encode()
            t = generation_timeouts(state.tps, max_tokens)
            try:
                conn = http.client.HTTPConnection(LOOPBACK, state.upstream_port, timeout=t["first_token"])
                headers = {"Content-Type": "application/json", "Authorization": f"Bearer {state.upstream_key}"}
                conn.request(method, self.path, body=payload, headers=headers)
                resp = conn.getresponse()
            except (OSError, http.client.HTTPException):
                return self._send(504, {"error": "aetherion runtime did not respond in time", "code": "runtime_timeout"}, origin)
            if not stream or resp.status != 200:  # upstream errors are always plain JSON
                data = resp.read(16 * 1024 * 1024)
                self.send_response(resp.status)
                self._cors(origin)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                return
            self.send_response(resp.status)
            self._cors(origin)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            deadline = time.monotonic() + t["total"]
            first = True
            try:
                while time.monotonic() < deadline:
                    chunk = resp.read1(65536)
                    if not chunk:
                        break
                    if first and conn.sock:
                        conn.sock.settimeout(t["idle_between_chunks"])
                        first = False
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (OSError, http.client.HTTPException):
                pass
            finally:
                conn.close()

    return Handler


def serve(state: GatewayState, host: str = LOOPBACK) -> ThreadingHTTPServer:
    if host not in (LOOPBACK, "localhost"):
        raise ValueError("the Aetherion gateway binds to 127.0.0.1 only")
    server = ThreadingHTTPServer((LOOPBACK, state.port), make_handler(state))
    server.daemon_threads = True
    if state.port == 0:
        state.port = server.server_address[1]
        server.RequestHandlerClass = make_handler(state)
    return server
