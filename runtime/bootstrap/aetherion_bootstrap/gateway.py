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
from urllib.parse import urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__
from .service import LOOPBACK, generation_timeouts
from .federation_evidence import PublicEvidence
from . import os_automation

MAX_BODY = 1024 * 1024
PAIR_CODE_TTL = 120
PAIR_MAX_ATTEMPTS = 5
SESSION_TTL = 30 * 24 * 3600
MAX_PENDING_PAIRS = 64
MAX_ACTIVE_SESSIONS = 128
PAIR_REQUEST_INTERVAL = 2
PROXIED = {("GET", "/v1/models"), ("POST", "/v1/chat/completions")}
PROTOCOL = "aetherion-gateway/1"


_HOST_RE = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
LOOPBACK_HOSTS = ("127.0.0.1", "localhost")


def parse_origin(origin) -> str:
    """Strictly parse an allowlist entry and return its canonical serialization (or raise ValueError).

    Accepted: ``https://<ascii-lowercase-host>[:port]``, or ``http://127.0.0.1|localhost[:port]`` for local
    development. Refused: wildcards, userinfo, paths (even "/"), queries, fragments, whitespace,
    uppercase, IDN/non-ASCII, empty or out-of-range ports, and anything not equal to its canonical form.
    """
    if not isinstance(origin, str) or not origin.isascii() or origin != origin.strip() or "*" in origin:
        raise ValueError(f"origin not allowed in allowlist: {origin!r}")
    try:
        parts = urlsplit(origin)
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"origin not allowed in allowlist: {origin!r}") from exc
    host = parts.hostname or ""
    if (parts.path or parts.query or parts.fragment or "@" in parts.netloc or not _HOST_RE.fullmatch(host)
            or parts.netloc != (host if port is None else f"{host}:{port}") or port == 0):
        raise ValueError(f"origin not allowed in allowlist: {origin!r}")
    if parts.scheme == "https":
        pass
    elif parts.scheme == "http" and host in LOOPBACK_HOSTS:
        pass
    else:
        raise ValueError(f"origin not allowed in allowlist (https only): {origin!r}")
    canonical = f"{parts.scheme}://{host}" + ("" if port is None else f":{port}")
    if canonical != origin:
        raise ValueError(f"origin not in canonical form: {origin!r} (use {canonical!r})")
    return canonical


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class GatewayState:
    def __init__(self, *, port: int, upstream_port: int | None, upstream_key: str | None, owner_token: str,
                 allowed_origins: list[str], max_tokens_cap: int = 1024, tokens_per_second: float | None = None,
                 announce=None, acceptance: dict | None = None, runtime=None, idle_unload_seconds: float = 0,
                 identity=None):
        allowed_origins = [parse_origin(o) for o in allowed_origins]
        # No wildcard or pattern matching exists: previews are allowed by exact HTTPS origin only
        # (owner decision 2026-11-29).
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
        # Idle unload: ``runtime`` (optional) has .loaded, .load() -> dict, .unload(). When set, the model
        # is unloaded after ``idle_unload_seconds`` without requests and reloaded (SHA re-verified,
        # admission re-checked, self-test re-run) on the next authorized model request.
        self.identity = identity
        self.public_evidence = PublicEvidence()
        self.runtime = runtime
        self.idle_unload_seconds = idle_unload_seconds
        self.inflight = 0
        self.last_activity = time.monotonic()
        self.runtime_lock = threading.Lock()
        # Crash recovery: a managed runtime that reports .alive() == False while marked loaded has
        # died (crash, OOM kill). It is recorded, its stale state cleaned, and treated exactly like an
        # idle unload: the next authorized model request reloads it with full re-verification.
        self.crashes = 0
        self.last_crash: dict | None = None

    def _detect_crash_locked(self) -> bool:
        rt = self.runtime
        alive = getattr(rt, "alive", None)
        if rt is None or not rt.loaded or alive is None or alive():
            return False
        self.crashes += 1
        self.last_crash = {"at": int(time.time()), "inflight": self.inflight,
                           "action": "model will reload on the next authorized model request"}
        try:
            rt.unload()  # removes the stale pid record; only ever touches the process we started
        finally:
            rt.loaded = False
        self.announce("Aetherion runtime process exited unexpectedly; it will reload on the next request.")
        return True

    def detect_crash(self) -> bool:
        with self.runtime_lock:
            return self._detect_crash_locked()

    def runtime_acquire(self) -> tuple[bool, str]:
        with self.runtime_lock:
            self._detect_crash_locked()
            if self.runtime is not None and not self.runtime.loaded:
                res = self.runtime.load()
                if not res.get("ready"):
                    return False, str(res.get("reason") or "reload failed")
                self.acceptance = res.get("acceptance") or {}
                self.tps = res.get("tps") or self.tps
            self.inflight += 1
            self.last_activity = time.monotonic()
        return True, "ok"

    def runtime_release(self) -> None:
        with self.runtime_lock:
            self.inflight = max(0, self.inflight - 1)
            self.last_activity = time.monotonic()

    def maybe_unload(self, now: float | None = None, *, pressure: bool = False) -> bool:
        now = time.monotonic() if now is None else now
        with self.runtime_lock:
            if (self.runtime is None or not self.runtime.loaded or self.inflight or not self.idle_unload_seconds
                    or (not pressure and now - self.last_activity < self.idle_unload_seconds)):
                return False
            self.runtime.unload()
            return not self.runtime.loaded

    @property
    def idle(self) -> bool:
        return self.runtime is not None and not self.runtime.loaded

    def canonical_origin(self, origin: str | None) -> str | None:
        """The allowlisted spelling of ``origin`` (exact entry only), else None."""
        if not origin:
            return None
        return self.allowed_map.get(origin)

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
            if self.path == "/aetherion/v1/os/automation":
                # Separate opt-in: existing inference consent is not consent to disclose OS state.
                if not os_automation.enabled_origin():
                    return self._send(404, {"error": "OS status disabled", "code": "not_found"}, origin)
                if origin != os_automation.enabled_origin():
                    return self._send(403, {"error": "OS status origin not allowed", "code": "origin_not_allowed"}, origin)
                token = self._token()
                if (not token or hmac.compare_digest(_h(token), state.owner_hash)
                        or not state.authorized(token, origin)):
                    return self._send(401, {"error": "paired browser required", "code": "unauthorized"}, origin)
                return self._send(200, os_automation.observe(), origin)
            if self.path == "/aetherion/v1/status":
                state.detect_crash()
                live = self._upstream_ready()
                acc = state.acceptance
                accepted = bool(acc.get("model_verified") and acc.get("self_test_passed"))
                # "ready" requires live health AND startup acceptance (verified model bytes,
                # authenticated model listing, one real generation); health alone is only "live".
                if state.idle:
                    st = "idle"  # unloaded to free memory; reloads (re-verified) on the next model request
                else:
                    st = "ready" if (live and accepted) else ("live" if live else "offline")
                return self._send(200, {"service": "aetherion-gateway", "protocol": PROTOCOL,
                                        "version": __version__, "state": st, "health": live,
                                        "accepted": accepted, "edition": acc.get("edition"),
                                        "authorized": state.authorized(self._token(), origin),
                                        "pairing": "code-confirmation", "recovered_crashes": state.crashes}, origin)
            if self.path == "/aetherion/v1/federation/status":
                if not state.authorized(self._token(), origin):
                    return self._send(401, {"error": "unauthorized", "code": "unauthorized"}, origin)
                return self._send(200, state.public_evidence.report(), origin)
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
            ok, reason = state.runtime_acquire()
            if not ok:
                code = "insufficient_resources" if "headroom" in reason or "RAM" in reason else "runtime_offline"
                return self._send(503, {"error": f"aetherion runtime could not be loaded: {reason}", "code": code}, origin)
            try:
                return self._proxy(method, origin, body)
            finally:
                state.runtime_release()

        def _proxy(self, method, origin, body):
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
                is_chat = self.path == "/v1/chat/completions"
                if is_chat and state.identity is not None:
                    body = state.identity.prepare(body)  # model-agnostic identity; never overrides a caller's system message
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
                if resp.status == 200:  # journal before replying so sequential clients see ordered turns
                    self._journal(origin, body, data, stream=False)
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
            captured = bytearray()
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
                    if state.identity is not None and len(captured) < 4 * 1024 * 1024:
                        captured += chunk
            except (OSError, http.client.HTTPException):
                pass
            finally:
                conn.close()
            self._journal(origin, body, bytes(captured), stream=True)

        def _journal(self, origin, body, data, stream):
            """Append the last user turn and the reply to this origin's memory scope (only if enabled)."""
            mem = state.identity
            if mem is None or not mem.journal_enabled or self.path != "/v1/chat/completions" or not body:
                return
            from .identity import extract_reply
            user = next((m for m in reversed(body.get("messages") or [])
                         if isinstance(m, dict) and m.get("role") == "user" and isinstance(m.get("content"), str)), None)
            reply = extract_reply(data, stream)
            try:
                mem.append_turn(origin, user["content"] if user else None, reply)
            except OSError as exc:  # never fail the user's request because the journal is unavailable
                state.announce(f"[aetherion] memory journal write failed: {exc}")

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
