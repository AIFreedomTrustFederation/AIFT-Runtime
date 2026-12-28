"""Opt-in, synthetic-only llama.cpp A/B experiment; never touches live runtime."""
import argparse
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import platform
import re
import secrets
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
        if key in ("MemAvailable", "SwapTotal"):
            values[key] = int(rest.split()[0])
    if set(values) != {"MemAvailable", "SwapTotal"}:
        raise Blocked("memory_evidence_unavailable")
    return values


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


def run_arm(binary, model, revision, ram, threads, swap, scratch):
    ensure_port_free()
    if meminfo()["MemAvailable"] < model.stat().st_size // 1024 + 1024 * 1024:
        raise Blocked("insufficient_available_memory")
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
            ensure_resources(swap)
            start = time.monotonic()
            response = request(key, "/v1/chat/completions", completion_payload(index, ram),
                               timeout=remaining(arm_deadline))
            row = observation(response, index, time.monotonic() - start)
            if not ram and row["cached_tokens"] != 0:
                raise Blocked("cold_control_reused_cache")
            rows.append(row)
            ensure_resources(swap)
        high = peak(proc.pid)
        if proc.poll() is not None:
            raise Blocked("server_exited")
        return {"rows": rows, "peak_rss_kib": high, "geometry": geometry}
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
              "peak_rss_delta_le_128mib": delta <= LIMIT_KIB}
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
    parser.add_argument("--approved-synthetic-run", action="store_true")
    args = parser.parse_args()
    if not args.approved_synthetic_run:
        parser.error("explicit operator approval required")
    # Exclusive private receipt; no arbitrary overwrite.
    fd = os.open(args.report, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    receipt = {"work": WORK, "status": "blocked", "baseline_revision": PARENT,
               "candidate_revision": CANDIDATE, "context": 1024, "cache_mib": 128,
               "disk_cache": False, "architecture": platform.machine(), "threads": args.threads,
               "production_authorization": "not_granted", "identity_isolation": "not_proven",
               "order": args.order, "arm_deadline_seconds": ARM_SECONDS,
               "harness_sha256": sha256(Path(__file__))}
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
    except Blocked as exc:
        receipt.update(status="blocked", reason=str(exc))
    except (OSError, ValueError, subprocess.SubprocessError):
        receipt.update(status="blocked", reason="runtime_or_artifact_error")
    finally:
        with os.fdopen(fd, "w") as f:
            json.dump(receipt, f, indent=2, allow_nan=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
    return 0 if receipt["status"] == "synthetic_gates_passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
