"""aetherion-bootstrap command line.

    python3 -m aetherion_bootstrap detect
    python3 -m aetherion_bootstrap discover [--hash-models]
    python3 -m aetherion_bootstrap plan    --manifest M [--model ID]
    python3 -m aetherion_bootstrap install --manifest M [--model ID] [--accept-license ID]
    python3 -m aetherion_bootstrap start | status | stop | selftest
    python3 -m aetherion_bootstrap serve   (foreground: runtime + gateway, for service managers)
    python3 -m aetherion_bootstrap rollback
    python3 -m aetherion_bootstrap unit systemd|launchd|windows
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import __version__, calibration, download, hardware, install, manifest, records, resources, service, units

DEFAULT_UPSTREAM_PORT = 18080   # llama-server, loopback, API-key protected, no browser CORS
DEFAULT_GATEWAY_PORT = 8796     # browser-facing gateway, loopback, origin allowlist + token
DEFAULT_ORIGINS = ["https://aifreedomtrust.com", "https://www.aifreedomtrust.com"]
# Existing local services that must keep running until their replacements pass physical acceptance.
RESERVED_PORTS = {8080: "existing Aetherion llama.cpp service", 8794: "existing MoBox/aiftd companion",
                  8787: "Federation Console (aiftd)", 8788: "AIFT-OS Console observation"}


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, sort_keys=True, default=str))


def _layout(args) -> install.Layout:
    return install.Layout(Path(args.home) if args.home else install.default_home())


def cmd_detect(args) -> int:
    _print(hardware.detect(_layout(args).home))
    return 0


def cmd_discover(args) -> int:
    layout = _layout(args)
    _print(install.discover_existing(layout, hash_models=args.hash_models,
                                     probe_ports=tuple(args.probe_port or (8080,))))
    return 0


def _plan(args, layout):
    doc = manifest.merge([manifest.load(m, allow_file_urls=args.allow_file_urls) for m in args.manifest])
    hw = hardware.detect(layout.home)
    rt = manifest.pick_runtime(doc, hw["target"])
    measured = install.read_state(layout).get("measured_overhead_mib") or {}
    decision = resources.choose(doc, hw, args.edition, model_id=args.model, requested_ctx=args.ctx,
                                sensors=resources.sense(), measured=measured, allow_file_urls=args.allow_file_urls)
    args._decision = decision
    return doc, hw, rt, decision["model"]


def _decision_summary(decision: dict) -> dict:
    return {k: decision.get(k) for k in ("selection", "device_profile", "effective_profile", "notes", "sensors",
                                         "memory", "reserve_mib", "estimate", "threads", "rejected",
                                         "launch_admissible_now")} | {
        "model_id": decision["model"]["id"] if decision.get("model") else None}


def cmd_plan(args) -> int:
    layout = _layout(args)
    doc, hw, rt, model = _plan(args, layout)
    eligible, excluded = manifest.edition_models(doc, args.edition, args.allow_file_urls)
    _print({
        "edition": args.edition,
        "selection": args._decision.get("selection"),
        "resources": _decision_summary(args._decision),
        "eligible_models": [m["id"] for m in eligible], "excluded_models": excluded,
        "manifest_version": doc["version"], "channel": doc["channel"], "target": hw["target"],
        "profile": hw["profile"], "runtime": rt and {k: rt[k] for k in ("target", "size", "sha256")},
        "model": model and {k: model.get(k) for k in ("id", "base_model", "quantization", "size", "sha256", "license")},
        "fits": bool(rt and model),
        "launch_admission": manifest.launch_admission(model, hw) if model else None,
    })
    return 0 if (rt and model) else 3


def cmd_install(args) -> int:
    layout = _layout(args)
    doc, hw, rt, model = _plan(args, layout)
    if not rt:
        print(f"No runtime for target {hw['target']} in manifest {doc['version']}", file=sys.stderr)
        return 3
    if args.edition == "research" and not args.acknowledge_research_use:
        print("The Research Edition is opt-in and licensed for non-commercial research/evaluation only.\n"
              f"Re-run with --edition research --acknowledge-research-use to confirm:\n  {records.RESEARCH_ACK}",
              file=sys.stderr)
        return 4
    if not model:
        _, excluded = manifest.edition_models(doc, args.edition, args.allow_file_urls)
        what = f"Model {args.model!r}" if args.model else f"No release-eligible {args.edition} model"
        print(f"{what}: not installable on this device now (edition/license/resource checks; see `plan`).",
              file=sys.stderr)
        for item in args._decision.get("rejected", []):
            print(f"  rejected {item['id']}: {item['reason']}", file=sys.stderr)
        for item in excluded:
            print(f"  excluded {item['id']}: {item['reason']}", file=sys.stderr)
        return 3
    ok, reason = records.eligible(model, args.edition, args.allow_file_urls)
    if not ok:  # defence in depth (pick_model already filters)
        print(f"Refusing to install: {reason}", file=sys.stderr)
        return 3
    lic = model["license"]
    research_ack = args.edition == "research" and args.acknowledge_research_use
    if lic.get("requires_acceptance") and args.accept_license != lic["id"] and not research_ack:
        print(f"Model {model['id']} is licensed under {lic['id']} ({lic.get('url', 'no url')}). "
              f"Re-run with --accept-license {lic['id']} after reading it.", file=sys.stderr)
        return 4
    layout.ensure()
    archive = layout.runtimes / f"{rt['sha256']}.{rt['format']}"
    ev_rt = download.fetch(rt["urls"], archive, rt["sha256"], rt["size"])
    # Never extract over a current/previous slot, even for an unchanged runtime archive.
    # Keep failed candidates for inspection; the active pointer is changed only after verification.
    stage = Path(tempfile.mkdtemp(prefix="candidate-", dir=layout.runtimes))
    rt_dir = stage / "runtime"
    binary = install.unpack_runtime(archive, rt["format"], rt_dir, rt["entrypoint"])
    binary_sha256 = download.sha256_file(binary)
    model_path = layout.model_path(model["sha256"])
    ev_model = download.fetch(model["urls"], model_path, model["sha256"], model["size"],
                              progress=_progress if sys.stderr.isatty() else None)
    legal = install.install_legal_files(layout, model)
    install.write_secret(layout.upstream_key)
    install.write_secret(layout.gateway_token)
    slot = {"edition": args.edition, "license_id": model["record"]["license"]["id"],
            "license_file": legal["license"], "notice_file": legal["notice"],
            "research_acknowledged_at": int(__import__("time").time()) if args.edition == "research" else None,"manifest_version": doc["version"], "runtime_target": rt["target"], "runtime_sha256": rt["sha256"],
            "runtime_bin": str(binary), "runtime_binary_sha256": binary_sha256, "model_id": model["id"], "model_sha256": model["sha256"],
            "model_size": model["size"], "model_path": str(model_path),
            "ctx_size": args._decision["estimate"]["ctx_size"], "resources": model.get("resources"),
            "min_ram_mib": model["min_hardware"]["ram_mib"],
            "resource_decision": _decision_summary(args._decision), "chat_template": model.get("chat_template")}
    result = {"installed": slot, "runtime_download": ev_rt, "model_download": ev_model,
              "launch_admission": manifest.launch_admission(slot, hardware.detect(layout.home))}
    if args.verify:
        # Transactional switch: verify the candidate on a separate free loopback port and pid file,
        # without touching a running service; activate ONLY after a real generation passes.
        port = _free_port()
        ready = _start_upstream(args, layout, slot, port=port, pid_name="llama-server-verify.pid")
        key = layout.upstream_key.read_text().strip()
        test = service.self_test(port, key) if ready.get("ready") else {}
        if ready.get("pid"):
            ready["peak_rss_mib"] = resources.peak_rss_mib(ready["pid"])
        service.stop(layout.run / "llama-server-verify.pid")
        result["verify"] = {"ready": ready.get("ready"), "reason": ready.get("reason"), "self_test": test,
                            "port": port}
        if not (ready.get("ready") and test.get("passed")):
            result["activated"] = False
            result["note"] = "verification failed; the current installation was left unchanged"
            _print(result)
            return 7
        slot["verified"] = {"at": int(__import__("time").time()), "predicted_per_second": test.get("predicted_per_second"),
                            "peak_rss_mib": ready.get("peak_rss_mib")}
    state = install.activate(layout, slot)
    result["activated"] = True
    result["rollback_available"] = bool(state.get("previous"))
    if args.verify:
        _record_tps(layout, test, slot, ready.get("peak_rss_mib"),
                    ready.get("launch_admission", {}).get("context"),
                    ready.get("launch_admission", {}).get("available_mib"), "install-verify")
    _print(result)
    return 0


def _free_port() -> int:
    import socket
    while True:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((service.LOOPBACK, 0))
            port = sock.getsockname()[1]
        if port not in RESERVED_PORTS and port not in (DEFAULT_UPSTREAM_PORT, DEFAULT_GATEWAY_PORT):
            return port


def _progress(done, total):
    pct = 100.0 * done / total if total else 0
    print(f"\r  {done / 2**20:,.1f} / {total / 2**20:,.1f} MiB ({pct:5.1f}%)", end="", file=sys.stderr, flush=True)
    if done >= total:
        print(file=sys.stderr)


def _current(layout):
    cur = install.read_state(layout).get("current")
    if not cur:
        raise SystemExit("No managed Aetherion installation. Run `install` first (or `discover`).")
    return cur


def _start_upstream(args, layout, cur, port=None, pid_name="llama-server.pid"):
    port = port or args.upstream_port
    model_path = Path(cur["model_path"])
    if not model_path.is_file() or model_path.stat().st_size != cur["model_size"] or \
            download.sha256_file(model_path) != cur["model_sha256"]:
        return {"ready": False, "reason": "installed model bytes do not match the recorded SHA-256", "model_verified": False}
    hw = hardware.detect(layout.home)
    # Two independent gates, both must pass (the stricter one wins):
    # 1. manifest.launch_admission: conservative engineering policy (Android 2048 MiB floor,
    #    ctx <= 512, <= 2 threads) that preserves the physical acceptance gate.
    # 2. resources.admit: weights + KV + measured/catalog overhead + reserve on AVAILABLE memory.
    admission = manifest.launch_admission(cur, hw)
    if not admission["allowed"]:
        return {"ready": False, "reason": admission["reason"], "model_verified": True,
                "launch_admission": admission}
    measured = install.read_state(layout).get("measured_overhead_mib") or {}
    ok, reason, est = resources.admit(dict(cur, ctx_size=admission["context"]), hw, measured)
    if not ok:  # never start a model the device cannot hold next to the existing services
        return {"ready": False, "reason": reason, "estimate": est, "model_verified": True,
                "launch_admission": admission}
    sensors = resources.sense()
    threads = args.threads or resources.threads_for(hw.get("cpu_count"), sensors)
    cap = admission.get("default_threads")  # Android: 2 for initial acceptance
    if cap:
        threads = min(threads, cap) if threads else cap
    timeout = args.timeout or service.readiness_timeout(cur["model_size"], hw["memory"].get("total_mib"),
                                                        hw.get("cpu_count"))
    binary = Path(cur.get("runtime_bin") or "")
    problem = _runtime_binary_problem(binary, cur.get("runtime_binary_sha256"))
    if problem:
        return {"ready": False, "reason": problem, "model_verified": True, "runtime_verified": False,
                "launch_admission": admission, "estimate": est}
    return service.start(binary, model_path, port,
                         layout.upstream_key, layout.logs / pid_name.replace(".pid", ".log"), layout.run / pid_name,
                         timeout, ctx_size=admission["context"], threads=threads,
                         extra=["--chat-template", cur["chat_template"]] if cur.get("chat_template") else None) | {
                             "model_verified": True, "runtime_verified": True, "launch_admission": admission, "estimate": est}


def cmd_start(args) -> int:
    layout = _layout(args)
    cur = _current(layout)
    res = _start_upstream(args, layout, cur)
    if res.get("ready") and not args.skip_selftest:
        res["self_test"] = service.self_test(args.upstream_port, layout.upstream_key.read_text().strip())
        _record_tps(layout, res["self_test"], cur, resources.peak_rss_mib(res["pid"]) if res.get("pid") else None,
                    res.get("launch_admission", {}).get("context"),
                    res.get("launch_admission", {}).get("available_mib"), "start")
    _print(res)
    return 0 if res.get("ready") else 5


def _record_tps(layout, test, slot=None, peak_rss=None, actual_context=None, available_before=None, source="start"):
    if test.get("passed") and test.get("predicted_per_second"):
        state = install.read_state(layout)
        state["measured"] = {"predicted_per_second": test["predicted_per_second"]}
        if slot and type(peak_rss) is int and peak_rss > 0 and type(actual_context) is int and actual_context > 0:
            model = {"size": slot["model_size"], "resources": slot.get("resources") or {}}
            over = state.setdefault("measured_overhead_mib", {})
            digest = slot["model_sha256"]
            sample = resources.measured_overhead(peak_rss, model, actual_context)
            # A low RSS sample can omit mapped weights/swapped pages. Never
            # reduce the existing estimate based on one such observation.
            baseline = resources.estimate(model, actual_context)["overhead_mib"]
            over[digest] = max(over.get(digest, 0), baseline, sample)
            state["last_memory_sample"] = {"model_sha256": digest, "peak_rss_mib": peak_rss,
                                           "actual_context": actual_context, "overhead_mib": sample,
                                           "kind": "process_high_water_rss_not_total_device_memory"}
            calibration.record(state, model_sha256=digest, ctx=actual_context, peak_hwm_mib=peak_rss,
                               available_before_mib=available_before, source=source)
        install.write_state(layout, state)


def _runtime_binary_problem(binary: Path, expected_digest: str | None) -> str | None:
    """Check the executable against the digest recorded from the verified archive."""
    if not expected_digest:
        return "runtime binary digest not recorded; reinstall with verification"
    try:
        if not binary.is_file():
            return f"runtime binary missing: {binary}"
        if not os.access(binary, os.X_OK):
            return f"runtime binary not executable: {binary}"
        if download.sha256_file(binary) != expected_digest:
            return "runtime binary bytes do not match the recorded SHA-256"
    except OSError:
        return "runtime binary could not be read for SHA-256 verification"
    return None


def slot_health(slot: dict | None) -> dict:
    """Integrity of one installed slot: model bytes (size + SHA-256), runtime binary, licence file."""
    if not slot:
        return {"present": False, "ok": False, "problems": ["no slot recorded"]}
    problems = []
    model = Path(slot.get("model_path") or "")
    if not model.is_file():
        problems.append(f"model file missing: {model}")
    elif model.stat().st_size != slot.get("model_size"):
        problems.append(f"model size {model.stat().st_size} != recorded {slot.get('model_size')}")
    elif download.sha256_file(model) != slot.get("model_sha256"):
        problems.append("model bytes do not match the recorded SHA-256")
    binary = Path(slot.get("runtime_bin") or "")
    problem = _runtime_binary_problem(binary, slot.get("runtime_binary_sha256"))
    if problem:
        problems.append(problem)
    lic = slot.get("license_file")
    if lic and not Path(lic).is_file():
        problems.append(f"licence file missing: {lic}")
    return {"present": True, "ok": not problems, "model_id": slot.get("model_id"),
            "model_sha256": slot.get("model_sha256"), "runtime_sha256": slot.get("runtime_sha256"), "problems": problems}


def _runtime_running(layout, upstream_port: int) -> bool:
    return (service.owned_process_alive(layout.run / "llama-server.pid")
            or service.owned_process_alive(layout.run / "llama-server-verify.pid")
            or not service.port_free(upstream_port))


def _doctor(args, layout, repair: bool) -> tuple[dict, int]:
    state = install.read_state(layout)
    report = {"current": slot_health(state.get("current")), "previous": slot_health(state.get("previous"))}
    if report["current"]["ok"]:
        report["status"] = "healthy"
        return report, 0
    if not state.get("current"):
        report["status"] = "not installed"
        report["action"] = "run `install` (see runtime/bootstrap/README.md)"
        return report, 3
    report["status"] = "current installation is damaged"
    if not repair:
        report["action"] = ("`doctor --repair` would switch back to the previous installation, which verifies"
                            if report["previous"]["ok"] else "reinstall with `install --verify`; no healthy previous slot")
        return report, 8
    if not report["previous"]["ok"]:
        report["action"] = "reinstall with `install --verify`; no healthy previous slot (nothing was changed or deleted)"
        return report, 8
    if _runtime_running(layout, args.upstream_port):
        report["action"] = "stop the running runtime first; doctor never stops it (nothing was changed)"
        return report, 9
    install.rollback(layout)
    state = install.read_state(layout)
    state.setdefault("history", []).append({"at": int(time.time()), "event": "doctor-repair",
                                            "damaged": report["current"]["problems"]})
    state["history"] = state["history"][-20:]
    install.write_state(layout, state)
    report["status"] = "repaired"
    report["action"] = (f"switched to the previous installation ({report['previous']['model_id']}); the damaged files were "
                        "kept for inspection")
    return report, 0


def cmd_doctor(args) -> int:
    report, rc = _doctor(args, _layout(args), args.repair)
    _print(report)
    return rc


def cmd_update(args) -> int:
    """Install what the manifests now choose for this device, always with --verify (kept on failure)."""
    layout = _layout(args)
    cur = install.read_state(layout).get("current")
    if not cur:
        print("Nothing is installed yet; use `install`.", file=sys.stderr)
        return 3
    doc, hw, rt, model = _plan(args, layout)
    if (rt and model and model["sha256"] == cur.get("model_sha256")
            and rt["sha256"] == cur.get("runtime_sha256") and slot_health(cur)["ok"]):
        _print({"update": "up-to-date", "model": model["id"], "model_sha256": model["sha256"],
                "runtime_sha256": rt["sha256"], "manifest_version": doc["version"]})
        return 0
    if _runtime_running(layout, args.upstream_port):
        print("The runtime is running; stop it first (update never stops it). Nothing was changed.", file=sys.stderr)
        return 9
    args.verify = True  # an update is only activated after a real load + generation
    return cmd_install(args)

def cmd_calibration(args) -> int:
    """Shadow-mode calibration report for the installed model (advisory; changes nothing)."""
    layout = _layout(args)
    cur = _current(layout)
    state = install.read_state(layout)
    _print(calibration.shadow_decision(cur, hardware.detect(layout.home), state))
    return 0



def cmd_selftest(args) -> int:
    layout = _layout(args)
    res = service.self_test(args.upstream_port, layout.upstream_key.read_text().strip())
    _record_tps(layout, res)
    _print(res)
    return 0 if res.get("passed") else 6


def cmd_status(args) -> int:
    layout = _layout(args)
    state = install.read_state(layout)
    key = layout.upstream_key.read_text().strip() if layout.upstream_key.exists() else None
    ready = service.wait_ready(args.upstream_port, key, 2.0) if key else {"ready": False, "reason": "no key"}
    _print({"current": state.get("current"), "previous": state.get("previous"), "upstream": ready,
            "measured": state.get("measured")})
    return 0 if ready.get("ready") else 1


def cmd_stop(args) -> int:
    _print(service.stop(_layout(args).run / "llama-server.pid"))
    return 0


def cmd_rollback(args) -> int:
    layout = _layout(args)
    state = install.rollback(layout)
    _print({"current": state["current"], "previous": state["previous"]})
    return 0


def _gateway_config(layout) -> dict:
    try:
        cfg = json.loads(layout.gateway_config.read_text())
    except (OSError, ValueError):
        return {}
    return cfg if isinstance(cfg, dict) else {}


def _origins(args, layout):
    """Production origins are always allowed; extra EXACT origins come from flags or gateway.json.

    There is deliberately no wildcard/pattern support. A gateway.json "allowed_origin_patterns" key is
    refused rather than ignored, so a stale config cannot silently widen or narrow access.
    """
    cfg = _gateway_config(layout)
    if "allowed_origin_patterns" in cfg:
        raise ValueError("gateway.json: allowed_origin_patterns is not supported; list exact https origins")
    origins = [] if args.no_default_origins else list(DEFAULT_ORIGINS)
    origins += list(args.allow_origin or []) + list(cfg.get("allowed_origins", []))
    return sorted(set(origins))


class _ManagedRuntime:
    """The llama-server owned by `serve`. load() re-reads state.json, so a slot activated by a
    transactional `install --verify` takes effect at the next (re)load."""

    def __init__(self, args, layout):
        self.args, self.layout, self.loaded = args, layout, True

    def load(self) -> dict:
        cur = _current(self.layout)
        res = _start_upstream(self.args, self.layout, cur)
        if not res.get("ready"):
            return res
        test = service.self_test(self.args.upstream_port, self.layout.upstream_key.read_text().strip())
        _record_tps(self.layout, test, cur, resources.peak_rss_mib(res["pid"]) if res.get("pid") else None,
                    res.get("launch_admission", {}).get("context"),
                    res.get("launch_admission", {}).get("available_mib"), "reload")
        if not test.get("passed"):
            service.stop(self.layout.run / "llama-server.pid")
            return {"ready": False, "reason": "self-test failed after reload"}
        self.loaded = True
        return {"ready": True, "tps": test.get("predicted_per_second"),
                "acceptance": {"model_verified": res.get("model_verified", False), "listed_models": res.get("model_ids"),
                               "self_test_passed": True, "edition": cur.get("edition"),
                               "model_sha256": cur.get("model_sha256")}}

    def unload(self) -> None:
        service.stop(self.layout.run / "llama-server.pid")
        self.loaded = False

    def alive(self) -> bool:
        """True while the llama-server we started (recorded PID + matching binary) is running."""
        return service.owned_process_alive(self.layout.run / "llama-server.pid")


def _idle_watch(gw, stop_event) -> None:
    pressure = resources.IdlePressure()
    interval = max(1.0, min(15.0, gw.idle_unload_seconds / 4)) if gw.idle_unload_seconds else 15.0
    while not stop_event.wait(interval):
        low = pressure.observe(hardware.memory())
        gw.detect_crash()
        gw.maybe_unload(pressure=low)


def cmd_serve(args) -> int:
    from .gateway import GatewayState, serve
    layout = _layout(args)
    if getattr(args, "auto_recover", False):
        report, rc = _doctor(args, layout, repair=True)
        if report["status"] == "repaired":
            print(json.dumps({"event": "auto_recovered", "action": report["action"],
                              "damaged": report["current"]["problems"]}), flush=True)
        elif rc != 0:
            _print(report)
            return rc
    cur = _current(layout)
    wait_min = getattr(args, "wait_for_resources", 0) or 0

    def _waiting(res, delay, tries):
        adm = res.get("launch_admission") or {}
        print(json.dumps({"event": "waiting_for_resources", "attempt": tries, "next_check_seconds": delay,
                          "available_mib": adm.get("available_mib"), "required_mib": adm.get("required_mib"),
                          "reason": res.get("reason")}), flush=True)

    res = resources.wait_until_admitted(lambda: _start_upstream(args, layout, cur), wait_min * 60, on_wait=_waiting) \
        if wait_min > 0 else _start_upstream(args, layout, cur)
    if not res.get("ready"):
        _print(res)
        return 5
    key = layout.upstream_key.read_text().strip()
    test = service.self_test(args.upstream_port, key) if not args.skip_selftest else {}
    _record_tps(layout, test, cur, resources.peak_rss_mib(res["pid"]) if res.get("pid") else None,
                res.get("launch_admission", {}).get("context"),
                res.get("launch_admission", {}).get("available_mib"), "serve")
    gw = GatewayState(port=args.gateway_port, upstream_port=args.upstream_port, upstream_key=key,
                      owner_token=install.write_secret(layout.gateway_token),
                      allowed_origins=_origins(args, layout),
                      tokens_per_second=test.get("predicted_per_second"),
                      acceptance={"model_verified": res.get("model_verified", False),
                                  "listed_models": res.get("model_ids"),
                                  "self_test_passed": bool(test.get("passed")),
                                  "edition": cur.get("edition"), "model_sha256": cur.get("model_sha256")})
    from .identity import IdentityLayer
    journal = bool(args.memory_journal or _gateway_config(layout).get("memory_journal") is True)
    gw.identity = IdentityLayer(layout.home, journal=journal, inject=not args.no_identity,
                                model_info=lambda: {**_current(layout), "edition": _current(layout).get("edition")})
    idle_minutes = args.idle_unload_minutes
    if idle_minutes is None:
        idle_minutes = 10 if hardware.is_android() else 0
    # The managed runtime is always attached so a crashed llama-server is detected and reloaded on
    # the next request; idle unloading only happens when idle_unload_seconds > 0.
    gw.runtime = _ManagedRuntime(args, layout)
    gw.idle_unload_seconds = idle_minutes * 60 if idle_minutes > 0 else 0
    stop_event = threading.Event()
    try:
        server = serve(gw)
    except Exception:
        service.stop(layout.run / "llama-server.pid")
        raise
    watcher = None
    if gw.runtime is not None:
        watcher = threading.Thread(target=_idle_watch, args=(gw, stop_event), daemon=True)
        watcher.start()
    print(json.dumps({"event": "serving", "gateway": f"http://127.0.0.1:{gw.port}", "upstream_port": args.upstream_port,
                      "allowed_origins": sorted(gw.allowed), "self_test": test}), flush=True)
    def _shutdown(*_):
        stop_event.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    try:
        server.serve_forever()
    finally:
        stop_event.set()
        if watcher is not None:
            watcher.join(timeout=20)
        server.server_close()
        service.stop(layout.run / "llama-server.pid")
    return 0


def cmd_memory(args) -> int:
    from .identity import IdentityLayer
    layout = _layout(args)
    layer = IdentityLayer(layout.home, journal=False)
    if args.action == "identity":
        _print(layer.identity)
        return 0
    if args.action == "recall":
        if not args.query:
            raise ValueError("memory recall requires a query")
        result = layer.recall(None, args.query)
        _print(result)
        return 0 if result["status"] in ("verified", "empty") else 8
    if args.action == "forget":
        if not args.query:
            raise ValueError("memory forget requires a scope name from `memory stats`")
        result = layer.forget_scope(args.query)
        _print(result)
        return 0 if result["status"] == "deleted" else 8
    scopes = layer.scopes()
    if args.action == "stats":
        counts = {sc: layer.scope_record_count(sc) for sc in scopes}
        unreadable = [sc for sc, n in counts.items() if n is None]
        report = {"identity": layer.identity["name"], "journal_scopes": counts}
        if unreadable:
            # Listed but unsafe/unreadable scopes are reported (never counted as empty), like
            # `memory verify` reports them with ok: false and exit 8.
            report["unreadable_scopes"] = unreadable
        _print(report)
        return 8 if unreadable else 0
    results = {sc: layer.verify_scope(sc) for sc in scopes}
    _print(results)
    return 0 if all(r["ok"] for r in results.values()) else 8


def cmd_unit(args) -> int:
    print(units.render(args.kind, _layout(args).home))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="aetherion-bootstrap", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--home", help="install root (default: platform data dir or $AETHERION_HOME)")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("detect").set_defaults(func=cmd_detect)
    d = sub.add_parser("discover")
    d.add_argument("--hash-models", action="store_true", help="SHA-256 any legacy GGUF found (slow for 2 GB)")
    d.add_argument("--probe-port", type=int, action="append")
    d.set_defaults(func=cmd_discover)
    for name, func in (("plan", cmd_plan), ("install", cmd_install), ("update", cmd_update)):
        s = sub.add_parser(name)
        s.add_argument("--manifest", required=True, action="append",
                       help="release manifest (repeatable: runtime release + model catalog)")
        s.add_argument("--model", help="named model; still subject to edition, license and resource checks")
        s.add_argument("--ctx", type=int, help="required context length (tokens); KV cache is budgeted for it")
        s.add_argument("--edition", choices=records.EDITIONS, default="community",
                       help="community (default, permissive licenses) | research (opt-in, non-commercial) | genesis (reserved)")
        s.add_argument("--allow-file-urls", action="store_true", help="tests only: accept file:// artifact URLs")
        if name in ("install", "update"):
            s.add_argument("--accept-license")
            s.add_argument("--acknowledge-research-use", action="store_true",
                           help="required with --edition research: non-commercial research/evaluation use only")
            s.add_argument("--verify", action="store_true",
                           help="load the new install and run a real generation; roll back on failure")
            s.add_argument("--upstream-port", type=int, default=DEFAULT_UPSTREAM_PORT)
            s.add_argument("--threads", type=int)
            s.add_argument("--timeout", type=float)
        s.set_defaults(func=func)
    for name, func in (("start", cmd_start), ("serve", cmd_serve), ("status", cmd_status),
                       ("stop", cmd_stop), ("selftest", cmd_selftest), ("rollback", cmd_rollback)):
        s = sub.add_parser(name)
        s.add_argument("--upstream-port", type=int, default=DEFAULT_UPSTREAM_PORT)
        s.add_argument("--gateway-port", type=int, default=DEFAULT_GATEWAY_PORT)
        s.add_argument("--threads", type=int)
        s.add_argument("--timeout", type=float, help="override adaptive readiness timeout (seconds)")
        s.add_argument("--skip-selftest", action="store_true")
        s.add_argument("--memory-journal", action="store_true",
                       help="consent: keep an append-only local memory journal of chats (off by default)")
        s.add_argument("--no-identity", action="store_true",
                       help="do not add the Aetherion identity system message to requests that have none")
        s.add_argument("--idle-unload-minutes", type=float, default=None,
                       help="unload the model after N idle minutes, reload on demand (default: 10 on Android, off elsewhere)")
        s.add_argument("--auto-recover", action="store_true",
                       help="before starting, check the installation and switch back to the previous one if the "
                            "current one is damaged (never deletes anything)")
        s.add_argument("--wait-for-resources", type=float, default=0, metavar="MINUTES",
                       help="if memory admission refuses the start, re-check at 5, 8, 13, 21, 34, 55, then 60 s "
                            "intervals for up to MINUTES (never stops other services; default 0: fail at once)")
        s.add_argument("--allow-origin", action="append", help="extra exact origin to allow (repeatable)")
        s.add_argument("--no-default-origins", action="store_true",
                       help="do not allow the production origins (development only)")
        s.set_defaults(func=func)
    dr = sub.add_parser("doctor", help="check the current and previous installation; --repair switches back if needed")
    dr.add_argument("--repair", action="store_true",
                    help="if the current installation is damaged and the previous one verifies, switch back to it")
    dr.add_argument("--upstream-port", type=int, default=DEFAULT_UPSTREAM_PORT)
    dr.set_defaults(func=cmd_doctor)

    cal = sub.add_parser("calibration", help="EXPERIMENTAL shadow-mode memory calibration report (changes nothing)")
    cal.set_defaults(func=cmd_calibration)

    ac = sub.add_parser("acceptance", help="device acceptance run of the installed slot; writes an evidence record")
    ac.add_argument("--gateway-port", type=int, default=DEFAULT_GATEWAY_PORT)
    ac.add_argument("--upstream-port", type=int, default=DEFAULT_UPSTREAM_PORT)
    ac.add_argument("--idle-seconds", type=float, default=20.0,
                    help="idle-unload timeout used for the run (0 skips the idle/reload check)")
    ac.add_argument("--origin", default=DEFAULT_ORIGINS[0], help="allowed browser origin used for the pairing check")
    ac.add_argument("--archive", help="downloaded runtime archive to re-check against the installed digest")
    ac.add_argument("--attest", action="store_true", help="also run `gh attestation verify` on --archive")
    ac.add_argument("--memory-write-test", action="store_true",
                    help="enable the memory journal for the run and verify a test phrase survives restart "
                         "(writes one test turn to this device's journal)")
    ac.add_argument("--wait-for-resources", type=float, default=0, metavar="MINUTES",
                    help="if memory admission refuses, re-check at 5, 8, 13, 21, 34, 55, then 60 s intervals for up "
                         "to MINUTES before reporting BLOCKED (never stops other services)")
    ac.add_argument("--out", help="record directory (default: <home>/acceptance/<UTC timestamp>)")
    ac.set_defaults(func=lambda a: __import__("aetherion_bootstrap.acceptance", fromlist=["x"]).cmd_acceptance(a))
    mm = sub.add_parser("memory", help="model-agnostic identity and memory journal")
    mm.add_argument("action", choices=["identity", "stats", "verify", "recall", "forget"])
    mm.add_argument("query", nargs="?",
                    help="recall: search text (local-owner journal only); forget: a scope name from `memory stats`")
    mm.set_defaults(func=cmd_memory)
    u = sub.add_parser("unit")
    u.add_argument("kind", choices=["systemd", "launchd", "windows"])
    u.set_defaults(func=cmd_unit)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.func in (cmd_start, cmd_serve, cmd_install):
        for name in ("gateway_port", "upstream_port"):
            port = getattr(args, name, None)
            if port in RESERVED_PORTS:
                print(f"error: port {port} is reserved for the {RESERVED_PORTS[port]}; it is preserved until its "
                      "replacement passes physical acceptance. Choose another port.", file=sys.stderr)
                return 2
    try:
        return args.func(args)
    except (manifest.ManifestError, records.RecordError, download.DownloadError, RuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
