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
        for cid in acceptance.PROVENANCE_REQUIRED:
            r.add(cid, cid, "pass")
        r.add("a", "A", "pass")
        r.add("m", "M", "manual")
        self.assertEqual(r.verdict(True), "PASS")
        self.assertEqual(r.verdict(False), "PASS-NON-PHYSICAL")
        r.add("b", "B", "fail")
        self.assertEqual(r.verdict(True), "FAIL")
        r.add("c", "C", "blocked")
        self.assertEqual(r.verdict(True), "BLOCKED")
        self.assertEqual(acceptance.EXIT["PASS-NON-PHYSICAL"], 10, "a non-physical pass never exits 0")

    def test_physical_pass_requires_full_provenance(self):
        r = acceptance.Run()
        for cid in ("source_clean", "model_sha256", "archive_sha256", "runtime_binary"):
            r.add(cid, cid, "pass")
        r.add("attestation", "attestation", "skipped")
        self.assertEqual(r.verdict(True), "INCOMPLETE")
        self.assertEqual(acceptance.EXIT["INCOMPLETE"], 4)
        r.checks[-1]["status"] = "pass"
        self.assertEqual(r.verdict(True), "PASS")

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
                "runtime_bin": str(self.binary), "runtime_binary_sha256": service_sha(self.binary),
                "model_id": "fixture-0", "model_sha256": service_sha(model),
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
                                memory_write_test=True, out=None, wait_for_resources=0)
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
        self.assertEqual(record["calibration_sample"]["source"], "acceptance-non-physical")
        self.assertEqual(record["admission"]["calibration_shadow"]["authoritative"], False)
        state = install.read_state(install.Layout(self.home))
        self.assertTrue(state["calibration"]["models"][state["current"]["model_sha256"]])
        self.assertIsInstance(res["peak_upstream_hwm_mib"], int)

    def device(self):
        return acceptance.device_identity(lambda _k: None, android=False)

    def make_archive(self, payload: bytes) -> tuple[Path, str]:
        import io
        import tarfile
        arc = self.tmp / f"rt-{len(payload)}.tar.gz"
        with tarfile.open(arc, "w:gz") as tar:
            info = tarfile.TarInfo("aetherion-runtime-linux-x64/bin/llama-server")
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))
        digest = hashlib.sha256(arc.read_bytes()).hexdigest()
        layout = install.Layout(self.home)
        state = install.read_state(layout)
        state["current"]["runtime_sha256"] = digest
        install.write_state(layout, state)
        return arc, digest

    def test_archive_and_installed_binary_are_both_checked(self):
        arc, _ = self.make_archive(self.binary.read_bytes())
        record, _ = acceptance.run_acceptance(self.args(archive=str(arc), idle_seconds=0), device=self.device(),
                                              existing_ports={})
        by_id = {c["id"]: c["status"] for c in record["checks"]}
        self.assertEqual((by_id["archive_sha256"], by_id["runtime_binary"]), ("pass", "pass"))
        arc2, _ = self.make_archive(b"a different binary")
        record, code = acceptance.run_acceptance(self.args(archive=str(arc2)), device=self.device(), existing_ports={})
        by_id = {c["id"]: c["status"] for c in record["checks"]}
        self.assertEqual((by_id["archive_sha256"], by_id["runtime_binary"], code), ("pass", "fail", 1))
        self.assertNotIn("startup", by_id, "nothing launched with a mismatched binary")

    def test_running_runtime_from_same_home_is_blocked_not_stopped(self):
        layout = install.Layout(self.home)
        sleep = shutil.which("sleep")
        other = subprocess.Popen([sleep, "30"])
        try:
            (layout.run / "llama-server.pid").write_text(json.dumps({"pid": other.pid, "binary": sleep}))
            record, code = acceptance.run_acceptance(self.args(), device=self.device(), existing_ports={})
            self.assertEqual((record["verdict"], code), ("BLOCKED", 3))
            self.assertIsNone(other.poll(), "the operator's runtime was not touched")
        finally:
            other.kill()
            other.wait()
            (layout.run / "llama-server.pid").unlink(missing_ok=True)

    def test_interrupted_run_cleans_up_its_own_processes(self):
        from unittest import mock
        args = self.args()
        real_chat = acceptance._chat
        calls = {"n": 0}

        def boom(*a, **k):
            calls["n"] += 1
            if calls["n"] == 1:
                raise KeyboardInterrupt("operator pressed Ctrl-C")
            return real_chat(*a, **k)

        with mock.patch.object(acceptance, "_chat", boom):
            record, code = acceptance.run_acceptance(args, device=self.device(), existing_ports={})
        by_id = {c["id"]: c for c in record["checks"]}
        self.assertEqual((record["verdict"], code), ("FAIL", 1))
        self.assertIn("KeyboardInterrupt", by_id["aborted"]["detail"])
        self.assertTrue(service.port_free(args.gateway_port) and service.port_free(args.upstream_port))
        self.assertFalse(service.owned_process_alive(install.Layout(self.home).run / "llama-server.pid"))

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

    def test_waiting_for_resources_is_bounded_and_recorded(self):
        layout = install.Layout(self.home)
        state = install.read_state(layout)
        state["current"]["min_ram_mib"] = 10 ** 7
        install.write_state(layout, state)
        from unittest import mock
        from aetherion_bootstrap import resources
        sleeps = []
        clock = {"t": 0.0}

        real_wait = resources.wait_until_admitted

        def fake_wait(attempt, deadline, **kw):
            return real_wait(attempt, deadline, sleep=lambda d: (sleeps.append(d), clock.__setitem__("t", clock["t"] + d)),
                                                 clock=lambda: clock["t"], on_wait=kw.get("on_wait"))

        with mock.patch.object(acceptance.resources, "wait_until_admitted", fake_wait):
            record, code = acceptance.run_acceptance(self.args(wait_for_resources=1), device=self.device(), existing_ports={})
        self.assertEqual((record["verdict"], code), ("BLOCKED", 3))
        self.assertEqual(sleeps, [5, 8, 13, 21, 13], "bounded by the one-minute deadline")
        self.assertEqual(len(record["admission"]["waited"]["checks"]), 5)
        self.assertIn("waited 60 s", record["checks"][-1]["detail"])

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


class SourceTreeTests(unittest.TestCase):
    def test_dirty_source_is_never_a_full_pass(self):
        r = acceptance.Run()
        r.add("source_clean", "src", "skipped", "tracked files differ")
        for cid in acceptance.PROVENANCE_REQUIRED[1:]:
            r.add(cid, cid, "pass")
        self.assertEqual(r.verdict(True), "INCOMPLETE")

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_running_the_launcher_leaves_no_bytecode_in_the_tree(self):
        with tempfile.TemporaryDirectory() as d:
            copy = Path(d) / "rt"
            shutil.copytree(ROOT / "runtime" / "bootstrap", copy, ignore=shutil.ignore_patterns("__pycache__"))
            env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPYCACHEPREFIX", "PYTHONDONTWRITEBYTECODE")}
            res = subprocess.run([sys.executable, str(copy / "aetherion-bootstrap"), "--home", str(Path(d) / "h"), "detect"],
                                 capture_output=True, text=True, env=env, timeout=120)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(list(copy.rglob("__pycache__")) + list(copy.rglob("*.pyc")), [])


class OwnershipHelperTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith("linux"), "uses /proc")
    def test_signal_owned_refuses_wrong_parent_or_binary(self):
        import signal as sig
        sleep = shutil.which("sleep")
        proc = subprocess.Popen([sleep, "30"])
        try:
            self.assertFalse(acceptance.signal_owned(proc.pid, sig.SIGKILL, proc.pid + 999999, sleep), "wrong parent")
            self.assertFalse(acceptance.signal_owned(proc.pid, sig.SIGKILL, os.getpid(), "/bin/false"), "wrong binary")
            self.assertIsNone(proc.poll(), "process untouched")
            self.assertTrue(acceptance.signal_owned(proc.pid, sig.SIGKILL, os.getpid(), sleep))
            proc.wait(timeout=10)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def test_archive_binary_sha256(self):
        import io
        import tarfile
        with tempfile.TemporaryDirectory() as d:
            arc = Path(d) / "rt.tar.gz"
            with tarfile.open(arc, "w:gz") as tar:
                for name, data in (("rt/bin/llama-server", b"ELF-ish"), ("rt/README", b"x")):
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
            self.assertEqual(acceptance.archive_binary_sha256(arc), hashlib.sha256(b"ELF-ish").hexdigest())
            self.assertIsNone(acceptance.archive_binary_sha256(Path(d) / "missing.tar.gz"))


@unittest.skipUnless(sys.platform.startswith("linux"), "uses /proc for process ownership")
class InstallAndAcceptScriptTests(unittest.TestCase):
    """runtime/android/acceptance/install-and-accept.sh end to end against a fake runtime archive."""

    def setUp(self):
        import tarfile
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        binary = build_fake_server(self.tmp)
        if binary is None:
            self.skipTest("no C compiler / Python headers to build the fake llama-server fixture")
        self.archive = self.tmp / "aetherion-runtime-linux-x64.tar.gz"
        with tarfile.open(self.archive, "w:gz") as tar:
            tar.add(binary, arcname="aetherion-runtime-linux-x64/bin/llama-server")
        model = self.tmp / "fixture.gguf"
        model.write_bytes(os.urandom(1024 * 1024))
        digest = service_sha(model)
        cat = json.loads((ROOT / "runtime" / "bootstrap" / "manifests" / "aetherion-models.v1.json").read_text())
        m = next(x for x in cat["models"] if x["id"] == "qwen2.5-0.5b-instruct-q4km")
        m.update(sha256=digest, size=model.stat().st_size, urls=["file://" + str(model)])
        m["record"].update(sha256=digest, size=model.stat().st_size)
        lic = self.tmp / "LICENSE.txt"
        lic.write_text("Apache License 2.0 (test fixture copy)\n")
        m["record"]["license"].update(text_url="file://" + str(lic), text_sha256=service_sha(lic),
                                      text_size=lic.stat().st_size)
        cat["defaults"]["community"] = {p: m["id"] for p in cat["defaults"]["community"]}
        self.catalog = self.tmp / "catalog.json"
        self.write_catalog(cat)
        self.cat = cat
        self.home = self.tmp / "home"

    def write_catalog(self, cat):
        self.catalog.write_text(json.dumps(cat))

    def run_script(self, *extra):
        env = dict(os.environ, AETHERION_HOME=str(self.home), AETHERION_CATALOG=str(self.catalog))
        env.pop("GH_TOKEN", None)
        env["AETHERION_GH"] = ""  # hermetic: no attestation lookup; PATH stays intact (gh may share /usr/bin with bash)
        return subprocess.run([shutil.which("bash") or "/bin/bash", str(ROOT / "runtime/android/acceptance/install-and-accept.sh"), str(self.archive),
                               "--gateway-port", str(free_port()), "--upstream-port", str(free_port()),
                               "--idle-seconds", "4", *extra],
                              env=env, capture_output=True, text=True, timeout=600)

    def test_one_command_install_acceptance_and_evidence(self):
        res = self.run_script()
        self.assertEqual(res.returncode, 10, res.stderr[-3000:])
        runs = sorted((self.home / "acceptance").iterdir())
        out = next(p for p in runs if p.is_dir())
        record = json.loads((out / "record.json").read_text())
        self.assertEqual(record["verdict"], "PASS-NON-PHYSICAL")
        by_id = {c["id"]: c["status"] for c in record["checks"]}
        self.assertEqual((by_id["archive_sha256"], by_id["runtime_binary"]), ("pass", "pass"))
        self.assertEqual(by_id["attestation"], "skipped", "no gh: never claimed")
        self.assertTrue(json.loads((out / "install.json").read_text())["activated"])
        sums = subprocess.run(["sha256sum", "-c", "SHA256SUMS"], cwd=out, capture_output=True, text=True)
        self.assertEqual(sums.returncode, 0, sums.stdout + sums.stderr)
        self.assertTrue(Path(str(out) + ".evidence.tar.gz").is_file())

    def test_licence_is_never_accepted_for_the_operator(self):
        m = next(x for x in self.cat["models"] if x["id"] == "qwen2.5-0.5b-instruct-q4km")
        m["license"]["requires_acceptance"] = True
        self.write_catalog(self.cat)
        res = self.run_script()
        self.assertEqual(res.returncode, 5, res.stderr[-2000:])
        self.assertIn("--accept-license", res.stderr)
        self.assertFalse((self.home / "state.json").exists() and
                         json.loads((self.home / "state.json").read_text()).get("current"))
        res = self.run_script("--accept-license", "Apache-2.0")
        self.assertEqual(res.returncode, 10, res.stderr[-3000:])


def service_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def free_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


if __name__ == "__main__":
    unittest.main()


UNSAFE_SCOPE_CASES = ("dangling_roots", "loop_roots", "dangling_scope_dir", "scope_file_symlink")


def make_unsafe_scope(home: Path, case: str) -> None:
    """Turn memory/local-owner into one of the unsafe states scopes() lists but cannot read."""
    from aetherion_bootstrap import identity
    layer = identity.IdentityLayer(home, journal=True)
    layer.append(None, "user", "synthetic")
    d = home / "memory" / "local-owner"
    roots = d / "roots.jsonl"
    if case == "dangling_roots":
        roots.unlink()
        roots.symlink_to(home / "missing")
    elif case == "loop_roots":
        roots.unlink()
        roots.symlink_to(roots)
    else:
        for child in d.iterdir():
            child.unlink()
        d.rmdir()
        if case == "dangling_scope_dir":
            d.symlink_to(home / "missing-dir")
        else:
            target = home / "scope-is-a-file"
            target.write_text("not a directory\n")
            d.symlink_to(target)


@unittest.skipUnless(sys.platform.startswith("linux"), "uses /proc for process ownership")
class UnsafeScopeRestartTests(unittest.TestCase):
    def test_unsafe_scopes_record_restart_persistence_fail_without_aborting(self):
        import contextlib
        import io
        from aetherion_bootstrap import identity
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        binary = build_fake_server(tmp)
        if binary is None:
            self.skipTest("no C compiler / Python headers to build the fake llama-server fixture")
        try:
            (tmp / "probe").symlink_to(tmp / "nowhere")
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        for case in UNSAFE_SCOPE_CASES:
            with self.subTest(case=case):
                home = tmp / case / "home"
                layout = install.Layout(home)
                layout.ensure()
                model = layout.models / "fixture.gguf"
                model.write_bytes(os.urandom(64 * 1024))
                lic = home / "LICENSE-fixture"
                lic.write_text("Apache-2.0 (fixture)\n")
                install.write_secret(layout.upstream_key)
                install.write_secret(layout.gateway_token)
                slot = {"edition": "community", "license_id": "Apache-2.0", "license_file": str(lic),
                        "notice_file": None, "manifest_version": "test", "runtime_target": "linux-x64",
                        "runtime_sha256": "0" * 64, "runtime_bin": str(binary),
                        "runtime_binary_sha256": service_sha(binary), "model_id": "fixture-0",
                        "model_sha256": service_sha(model), "model_size": model.stat().st_size,
                        "model_path": str(model), "ctx_size": 512, "resources": {}, "min_ram_mib": 0,
                        "chat_template": None}
                install.activate(layout, slot)
                make_unsafe_scope(home, case)
                args = argparse.Namespace(home=str(home), gateway_port=free_port(), upstream_port=free_port(),
                                          idle_seconds=0, origin="https://aifreedomtrust.com", archive=None,
                                          attest=False, memory_write_test=True, out=None, wait_for_resources=0)
                device = acceptance.device_identity(lambda _k: None, android=False)
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    record, code = acceptance.run_acceptance(args, device=device, existing_ports={})
                by_id = {c["id"]: c for c in record["checks"]}
                self.assertNotIn("aborted", by_id, by_id.get("aborted"))
                self.assertIn("restart_persistence", by_id)
                self.assertEqual(by_id["restart_persistence"]["status"], "fail")
                self.assertIn("unreadable journal scopes ['local-owner']", by_id["restart_persistence"]["detail"])
                self.assertIn("shutdown", by_id, "the run continues past restart_persistence")
                counts, unreadable = acceptance.journal_scope_counts(identity.IdentityLayer(home, journal=False))
                self.assertEqual((counts, unreadable), ({"local-owner": None}, ["local-owner"]))
