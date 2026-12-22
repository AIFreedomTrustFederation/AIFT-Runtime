"""Device acceptance harness for the Aetherion runtime (``aetherion-bootstrap acceptance``).

One command runs the installed Aetherion slot through its whole lifecycle on THIS device and writes a
JSON + Markdown evidence record:

  device identity (physical vs emulator) -> provenance (model SHA-256, runtime archive digest,
  optional ``gh attestation verify``) -> resource admission (the 2048 MiB Android floor is kept) ->
  gateway startup -> real inference with measured prompt/generation speed -> context allocation ->
  streaming -> cancellation -> unauthenticated rejection -> pairing + revocation -> idle unload and
  automatic reload -> crash recovery -> restart persistence -> shutdown -> preservation of the
  operator's existing services.

Process ownership is strict. The harness starts exactly one gateway child (``serve``) on ports it
first proves are free, and only ever signals that child and the llama-server that child started
(recorded PID + matching binary + parent PID). It never stops, restarts or kills anything else, and
it never frees memory by terminating other services: if admission fails it reports BLOCKED and
launches nothing. Existing services (default 127.0.0.1:8080 and :8794) are observed before and after
and must be unchanged.

The record states whether the run was on physical Android ARM64 hardware. An emulator, a desktop
Linux host or CI is reported as non-physical and can never produce a physical PASS.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import platform
import queue
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import __version__, download, hardware, install, manifest, resources, service

SCHEMA = "aetherion-acceptance/1"
LOOPBACK = "127.0.0.1"
EXISTING_SERVICES = {8080: "/health", 8794: "/health"}  # observed only, never touched
REPO = "AIFreedomTrustFederation/AIFT-Runtime"
EMULATOR_HARDWARE = {"goldfish", "ranchu", "vbox86", "cutf_cvm", "gce_x86"}
EXIT = {"PASS": 0, "FAIL": 1, "BLOCKED": 3, "INCOMPLETE": 4, "PASS-NON-PHYSICAL": 10}
# A physical PASS requires the full provenance chain, not just a working runtime.
PROVENANCE_REQUIRED = ("source_clean", "model_sha256", "archive_sha256", "runtime_binary", "attestation")


# --- device ---------------------------------------------------------------------------------------
def _getprop(name: str, run=subprocess.run) -> str | None:
    exe = shutil.which("getprop")
    if not exe:
        return None
    try:
        out = run([exe, name], capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    value = (out.stdout or "").strip()
    return value or None


def device_identity(getprop=_getprop, android: bool | None = None, machine: str | None = None) -> dict:
    """Identify the device and decide, conservatively, whether it is physical Android ARM64."""
    android = hardware.is_android() if android is None else android
    arch = hardware.normalize_arch(machine or platform.machine())
    keys = ["ro.product.manufacturer", "ro.product.model", "ro.product.device", "ro.build.version.release",
            "ro.build.version.sdk", "ro.hardware", "ro.product.cpu.abi", "ro.kernel.qemu", "ro.boot.qemu",
            "ro.build.fingerprint"]
    props = {k: getprop(k) for k in keys} if android else {}
    markers = []
    if props.get("ro.kernel.qemu") == "1" or props.get("ro.boot.qemu") == "1":
        markers.append("qemu property set")
    if (props.get("ro.hardware") or "").lower() in EMULATOR_HARDWARE:
        markers.append(f"emulator hardware {props.get('ro.hardware')}")
    model = (props.get("ro.product.model") or "").lower()
    if any(m in model for m in ("sdk_gphone", "emulator", "android sdk built for")):
        markers.append(f"emulator model {props.get('ro.product.model')}")
    if "generic" in (props.get("ro.build.fingerprint") or "").lower():
        markers.append("generic build fingerprint")
    known = bool(android and props.get("ro.product.model") and props.get("ro.hardware"))
    physical = bool(android and arch == "arm64" and known and not markers)
    reason = ("physical Android ARM64 device" if physical else
              "not Android" if not android else
              f"architecture {arch}, not arm64" if arch != "arm64" else
              "device properties unavailable (getprop)" if not known else
              "emulator: " + "; ".join(markers))
    return {"android": android, "arch": arch, "kernel": platform.release(), "python": platform.python_version(),
            "properties": props, "emulator_markers": markers, "physical": physical, "physical_reason": reason}


# --- small helpers ------------------------------------------------------------------------------
def _sha256(path: Path) -> str:
    return download.sha256_file(path)


def _proc_status(pid: int) -> dict:
    out = {}
    try:
        text = Path(f"/proc/{pid}/status").read_text()
    except OSError:
        return out
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        if key in ("VmRSS", "VmHWM", "PPid"):
            try:
                out[key] = int(rest.split()[0])
            except (IndexError, ValueError):
                pass
    return out


def _pid_record(pid_file: Path) -> dict | None:
    try:
        return json.loads(pid_file.read_text())
    except (OSError, ValueError):
        return None


def signal_owned(pid: int, sig: int, owner_ppid: int, binary: str) -> bool:
    """Signal ``pid`` only if it runs ``binary`` and is a child of ``owner_ppid``.

    Where the kernel supports pidfd (Linux >= 5.3) the check and the signal use the same process
    handle, so a PID reused in between cannot be hit. Older kernels (Android 4.19) fall back to
    check-then-kill, with the ownership re-checked immediately before the signal.
    """
    def owned() -> bool:
        try:
            exe = os.path.realpath(os.readlink(f"/proc/{pid}/exe"))
        except OSError:
            return False
        return exe == os.path.realpath(binary) and _proc_status(pid).get("PPid") == owner_ppid

    pidfd = None
    if hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"):
        try:
            pidfd = os.pidfd_open(pid)
        except OSError:
            pidfd = None
    try:
        if not owned():
            return False
        if pidfd is not None:
            signal.pidfd_send_signal(pidfd, sig)
        else:
            os.kill(pid, sig)
        return True
    except ProcessLookupError:
        return False
    finally:
        if pidfd is not None:
            os.close(pidfd)


def archive_binary_sha256(archive: Path, name: str = "llama-server") -> str | None:
    """SHA-256 of the single regular file called ``name`` inside a runtime tar.gz (None if absent/ambiguous)."""
    try:
        with tarfile.open(archive, "r:*") as tar:
            members = [m for m in tar.getmembers() if m.isfile() and Path(m.name).name == name]
            if len(members) != 1:
                return None
            fh = tar.extractfile(members[0])
            h = hashlib.sha256()
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
            return h.hexdigest()
    except (OSError, tarfile.TarError):
        return None


def probe_existing(ports=EXISTING_SERVICES, timeout: float = 3.0) -> dict:
    """HTTP status of each pre-existing local service (read-only GET; nothing is changed)."""
    out = {}
    for port, path in ports.items():
        if service.port_free(port):
            out[str(port)] = {"listening": False}
            continue
        try:
            conn = http.client.HTTPConnection(LOOPBACK, port, timeout=timeout)
            conn.request("GET", path)
            resp = conn.getresponse()
            resp.read(4096)
            out[str(port)] = {"listening": True, "http_status": resp.status}
        except (OSError, http.client.HTTPException) as exc:
            out[str(port)] = {"listening": True, "http_status": None, "error": type(exc).__name__}
    return out


class Client:
    """Minimal loopback HTTP client for the gateway (Host header pinned to 127.0.0.1:<port>)."""

    def __init__(self, port: int):
        self.port = port

    def _conn(self, timeout):
        return http.client.HTTPConnection(LOOPBACK, self.port, timeout=timeout)

    def request(self, method, path, *, token=None, origin=None, body=None, timeout=30.0):
        headers = {"Host": f"{LOOPBACK}:{self.port}"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if origin:
            headers["Origin"] = origin
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        conn = self._conn(timeout)
        try:
            conn.request(method, path, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read(8 * 1024 * 1024)
        finally:
            conn.close()
        try:
            doc = json.loads(raw) if raw else {}
        except ValueError:
            doc = {"_raw": raw[:200].decode("utf-8", "replace")}
        return resp.status, doc

    def stream(self, body, *, token, timeout=300.0, stop_after: int | None = None):
        """POST a streaming chat; returns chunk count, text, whether [DONE] was seen, timings."""
        headers = {"Host": f"{LOOPBACK}:{self.port}", "Authorization": f"Bearer {token}",
                   "Content-Type": "application/json", "Accept": "text/event-stream"}
        conn = self._conn(timeout)
        start = time.monotonic()
        first = None
        chunks, text, done = 0, "", False
        try:
            conn.request("POST", "/v1/chat/completions", body=json.dumps(dict(body, stream=True)).encode(),
                         headers=headers)
            resp = conn.getresponse()
            if resp.status != 200:
                return {"http_status": resp.status, "chunks": 0, "done": False,
                        "error": resp.read(2000).decode("utf-8", "replace")}
            while True:
                line = resp.fp.readline()
                if not line:
                    break
                line = line.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    done = True
                    break
                try:
                    piece = json.loads(data)["choices"][0].get("delta", {}).get("content")
                except (ValueError, KeyError, IndexError, TypeError, AttributeError):
                    piece = None
                if piece:
                    chunks += 1
                    text += piece
                    if first is None:
                        first = time.monotonic() - start
                    if stop_after and chunks >= stop_after:
                        break  # cancellation: close the connection mid-stream
        finally:
            conn.close()
        return {"http_status": 200, "chunks": chunks, "done": done, "text": text[:300],
                "first_token_seconds": round(first, 3) if first is not None else None,
                "elapsed_seconds": round(time.monotonic() - start, 3)}


class Sampler(threading.Thread):
    """Samples device memory every second and thermal/battery every 5 s while the harness runs."""

    def __init__(self, pid_file: Path, sense=resources.sense, memory=hardware.memory):
        super().__init__(daemon=True)
        self.pid_file, self.sense, self.memory = pid_file, sense, memory
        self.stop_event = threading.Event()
        self.samples = 0
        self.min_available_mib = None
        self.peak_rss_mib = None
        self.peak_hwm_mib = None
        self.max_temp_c = None
        self.sensors_first = None
        self.sensors_last = None

    def _sense(self):
        try:
            s = self.sense()
        except Exception:  # sensors are best-effort; never abort the run
            return
        if self.sensors_first is None:
            self.sensors_first = s
        self.sensors_last = s
        temp = (s.get("thermal") or {}).get("max_c")
        if isinstance(temp, (int, float)):
            self.max_temp_c = temp if self.max_temp_c is None else max(self.max_temp_c, temp)

    def run(self):
        tick = 0
        while not self.stop_event.is_set():
            mem = self.memory()
            avail = mem.get("available_mib")
            if type(avail) is int:
                self.min_available_mib = avail if self.min_available_mib is None else min(self.min_available_mib, avail)
            rec = _pid_record(self.pid_file)
            if rec and service.owned_process_alive(self.pid_file):
                st = _proc_status(int(rec["pid"]))
                if "VmRSS" in st:
                    rss = st["VmRSS"] // 1024
                    self.peak_rss_mib = rss if self.peak_rss_mib is None else max(self.peak_rss_mib, rss)
                if "VmHWM" in st:
                    hwm = st["VmHWM"] // 1024
                    self.peak_hwm_mib = hwm if self.peak_hwm_mib is None else max(self.peak_hwm_mib, hwm)
            if tick % 5 == 0:
                self._sense()
            self.samples += 1
            tick += 1
            self.stop_event.wait(1.0)

    def finish(self) -> dict:
        self.stop_event.set()
        self.join(timeout=10)
        self._sense()
        return {"samples": self.samples, "min_available_mib": self.min_available_mib,
                "peak_upstream_rss_mib": self.peak_rss_mib, "peak_upstream_hwm_mib": self.peak_hwm_mib,
                "max_thermal_c": self.max_temp_c, "sensors_start": self.sensors_first,
                "sensors_end": self.sensors_last,
                "note": "process RSS of the harness-owned llama-server; device-wide minimum MemAvailable"}


class Gateway:
    """The single gateway child this harness owns."""

    def __init__(self, home: Path, gateway_port: int, upstream_port: int, idle_seconds: float,
                 memory_journal: bool, python=sys.executable):
        self.home, self.port, self.upstream_port = home, gateway_port, upstream_port
        self.idle_seconds, self.memory_journal, self.python = idle_seconds, memory_journal, python
        self.proc: subprocess.Popen | None = None
        self.lines: "queue.Queue[tuple[float, str, str]]" = queue.Queue()
        self.log: list[str] = []
        self.serving: dict | None = None

    def _reader(self, stream, name):
        for raw in iter(stream.readline, ""):
            line = raw.rstrip("\n")
            self.lines.put((time.time(), name, line))
            self.log.append(f"{name}: {line}")
            if name == "stdout" and line.startswith("{") and '"event": "serving"' in line:
                try:
                    self.serving = json.loads(line)
                except ValueError:
                    pass

    def start(self, timeout: float) -> dict:
        pkg_root = str(Path(__file__).resolve().parent.parent)
        env = dict(os.environ, PYTHONPATH=pkg_root + os.pathsep + os.environ.get("PYTHONPATH", ""),
                   PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1")
        cmd = [self.python, "-m", "aetherion_bootstrap", "--home", str(self.home), "serve",
               "--gateway-port", str(self.port), "--upstream-port", str(self.upstream_port),
               "--idle-unload-minutes", repr(self.idle_seconds / 60.0)]
        if self.memory_journal:
            cmd.append("--memory-journal")
        started = time.monotonic()
        self.serving = None
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                     text=True, env=env)  # noqa: S603 - fixed argv, no shell
        for stream, name in ((self.proc.stdout, "stdout"), (self.proc.stderr, "stderr")):
            threading.Thread(target=self._reader, args=(stream, name), daemon=True).start()
        deadline = started + timeout
        while time.monotonic() < deadline:
            if self.serving:
                return {"ok": True, "seconds": round(time.monotonic() - started, 2), "pid": self.proc.pid}
            if self.proc.poll() is not None:
                time.sleep(0.3)  # let the readers drain
                return {"ok": False, "exit_code": self.proc.returncode, "output": self.log[-20:]}
            time.sleep(0.2)
        return {"ok": False, "reason": f"gateway did not report serving within {timeout:.0f}s",
                "output": self.log[-20:]}

    def _close_pipes(self):
        time.sleep(0.2)  # let the reader threads drain the last lines
        for stream in (self.proc.stdout, self.proc.stderr):
            try:
                stream.close()
            except (OSError, ValueError):
                pass

    def stop(self, grace: float = 30.0) -> dict:
        if not self.proc or self.proc.poll() is not None:
            if self.proc:
                self._close_pipes()
            return {"stopped": False, "reason": "not running"}
        self.proc.send_signal(signal.SIGTERM)  # our own child only
        try:
            self.proc.wait(timeout=grace)
            out = {"stopped": True, "exit_code": self.proc.returncode}
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=10)
            out = {"stopped": True, "forced": True}
        self._close_pipes()
        return out

    def code_after(self, since: float, timeout: float = 10.0) -> str | None:
        """The pairing code the gateway announced on its own stderr (the operator's terminal)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                at, name, line = self.lines.get(timeout=0.5)
            except queue.Empty:
                continue
            if name == "stderr" and at >= since - 1:
                m = re.search(r"\b(\d{6})\b", line)
                if m:
                    return m.group(1)
        return None


# --- the run ------------------------------------------------------------------------------------
class Run:
    def __init__(self):
        self.checks: list[dict] = []

    def add(self, cid: str, title: str, status: str, detail: str = "", **data) -> dict:
        assert status in ("pass", "fail", "blocked", "skipped", "manual")
        rec = {"id": cid, "title": title, "status": status, "detail": detail}
        if data:
            rec["data"] = data
        self.checks.append(rec)
        print(f"[{status.upper():7}] {title}{' — ' + detail if detail else ''}", file=sys.stderr, flush=True)
        return rec

    def verdict(self, physical: bool) -> str:
        statuses = {c["status"] for c in self.checks}
        if "blocked" in statuses:
            return "BLOCKED"
        if "fail" in statuses:
            return "FAIL"
        if not physical:
            return "PASS-NON-PHYSICAL"
        by_id = {c["id"]: c["status"] for c in self.checks}
        if any(by_id.get(k) != "pass" for k in PROVENANCE_REQUIRED):
            return "INCOMPLETE"  # physical and working, but provenance was not fully verified
        return "PASS"


def _wait_state(client: Client, want: str, timeout: float, token=None) -> tuple[bool, dict, float]:
    start = time.monotonic()
    doc = {}
    while time.monotonic() - start < timeout:
        try:
            status, doc = client.request("GET", "/aetherion/v1/status", token=token, timeout=5)
        except OSError:
            status, doc = 0, {}
        if status == 200 and doc.get("state") == want:
            return True, doc, time.monotonic() - start
        time.sleep(0.5)
    return False, doc, time.monotonic() - start


def _chat(client: Client, token: str, content: str, max_tokens: int = 64, timeout: float = 300.0):
    start = time.monotonic()
    status, doc = client.request("POST", "/v1/chat/completions", token=token, timeout=timeout,
                                 body={"model": "aetherion", "messages": [{"role": "user", "content": content}],
                                       "max_tokens": max_tokens, "temperature": 0, "stream": False})
    elapsed = time.monotonic() - start
    text = ""
    try:
        text = doc["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        pass
    t = doc.get("timings") or {}
    return status, {"text": text.strip()[:300], "elapsed_seconds": round(elapsed, 3),
                    "prompt_tokens": t.get("prompt_n"), "prompt_tokens_per_second": t.get("prompt_per_second"),
                    "generated_tokens": t.get("predicted_n"),
                    "generation_tokens_per_second": t.get("predicted_per_second"), "error": doc.get("code")}


def _git_commit() -> str | None:
    root = Path(__file__).resolve().parents[3]
    if not (root / ".git").exists() or not shutil.which("git"):
        return None
    try:
        out = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True,
                             timeout=10, check=False)
        dirty = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"],
                               capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    sha = out.stdout.strip()
    return (sha + ("-dirty" if dirty.stdout.strip() else "")) if sha else None


def run_acceptance(args, *, device=None, existing_ports=EXISTING_SERVICES) -> tuple[dict, int]:
    layout = install.Layout(Path(args.home) if args.home else install.default_home())
    run = Run()
    started = datetime.now(timezone.utc)
    dev = device if device is not None else device_identity()
    run.add("device", "Device identity", "pass" if dev["physical"] else "skipped", dev["physical_reason"])
    commit = _git_commit()
    if commit is None:
        run.add("source_clean", "Harness source is a clean, identified git checkout", "skipped",
                "not run from a git checkout: the source revision cannot be proven")
    elif commit.endswith("-dirty"):
        run.add("source_clean", "Harness source is a clean, identified git checkout", "skipped",
                f"tracked files differ from {commit[:12]}: this record cannot be a full PASS")
    else:
        run.add("source_clean", "Harness source is a clean, identified git checkout", "pass", commit)

    record = {"schema": SCHEMA, "started_at": started.isoformat(timespec="seconds"),
              "harness": {"version": __version__, "source_commit": commit, "argv": sys.argv[1:]},
              "device": dev, "physical": dev["physical"], "checks": run.checks}

    def finish(gateway=None, sampler=None):
        if gateway is not None:
            gateway.stop()
        if sampler is not None:
            record["resources"] = sampler.finish()
            _calibration_sample(layout, record)
        record["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        record["verdict"] = run.verdict(dev["physical"])
        record["manual_pending"] = [c["id"] for c in run.checks if c["status"] == "manual"]
        return record, EXIT[record["verdict"]]

    # Installed slot + provenance --------------------------------------------------------------
    state = install.read_state(layout)
    cur = state.get("current")
    if not cur:
        run.add("install", "Installed Aetherion slot", "blocked",
                f"no installation under {layout.home}; run `install` first")
        return finish()
    record["slot"] = {k: cur.get(k) for k in ("model_id", "model_sha256", "model_size", "edition", "license_id",
                                              "runtime_target", "runtime_sha256", "ctx_size", "manifest_version")}
    model_path = Path(cur["model_path"])
    ok = model_path.is_file() and model_path.stat().st_size == cur["model_size"] and _sha256(model_path) == cur["model_sha256"]
    run.add("model_sha256", "Model bytes match the recorded SHA-256", "pass" if ok else "fail", cur["model_sha256"][:16])
    binary = Path(cur["runtime_bin"])
    if binary.is_file():
        record["slot"]["runtime_bin_sha256"] = _sha256(binary)
    run.add("license", "Model license and notice present", "pass" if Path(cur.get("license_file") or "/nonexistent").is_file()
            else "fail", cur.get("license_id") or "")
    if args.archive:
        archive = Path(args.archive)
        digest = _sha256(archive) if archive.is_file() else None
        run.add("archive_sha256", "Runtime archive digest matches the installed slot",
                "pass" if digest == cur.get("runtime_sha256") else "fail", digest or "archive not found")
        inner = archive_binary_sha256(archive) if digest else None
        installed = record["slot"].get("runtime_bin_sha256")
        run.add("runtime_binary", "Installed runtime binary is byte-identical to the archive's llama-server",
                "pass" if inner and inner == installed else "fail",
                f"archive {str(inner)[:16]}, installed {str(installed)[:16]}")
        if args.attest:
            gh = os.environ.get("AETHERION_GH") or shutil.which("gh")
            if not gh:
                run.add("attestation", "Build provenance attestation (gh attestation verify)", "fail", "gh not installed")
            else:
                out = subprocess.run([gh, "attestation", "verify", str(archive), "--repo", REPO],
                                     capture_output=True, text=True, timeout=180, check=False)
                run.add("attestation", "Build provenance attestation (gh attestation verify)",
                        "pass" if out.returncode == 0 else "fail", (out.stdout or out.stderr).strip()[-300:])
        else:
            run.add("attestation", "Build provenance attestation", "skipped", "pass --attest (needs gh) to verify")
    else:
        run.add("archive_sha256", "Runtime archive digest", "skipped",
                "pass --archive <downloaded archive> to re-check the digest")
        run.add("runtime_binary", "Installed runtime binary vs archive", "skipped", "needs --archive")
        run.add("attestation", "Build provenance attestation", "skipped", "needs --archive and --attest")
    if any(c["status"] == "fail" for c in run.checks):
        return finish()

    # Ports, existing services, admission -----------------------------------------------------
    before = probe_existing(existing_ports)
    record["existing_services_before"] = before
    busy = [p for p in (args.gateway_port, args.upstream_port) if not service.port_free(p)]
    if busy:
        run.add("ports", "Harness ports are free", "blocked",
                f"127.0.0.1:{busy} in use by a process this harness does not own; it will not be stopped. "
                "Free it yourself or choose --gateway-port/--upstream-port")
        return finish()
    run.add("ports", "Harness ports are free", "pass", f"gateway {args.gateway_port}, upstream {args.upstream_port}")
    for name in ("llama-server.pid", "llama-server-verify.pid"):
        pf = layout.run / name
        if service.owned_process_alive(pf):
            run.add("home_idle", "No Aetherion runtime from this home is already running", "blocked",
                    f"{pf} records running pid {(_pid_record(pf) or {}).get('pid')}; stop that service yourself "
                    "(this harness never stops it) and re-run")
            return finish()
    run.add("home_idle", "No Aetherion runtime from this home is already running", "pass")
    def attempt():
        hw = hardware.detect(layout.home)
        adm = manifest.launch_admission(cur, hw)
        ok, reason, est = resources.admit(dict(cur, ctx_size=adm["context"]), hw, state.get("measured_overhead_mib") or {})
        return {"ready": adm["allowed"] and ok, "model_verified": True, "launch_admission": adm,
                "reason": adm["reason"] if not adm["allowed"] else reason, "hw": hw, "est": est}

    wait_min = getattr(args, "wait_for_resources", 0) or 0
    waits = []
    att = resources.wait_until_admitted(attempt, wait_min * 60, on_wait=lambda r, d, n: (
        waits.append({"attempt": n, "available_mib": r["launch_admission"].get("available_mib"), "next_check_seconds": d}),
        print(f"[WAITING] memory: {r['launch_admission'].get('available_mib')} MiB available, "
              f"{r['launch_admission'].get('required_mib')} required; next check in {d} s", file=sys.stderr, flush=True))) \
        if wait_min > 0 else attempt()
    hw, admission, est = att["hw"], att["launch_admission"], att["est"]
    ok = att["ready"]
    reason = att["reason"]
    record["admission"] = {"launch_admission": admission, "resource_estimate": est, "memory": hw.get("memory"),
                           "waited": {"minutes_allowed": wait_min, "seconds": att.get("waited_seconds", 0),
                                      "checks": waits}}
    from . import calibration
    record["admission"]["calibration_shadow"] = calibration.shadow_decision(cur, hw, state)
    if not ok:
        why = reason
        run.add("admission", "Resource admission (Android floor 2048 MiB available)", "blocked",
                (f"waited {att.get('waited_seconds', 0)} s; " if wait_min > 0 else "") + f"{why}: available {admission.get('available_mib')} MiB, required {admission.get('required_mib')} MiB. "
                "Nothing was launched and no other service was touched.")
        return finish()
    run.add("admission", "Resource admission", "pass",
            f"available {admission['available_mib']} MiB ≥ required {admission['required_mib']} MiB; "
            f"context {admission['context']}")

    # Start; everything from here runs under guaranteed cleanup -----------------------------------
    pid_file = layout.run / "llama-server.pid"
    sampler = Sampler(pid_file)
    sampler.start()
    gw = Gateway(layout.home, args.gateway_port, args.upstream_port, args.idle_seconds, args.memory_write_test)
    run_start = time.time()
    try:
        _lifecycle(args, run, record, layout, cur, hw, admission, gw, pid_file, existing_ports, before)
    except BaseException as exc:  # includes KeyboardInterrupt: still clean up and write the record
        run.add("aborted", "Run finished without interruption", "fail", f"{type(exc).__name__}: {exc}"[:300])
    finally:
        gw.stop()
        rec = _pid_record(pid_file)
        if rec and int(rec.get("started", 0)) >= int(run_start) - 1 and service.owned_process_alive(pid_file):
            # The gateway child died and left the llama-server it started: this run's own process.
            service.stop(pid_file)
            run.add("orphan", "No runtime process left behind", "fail",
                    f"pid {rec.get('pid')} started by this run's gateway outlived it; stopped")
    return finish(None, sampler)


def journal_scope_counts(layer) -> tuple[dict, list[str]]:
    """Record counts per listed memory scope for the restart-persistence check.

    Unsafe scopes that `scopes()` lists (dangling or symlinked journals or scope directories,
    special files) and malformed journals are reported as unreadable (count None) instead of
    raising, so the check records `restart_persistence` as fail rather than aborting the run.
    """
    counts, unreadable = {}, []
    for sc in layer.scopes():
        n = layer.scope_record_count(sc)
        counts[sc] = n
        if n is None:
            unreadable.append(sc)
    return counts, unreadable


def _lifecycle(args, run, record, layout, cur, hw, admission, gw, pid_file, existing_ports, before):
    readiness = service.readiness_timeout(cur["model_size"], (hw.get("memory") or {}).get("total_mib"),
                                          hw.get("cpu_count"))
    res = gw.start(readiness * 2 + 120)
    if not res["ok"]:
        run.add("startup", "Gateway + runtime startup", "fail", res.get("reason") or f"exit {res.get('exit_code')}",
                output=res.get("output"))
        return
    run.add("startup", "Gateway + runtime startup (startup self-test included)", "pass", f"{res['seconds']} s",
            self_test=(gw.serving or {}).get("self_test"))
    client = Client(args.gateway_port)
    owner = layout.gateway_token.read_text().strip()

    ready, doc, _ = _wait_state(client, "ready", 30)
    run.add("status_ready", "Gateway reports Ready (health + acceptance)", "pass" if ready and doc.get("accepted") else "fail",
            f"state {doc.get('state')}, edition {doc.get('edition')}")

    # Unauthenticated rejection
    s1, d1 = client.request("GET", "/v1/models")
    s2, d2 = client.request("POST", "/v1/chat/completions",
                            body={"messages": [{"role": "user", "content": "hi"}], "max_tokens": 4})
    run.add("unauthenticated", "Unauthenticated model requests are rejected (401)",
            "pass" if (s1, s2) == (401, 401) else "fail", f"GET /v1/models {s1}, POST chat {s2}")

    # Real inference + speeds
    status, inf = _chat(client, owner, "In one short sentence, what is the sea?", max_tokens=64)
    real = status == 200 and bool(inf["text"]) and (inf.get("generated_tokens") or 0) > 0
    run.add("inference", "Real inference with measured prompt and generation speed", "pass" if real else "fail",
            f"{inf.get('generated_tokens')} tokens at {inf.get('generation_tokens_per_second')} tok/s; "
            f"prompt {inf.get('prompt_tokens')} at {inf.get('prompt_tokens_per_second')} tok/s", **inf)

    # Context allocation (upstream /props, read with the local upstream key)
    key = layout.upstream_key.read_text().strip()
    pstatus, props = service.http_json(f"http://{LOOPBACK}:{args.upstream_port}/props", token=key, timeout=10)
    n_ctx = (props.get("default_generation_settings") or {}).get("n_ctx") or props.get("n_ctx")
    run.add("context", "Context allocated as admitted", "pass" if n_ctx == admission["context"] else "fail",
            f"runtime n_ctx {n_ctx}, admitted {admission['context']}", http_status=pstatus)

    # Streaming
    st = client.stream({"model": "aetherion", "messages": [{"role": "user", "content": "Name three colours."}],
                        "max_tokens": 48, "temperature": 0}, token=owner)
    run.add("streaming", "Token streaming ends with [DONE]", "pass" if st["chunks"] >= 2 and st["done"] else "fail",
            f"{st['chunks']} chunks, first token {st.get('first_token_seconds')} s", **st)

    # Cancellation
    cancel = client.stream({"model": "aetherion", "messages": [{"role": "user", "content": "Count from 1 to 300."}],
                            "max_tokens": 400, "temperature": 0}, token=owner, stop_after=3)
    after_status, after = _chat(client, owner, "Say OK.", max_tokens=8, timeout=120)
    cancelled = cancel["chunks"] >= 3 and not cancel["done"] and after_status == 200
    run.add("cancellation", "Cancelling a stream mid-reply; the runtime keeps serving", "pass" if cancelled else "fail",
            f"closed after {cancel['chunks']} chunks; next request HTTP {after_status} in {after['elapsed_seconds']} s")

    # Pairing + revocation (code read from the gateway's own terminal output)
    origin = args.origin
    since = time.time()
    ps, pdoc = client.request("POST", "/aetherion/v1/pair/start", origin=origin, body={})
    code = gw.code_after(since) if ps == 200 else None
    tok = None
    if code:
        cs, cdoc = client.request("POST", "/aetherion/v1/pair/complete", origin=origin,
                                  body={"pairing_id": pdoc.get("pairing_id"), "code": code})
        tok = cdoc.get("token") if cs == 200 else None
    use_s = client.request("GET", "/v1/models", token=tok, origin=origin)[0] if tok else None
    wrong_origin = client.request("GET", "/v1/models", token=tok, origin=None)[0] if tok else None
    rev_s = client.request("DELETE", "/aetherion/v1/pair", token=tok, origin=origin)[0] if tok else None
    after_rev = client.request("GET", "/v1/models", token=tok, origin=origin)[0] if tok else None
    paired = (use_s, wrong_origin, rev_s, after_rev) == (200, 401, 204, 401)
    run.add("pairing", "Pairing code → origin-bound token → revocation", "pass" if paired else "fail",
            f"start {ps}, use {use_s}, other origin {wrong_origin}, revoke {rev_s}, after revoke {after_rev}")

    # Idle unload + automatic reload
    if args.idle_seconds > 0:
        went_idle, idoc, waited = _wait_state(client, "idle", args.idle_seconds + 60)
        unloaded = went_idle and not service.owned_process_alive(pid_file)
        mem_idle = hardware.memory().get("available_mib")
        rs, reload_ = _chat(client, owner, "Say hello.", max_tokens=16) if went_idle else (None, {})
        back, _, _ = _wait_state(client, "ready", 30)
        run.add("idle_reload", "Idle unload frees the model; next request reloads it automatically",
                "pass" if unloaded and rs == 200 and back else "fail",
                f"idle after {waited:.0f} s (available {mem_idle} MiB); reload request HTTP {rs} "
                f"in {reload_.get('elapsed_seconds')} s", reload=reload_)
    else:
        run.add("idle_reload", "Idle unload and reload", "skipped", "--idle-seconds 0")

    # Crash recovery: kill ONLY the llama-server our gateway child started
    rec = _pid_record(pid_file)
    killed = bool(rec and signal_owned(int(rec["pid"]), signal.SIGKILL, gw.proc.pid, rec.get("binary", "")))
    if not killed:
        run.add("crash_recovery", "Crash recovery", "fail", "could not prove ownership of the runtime process; not killed")
    else:
        seen, cdoc, _ = _wait_state(client, "idle", 30)
        rs, rec_ = _chat(client, owner, "Say hello again.", max_tokens=16)
        back, bdoc, _ = _wait_state(client, "ready", 30)
        run.add("crash_recovery", "Runtime crash is detected and recovered on the next request",
                "pass" if seen and (cdoc.get("recovered_crashes") or 0) >= 1 and rs == 200 and back else "fail",
                f"crash seen {seen} (recovered_crashes {cdoc.get('recovered_crashes')}); recovery request HTTP {rs} "
                f"in {rec_.get('elapsed_seconds')} s", recovery=rec_)

    # Restart persistence
    from .identity import IdentityLayer
    marker = None
    if args.memory_write_test:
        marker = f"acceptance marker {int(time.time())}"
        _chat(client, owner, f"Remember this test phrase: {marker}", max_tokens=8)
    layer = IdentityLayer(layout.home, journal=False)
    ident_before = json.dumps(layer.identity, sort_keys=True)
    counts_before, unreadable_before = journal_scope_counts(layer)
    stop1 = gw.stop()
    gone = not service.owned_process_alive(pid_file) and service.port_free(args.gateway_port)
    res2 = gw.start(readiness * 2 + 120)
    layer2 = IdentityLayer(layout.home, journal=False)
    counts_after, unreadable_after = journal_scope_counts(layer2)
    unreadable = sorted(set(unreadable_before) | set(unreadable_after))
    try:
        verified = not unreadable and all(layer2.verify_scope(sc)["ok"] for sc in layer2.scopes())
    except OSError:
        verified = False
    found = not marker
    if marker and not unreadable:
        try:
            found = any(marker in json.dumps(r) for sc in layer2.scopes()
                        for r in layer2.scope_records(sc))
        except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
            found = False
    persisted = (res2["ok"] and gone and json.dumps(layer2.identity, sort_keys=True) == ident_before
                 and all(isinstance(v, int) and isinstance(counts_after.get(k), int) and counts_after[k] >= v
                     for k, v in counts_before.items()) and verified and found)
    ready2 = _wait_state(client, "ready", 30)[0] if res2["ok"] else False
    run.add("restart_persistence", "Identity and memory journal survive a clean restart",
            "pass" if persisted and ready2 else "fail",
            f"clean stop {stop1.get('stopped')}, ports released {gone}, restarted {res2['ok']}, journal verified {verified}"
            + (f", test phrase found {found}" if marker else " (non-mutating; use --memory-write-test to write and read back)")
            + (f", unreadable journal scopes {unreadable}" if unreadable else ""),
            journal_records=counts_after)
    if res2["ok"]:
        s3, inf3 = _chat(client, owner, "Say OK.", max_tokens=8)
        run.add("post_restart_inference", "Inference after restart", "pass" if s3 == 200 and inf3["text"] else "fail",
                f"HTTP {s3}")

    # Shutdown + preservation
    stop2 = gw.stop()
    released = not service.owned_process_alive(pid_file) and service.port_free(args.gateway_port) \
        and service.port_free(args.upstream_port)
    run.add("shutdown", "Clean shutdown releases the model and both ports", "pass" if released else "fail",
            f"stopped {stop2.get('stopped')}")
    after_services = probe_existing(existing_ports)
    record["existing_services_after"] = after_services
    present = {p: v for p, v in before.items() if v.get("listening")}
    if not present:
        run.add("preserve_services", "Existing services unchanged", "skipped", "none were running before the test")
    else:
        same = all(after_services.get(p) == v for p, v in present.items())
        run.add("preserve_services", "Existing services unchanged (observed, never touched)", "pass" if same else "fail",
                json.dumps({"before": present, "after": {p: after_services.get(p) for p in present}}))

    run.add("desktop", "Universal Desktop on this device reaches the gateway", "manual",
            "operator step: start `serve`, open https://aifreedomtrust.com/os/ in this device's browser, allow "
            "loopback, pair with the code shown in the terminal, send one message, then Disconnect & revoke")


def _calibration_sample(layout, record) -> None:
    """Store this run's measured runtime peak as a controlled calibration sample (shadow mode only)."""
    from . import calibration
    peak = (record.get("resources") or {}).get("peak_upstream_hwm_mib")
    slot = record.get("slot") or {}
    adm = (record.get("admission") or {}).get("launch_admission") or {}
    by_id = {c["id"]: c["status"] for c in record["checks"]}
    if type(peak) is not int or by_id.get("inference") != "pass":
        return  # only a run that really generated counts as a measurement
    state = install.read_state(layout)
    sample = calibration.record(state, model_sha256=slot.get("model_sha256"), ctx=adm.get("context"), peak_hwm_mib=peak,
                                available_before_mib=adm.get("available_mib"),
                                source="acceptance-physical" if record.get("physical") else "acceptance-non-physical")
    if sample:
        install.write_state(layout, state)
        record["calibration_sample"] = sample


# --- record output ------------------------------------------------------------------------------
def render_markdown(record: dict, json_sha256: str) -> str:
    dev = record["device"]
    props = dev.get("properties") or {}
    lines = [f"# Aetherion device acceptance — {record['verdict']}", "",
             f"* Started: {record['started_at']} · finished: {record.get('finished_at')}",
             f"* Harness: {record['harness']['version']} · source commit `{record['harness'].get('source_commit')}`",
             f"* Device: {props.get('ro.product.manufacturer')} {props.get('ro.product.model')} · Android "
             f"{props.get('ro.build.version.release')} (SDK {props.get('ro.build.version.sdk')}) · {dev['arch']} · "
             f"kernel {dev['kernel']}",
             f"* Physical hardware: **{'yes' if record['physical'] else 'no'}** — {dev['physical_reason']}",
             f"* Record: `record.json` SHA-256 `{json_sha256}`", ""]
    if record.get("slot"):
        s = record["slot"]
        lines += [f"* Model `{s.get('model_id')}` `{s.get('model_sha256')}` · edition {s.get('edition')} · "
                  f"runtime {s.get('runtime_target')} archive `{s.get('runtime_sha256')}`", ""]
    lines += ["| Check | Result | Detail |", "|---|---|---|"]
    for c in record["checks"]:
        detail = c["detail"].replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {c['title']} | {c['status'].upper()} | {detail} |")
    r = record.get("resources")
    if r:
        lines += ["", "## Resources", "",
                  f"* Minimum available memory during the run: {r.get('min_available_mib')} MiB",
                  f"* Peak runtime RSS / high-water: {r.get('peak_upstream_rss_mib')} / {r.get('peak_upstream_hwm_mib')} MiB",
                  f"* Maximum thermal reading: {r.get('max_thermal_c')} °C",
                  f"* Battery at start / end: {((r.get('sensors_start') or {}).get('battery'))} / "
                  f"{((r.get('sensors_end') or {}).get('battery'))}"]
    lines += ["", "Emulators, cross-compilation and hosted CI are never reported as physical acceptance. "
              "Steps marked MANUAL are not covered by this record until the operator confirms them.", ""]
    return "\n".join(lines)


def write_record(record: dict, out_dir: Path) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(record, indent=2, sort_keys=True, default=str) + "\n").encode()
    (out_dir / "record.json").write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    (out_dir / "record.md").write_text(render_markdown(record, digest), encoding="utf-8")
    return {"json": str(out_dir / "record.json"), "markdown": str(out_dir / "record.md"), "sha256": digest}


def cmd_acceptance(args) -> int:
    record, code = run_acceptance(args)
    home = Path(args.home) if args.home else install.default_home()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = Path(args.out) if args.out else home / "acceptance" / stamp
    paths = write_record(record, out)
    print(json.dumps({"verdict": record["verdict"], "physical": record["physical"], "record": paths,
                      "manual_pending": record.get("manual_pending")}, indent=2))
    return code


__all__ = ["device_identity", "run_acceptance", "write_record", "render_markdown", "cmd_acceptance", "SCHEMA"]
