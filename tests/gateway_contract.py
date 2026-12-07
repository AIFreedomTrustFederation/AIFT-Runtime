#!/usr/bin/env python3
"""Black-box contract check for any aetherion-gateway/1 implementation (Python serve, Android app).

Speaks raw HTTP over a socket so Host and Origin can be set exactly. Run against a gateway that
allows ``https://aifreedomtrust.com`` and ``https://www.aifreedomtrust.com``, proxies a working
upstream, and writes each pairing code it announces to CODE_FILE (the operator's screen stand-in):

    python3 tests/gateway_contract.py --port 8796 --code-file /tmp/code --owner-token TOKEN

Prints one PASS/FAIL line per check and a JSON summary; exits 0 only if every check passes.
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
import time
from pathlib import Path

ORIGIN = "https://aifreedomtrust.com"
OTHER_ORIGIN = "https://www.aifreedomtrust.com"


class Resp:
    def __init__(self, status: int, headers: dict, body: bytes):
        self.status, self.headers, self.body = status, headers, body

    def json(self):
        return json.loads(self.body or b"{}")


def raw(port, method, path, *, host=None, origin=None, token=None, body=None, headers=None, timeout=60.0,
        stream_until=None):
    """One request on a fresh connection. ``stream_until(n_chunks)`` closes early when it returns True."""
    h = {"Host": host or f"127.0.0.1:{port}"}
    if origin:
        h["Origin"] = origin
    if token:
        h["Authorization"] = f"Bearer {token}"
    data = b""
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        h["Content-Type"] = "application/json"
        h["Content-Length"] = str(len(data))
    elif method in ("POST",):
        h["Content-Length"] = "0"
    h.update(headers or {})
    req = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in h.items()) + "\r\n"
    s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    try:
        s.sendall(req.encode() + data)
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
        head, _, rest = buf.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        status = int(lines[0].split()[1])
        headers = {}
        for line in lines[1:]:
            k, _, v = line.partition(":")
            headers[k.strip().lower()] = v.strip()
        body = rest
        if "content-length" in headers:
            want = int(headers["content-length"])
            while len(body) < want:
                chunk = s.recv(65536)
                if not chunk:
                    break
                body += chunk
            return Resp(status, headers, body[:want])
        while True:  # close-delimited (event stream) or chunked
            if stream_until and stream_until(body.count(b"data:")):
                break
            try:
                chunk = s.recv(65536)
            except socket.timeout:
                break
            if not chunk:
                break
            body += chunk
        if headers.get("transfer-encoding", "").lower() == "chunked":
            body = dechunk(body)
        return Resp(status, headers, body)
    finally:
        s.close()


def dechunk(data: bytes) -> bytes:
    out = b""
    while data:
        size_line, _, data = data.partition(b"\r\n")
        try:
            size = int(size_line.split(b";")[0], 16)
        except ValueError:
            break
        if size == 0:
            break
        out += data[:size]
        data = data[size + 2:]
    return out


def tokens_of(sse: bytes) -> tuple[int, bool]:
    n, done = 0, False
    for line in sse.decode("utf-8", "replace").splitlines():
        if line.startswith("data:"):
            payload = line[5:].strip()
            if payload == "[DONE]":
                done = True
            else:
                n += 1
    return n, done


def run(port: int, code_file: Path, owner: str) -> list[tuple[str, bool, str]]:
    results = []

    def check(name, ok, detail=""):
        results.append((name, bool(ok), str(detail)))
        print(f"{'PASS' if ok else 'FAIL'} {name}{' — ' + str(detail) if detail else ''}", flush=True)

    def code_after(t0, timeout=10.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                if code_file.stat().st_mtime >= t0 - 1:
                    text = code_file.read_text().strip()
                    if len(text) == 6 and text.isdigit():
                        return text
            except OSError:
                pass
            time.sleep(0.1)
        return None

    chat = lambda content, **kw: {"model": "aetherion", "messages": [{"role": "user", "content": content}], **kw}

    r = raw(port, "GET", "/aetherion/v1/status", host="evil.example:80")
    check("DNS-rebinding: foreign Host is 421 host_not_allowed", r.status == 421 and r.json().get("code") == "host_not_allowed", r.status)
    r = raw(port, "GET", "/aetherion/v1/status", origin="https://evil.example")
    check("unknown Origin is 403 with no CORS header",
          r.status == 403 and r.json().get("code") == "origin_not_allowed" and "access-control-allow-origin" not in r.headers, r.status)
    r = raw(port, "OPTIONS", "/v1/chat/completions", origin=ORIGIN,
            headers={"Access-Control-Request-Method": "POST", "Access-Control-Request-Private-Network": "true"})
    check("preflight: 204, exact origin echoed, private-network allowed",
          r.status == 204 and r.headers.get("access-control-allow-origin") == ORIGIN
          and r.headers.get("access-control-allow-private-network") == "true"
          and "Authorization" in r.headers.get("access-control-allow-headers", ""), r.headers)
    r = raw(port, "GET", "/aetherion/v1/status", origin=ORIGIN)
    st = r.json()
    check("status: protocol, service, truthful state, not authorized without a token",
          r.status == 200 and st.get("protocol") == "aetherion-gateway/1" and st.get("service") == "aetherion-gateway"
          and st.get("state") in ("ready", "live", "idle", "offline") and st.get("authorized") is False
          and st.get("pairing") == "code-confirmation" and isinstance(st.get("health"), bool), st)
    r = raw(port, "GET", "/v1/models", origin=ORIGIN)
    check("model access without a token is 401 + WWW-Authenticate",
          r.status == 401 and r.json().get("code") == "unauthorized" and r.headers.get("www-authenticate") == "Bearer", r.status)
    r = raw(port, "POST", "/v1/chat/completions", origin=ORIGIN, body=chat("hi"))
    check("chat without a token is 401", r.status == 401, r.status)
    r = raw(port, "GET", "/v1/models", token=owner)
    check("owner token (native, no Origin) can list models", r.status == 200 and "data" in r.json(), r.status)
    r = raw(port, "GET", "/upstream-only/props", token=owner)
    check("only the proxied subset is reachable (404 otherwise)", r.status == 404 and r.json().get("code") == "not_found", r.status)

    r = raw(port, "POST", "/aetherion/v1/pair/start", body={})
    check("pairing needs a browser Origin (400 origin_required)", r.status == 400 and r.json().get("code") == "origin_required", r.status)
    t0 = time.time()
    r = raw(port, "POST", "/aetherion/v1/pair/start", origin=ORIGIN, body={})
    pid = r.json().get("pairing_id")
    check("pair/start returns a pairing id and expiry", r.status == 200 and isinstance(pid, str) and r.json().get("expires_in") == 120, r.json())
    r2 = raw(port, "POST", "/aetherion/v1/pair/start", origin=ORIGIN, body={})
    check("repeated pair/start within 2 s is 429 + Retry-After", r2.status == 429 and r2.headers.get("retry-after") == "2", r2.status)
    code = code_after(t0)
    check("pairing code announced on the device (not in the HTTP reply)", code is not None and code not in r.body.decode(), code)
    wrong = "000000" if code != "000000" else "111111"
    r = raw(port, "POST", "/aetherion/v1/pair/complete", origin=ORIGIN, body={"pairing_id": pid, "code": wrong})
    check("wrong code is 403 pairing_failed", r.status == 403 and r.json().get("code") == "pairing_failed", r.status)
    r = raw(port, "POST", "/aetherion/v1/pair/complete", origin=OTHER_ORIGIN, body={"pairing_id": pid, "code": code})
    check("the right code from another origin is refused", r.status == 403, r.status)
    t0 = time.time()
    time.sleep(2.1)  # previous pairing from ORIGIN was consumed by the cross-origin attempt; start a new one
    r = raw(port, "POST", "/aetherion/v1/pair/start", origin=ORIGIN, body={})
    pid = r.json().get("pairing_id")
    code = code_after(t0)
    r = raw(port, "POST", "/aetherion/v1/pair/complete", origin=ORIGIN, body={"pairing_id": pid, "code": code})
    tok = r.json().get("token") if r.status == 200 else None
    check("right code from the same origin yields a session token", r.status == 200 and isinstance(tok, str) and len(tok) >= 32
          and r.json().get("expires_in") == 30 * 24 * 3600, r.status)
    r = raw(port, "POST", "/aetherion/v1/pair/complete", origin=ORIGIN, body={"pairing_id": pid, "code": code})
    check("a pairing code works once", r.status == 403, r.status)

    r = raw(port, "GET", "/aetherion/v1/status", origin=ORIGIN, token=tok)
    check("status reports authorized with the session token", r.json().get("authorized") is True, r.json().get("authorized"))
    r = raw(port, "GET", "/v1/models", origin=OTHER_ORIGIN, token=tok)
    check("a session token is bound to its origin", r.status == 401, r.status)
    r = raw(port, "POST", "/v1/chat/completions", origin=ORIGIN, token=tok, body=chat("Say hello.", max_tokens=16))
    try:
        text = r.json()["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError, ValueError):
        text = None
    check("chat (non-stream) through the gateway", r.status == 200 and bool(text)
          and r.headers.get("access-control-allow-origin") == ORIGIN, r.status)
    r = raw(port, "POST", "/v1/chat/completions", origin=ORIGIN, token=tok, body=chat("x", max_tokens="many"))
    check("invalid max_tokens is 400 invalid_generation_options",
          r.status == 400 and r.json().get("code") == "invalid_generation_options", r.status)
    r = raw(port, "POST", "/v1/chat/completions", origin=ORIGIN, token=tok, body=chat("x", stream="yes"))
    check("non-boolean stream is 400 invalid_generation_options", r.status == 400, r.status)
    r = raw(port, "POST", "/v1/chat/completions", origin=ORIGIN, token=tok, body=b"[1,2]")
    check("a non-object body is 400 invalid_request", r.status == 400 and r.json().get("code") == "invalid_request", r.status)
    r = raw(port, "POST", "/v1/chat/completions", origin=ORIGIN, token=tok, body=b"{}",
            headers={"Transfer-Encoding": "chunked"})
    check("Transfer-Encoding is refused (400 invalid_request)", r.status == 400, r.status)

    r = raw(port, "POST", "/v1/chat/completions", origin=ORIGIN, token=tok, body=chat("Name three colours.", stream=True, max_tokens=24))
    n, done = tokens_of(r.body)
    check("streaming: event-stream, several chunks, ends with [DONE]",
          r.status == 200 and r.headers.get("content-type", "").startswith("text/event-stream") and n >= 2 and done, (n, done))
    t = time.monotonic()
    r = raw(port, "POST", "/v1/chat/completions", origin=ORIGIN, token=tok,
            body=chat("Count from 1 to 300.", stream=True, max_tokens=300), stream_until=lambda k: k >= 3)
    n, done = tokens_of(r.body)
    r2 = raw(port, "POST", "/v1/chat/completions", origin=ORIGIN, token=tok, body=chat("Say OK.", max_tokens=8))
    check("cancellation: closing mid-stream ends it; the gateway keeps serving",
          n >= 3 and not done and r2.status == 200, f"{n} chunks, then HTTP {r2.status} after {time.monotonic() - t:.1f}s")

    r = raw(port, "DELETE", "/aetherion/v1/pair", origin=ORIGIN, token=tok)
    check("revocation is 204", r.status == 204, r.status)
    r = raw(port, "DELETE", "/aetherion/v1/pair", origin=ORIGIN, token=tok)
    check("revoking again is 401", r.status == 401, r.status)
    r = raw(port, "GET", "/v1/models", origin=ORIGIN, token=tok)
    check("a revoked token no longer works", r.status == 401, r.status)
    r = raw(port, "DELETE", "/aetherion/v1/pair", token=owner)
    check("the owner token cannot be revoked through the browser endpoint", r.status == 401, r.status)
    return results


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--code-file", type=Path, required=True)
    p.add_argument("--owner-token", required=True)
    a = p.parse_args(argv)
    results = run(a.port, a.code_file, a.owner_token)
    failed = [n for n, ok, _ in results if not ok]
    print(json.dumps({"contract": "aetherion-gateway/1", "checks": len(results), "failed": failed}))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
