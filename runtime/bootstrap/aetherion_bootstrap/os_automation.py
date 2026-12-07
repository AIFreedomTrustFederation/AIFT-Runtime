"""Opt-in aggregate-only read adapter to the owner-authenticated AIFT-OS API.

No model acquisition, browser credential forwarding, redirects, arbitrary
URLs, task mutation, or raw upstream response forwarding.
"""
from __future__ import annotations

import http.client
import json
import math
import os
import socket
import stat
import threading
import time

PROTOCOL = "aift-os-automation/1"
STATES = {"observed", "not_configured", "invalid_configuration", "unavailable", "invalid_response"}
JOB_STATES = {"queued", "retry", "running", "done", "dead"}
REQUEST_TIMEOUT = 2
MAX_BODY = 16384
MAX_COUNT = 9007199254740991


def enabled_origin():
    return os.getenv("AIFT_OS_DESKTOP_ORIGIN", "")


def unavailable(state):
    return {"protocol": PROTOCOL, "automation": {"state": state, "identity_verified": False}}


def normalize(doc):
    if not isinstance(doc, dict) or doc.get("protocol") != PROTOCOL:
        return unavailable("invalid_response")
    value = doc.get("automation")
    if not isinstance(value, dict) or value.get("identity_verified") is not False:
        return unavailable("invalid_response")
    state = value.get("state")
    if not isinstance(state, str) or state not in STATES:
        return unavailable("invalid_response")
    if state != "observed":
        return unavailable(state)
    paused = value.get("paused")
    jobs = value.get("jobs", {})  # Go omitempty omits an empty queue map.
    last = value.get("last_scheduled")
    if type(paused) is not bool or not isinstance(jobs, dict):
        return unavailable("invalid_response")
    if any(k not in JOB_STATES or type(v) is not int or not 0 <= v <= MAX_COUNT
           for k, v in jobs.items()):
        return unavailable("invalid_response")
    if last is not None and (type(last) not in (int, float) or not 0 <= last <= MAX_COUNT
                             or not math.isfinite(last)):
        return unavailable("invalid_response")
    return {"protocol": PROTOCOL, "automation": {
        "state": "observed", "identity_verified": False, "paused": paused,
        "jobs": dict(jobs), "last_scheduled": last,
    }}


def _status_token(path):
    # Read only an owner-private regular file; no symlinks or FIFO/device reads.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_size > 512):
            raise ValueError("invalid credential file")
        raw = stream.read(513).rstrip(b"\r\n")
    if not 32 <= len(raw) <= 512 or any(b < 33 or b > 126 for b in raw):
        raise ValueError("invalid credential")
    return raw.decode("ascii")


def observe():
    raw_port = os.getenv("AIFT_OS_STATUS_PORT", "")
    token_file = os.getenv("AIFT_OS_STATUS_TOKEN_FILE", "")
    if not raw_port and not token_file:
        return unavailable("not_configured")
    try:
        if not raw_port.isascii() or not raw_port.isdecimal() or len(raw_port) > 5:
            raise ValueError("invalid port")
        port = int(raw_port)
        if not 1 <= port <= 65535 or not token_file:
            raise ValueError("invalid configuration")
        token = _status_token(token_file)
    except (OSError, ValueError, AttributeError):
        return unavailable("invalid_configuration")
    deadline = time.monotonic() + REQUEST_TIMEOUT
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=REQUEST_TIMEOUT)
    timer = None
    response = None
    try:
        conn.connect()
        sock = conn.sock
        remaining = deadline - time.monotonic()
        if remaining <= 0 or sock is None:
            return unavailable("unavailable")

        def interrupt():
            # Capture this request's socket: HTTPConnection may detach it while
            # reading a Connection: close response. Shutdown interrupts reads
            # even when the response's buffered file still owns the descriptor.
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        timer = threading.Timer(remaining, interrupt)
        timer.daemon = True
        timer.start()
        conn.request("GET", "/v1/automation/status", headers={
            "Authorization": "Bearer " + token, "Accept": "application/json",
        })
        response = conn.getresponse()
        if response.status != 200:
            return unavailable("unavailable")
        body = response.read(MAX_BODY + 1)
        if time.monotonic() >= deadline:
            return unavailable("unavailable")
        if len(body) > MAX_BODY or response.length not in (None, 0):
            return unavailable("invalid_response")
        try:
            return normalize(json.loads(body))
        except (ValueError, UnicodeError, RecursionError, OverflowError):
            return unavailable("invalid_response")
    except (OSError, http.client.HTTPException):
        return unavailable("unavailable")
    finally:
        if timer is not None:
            timer.cancel()
        if response is not None:
            response.close()
        conn.close()
