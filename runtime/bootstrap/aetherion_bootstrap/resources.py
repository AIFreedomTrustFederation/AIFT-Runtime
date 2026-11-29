"""Adaptive Resource Manager: choose (model, context, threads) that this device can run *now*.

Starting point: the catalog's locked ``defaults`` table for the edition (manifest.py). This module
only ever steps *down* from it. Inputs:

* available RAM (MemAvailable / free / GlobalMemoryStatusEx via hardware.memory)
* runtime overhead: measured on this device (state.json) > measured in the catalog evidence
  (``resources.overhead_mib``) > a conservative formula
* context requirement: KV-cache bytes per token x requested context
* thermal state (sysfs thermal zones; Termux battery temperature) and battery state
  (sysfs power_supply; ``termux-battery-status`` when Termux:API is installed)

Every sensor is optional. When the OS does not expose it, the level is "unknown" and causes no
step-down. Unknown memory fails closed: nothing is admitted without a known available-RAM figure.
An explicitly named model goes through exactly the same edition, license and resource checks. There is no
override flag.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path

from . import hardware, manifest, records

MIB = 1024 * 1024
HOT_C = 75.0          # step down one profile, halve threads
CRITICAL_C = 85.0     # lightweight only, quarter threads
BATTERY_LOW = 30      # discharging at or below: step down one profile
BATTERY_CRITICAL = 15  # discharging at or below: lightweight only
MIN_CTX = 1024
FALLBACK_KV_BYTES_PER_TOKEN = 128 * 1024  # pessimistic (no GQA, 16 layers x 16 heads x 128 dim, f16)
CATALOG_OVERHEAD_MARGIN = 1.25   # catalog evidence comes from another machine
DEVICE_OVERHEAD_MARGIN = 1.10    # measured on this device


# --- sensing ---------------------------------------------------------------------------------
def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _termux_battery(run=subprocess.run) -> dict | None:
    binary = shutil.which("termux-battery-status")
    if not binary:
        return None
    try:
        out = run([binary], capture_output=True, text=True, timeout=5, check=True)
        data = json.loads(out.stdout)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def thermal_state(root: Path = Path("/"), termux: dict | None = None) -> dict:
    temps = []
    for zone in sorted((root / "sys/class/thermal").glob("thermal_zone*")):
        raw = _read(zone / "temp")
        try:
            value = int(raw) / 1000.0 if raw is not None else None
        except ValueError:
            value = None
        if value is not None and 0.0 < value < 150.0:  # drop disabled/bogus zones
            temps.append(value)
    source = "sysfs" if temps else None
    if not temps and termux and isinstance(termux.get("temperature"), (int, float)):
        temps.append(float(termux["temperature"]))  # battery temperature: a coarse device proxy
        source = "termux-battery-status"
    if not temps:
        return {"max_c": None, "level": "unknown", "source": None}
    hottest = max(temps)
    level = "critical" if hottest >= CRITICAL_C else ("hot" if hottest >= HOT_C else "normal")
    return {"max_c": round(hottest, 1), "level": level, "source": source}


def battery_state(root: Path = Path("/"), termux: dict | None = None) -> dict:
    percent = status = None
    source = None
    for supply in sorted((root / "sys/class/power_supply").glob("*")):
        if (_read(supply / "type") or "").lower() != "battery":
            continue
        cap = _read(supply / "capacity")
        if cap and cap.isdigit():
            percent, status, source = int(cap), (_read(supply / "status") or "unknown").lower(), "sysfs"
            break
    if percent is None and termux and isinstance(termux.get("percentage"), int):
        percent, status, source = termux["percentage"], str(termux.get("status", "unknown")).lower(), "termux-battery-status"
    if percent is None:
        return {"percent": None, "status": "unknown", "level": "unknown", "source": None}
    discharging = status in ("discharging", "not charging", "not_charging")
    if discharging and percent <= BATTERY_CRITICAL:
        level = "critical"
    elif discharging and percent <= BATTERY_LOW:
        level = "low"
    else:
        level = "ok"
    return {"percent": percent, "status": status, "level": level, "source": source}


def sense(root: Path = Path("/"), run=subprocess.run, use_termux: bool | None = None) -> dict:
    if use_termux is None:
        use_termux = hardware.is_android() if hasattr(hardware, "is_android") else False
    termux = _termux_battery(run) if use_termux else None
    return {"thermal": thermal_state(root, termux), "battery": battery_state(root, termux)}


# --- estimation ------------------------------------------------------------------------------
def kv_mib(model: dict, ctx: int) -> float:
    per_token = (model.get("resources") or {}).get("kv_bytes_per_token") or FALLBACK_KV_BYTES_PER_TOKEN
    return per_token * ctx / MIB


def estimate(model: dict, ctx: int, measured_overhead_mib: float | None = None) -> dict:
    weights = model["size"] / MIB
    res = model.get("resources") or {}
    if measured_overhead_mib is not None:
        overhead, basis = measured_overhead_mib * DEVICE_OVERHEAD_MARGIN, "measured-on-device"
    elif isinstance(res.get("overhead_mib"), (int, float)):
        overhead, basis = res["overhead_mib"] * CATALOG_OVERHEAD_MARGIN, "catalog-evidence"
    else:
        overhead, basis = 0.8 * weights + 128, "conservative-formula"
    kv = kv_mib(model, ctx)
    return {"weights_mib": round(weights), "kv_mib": round(kv), "overhead_mib": round(overhead),
            "overhead_basis": basis, "required_mib": int(weights + kv + overhead + 0.5), "ctx_size": ctx}


def reserve_mib(total_mib: int | None) -> int:
    """RAM always left to the OS and the existing services (8080/8794 keep running)."""
    return max(256, int((total_mib or 0) * 0.05))


def measured_overhead(peak_rss_mib: float, model: dict, ctx: int) -> int:
    return max(0, int(peak_rss_mib - model["size"] / MIB - kv_mib(model, ctx)))


def threads_for(cpu_count: int | None, sensors: dict) -> int | None:
    if not cpu_count:
        return None
    level = (sensors.get("thermal") or {}).get("level")
    if level == "critical":
        return max(1, cpu_count // 4)
    if level == "hot" or (sensors.get("battery") or {}).get("level") in ("low", "critical"):
        return max(1, cpu_count // 2)
    return None  # llama.cpp default


def effective_profile(device_profile: str, sensors: dict) -> tuple[str, list[str]]:
    order = manifest.PROFILE_ORDER
    idx = order.index(device_profile)
    notes = []
    thermal = (sensors.get("thermal") or {}).get("level")
    battery = (sensors.get("battery") or {}).get("level")
    if thermal == "critical" or battery == "critical":
        notes.append(f"thermal={thermal} battery={battery}: lightweight only")
        return order[0], notes
    steps = (thermal == "hot") + (battery == "low")
    if steps:
        notes.append(f"thermal={thermal} battery={battery}: step down {steps} profile(s)")
    return order[max(0, idx - steps)], notes


def _ctx_options(model: dict, requested: int | None) -> list[int]:
    ctx_max = (model.get("resources") or {}).get("context_max") or model.get("context_default", 2048)
    if requested:
        return [requested] if requested <= ctx_max else []
    first = min(model.get("context_default", 2048), ctx_max)
    out = [first]
    while out[-1] // 2 >= MIN_CTX:
        out.append(out[-1] // 2)
    return out


def static_check(model: dict, hw: dict, profile: str) -> str | None:
    """Hardware compatibility that does not depend on current load. Returns a reason or None."""
    mh = model["min_hardware"]
    total = (hw.get("memory") or {}).get("total_mib")
    if manifest.PROFILE_ORDER.index(model["profile"]) > manifest.PROFILE_ORDER.index(profile):
        return f"model profile {model['profile']} exceeds effective device profile {profile}"
    if total is None or mh["ram_mib"] > total:
        return f"needs {mh['ram_mib']} MiB total RAM, device has {total}"
    if hw.get("disk_free_mib") is not None and mh["disk_mib"] > hw["disk_free_mib"]:
        return f"needs {mh['disk_mib']} MiB free disk, device has {hw['disk_free_mib']}"
    if mh.get("arch") and hw.get("arch") not in mh["arch"]:
        return f"arch {hw.get('arch')} not in {mh['arch']}"
    return None


def check(model: dict, hw: dict, profile: str, requested_ctx: int | None, measured: dict | None) -> tuple[dict | None, str]:
    """Static + dynamic fit of one model. Returns (estimate, reason)."""
    total = (hw.get("memory") or {}).get("total_mib")
    avail = (hw.get("memory") or {}).get("available_mib")
    why = static_check(model, hw, profile)
    if why:
        return None, why
    if type(total) is not int or type(avail) is not int or not 0 <= avail <= total or total <= 0:
        return None, "available RAM unknown or invalid: failing closed"
    options = _ctx_options(model, requested_ctx)
    if not options:
        return None, f"requested context {requested_ctx} exceeds the model maximum"
    budget = avail - reserve_mib(total)
    over = (measured or {}).get(model["sha256"])
    last = None
    for ctx in options:
        est = estimate(model, ctx, over)
        if est["required_mib"] <= budget:
            return est, "fits"
        last = est
    return None, (f"needs ~{last['required_mib']} MiB at ctx {last['ctx_size']} "
                  f"(weights {last['weights_mib']} + KV {last['kv_mib']} + overhead {last['overhead_mib']}, "
                  f"{last['overhead_basis']}); available {avail} MiB minus reserve {reserve_mib(total)}")


def choose(doc: dict, hw: dict, edition: str, *, model_id: str | None = None, requested_ctx: int | None = None,
           sensors: dict | None = None, measured: dict | None = None, allow_file_urls: bool = False) -> dict:
    """Decide what to install/run. Never returns a model that failed a compatibility check."""
    sensors = sensors or {"thermal": {"level": "unknown"}, "battery": {"level": "unknown"}}
    eligible, excluded = manifest.edition_models(doc, edition, allow_file_urls)
    device = hw.get("profile", "lightweight")
    profile, notes = effective_profile(device, sensors)
    decision = {"edition": edition, "device_profile": device, "effective_profile": profile, "notes": notes,
                "sensors": sensors, "memory": hw.get("memory"), "reserve_mib": reserve_mib((hw.get("memory") or {}).get("total_mib")),
                "rejected": [], "model": None, "estimate": None,
                "threads": threads_for(hw.get("cpu_count"), sensors)}
    by_id = {m["id"]: m for m in eligible}
    if model_id:
        if model_id not in by_id:
            reason = next((e["reason"] for e in excluded if e["id"] == model_id), "not in the manifest")
            decision["rejected"].append({"id": model_id, "reason": reason})
            decision["selection"] = "named"
            return decision
        candidates, decision["selection"] = [by_id[model_id]], "named"
    else:
        table = (doc.get("defaults") or {}).get(edition)
        order = manifest.PROFILE_ORDER
        if table is not None:
            decision["selection"] = "catalog-default"
            ids = []
            for p in reversed(order[:order.index(profile) + 1]):
                mid = table.get(p)
                if mid and mid not in ids:
                    ids.append(mid)
            candidates = [by_id[i] for i in ids if i in by_id]
        else:
            decision["selection"] = "largest-fit"
            candidates = sorted(eligible, key=lambda m: (order.index(m["profile"]), m["size"]), reverse=True)
    for m in candidates:
        ok, why = records.eligible(m, edition, allow_file_urls)
        if not ok:
            decision["rejected"].append({"id": m["id"], "reason": why})
            continue
        est, why = check(m, hw, profile, requested_ctx, measured)
        if est is None:
            decision["rejected"].append({"id": m["id"], "reason": why})
            continue
        if hw.get("os") == "android":
            admission = manifest.launch_admission(dict(m, context_default=est["ctx_size"]), hw)
            if not admission["allowed"]:
                decision["rejected"].append({"id": m["id"], "reason": admission["reason"]})
                continue
        decision["model"], decision["estimate"] = m, est
        decision["launch_admissible_now"] = True
        break
    if decision["model"] is None and hw.get("os") == "android":
        # Provisioning is separate from launch (see manifest.launch_admission): on a busy phone,
        # stage the smallest statically compatible, licence-eligible candidate without starting it.
        # Launch is re-admitted later against the memory available at that moment.
        static = [m for m in candidates if records.eligible(m, edition, allow_file_urls)[0]
                  and static_check(m, hw, profile) is None and _ctx_options(m, requested_ctx)]
        if static:
            m = min(static, key=lambda x: x["size"])
            over = (measured or {}).get(m["sha256"])
            decision["model"], decision["estimate"] = m, estimate(m, _ctx_options(m, requested_ctx)[-1], over)
            decision["launch_admissible_now"] = False
            decision["notes"] = list(decision["notes"]) + [
                "staged only: not launch-admissible with the memory available now; start re-checks"]
    return decision


def admit(slot: dict, hw: dict, measured: dict | None) -> tuple[bool, str, dict]:
    """Start-time admission for an installed slot (memory may have changed since install)."""
    model = {"size": slot["model_size"], "sha256": slot["model_sha256"], "resources": slot.get("resources") or {}}
    total = (hw.get("memory") or {}).get("total_mib")
    avail = (hw.get("memory") or {}).get("available_mib")
    est = estimate(model, slot.get("ctx_size", 2048), (measured or {}).get(slot["model_sha256"]))
    if type(total) is not int or type(avail) is not int or not 0 <= avail <= total or total <= 0:
        return False, "available RAM unknown or invalid: failing closed", est
    budget = avail - reserve_mib(total)
    if est["required_mib"] > budget:
        return False, (f"insufficient memory headroom: need ~{est['required_mib']} MiB, "
                       f"available {avail} MiB minus reserve {reserve_mib(total)}"), est
    return True, "admitted", est


class IdlePressure:
    """Three consecutive known low-memory samples; unknown resets the streak."""
    def __init__(self):
        self.streak = 0

    def observe(self, mem: dict) -> bool:
        total, avail = mem.get("total_mib"), mem.get("available_mib")
        valid = (type(total) is int and type(avail) is int and total > 0 and 0 <= avail <= total)
        self.streak = min(3, self.streak + 1) if valid and avail < reserve_mib(total) else 0
        return self.streak >= 3


def peak_rss_mib(pid: int) -> int | None:
    text = _read(Path(f"/proc/{pid}/status"))
    if not text:
        return None
    for line in text.splitlines():
        if line.startswith("VmHWM:"):
            try:
                return int(line.split()[1]) // 1024
            except (IndexError, ValueError):
                return None
    return None


# Deferred startup: re-check admission at Fibonacci-spaced intervals (seconds), then every minute.
READINESS_BACKOFF = (5, 8, 13, 21, 34, 55, 60)


def readiness_delays():
    """5, 8, 13, 21, 34, 55, 60, 60, ... seconds."""
    for d in READINESS_BACKOFF:
        yield d
    while True:
        yield READINESS_BACKOFF[-1]


def is_resource_refusal(res: dict) -> bool:
    """True only for memory refusals worth waiting out; integrity or launch failures are not retried."""
    adm = res.get("launch_admission") or {}
    if adm and not adm.get("allowed") and adm.get("reason") in ("insufficient_available_memory", "memory_unknown"):
        return True
    reason = str(res.get("reason") or "")
    return res.get("model_verified") is True and reason.startswith(("insufficient memory headroom", "available RAM unknown"))


def wait_until_admitted(attempt, deadline_s: float, *, sleep=time.sleep, clock=time.monotonic, on_wait=None) -> dict:
    """Call ``attempt()`` until it is ready, it fails for a non-resource reason, or the deadline passes.

    Bounded: never past ``deadline_s`` and never more often than the backoff schedule. Nothing else is
    stopped to make room; the caller only re-checks the memory that is free at that moment.
    """
    start = clock()
    res = attempt()
    delays = readiness_delays()
    tries = 1
    while not res.get("ready") and is_resource_refusal(res):
        remaining = deadline_s - (clock() - start)
        if remaining <= 0:
            res = dict(res, waited_seconds=round(clock() - start), attempts=tries, gave_up="deadline")
            break
        delay = min(next(delays), remaining)
        if on_wait:
            on_wait(res, delay, tries)
        sleep(delay)
        res = attempt()
        tries += 1
    else:
        res = dict(res, waited_seconds=round(clock() - start), attempts=tries)
    return res


__all__ = ["sense", "thermal_state", "battery_state", "estimate", "check", "static_check", "choose", "admit",
           "measured_overhead", "peak_rss_mib", "threads_for", "effective_profile", "reserve_mib",
           "readiness_delays", "is_resource_refusal", "wait_until_admitted"]
