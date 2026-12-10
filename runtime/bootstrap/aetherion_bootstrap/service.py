"""Loopback-only llama.cpp server lifecycle with adaptive readiness timeouts.

The server is always bound to 127.0.0.1, protected by an owner-only API key
file, and its browser CORS is restricted to same-origin ("localhost" mode):
browsers reach Aetherion only through the gateway's origin allowlist.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

LOOPBACK = "127.0.0.1"
GIB = 1024 ** 3


def readiness_timeout(model_bytes: int, total_ram_mib: int | None, cpu_count: int | None) -> float:
    """Seconds to wait for model load: base + per-GiB, slower on small devices."""
    seconds = 30.0 + 25.0 * (model_bytes / GIB)
    if total_ram_mib and total_ram_mib < 6 * 1024:
        seconds *= 2.0
    if cpu_count and cpu_count <= 4:
        seconds *= 1.5
    return min(max(seconds, 30.0), 900.0)


def generation_timeouts(tokens_per_second: float | None, max_tokens: int) -> dict:
    """Timeouts for a request: time to first token and idle gap between chunks."""
    tps = tokens_per_second if tokens_per_second and tokens_per_second > 0 else 2.0
    return {
        "connect": 5.0,
        "first_token": min(max(20.0, 200.0 / tps), 300.0),
        "idle_between_chunks": min(max(15.0, 20.0 / tps), 120.0),
        "total": min(max(60.0, 1.5 * max_tokens / tps + 30.0), 1800.0),
    }


def port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((LOOPBACK, port))
        except OSError:
            return False
    return True


def build_command(binary: Path, model: Path, port: int, key_file: Path, *, ctx_size: int = 2048,
                  threads: int | None = None, alias: str = "aetherion", extra: list[str] | None = None) -> list[str]:
    cmd = [
        str(binary), "-m", str(model),
        "--host", LOOPBACK, "--port", str(port),
        "--api-key-file", str(key_file),
        "--cors-origins", "localhost",
        "--ctx-size", str(ctx_size),
        "--alias", alias,
        "--no-webui",
    ]
    if threads:
        cmd += ["--threads", str(threads)]
    if extra:
        if any(arg in ("--host", "--cors-origins", "--api-key", "--api-key-file") for arg in extra):
            raise ValueError("extra args may not override host, CORS or authentication")
        cmd += extra
    return cmd


def http_json(url: str, token: str | None = None, body: dict | None = None, timeout: float = 5.0) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read(4 * 1024 * 1024) or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read(65536) or b"{}")
        except ValueError:
            return exc.code, {}


def wait_ready(port: int, token: str, timeout: float, proc: subprocess.Popen | None = None) -> dict:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            return {"ready": False, "reason": f"server exited with code {proc.returncode}"}
        try:
            status, body = http_json(f"http://{LOOPBACK}:{port}/health", timeout=3)
            last = (status, body)
            if status == 200 and body.get("status") == "ok":
                mstatus, models = http_json(f"http://{LOOPBACK}:{port}/v1/models", token=token, timeout=3)
                ids = [m.get("id") for m in models.get("data", []) if isinstance(m, dict)]
                if mstatus == 200 and ids:
                    return {"ready": True, "model_ids": ids}
        except (OSError, ValueError):
            pass
        time.sleep(0.5)
    return {"ready": False, "reason": f"not ready within {timeout:.0f}s", "last": str(last)[:200]}


def self_test(port: int, token: str, timeout: float = 120.0) -> dict:
    """One short real generation; reports measured tokens/second."""
    body = {"model": "aetherion",
            "messages": [{"role": "user", "content": "Count from 1 to 20, separated by spaces."}],
            "max_tokens": 48, "temperature": 0, "stream": False}
    start = time.monotonic()
    status, out = http_json(f"http://{LOOPBACK}:{port}/v1/chat/completions", token=token, body=body, timeout=timeout)
    elapsed = time.monotonic() - start
    if status != 200:
        return {"passed": False, "http_status": status, "error": str(out)[:300]}
    try:
        text = out["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return {"passed": False, "error": "no choices in response"}
    timings = out.get("timings")
    usage = out.get("usage")
    timings = timings if isinstance(timings, dict) else {}
    usage = usage if isinstance(usage, dict) else {}
    tokens = usage.get("completion_tokens")
    generated = type(tokens) is int and tokens > 0
    output = text.strip() if isinstance(text, str) else ""
    passed = bool(output and generated)
    return {
        "passed": passed,
        "text": output[:200],
        "completion_tokens": tokens if generated else None,
        "predicted_per_second": timings.get("predicted_per_second"),
        "elapsed_seconds": round(elapsed, 3),
        **({} if passed else {"error": "missing nonempty output or measured positive completion tokens"}),
    }


def start(binary: Path, model: Path, port: int, key_file: Path, log_file: Path, pid_file: Path,
          timeout: float, **kwargs) -> dict:
    if not port_free(port):
        raise RuntimeError(f"127.0.0.1:{port} is already in use; refusing to start a second server")
    token = key_file.read_text().strip()
    cmd = build_command(binary, model, port, key_file, **kwargs)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    log = open(log_file, "ab")
    popen_kwargs = {"stdout": log, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL}
    if os.name == "posix":
        popen_kwargs["start_new_session"] = True
    proc = subprocess.Popen(cmd, **popen_kwargs)  # noqa: S603 - fixed argv, no shell
    pid_file.write_text(json.dumps({"pid": proc.pid, "binary": str(binary), "port": port, "started": int(time.time())}))
    ready = wait_ready(port, token, timeout, proc)
    ready.update({"pid": proc.pid, "port": port, "command": cmd[:1] + ["…"], "log": str(log_file)})
    if not ready["ready"] and proc.poll() is None:
        stop(pid_file)
    return ready


def _pid_matches(pid: int, binary: str) -> bool:
    if sys.platform.startswith("linux"):
        try:
            exe = os.readlink(f"/proc/{pid}/exe")
        except OSError:
            return False
        return os.path.realpath(exe) == os.path.realpath(binary)
    return True  # other platforms: rely on the recorded pid file only


def owned_process_alive(pid_file: Path) -> bool:
    """True only if the recorded PID is running the recorded binary (never a reused PID)."""
    try:
        rec = json.loads(pid_file.read_text())
    except (OSError, ValueError):
        return False
    pid = int(rec.get("pid", 0))
    if pid <= 1:
        return False
    try:
        os.waitpid(pid, os.WNOHANG)  # reap our own exited child so it is not seen as a zombie
    except ChildProcessError:
        pass
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return _pid_matches(pid, rec.get("binary", ""))


def stop(pid_file: Path, grace: float = 10.0) -> dict:
    """Stop only the process we started (recorded PID + matching binary); never pkill."""
    try:
        rec = json.loads(pid_file.read_text())
    except (OSError, ValueError):
        return {"stopped": False, "reason": "no pid file"}
    pid = int(rec.get("pid", 0))
    if pid <= 1 or not _pid_matches(pid, rec.get("binary", "")):
        pid_file.unlink(missing_ok=True)
        return {"stopped": False, "reason": "recorded process is not running (stale pid file removed)"}
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except OSError:
            break
        try:
            os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            pass
        time.sleep(0.2)
    else:
        os.kill(pid, signal.SIGKILL)
    pid_file.unlink(missing_ok=True)
    return {"stopped": True, "pid": pid}
