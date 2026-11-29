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
import signal
import sys
import threading
from pathlib import Path

from . import __version__, download, hardware, install, manifest, records, service, units

DEFAULT_UPSTREAM_PORT = 18080   # llama-server, loopback, API-key protected, no browser CORS
DEFAULT_GATEWAY_PORT = 8796     # browser-facing gateway, loopback, origin allowlist + token
DEFAULT_ORIGINS = ["https://aifreedomtrust.com", "https://www.aifreedomtrust.com"]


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
    model = manifest.pick_model(doc, hw, args.model, edition=args.edition, allow_file_urls=args.allow_file_urls)
    return doc, hw, rt, model


def cmd_plan(args) -> int:
    layout = _layout(args)
    doc, hw, rt, model = _plan(args, layout)
    eligible, excluded = manifest.edition_models(doc, args.edition, args.allow_file_urls)
    _print({
        "edition": args.edition,
        "selection": "named" if args.model else (
            "catalog-default" if (doc.get("defaults") or {}).get(args.edition) is not None else "largest-fit"),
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
        print(f"No release-eligible {args.edition} model in the manifest fits this device (see `plan`).", file=sys.stderr)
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
    rt_dir = layout.runtimes / f"{doc['version']}-{rt['target']}"
    binary = install.unpack_runtime(archive, rt["format"], rt_dir, rt["entrypoint"])
    model_path = layout.model_path(model["sha256"])
    ev_model = download.fetch(model["urls"], model_path, model["sha256"], model["size"],
                              progress=_progress if sys.stderr.isatty() else None)
    legal = install.install_legal_files(layout, model)
    install.write_secret(layout.upstream_key)
    install.write_secret(layout.gateway_token)
    slot = {"edition": args.edition, "license_id": model["record"]["license"]["id"],
            "license_file": legal["license"], "notice_file": legal["notice"],
            "research_acknowledged_at": int(__import__("time").time()) if args.edition == "research" else None,"manifest_version": doc["version"], "runtime_target": rt["target"], "runtime_sha256": rt["sha256"],
            "runtime_bin": str(binary), "model_id": model["id"], "model_sha256": model["sha256"],
            "model_size": model["size"], "model_path": str(model_path), "ctx_size": model.get("context_default", 2048),
            "chat_template": model.get("chat_template"), "min_ram_mib": model["min_hardware"]["ram_mib"]}
    state = install.activate(layout, slot)
    result = {"installed": slot, "runtime_download": ev_rt, "model_download": ev_model,
              "rollback_available": bool(state.get("previous")),
              "launch_admission": manifest.launch_admission(slot, hardware.detect(layout.home))}
    if args.verify:
        # Update acceptance: load the new slot and run one real generation; roll back on failure.
        ready = _start_upstream(args, layout, slot)
        test = service.self_test(args.upstream_port, layout.upstream_key.read_text().strip()) if ready.get("ready") else {}
        service.stop(layout.run / "llama-server.pid")
        result["verify"] = {"ready": ready.get("ready"), "self_test": test}
        if not (ready.get("ready") and test.get("passed")):
            if state.get("previous"):
                install.rollback(layout)
                result["rolled_back_to"] = state["previous"].get("manifest_version")
            _print(result)
            return 7
        _record_tps(layout, test)
    _print(result)
    return 0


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


def _start_upstream(args, layout, cur):
    model_path = Path(cur["model_path"])
    if not model_path.is_file() or model_path.stat().st_size != cur["model_size"] or \
            download.sha256_file(model_path) != cur["model_sha256"]:
        return {"ready": False, "reason": "installed model bytes do not match the recorded SHA-256", "model_verified": False}
    hw = hardware.detect(layout.home)
    admission = manifest.launch_admission(cur, hw)
    if not admission["allowed"]:
        return {"ready": False, "reason": admission["reason"], "model_verified": True,
                "launch_admission": admission}
    timeout = args.timeout or service.readiness_timeout(cur["model_size"], hw["memory"].get("total_mib"),
                                                        hw.get("cpu_count"))
    return service.start(Path(cur["runtime_bin"]), Path(cur["model_path"]), args.upstream_port,
                         layout.upstream_key, layout.logs / "llama-server.log", layout.run / "llama-server.pid",
                         timeout, ctx_size=admission["context"],
                         threads=(min(args.threads, 2) if hw.get("os") == "android" and args.threads else
                                  args.threads or admission["default_threads"]),
                         extra=["--chat-template", cur["chat_template"]] if cur.get("chat_template") else None) | {"model_verified": True, "launch_admission": admission}


def cmd_start(args) -> int:
    layout = _layout(args)
    cur = _current(layout)
    res = _start_upstream(args, layout, cur)
    if res.get("ready") and not args.skip_selftest:
        res["self_test"] = service.self_test(args.upstream_port, layout.upstream_key.read_text().strip())
        _record_tps(layout, res["self_test"])
    _print(res)
    return 0 if res.get("ready") else 5


def _record_tps(layout, test):
    if test.get("passed") and test.get("predicted_per_second"):
        state = install.read_state(layout)
        state["measured"] = {"predicted_per_second": test["predicted_per_second"]}
        install.write_state(layout, state)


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
    """Production origins are always allowed; extra exact origins come from flags or gateway.json."""
    cfg = _gateway_config(layout)
    origins = [] if args.no_default_origins else list(DEFAULT_ORIGINS)
    origins += list(args.allow_origin or []) + list(cfg.get("allowed_origins", []))
    return sorted(set(origins))


def _origin_patterns(args, layout):
    """Wildcard preview patterns are OFF unless explicitly configured (flag or gateway.json)."""
    cfg = _gateway_config(layout)
    return sorted(set(list(args.allow_origin_pattern or []) + list(cfg.get("allowed_origin_patterns", []))))


def cmd_serve(args) -> int:
    from .gateway import GatewayState, serve
    layout = _layout(args)
    cur = _current(layout)
    res = _start_upstream(args, layout, cur)
    if not res.get("ready"):
        _print(res)
        return 5
    key = layout.upstream_key.read_text().strip()
    test = service.self_test(args.upstream_port, key) if not args.skip_selftest else {}
    _record_tps(layout, test)
    gw = GatewayState(port=args.gateway_port, upstream_port=args.upstream_port, upstream_key=key,
                      owner_token=install.write_secret(layout.gateway_token),
                      allowed_origins=_origins(args, layout),
                      allowed_origin_patterns=_origin_patterns(args, layout),
                      tokens_per_second=test.get("predicted_per_second"),
                      acceptance={"model_verified": res.get("model_verified", False),
                                  "listed_models": res.get("model_ids"),
                                  "self_test_passed": bool(test.get("passed")),
                                  "edition": cur.get("edition"), "model_sha256": cur.get("model_sha256")})
    server = serve(gw)
    print(json.dumps({"event": "serving", "gateway": f"http://127.0.0.1:{gw.port}", "upstream_port": args.upstream_port,
                      "allowed_origins": sorted(gw.allowed),
                      "allowed_origin_patterns": [p.pattern for p in gw.patterns], "self_test": test}), flush=True)
    stop_event = threading.Event()

    def _shutdown(*_):
        stop_event.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    try:
        server.serve_forever()
    finally:
        service.stop(layout.run / "llama-server.pid")
    return 0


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
    for name, func in (("plan", cmd_plan), ("install", cmd_install)):
        s = sub.add_parser(name)
        s.add_argument("--manifest", required=True, action="append",
                       help="release manifest (repeatable: runtime release + model catalog)")
        s.add_argument("--model")
        s.add_argument("--edition", choices=records.EDITIONS, default="community",
                       help="community (default, permissive licenses) | research (opt-in, non-commercial) | genesis (reserved)")
        s.add_argument("--allow-file-urls", action="store_true", help="tests only: accept file:// artifact URLs")
        if name == "install":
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
        s.add_argument("--allow-origin", action="append", help="extra exact origin to allow (repeatable)")
        s.add_argument("--allow-origin-pattern", action="append",
                       help="explicit preview pattern of the form https://*.<project>.pages.dev (repeatable; off by default)")
        s.add_argument("--no-default-origins", action="store_true",
                       help="do not allow the production origins (development only)")
        s.set_defaults(func=func)
    u = sub.add_parser("unit")
    u.add_argument("kind", choices=["systemd", "launchd", "windows"])
    u.set_defaults(func=cmd_unit)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (manifest.ManifestError, records.RecordError, download.DownloadError, RuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
