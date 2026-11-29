"""Draft-only release bundle assembly and third-party notices (no model weights, ever)."""

from __future__ import annotations

import hashlib
import io
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOOT = ROOT / "runtime" / "bootstrap"


def make_archive(d: Path, target: str, notices: bytes = b"NOTICES v1\n", extra: dict | None = None) -> Path:
    path = d / f"aetherion-runtime-{target}.tar.gz"
    files = {f"aetherion-runtime-{target}/bin/llama-server": b"\x7fELF fake",
             f"aetherion-runtime-{target}/THIRD-PARTY-NOTICES.txt": notices, **(extra or {})}
    with tarfile.open(path, "w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    (d / (path.name + ".sha256")).write_text(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n")
    return path


class BundleTests(unittest.TestCase):
    def run_tool(self, art: Path, out: Path):
        return subprocess.run([sys.executable, str(BOOT / "assemble-release-bundle.py"), "--version", "dry-run-test",
                               "--base-url", "https://example.invalid/draft", "--artifacts", str(art), "--out", str(out)],
                              capture_output=True, text=True)

    def test_bundle_contents_and_checksums(self):
        art, out = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp()) / "bundle"
        for t in ("linux-x64", "linux-arm64", "android-arm64"):
            make_archive(art, t)
        res = self.run_tool(art, out)
        self.assertEqual(res.returncode, 0, res.stderr)
        names = sorted(p.name for p in out.iterdir())
        for n in ("LICENSE", "NOTICE.md", "SHA256SUMS", "THIRD-PARTY-NOTICES.txt", "aetherion-release-manifest.json"):
            self.assertIn(n, names)
        self.assertFalse(any(n.endswith(".gguf") for n in names))
        sums = dict(line.split("  ")[::-1] for line in (out / "SHA256SUMS").read_text().splitlines())
        for name, digest in sums.items():
            self.assertEqual(hashlib.sha256((out / name).read_bytes()).hexdigest(), digest)
        self.assertIn("No model weights", (out / "NOTICE.md").read_text())

    def test_refuses_weights_mismatches_and_strays(self):
        cases = {
            "gguf in archive": lambda d: make_archive(d, "linux-x64", extra={"x/m.bin": b"GGUF\x03rest"}),
            "gguf beside": lambda d: (make_archive(d, "linux-x64"), (d / "aetherion.gguf").write_bytes(b"GGUF")),
            "bad sha": lambda d: (make_archive(d, "linux-x64"), (d / "aetherion-runtime-linux-x64.tar.gz.sha256").write_text("0" * 64)),
            "notices differ": lambda d: (make_archive(d, "linux-x64"), make_archive(d, "linux-arm64", b"other\n")),
            "no notices": lambda d: _no_notices(d),
            "stray file": lambda d: (make_archive(d, "linux-x64"), (d / "secrets.txt").write_text("x")),
        }
        for name, setup in cases.items():
            with self.subTest(name):
                art = Path(tempfile.mkdtemp())
                setup(art)
                self.assertNotEqual(self.run_tool(art, Path(tempfile.mkdtemp()) / "b").returncode, 0)


def _no_notices(d: Path):
    path = d / "aetherion-runtime-linux-x64.tar.gz"
    with tarfile.open(path, "w:gz") as tar:
        info = tarfile.TarInfo("aetherion-runtime-linux-x64/bin/llama-server")
        info.size = 3
        tar.addfile(info, io.BytesIO(b"elf"))
    (d / (path.name + ".sha256")).write_text(hashlib.sha256(path.read_bytes()).hexdigest() + "\n")


class NoticesTests(unittest.TestCase):
    def test_fails_closed_when_a_component_is_missing(self):
        src = Path(tempfile.mkdtemp())
        (src / "LICENSE").write_text("MIT")
        res = subprocess.run([sys.executable, str(BOOT / "third-party-notices.py"), str(src), str(src / "out.txt")],
                             capture_output=True, text=True)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("missing expected third-party file", res.stderr + res.stdout)


if __name__ == "__main__":
    unittest.main()
