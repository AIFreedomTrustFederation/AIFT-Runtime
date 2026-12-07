"""`update` (verified, kept on failure) and `doctor [--repair]` (switch back, never delete) via the real CLI."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "runtime" / "bootstrap"))
from test_aetherion_acceptance import build_fake_server, free_port  # noqa: E402

B = ROOT / "runtime" / "bootstrap" / "aetherion-bootstrap"
MODEL_ID = "qwen2.5-0.5b-instruct-q4km"


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


class StateDurabilityTests(unittest.TestCase):
    def test_corrupt_state_is_not_an_empty_installation(self):
        from aetherion_bootstrap import install
        with tempfile.TemporaryDirectory() as temp:
            layout = install.Layout(Path(temp))
            for bad in (b"{", b"[]", b'{"schema":"unknown"}'):
                layout.state_file.write_bytes(bad)
                with self.assertRaises(RuntimeError):
                    install.read_state(layout)
                self.assertEqual(layout.state_file.read_bytes(), bad)

    def test_failed_replace_preserves_current_and_staged_records(self):
        from unittest.mock import patch
        from aetherion_bootstrap import install
        with tempfile.TemporaryDirectory() as temp:
            layout = install.Layout(Path(temp))
            old = install.read_state(layout)
            install.write_state(layout, old)
            raw = layout.state_file.read_bytes()
            candidate = dict(old, current={"model_id": "candidate"})
            with patch.object(install.os, "replace", side_effect=OSError("injected replace failure")):
                with self.assertRaises(OSError):
                    install.write_state(layout, candidate)
            self.assertEqual(layout.state_file.read_bytes(), raw)
            staged = list(layout.home.glob(".state-*.tmp"))
            self.assertEqual(len(staged), 1)
            self.assertEqual(json.loads(staged[0].read_text()), candidate)
            install.write_state(layout, candidate)
            self.assertEqual(install.read_state(layout), candidate)
            self.assertTrue(staged[0].exists(), "failed staging evidence preserved")


@unittest.skipUnless(sys.platform.startswith("linux"), "uses /proc for process ownership")
class UpdateDoctorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        binary = build_fake_server(self.tmp)
        if binary is None:
            self.skipTest("no C compiler / Python headers to build the fake llama-server fixture")
        self.good_rt = self.runtime_manifest("good", binary)
        broken = self.tmp / "broken-llama-server"
        broken.write_text("#!/bin/sh\nexit 1\n")
        broken.chmod(0o755)
        self.broken_rt = self.runtime_manifest("broken", broken)
        self.lic = self.tmp / "LICENSE.txt"
        self.lic.write_text("Apache License 2.0 (test fixture copy)\n")
        self.home = self.tmp / "home"
        self.port = free_port()

    def runtime_manifest(self, tag: str, binary: Path) -> Path:
        arc = self.tmp / f"{tag}.tar.gz"
        with tarfile.open(arc, "w:gz") as tar:
            tar.add(binary, arcname="aetherion-runtime-linux-x64/bin/llama-server")
        man = self.tmp / f"runtime-{tag}.json"
        man.write_text(json.dumps({"schema": "aift.aetherion.release-manifest.v1", "version": f"test-{tag}", "channel": "test",
                                   "runtimes": [{"target": "linux-x64", "format": "tar.gz",
                                                 "entrypoint": "aetherion-runtime-linux-x64/bin/llama-server",
                                                 "urls": ["file://" + str(arc)], "sha256": sha(arc), "size": arc.stat().st_size,
                                                 "license": {"id": "MIT", "redistribution": "allowed"}}], "models": []}))
        return man

    def catalog(self, tag: str) -> Path:
        model = self.tmp / f"model-{tag}.gguf"
        model.write_bytes(os.urandom(512 * 1024))
        cat = json.loads((ROOT / "runtime/bootstrap/manifests/aetherion-models.v1.json").read_text())
        m = next(x for x in cat["models"] if x["id"] == MODEL_ID)
        m.update(sha256=sha(model), size=model.stat().st_size, urls=["file://" + str(model)])
        m["record"].update(sha256=sha(model), size=model.stat().st_size)
        m["record"]["license"].update(text_url="file://" + str(self.lic), text_sha256=sha(self.lic), text_size=self.lic.stat().st_size)
        cat["defaults"]["community"] = {p: MODEL_ID for p in cat["defaults"]["community"]}
        out = self.tmp / f"catalog-{tag}.json"
        out.write_text(json.dumps(cat))
        return out

    def cli(self, *args):
        env = dict(os.environ, PYTHONPYCACHEPREFIX="/tmp/pyc")
        return subprocess.run([str(B), "--home", str(self.home), *args], capture_output=True, text=True, env=env, timeout=300)

    def manifests(self, rt, cat):
        return ["--manifest", str(rt), "--manifest", str(cat), "--allow-file-urls", "--upstream-port", str(self.port)]

    def state(self):
        return json.loads((self.home / "state.json").read_text())

    def test_update_doctor_repair_lifecycle(self):
        cat1 = self.catalog("one")
        r = self.cli("install", *self.manifests(self.good_rt, cat1), "--verify")
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        first = self.state()["current"]["model_sha256"]
        r = self.cli("doctor")
        self.assertEqual((r.returncode, json.loads(r.stdout)["status"]), (0, "healthy"))

        r = self.cli("update", *self.manifests(self.good_rt, cat1))
        self.assertEqual((r.returncode, json.loads(r.stdout)["update"]), (0, "up-to-date"), r.stderr[-1000:])

        cat2 = self.catalog("two")
        r = self.cli("update", *self.manifests(self.good_rt, cat2))
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        st = self.state()
        second = st["current"]["model_sha256"]
        self.assertNotEqual(second, first)
        self.assertEqual(st["previous"]["model_sha256"], first)

        damaged = Path(st["current"]["model_path"])
        data = bytearray(damaged.read_bytes())
        data[1000] ^= 0xFF  # same size, different bytes: only the SHA-256 check can catch it
        damaged.write_bytes(bytes(data))
        r = self.cli("doctor")
        rep = json.loads(r.stdout)
        self.assertEqual((r.returncode, rep["status"]), (8, "current installation is damaged"))
        self.assertIn("SHA-256", " ".join(rep["current"]["problems"]))
        self.assertEqual(self.state()["current"]["model_sha256"], second, "doctor without --repair changes nothing")

        r = self.cli("doctor", "--repair")
        rep = json.loads(r.stdout)
        self.assertEqual((r.returncode, rep["status"]), (0, "repaired"))
        st = self.state()
        self.assertEqual(st["current"]["model_sha256"], first)
        self.assertEqual(st["history"][-1]["event"], "doctor-repair")
        self.assertTrue(damaged.exists(), "damaged files are kept for inspection, never deleted")

    def test_same_runtime_update_keeps_distinct_verified_executables(self):
        r = self.cli("install", *self.manifests(self.good_rt, self.catalog("one")), "--verify")
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        original = self.state()["current"]
        original_binary = Path(original["runtime_bin"])
        self.assertEqual(sha(original_binary), original["runtime_binary_sha256"])
        r = self.cli("update", *self.manifests(self.good_rt, self.catalog("two")))
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        st = self.state()
        new_binary = Path(st["current"]["runtime_bin"])
        self.assertNotEqual(original_binary, new_binary)
        self.assertEqual(st["previous"], original)
        self.assertEqual(sha(original_binary), original["runtime_binary_sha256"])
        self.assertEqual(sha(new_binary), st["current"]["runtime_binary_sha256"])
        # Keep executable permissions and file length while altering the bytes.
        data = bytearray(new_binary.read_bytes())
        data[-1] ^= 1
        new_binary.write_bytes(data)
        r = self.cli("doctor")
        rep = json.loads(r.stdout)
        self.assertEqual(r.returncode, 8)
        self.assertIn("runtime binary bytes", " ".join(rep["current"]["problems"]))
        self.assertTrue(rep["previous"]["ok"])
        self.assertTrue(new_binary.exists())
        self.assertEqual(self.state()["current"], st["current"])

    def test_failed_update_keeps_the_current_installation(self):
        r = self.cli("install", *self.manifests(self.good_rt, self.catalog("one")), "--verify")
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        before = self.state()["current"]
        r = self.cli("update", *self.manifests(self.broken_rt, self.catalog("two")))
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.state()["current"], before, "an update that fails verification is not activated")

    def test_repair_is_refused_while_the_runtime_runs(self):
        r = self.cli("install", *self.manifests(self.good_rt, self.catalog("one")), "--verify")
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        r = self.cli("update", *self.manifests(self.good_rt, self.catalog("two")))
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        st = self.state()
        Path(st["current"]["model_path"]).write_bytes(b"corrupted")
        sleep = shutil.which("sleep")
        proc = subprocess.Popen([sleep, "30"])
        try:
            (self.home / "run").mkdir(exist_ok=True)
            (self.home / "run" / "llama-server.pid").write_text(json.dumps({"pid": proc.pid, "binary": sleep}))
            r = self.cli("doctor", "--repair")
            self.assertEqual(r.returncode, 9)
            self.assertEqual(self.state()["current"], st["current"], "nothing changed while running")
            self.assertIsNone(proc.poll(), "the running process was not touched")
            r = self.cli("update", *self.manifests(self.good_rt, self.catalog("three")))
            self.assertEqual(r.returncode, 9)
        finally:
            proc.kill()
            proc.wait()


if __name__ == "__main__":
    unittest.main()
