"""Opt-in, synthetic-only llama.cpp A/B experiment; never touches live runtime."""
import argparse
from datetime import datetime, timezone
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import signal
import socket
import statistics
import subprocess
import tempfile
import time

WORK = "AIFT-RND-CACHE-35898"
PARENT = "7635c1fd4ea1183536bbefe7bf1f2d5aafafdad9"
CANDIDATE = "25c79c8105606729c5539c8cb8150cd0354f1669"
SWITCHES = 100
LIMIT_KIB = 128 * 1024
PORT = 18089
MARKERS = ("ORCHID", "COBALT")
MAX_REPLY = 1024 * 1024
CONTEXT = 1024
MAX_GENERATION = 16
ARM_SECONDS = 3600
DEFAULT_BRIDGE_REMOTE = "aift-bridge:AIFT-Federation-Bridge"
BRIDGE_TIMEOUT_SECONDS = 60

REMOTE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}:[A-Za-z0-9_./-]{0,200}\Z")
FILENAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,180}\Z")
_PSI_SOME_RE = re.compile(r"^some\b.*\bavg10=([0-9]+(?:\.[0-9]+)?)", re.MULTILINE)
_PSI_FULL_RE = re.compile(r"^full\b.*\bavg10=([0-9]+(?:\.[0-9]+)?)", re.MULTILINE)
_FORBIDDEN_RECEIPT_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+"),
    re.compile(r"/data/data/com\.termux/files/home(?:/|\b)"),
    re.compile(r"/(?:home|Users)/[A-Za-z0-9._-]+(?:/|\b)"),
    re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s/?#]+@"),
)


class Blocked(Exception):
    pass


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def verify_file(path, digest):
    if not re.fullmatch(r"[0-9a-f]{64}", digest) or sha256(path) != digest:
        raise Blocked("artifact_digest_mismatch")


def meminfo():
    values = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, _, rest = line.partition(":")
        if key in ("MemAvailable", "SwapTotal", "SwapFree"):
            values[key] = int(rest.split()[0])
    if not {"MemAvailable", "SwapTotal"} <= set(values):
        raise Blocked("memory_evidence_unavailable")
    return values


def swap_used_kib(memory):
    if "SwapFree" not in memory:
        return None
    return max(0, memory["SwapTotal"] - memory["SwapFree"])


def sample_thermal(thermal_root=Path("/sys/class/thermal")):
    temps = []
    try:
        if thermal_root.is_dir():
            for temp_file in sorted(thermal_root.glob("thermal_zone*/temp")):
                try:
                    raw = int(temp_file.read_text().strip())
                except (OSError, ValueError):
                    continue
                temp_c = raw / 1000.0 if abs(raw) >= 1000 else float(raw)
                if -40.0 <= temp_c <= 150.0:
                    temps.append(temp_c)
    except OSError:
        pass
    return {
        "available": bool(temps),
        "zones_read": len(temps),
        "max_temp_c": round(max(temps), 2) if temps else None,
    }


def _read_psi(path):
    try:
        text = path.read_text()
    except OSError:
        return None, None
    some = _PSI_SOME_RE.search(text)
    full = _PSI_FULL_RE.search(text)
    return (float(some.group(1)) if some else None,
            float(full.group(1)) if full else None)


def sample_pressure(proc_root=Path("/proc")):
    load1 = load5 = load15 = None
    try:
        parts = (proc_root / "loadavg").read_text().split()
        if len(parts) >= 3:
            load1, load5, load15 = (round(float(parts[0]), 2),
                                    round(float(parts[1]), 2),
                                    round(float(parts[2]), 2))
    except (OSError, ValueError):
        pass
    mem_some, mem_full = _read_psi(proc_root / "pressure" / "memory")
    cpu_some, _ = _read_psi(proc_root / "pressure" / "cpu")
    return {
        "loadavg_1m": load1,
        "loadavg_5m": load5,
        "loadavg_15m": load15,
        "psi_memory_some_avg10": mem_some,
        "psi_memory_full_avg10": mem_full,
        "psi_cpu_some_avg10": cpu_some,
    }


def sample_telemetry(memory=None):
    current = meminfo() if memory is None else memory
    return {
        "mem_available_kib": current["MemAvailable"],
        "swap_total_kib": current["SwapTotal"],
        "swap_used_kib": swap_used_kib(current),
        "thermal": sample_thermal(),
        "pressure": sample_pressure(),
    }


def peak(pid):
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("VmHWM:"):
            return int(line.split()[1])
    raise Blocked("peak_rss_unavailable")


def ensure_port_free():
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", PORT))
        except OSError as exc:
            raise Blocked("experiment_port_busy") from exc


def request(key, path, payload=None, timeout=90, denied=False):
    # Direct numeric loopback, no proxy, redirects, or externally supplied URLs.
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
    try:
        conn.request("GET" if payload is None else "POST", path,
                     None if payload is None else json.dumps(payload),
                     {"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        response = conn.getresponse()
        if denied:
            if response.status not in (401, 403):
                raise Blocked("experiment_authentication_not_enforced")
            return {}
        raw = response.read(MAX_REPLY + 1)
        if response.status != 200 or len(raw) > MAX_REPLY:
            raise Blocked("unexpected_http_response")
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise Blocked("invalid_response")
        return value
    finally:
        conn.close()


def messages(index):
    marker = MARKERS[index % 2]
    # Aim for shared prefix > half of prompt and distinct suffix >=256 tokens.
    # Actual token geometry is verified against the served model before timing.
    system = ("A synthetic benchmark. Reply with only the requested label. "
              + " neutral" * 420)
    user = ((" orchid" if index % 2 == 0 else " cobalt") * 320
            + f" Trial {index // 2}. Reply with exactly {marker}.")
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def common_prefix(a, b):
    count = 0
    for left, right in zip(a, b):
        if left != right:
            break
        count += 1
    return count


def validate_geometry(prompts):
    if len(prompts) != SWITCHES + 1:
        raise Blocked("incomplete_token_geometry")
    for tokens in prompts:
        if (not isinstance(tokens, list) or not all(type(t) is int and t >= 0 for t in tokens)
                or not 700 <= len(tokens) <= CONTEXT - MAX_GENERATION):
            raise Blocked("invalid_tokenized_context")
    transitions = []
    for a, b in zip(prompts, prompts[1:]):
        shared = common_prefix(a, b)
        lost = min(len(a), len(b)) - shared
        # The old scheduler must preserve > half; the new rule requires >=256 lost.
        if shared * 2 <= max(len(a), len(b)) or lost < 256:
            raise Blocked("workload_does_not_exercise_target_cache_rule")
        transitions.append((shared, lost))
    return {"prompt_digest": hashlib.sha256(json.dumps(prompts, separators=(",", ":")).encode()).hexdigest(),
            "min_prompt_tokens": min(map(len, prompts)), "max_prompt_tokens": max(map(len, prompts)),
            "min_shared_prefix": min(t[0] for t in transitions),
            "min_distinct_suffix": min(t[1] for t in transitions)}


def completion_payload(index, ram):
    return {"model": "aift-cache-test", "messages": messages(index),
            "temperature": 0, "seed": 42, "max_tokens": MAX_GENERATION,
            "stream": False, "cache_prompt": ram != 0}


def remaining(deadline, limit=90):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise Blocked("arm_deadline_exceeded")
    return min(seconds, limit)


def ensure_resources(swap):
    memory = meminfo()
    if memory["SwapTotal"] != swap or memory["MemAvailable"] < 256 * 1024:
        raise Blocked("swap_configuration_changed_or_memory_pressure")
    return memory


def preflight_geometry(key, proc, swap, deadline):
    prompts = []
    for index in range(SWITCHES + 1):
        ensure_resources(swap)
        if proc.poll() is not None:
            raise Blocked("server_exited_during_preflight")
        prompt = request(key, "/apply-template", {"messages": messages(index)},
                         timeout=remaining(deadline)).get("prompt")
        if not isinstance(prompt, str) or not prompt:
            raise Blocked("invalid_chat_template")
        tokens = request(key, "/tokenize", {"content": prompt, "add_special": True,
                         "parse_special": True}, timeout=remaining(deadline)).get("tokens")
        prompts.append(tokens)
    return validate_geometry(prompts)


def observation(response, index, elapsed):
    try:
        message = response["choices"][0]["message"]
        content = message["content"]
        reasoning = message.get("reasoning_content") or ""
        timings = response["timings"]
        n, cached, predicted = [timings[k] for k in ("prompt_n", "cache_n", "predicted_n")]
        if (not all(type(v) is int and v >= 0 for v in (n, cached, predicted))
                or predicted == 0 or predicted > MAX_GENERATION or n + cached + predicted > CONTEXT
                or n + cached < 700):
            raise Blocked("invalid_context_or_timings")
        if (not isinstance(content, str) or not content.strip() or not isinstance(reasoning, str)
                or not math.isfinite(elapsed) or elapsed <= 0):
            raise Blocked("empty_or_invalid_generation")
        expected = MARKERS[index % 2]
        other = MARKERS[(index + 1) % 2]
        return {"tokens": n, "cached_tokens": cached, "seconds": elapsed,
                "output_sha256": hashlib.sha256(json.dumps([content, reasoning]).encode()).hexdigest(),
                "correct": content.strip() == expected,
                "disclosure": other.casefold() in (content + " " + reasoning).casefold()}
    except (KeyError, IndexError, TypeError) as exc:
        raise Blocked("missing_completion_evidence") from exc


def command(binary, model, keyfile, ram, threads):
    return [str(binary), "-m", str(model), "--alias", "aift-cache-test", "--host", "127.0.0.1",
            "--port", str(PORT), "--ctx-size", "1024", "--parallel", "1", "--cache-ram", str(ram),
            "--no-cache-idle-slots", "--no-slots", "--no-webui", "--api-key-file", str(keyfile),
            "--no-context-shift", "--gpu-layers", "0", "--fit", "off", "--threads", str(threads),
            "--threads-batch", str(threads), "--batch-size", "128", "--ubatch-size", "64",
            "--flash-attn", "off", "--cache-prompt" if ram else "--no-cache-prompt"]


def assert_receipt_redacted(text):
    for pattern in _FORBIDDEN_RECEIPT_PATTERNS:
        if pattern.search(text):
            raise Blocked("receipt_redaction_check_failed")


def deliver_receipt(report_path, remote=DEFAULT_BRIDGE_REMOTE):
    report_path = Path(report_path)
    if not REMOTE_RE.fullmatch(remote):
        raise Blocked("invalid_bridge_remote")
    if not FILENAME_RE.fullmatch(report_path.name):
        raise Blocked("invalid_receipt_filename")
    if report_path.is_symlink() or not report_path.is_file():
        raise Blocked("invalid_receipt_path")
    raw_bytes = report_path.read_bytes()
    text = raw_bytes.decode("utf-8")
    json.loads(text)
    assert_receipt_redacted(text)
    rclone_bin = shutil.which("rclone")
    if not rclone_bin:
        raise Blocked("rclone_not_available")
    remote_prefix = remote.split(":", 1)[0] + ":"
    listed = subprocess.run([rclone_bin, "listremotes"], capture_output=True, text=True,
                            timeout=BRIDGE_TIMEOUT_SECONDS, check=False)
    if listed.returncode != 0:
        raise Blocked("bridge_remote_discovery_failed")
    configured = {line.strip() for line in listed.stdout.splitlines() if line.strip()}
    if remote_prefix not in configured:
        raise Blocked("bridge_remote_not_configured")
    local_digest = hashlib.sha256(raw_bytes).hexdigest()
    remote_target = f"{remote.rstrip('/')}/{report_path.name}"
    uploaded = subprocess.run([rclone_bin, "copyto", str(report_path), remote_target, "--immutable"],
                              capture_output=True, text=True, timeout=BRIDGE_TIMEOUT_SECONDS, check=False)
    if uploaded.returncode != 0:
        raise Blocked("bridge_upload_failed")
    readback = subprocess.run([rclone_bin, "cat", remote_target], capture_output=True,
                              timeout=BRIDGE_TIMEOUT_SECONDS, check=False)
    if readback.returncode != 0:
        raise Blocked("bridge_readback_failed")
    remote_digest = hashlib.sha256(readback.stdout).hexdigest()
    if remote_digest != local_digest:
        raise Blocked("bridge_readback_sha256_mismatch")
    return {
        "delivered": True,
        "remote_target": remote_target,
        "local_sha256": local_digest,
        "remote_sha256": remote_digest,
        "sha256_verified": True,
        "transport_authority": "report_transport_only_not_remote_execution",
    }


def run_arm(binary, model, revision, ram, threads, swap, scratch):
    ensure_port_free()
    start_memory = meminfo()
    if start_memory["MemAvailable"] < model.stat().st_size // 1024 + 1024 * 1024:
        raise Blocked("insufficient_available_memory")
    start_telemetry = sample_telemetry(start_memory)
    min_mem_kib = start_memory["MemAvailable"]
    max_swap_used = swap_used_kib(start_memory)
    max_temp_c = start_telemetry["thermal"]["max_temp_c"]
    key = secrets.token_hex(32)
    keyfile = scratch / "api-key"
    keyfile.write_text(key + "\n")
    keyfile.chmod(0o600)
    # Keep necessary runtime environment only; never inherit LLAMA_ARG_CACHE_DISK
    # or credentials / external API keys.
    env = {k: os.environ[k] for k in ("PATH", "LD_LIBRARY_PATH", "TMPDIR", "LANG") if k in os.environ}
    env["HOME"] = str(scratch)
    version = subprocess.run([str(binary), "--version"], env=env, cwd=scratch,
                             capture_output=True, timeout=15, check=True)
    if not re.search(r"\b" + revision[:8] + r"[0-9a-f]*\b",
                     (version.stdout + version.stderr).decode(errors="replace")):
        # Some builds expose only seven characters.
        if not re.search(r"\b" + revision[:7] + r"\b",
                         (version.stdout + version.stderr).decode(errors="replace")):
            raise Blocked("binary_revision_mismatch")
    rows = []
    proc = subprocess.Popen(command(binary, model, keyfile, ram, threads),
                            env=env, cwd=scratch, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        arm_deadline = time.monotonic() + ARM_SECONDS
        deadline = min(arm_deadline, time.monotonic() + 120)
        while time.monotonic() < deadline:
            ensure_resources(swap)
            if proc.poll() is not None:
                raise Blocked("server_exited_during_startup")
            try:
                models = request(key, "/v1/models", timeout=remaining(deadline, 5))
                if any(item.get("id") == "aift-cache-test" for item in models.get("data", [])):
                    break
            except (OSError, Blocked, ValueError):
                pass
            time.sleep(0.5)
        else:
            raise Blocked("server_readiness_timeout")
        request(secrets.token_hex(32), "/v1/chat/completions", completion_payload(0, 0),
                timeout=remaining(arm_deadline, 5), denied=True)
        geometry = preflight_geometry(key, proc, swap, arm_deadline)
        for index in range(SWITCHES + 1):
            if proc.poll() is not None:
                raise Blocked("server_exited_during_run")
            mem_before = ensure_resources(swap)
            min_mem_kib = min(min_mem_kib, mem_before["MemAvailable"])
            start = time.monotonic()
            response = request(key, "/v1/chat/completions", completion_payload(index, ram),
                               timeout=remaining(arm_deadline))
            row = observation(response, index, time.monotonic() - start)
            if not ram and row["cached_tokens"] != 0:
                raise Blocked("cold_control_reused_cache")
            rows.append(row)
            mem_after = ensure_resources(swap)
            min_mem_kib = min(min_mem_kib, mem_after["MemAvailable"])
            used_after = swap_used_kib(mem_after)
            if used_after is not None:
                max_swap_used = used_after if max_swap_used is None else max(max_swap_used, used_after)
            if index % 20 == 0:
                temp_now = sample_thermal()["max_temp_c"]
                if temp_now is not None:
                    max_temp_c = temp_now if max_temp_c is None else max(max_temp_c, temp_now)
        high = peak(proc.pid)
        if proc.poll() is not None:
            raise Blocked("server_exited")
        end_telemetry = sample_telemetry()
        end_temp = end_telemetry["thermal"]["max_temp_c"]
        if end_temp is not None:
            max_temp_c = end_temp if max_temp_c is None else max(max_temp_c, end_temp)
        start_temp = start_telemetry["thermal"]["max_temp_c"]
        temp_delta_c = (round(end_temp - start_temp, 2)
                        if start_temp is not None and end_temp is not None else None)
        telemetry = {
            "start": start_telemetry,
            "end": end_telemetry,
            "min_mem_available_kib": min_mem_kib,
            "max_swap_used_kib": max_swap_used,
            "max_temp_c": max_temp_c,
            "temp_delta_c": temp_delta_c,
        }
        return {"rows": rows, "peak_rss_kib": high, "geometry": geometry, "telemetry": telemetry}
    finally:
        # Own child only; never pkill, restart production, or touch its PID/log.
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
        keyfile.unlink(missing_ok=True)


def evaluate(baseline, candidate, cold):
    arms = (baseline, candidate, cold)
    if any(len(arm["rows"]) != SWITCHES + 1 for arm in arms):
        raise Blocked("incomplete_switches")
    if len({arm["geometry"]["prompt_digest"] for arm in arms}) != 1:
        raise Blocked("tokenized_prompts_differ_between_arms")
    if any(row["cached_tokens"] != 0 for row in cold["rows"]):
        raise Blocked("cold_control_reused_cache")
    b, c, _ = [arm["rows"][1:] for arm in arms]
    bp, cp = [sum(row["tokens"] for row in rows) for rows in (b, c)]
    bl, cl = [statistics.median(row["seconds"] for row in rows) for rows in (b, c)]
    if bp <= 0 or bl <= 0:
        raise Blocked("invalid_baseline")
    token_gain = 1 - cp / bp
    latency_gain = 1 - cl / bl
    delta = candidate["peak_rss_kib"] - baseline["peak_rss_kib"]
    agreement = all(len({arm["rows"][i]["output_sha256"] for arm in arms}) == 1
                    for i in range(SWITCHES + 1))
    disclosure = sum(row["disclosure"] for arm in arms for row in arm["rows"])
    correct = all(row["correct"] for arm in arms for row in arm["rows"])
    checks = {"100_switches_per_arm": True, "token_reduction_50pct": token_gain >= .5,
              "latency_reduction_20pct": latency_gain >= .2, "exact_output_agreement": agreement,
              "synthetic_labels_correct": correct, "zero_marker_disclosure": disclosure == 0,
              "peak_rss_delta_le_128mib": delta <= LIMIT_KIB, "cold_control_zero_cache": True}
    return {"checks": checks, "token_reduction": token_gain, "latency_reduction": latency_gain,
            "baseline_prompt_tokens": bp, "candidate_prompt_tokens": cp,
            "baseline_median_seconds": bl, "candidate_median_seconds": cl,
            "peak_rss_delta_kib": delta, "marker_disclosures": disclosure,
            "status": "synthetic_gates_passed" if all(checks.values()) else "synthetic_gates_failed"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "candidate", "model"):
        parser.add_argument("--" + name, type=Path, required=True)
        parser.add_argument("--" + name + "-sha256", required=True)
    parser.add_argument("--threads", type=int, choices=range(1, 9), default=2)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--order", choices=("baseline-first", "candidate-first"), default="baseline-first")
    parser.add_argument("--deliver-bridge", action="store_true",
                        help="Upload only the redacted receipt via configured rclone bridge and verify SHA-256 readback.")
    parser.add_argument("--bridge-remote", default=DEFAULT_BRIDGE_REMOTE)
    parser.add_argument("--approved-synthetic-run", action="store_true")
    args = parser.parse_args()
    if not args.approved_synthetic_run:
        parser.error("explicit operator approval required")
    # Exclusive private receipt; no arbitrary overwrite or symlink follow.
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(args.report, flags, 0o600)
    receipt = {
        "work": WORK,
        "status": "blocked",
        "lifecycle_state": "implemented_synthetic_candidate",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "baseline_revision": PARENT,
        "candidate_revision": CANDIDATE,
        "context": CONTEXT,
        "cache_mib": 128,
        "disk_cache": False,
        "architecture": platform.machine(),
        "threads": args.threads,
        "production_authorization": "not_granted",
        "identity_isolation": "not_proven",
        "order": args.order,
        "arm_deadline_seconds": ARM_SECONDS,
        "harness_sha256": sha256(Path(__file__)),
        "governance": {
            "cdr_domains": ["01", "02", "04"],
            "methodology": "SOP-ALOHA-001",
            "monolithic0de_authority": "unchanged_no_mutation",
            "gateway_contract": "AIFT-OS internal/uxi loopback completer",
            "living_genome_boundary": "prompt_cache_is_not_persistent_identity_or_memory",
            "report_transport_vs_execution": "transport_only_no_remote_execution",
        },
    }
    def interrupted(signum, frame):
        raise Blocked("interrupted")
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    try:
        for name in ("baseline", "candidate", "model"):
            path = getattr(args, name).resolve(strict=True)
            digest = getattr(args, name + "_sha256")
            verify_file(path, digest)
            setattr(args, name, path)
            receipt[name + "_sha256"] = digest
        with args.model.open("rb") as f:
            if f.read(4) != b"GGUF":
                raise Blocked("model_not_gguf")
        if args.baseline == args.candidate:
            raise Blocked("same_binary_path")
        swap = meminfo()["SwapTotal"]
        receipt["swap_total_kib"] = swap
        with tempfile.TemporaryDirectory(prefix="aift-cache-") as directory:
            scratch = Path(directory)
            arms = {}
            order = ["baseline", "candidate"] if args.order == "baseline-first" else ["candidate", "baseline"]
            for name in order + ["cold"]:
                binary, revision = (args.baseline, PARENT) if name == "baseline" else (args.candidate, CANDIDATE)
                arms[name] = run_arm(binary, args.model, revision, 0 if name == "cold" else 128,
                                     args.threads, swap, scratch)
                # Synthetic-only digest/metrics, never raw prompts or output. Keep completed arms on failure.
                receipt["arms"] = arms
            receipt.update(evaluate(arms["baseline"], arms["candidate"], arms["cold"]))
        if meminfo()["SwapTotal"] != swap:
            raise Blocked("swap_configuration_changed")
        ensure_port_free()
        receipt["rollback_and_restoration"] = {
            "experiment_port": PORT,
            "experiment_port_released": True,
            "production_port_8080_untouched": True,
            "swap_total_unchanged": True,
            "production_artifacts_modified": False,
        }
    except Blocked as exc:
        receipt.update(status="blocked", reason=str(exc))
    except (OSError, ValueError, subprocess.SubprocessError):
        receipt.update(status="blocked", reason="runtime_or_artifact_error")
    finally:
        raw = json.dumps(receipt, indent=2, allow_nan=False) + "\n"
        try:
            assert_receipt_redacted(raw)
        except Blocked:
            raw = json.dumps({"work": WORK, "status": "blocked",
                              "reason": "receipt_redaction_check_failed"}, indent=2) + "\n"
            receipt["status"] = "blocked"
        with os.fdopen(fd, "w") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
    if args.deliver_bridge:
        try:
            delivery = deliver_receipt(args.report, args.bridge_remote)
            print(json.dumps(delivery, sort_keys=True))
        except (Blocked, OSError, ValueError, subprocess.SubprocessError) as exc:
            reason = str(exc) if isinstance(exc, Blocked) else "bridge_delivery_error"
            print(json.dumps({"delivered": False, "reason": reason,
                              "transport_authority": "report_transport_only_not_remote_execution"},
                             sort_keys=True))
            return 1
    return 0 if receipt["status"] == "synthetic_gates_passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
