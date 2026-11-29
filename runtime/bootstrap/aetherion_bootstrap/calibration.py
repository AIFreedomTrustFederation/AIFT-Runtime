"""Experimental adaptive resource calibration (SHADOW MODE ONLY).

The production Android admission floor (2048 MiB available, manifest.launch_admission) is an
engineering policy, not a measured model minimum. This module gathers the evidence a future,
explicitly approved policy change would need, without changing any decision today:

* Every successful load records a sample: the llama-server's peak resident memory (VmHWM), the
  context and threads it ran with, and the memory available just before it started.
* ``shadow_decision`` computes a calibrated requirement from those samples (largest observed peak
  x CALIBRATION_MARGIN, plus the OS/service reserve) and reports what that policy WOULD decide next
  to what production admission DID decide.
* Evidence is "sufficient" only with >= MIN_SAMPLES samples on >= MIN_DAYS distinct days whose
  peaks agree within MAX_SPREAD. Sufficiency is reported, never acted on.

Nothing here is consulted by start, serve, install or the gateway. Using a calibrated requirement
for real admission needs physical acceptance records and the operator's approval in a separate,
reviewed change.
"""
from __future__ import annotations

import math
import time

from . import manifest, resources

SCHEMA = "aift.aetherion.calibration.v1"
CALIBRATION_MARGIN = 1.25
MIN_SAMPLES = 5
MIN_DAYS = 2
MAX_SPREAD = 1.20
KEEP_SAMPLES = 21
ANDROID_FLOOR_MIB = 2048  # manifest.launch_admission's production floor (reported, never changed here)


def _bucket(state: dict, sha: str, ctx: int) -> list:
    cal = state.setdefault("calibration", {"schema": SCHEMA, "models": {}})
    return cal.setdefault("models", {}).setdefault(sha, {}).setdefault(f"ctx:{int(ctx)}", [])


def record(state: dict, *, model_sha256: str, ctx: int, peak_hwm_mib, available_before_mib=None, threads=None,
           source: str = "serve", now: float | None = None) -> dict | None:
    """Append one sample (in place). Invalid measurements are ignored, never recorded as zero."""
    if type(peak_hwm_mib) is not int or peak_hwm_mib <= 0 or type(ctx) is not int or ctx <= 0:
        return None
    if not (isinstance(model_sha256, str) and len(model_sha256) == 64):
        return None
    sample = {"at": int(now if now is not None else time.time()), "peak_hwm_mib": peak_hwm_mib, "ctx": ctx,
              "threads": threads, "available_before_mib": available_before_mib if type(available_before_mib) is int else None,
              "source": source, "kind": "process_high_water_rss_not_total_device_memory"}
    bucket = _bucket(state, model_sha256, ctx)
    bucket.append(sample)
    del bucket[:-KEEP_SAMPLES]
    return sample


def samples(state: dict, sha: str, ctx: int) -> list:
    return list(((state.get("calibration") or {}).get("models") or {}).get(sha, {}).get(f"ctx:{int(ctx)}", []))


def evidence(sample_list: list) -> dict:
    peaks = [s["peak_hwm_mib"] for s in sample_list]
    days = {time.strftime("%Y-%m-%d", time.gmtime(s["at"])) for s in sample_list}
    spread = (max(peaks) / min(peaks)) if peaks else None
    reasons = []
    if len(peaks) < MIN_SAMPLES:
        reasons.append(f"{len(peaks)} of {MIN_SAMPLES} samples")
    if len(days) < MIN_DAYS:
        reasons.append(f"{len(days)} of {MIN_DAYS} distinct days")
    if spread is not None and spread > MAX_SPREAD:
        reasons.append(f"peak spread {spread:.2f} > {MAX_SPREAD}")
    return {"samples": len(peaks), "days": len(days), "max_peak_mib": max(peaks) if peaks else None,
            "min_peak_mib": min(peaks) if peaks else None, "spread": round(spread, 3) if spread else None,
            "sufficient": not reasons, "insufficient_because": reasons}


def shadow_decision(slot: dict, hw: dict, state: dict) -> dict:
    """What a calibrated policy would decide now, next to the production decision. Advisory only."""
    prod = manifest.launch_admission(slot, hw)
    ev = evidence(samples(state, slot["model_sha256"], prod["context"]))
    mem = hw.get("memory") or {}
    total, avail = mem.get("total_mib"), mem.get("available_mib")
    calibrated = None
    if ev["max_peak_mib"]:
        calibrated = int(math.ceil(ev["max_peak_mib"] * CALIBRATION_MARGIN)) + resources.reserve_mib(total)
    would = bool(calibrated is not None and type(avail) is int and avail >= calibrated)
    return {"schema": SCHEMA, "mode": "shadow", "authoritative": False,
            "production": {"allowed": prod["allowed"], "required_mib": prod["required_mib"], "reason": prod["reason"],
                           "floor_mib": ANDROID_FLOOR_MIB if hw.get("os") == "android" else None},
            "calibrated": {"required_mib": calibrated, "would_admit": would, "margin": CALIBRATION_MARGIN,
                           "reserve_mib": resources.reserve_mib(total)},
            "available_mib": avail, "context": prod["context"], "evidence": ev,
            "differs": would != prod["allowed"] if calibrated is not None else None,
            "note": "advisory only; production admission is unchanged until an approved, reviewed policy change"}


__all__ = ["SCHEMA", "record", "samples", "evidence", "shadow_decision", "CALIBRATION_MARGIN", "MIN_SAMPLES",
           "MIN_DAYS", "MAX_SPREAD"]
