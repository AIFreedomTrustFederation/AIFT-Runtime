"""Tests for the device acceptance harness (runtime/bootstrap/aetherion_bootstrap/acceptance.py).

The end-to-end test drives the real harness, gateway and supervision code against a fake
llama-server (tests/fixtures) on this host. It is therefore NON-PHYSICAL by construction and must
be reported as such; it never stands in for Android hardware acceptance.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime" / "bootstrap"))
from aetherion_bootstrap import acceptance, install, service  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"


def props(**over):
    base = {"ro.product.manufacturer": "samsung", "ro.product.model": "SM-G781U1", "ro.product.device": "r8q",
            "ro.build.version.release": "13", "ro.build.version.sdk": "33", "ro.hardware": "qcom",
            "ro.product.cpu.abi": "arm64-v8a", "ro.kernel.qemu": None, "ro.boot.qemu": None,
            "ro.build.fingerprint": "samsung/r8qsqw/r8q:13/TP1A/user/release-keys"}
    base.update(over)
    return lambda key: base.get(key)


class DeviceIdentityTests(unittest.TestCase):
    def test_physical_android_arm64(self):
        d = acceptance.device_identity(props(), android=True, machine="aarch64")
        self.assertTrue(d["physical"], d["physical_reason"])

    def test_emulators_are_never_physical(self):
        for over in ({"ro.kernel.qemu": "1"}, {"ro.boot.qemu": "1"}, {"ro.hardware": "ranchu"},
                     {"ro.product.model": "sdk_gphone64_arm64"},
                     {"ro.build.fingerprint": "google/sdk_gphone64_arm64/generic:14/user"}):
            d = acceptance.device_identity(props(**over), android=True, machine="aarch64")
            self.assertFalse(d["physical"], over)
            self.assertTrue(d["physical_reason"].startswith("emulator"), d["physical_reason"])

    def test_non_android_or_wrong_arch_or_unknown_props(self):
        self.assertFalse(acceptance.device_identity(props(), android=False, machine="aarch64")["physical"])
        self.assertIn("not arm64", acceptance.device_identity(props(), android=True, machine="x86_64")["physical_reason"])
        unknown = acceptance.device_identity(lambda _k: None, android=True, machine="aarch64")
        self.assertFalse(unknown["physical"])
        self.assertIn("unavailable", unknown["physical_reason"])


class VerdictTests(unittest.TestCase):
    def test_verdicts(self):
        r = acceptance.Run()
        r.add("a", "A", "pass")
        r.add("m", "M", "manual")
        self.assertEqual(r.verdict(True), "PASS")
        self.assertEqual(r.verdict(False), "PASS-NON-PHYSICAL")
        r.add("b", "B", "fail")
        self.assertEqual(r.verdict(True), "FAIL")
        r.add("c", "C", "blocked")
        self.assertEqual(r.verdict(True), "BLOCKED")
        self.assertEqual(acceptance.EXIT["PASS-NON-PHYSICAL"], 10, "a non-physical pass never exits 0")

    def test_record_hash_and_markdown(self):
        rec = {"schema": acceptance.SCHEMA, "started_at": "t0", "finished_at": "t1", "verdict": "PASS-NON-PHYSICAL",
               "physical": False, "harness": {"version": "x", "source_commit": "abc"},
               "device": acceptance.device_identity(props(), android=False, machine="x86_64"),
               "checks": [{"id": "a", "title": "A | pipe", "status": "pass", "detail": "ok"}]}
        with tempfile.TemporaryDirectory() as d:
            out = acceptance.write_record(rec, Path(d))
            raw = Path(out["json"]).read_bytes()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), out["sha256"])
            md = Path(out["markdown"]).read_text()
            self.assertIn(out["sha256"], md)
            self.assertIn("Physical hardware: **no**", md)


def build_fake_server(dest: Path) -> Path | None:
    cc = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    inc = sysconfig.get_paths().get("include")
    libdir = sysconfig.get_config_var("LIBDIR")
    ver = sysconfig.get_config_var("LDVERSION") or sysconfig.get_python_version()
    if not cc or not inc or not (Path(inc) / "Python.h").exists() or not libdir:
        return None
    out = dest / "llama-server"
    cmd = [cc, str(FIXTURES / "fake-llama-server-launcher.c"), "-o", str(out), f"-I{inc}",
           f'-DFAKE_SCRIPT="{FIXTURES / "fake_llama_server.py"}"', f'-DFAKE_HOME="{sys.base_prefix}"',
           f"-L{libdir}", f"-Wl,-rpath,{libdir}", f"-lpython{ver}", "-lm"]
    extra = (sysconfig.get_config_var("LIBS") or "").split() + (sysconfig.get_config_var("SYSLIBS") or "").split()
    res = subprocess.run(cmd + extra, capture_output=True, text=True, check=False)
    return out if res.returncode == 0 and out.exists() else None


class _Existing(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


@unittest.skipUnless(sys.platform.startswith("linux"), "uses /proc for process ownership")
class EndToEndNonPhysicalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.binary = build_fake_server(self.tmp)
        if self.binary is None:
            self.skipTest("no C compiler / Python headers to build the fake llama-server fixture")
        self.home = self.tmp / "home"
        layout = install.Layout(self.home)
        layout.ensure()
        model = layout.models / "fixture.gguf"
        model.write_bytes(os.urandom(1024 * 1024))
        lic = self.home / "LICENSE-fixture"
        lic.write_text("Apache-2.0 (fixture)\n")
        install.write_secret(layout.upstream_key)
        install.write_secret(layout.gateway_token)
        slot = {"edition": "community", "license_id": "Apache-2.0", "license_file": str(lic), "notice_file": None,
                "manifest_version": "test", "runtime_target": "linux-x64", "runtime_sha256": "0" * 64,
                "runtime_bin": str(self.binary), "model_id": "fixture-0", "model_sha256": service_sha(model),
                "model_size": model.stat().st_size, "model_path": str(model), "ctx_size": 512, "resources": {},
                "min_ram_mib": 0, "chat_template": None}
        install.activate(layout, slot)
        self.existing = ThreadingHTTPServer(("127.0.0.1", 0), _Existing)
        threading.Thread(target=self.existing.serve_forever, daemon=True).start()
        self.addCleanup(self.existing.server_close)
        self.addCleanup(self.existing.shutdown)

    def args(self, **over):
        ns = argparse.Namespace(home=str(self.home), gateway_port=free_port(), upstream_port=free_port(),
                                idle_seconds=4.0, origin="https://aifreedomtrust.com", archive=None, attest=False,
                                memory_write_test=True, out=None)
        for k, v in over.items():
            setattr(ns, k, v)
        return ns

    def test_full_lifecycle_passes_and_is_reported_non_physical(self):
        existing = {self.existing.server_address[1]: "/health"}
        device = acceptance.device_identity(lambda _k: None, android=False)
        record, code = acceptance.run_acceptance(self.args(), device=device, existing_ports=existing)
        by_id = {c["id"]: c for c in record["checks"]}
        failed = {k: v["detail"] for k, v in by_id.items() if v["status"] == "fail"}
        self.assertEqual(failed, {})
        self.assertEqual(record["verdict"], "PASS-NON-PHYSICAL")
        self.assertEqual(code, 10)
        for cid in ("startup", "status_ready", "unauthenticated", "inference", "context", "streaming", "cancellation",
                    "pairing", "idle_reload", "crash_recovery", "restart_persistence", "post_restart_inference",
                    "shutdown", "preserve_services"):
            self.assertEqual(by_id[cid]["status"], "pass", cid)
        self.assertEqual(by_id["desktop"]["status"], "manual")
        self.assertEqual(by_id["inference"]["data"]["generation_tokens_per_second"], 25.0)
        self.assertIn("test phrase found True", by_id["restart_persistence"]["detail"])
        self.assertTrue(self.existing.server_address, "the pre-existing service is still running")
        res = record["resources"]
        self.assertIsInstance(res["min_available_mib"], int)
        self.assertIsInstance(res["peak_upstream_hwm_mib"], int)

    def test_blocked_by_admission_launches_nothing(self):
        layout = install.Layout(self.home)
        state = install.read_state(layout)
        state["current"]["min_ram_mib"] = 10 ** 7  # far above any host
        install.write_state(layout, state)
        args = self.args()
        record, code = acceptance.run_acceptance(args, device=acceptance.device_identity(lambda _k: None, android=False),
                                                 existing_ports={})
        self.assertEqual((record["verdict"], code), ("BLOCKED", 3))
        self.assertIn("Nothing was launched", record["checks"][-1]["detail"])
        self.assertTrue(service.port_free(args.gateway_port) and service.port_free(args.upstream_port))
        self.assertFalse((layout.run / "llama-server.pid").exists())

    def test_busy_port_is_blocked_not_freed(self):
        busy = self.existing.server_address[1]
        record, code = acceptance.run_acceptance(self.args(gateway_port=busy),
                                                 device=acceptance.device_identity(lambda _k: None, android=False),
                                                 existing_ports={})
        self.assertEqual((record["verdict"], code), ("BLOCKED", 3))
        self.assertFalse(service.port_free(busy), "the process holding the port was not touched")

    def test_tampered_model_fails_before_launch(self):
        layout = install.Layout(self.home)
        model = Path(install.read_state(layout)["current"]["model_path"])
        model.write_bytes(b"tampered")
        record, code = acceptance.run_acceptance(self.args(), device=acceptance.device_identity(lambda _k: None, android=False),
                                                 existing_ports={})
        self.assertEqual((record["verdict"], code), ("FAIL", 1))
        self.assertNotIn("startup", {c["id"] for c in record["checks"]})


def service_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def free_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


if __name__ == "__main__":
    unittest.main()
