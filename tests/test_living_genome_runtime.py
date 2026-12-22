"""Read-only AIFT-Runtime adapter tests for the Living Genome package."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ADAPTER = ROOT / "runtime" / "living_genome.py"


def run_adapter(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ADAPTER), *args],
        text=True,
        capture_output=True,
        check=False,
    )


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class LivingGenomeRuntimeAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "package"
        (self.root / "sources").mkdir(parents=True)
        (self.root / "README.md").write_text("# Living Genome\n", encoding="utf-8")
        (self.root / "sources" / "a.json").write_text('{"ok": true}\n', encoding="utf-8")
        entries = []
        for relative in ("README.md", "sources/a.json"):
            path = self.root / relative
            entries.append({"path": relative, "size": path.stat().st_size, "sha256": sha256(path)})
        manifest = {
            "schema": "aift.living-genome.package.v1",
            "packageId": "aift.living-genome",
            "version": "0.1.0",
            "status": "canonical-draft",
            "source": {
                "repository": "https://github.com/AIFreedomTrustFederation/AIFT-Forge",
                "commit": "2d43b6c22b478a7e5a578226bc09f41a2e454d8f",
                "manifestSha256": sha256(self.root / "README.md"),
            },
            "authority": {
                "ratifiedAmendment": False,
                "executionAuthorized": False,
                "monetaryActivation": False,
                "productionCertified": False,
            },
            "entries": entries,
        }
        (self.root / "MANIFEST.json").write_text(json.dumps(manifest), encoding="utf-8")
        self.manifest = self.root / "MANIFEST.json"

    def test_discover_is_read_only_and_unauthorized(self) -> None:
        result = run_adapter("discover", "--manifest", str(self.manifest))
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["mode"], "read-only")
        self.assertFalse(output["executionAuthorized"])
        self.assertFalse(output["network"])
        self.assertEqual(output["entryCount"], 2)
        self.assertEqual(output["consumers"], ["Aetherion", "Monolithic0de", "Mysterion Cortex", "BookSmith"])

    def test_retrieve_verifies_digest_and_forbids_private_keys(self) -> None:
        result = run_adapter(
            "retrieve",
            "--manifest", str(self.manifest),
            "--root", str(self.root),
            "--entry", "sources/a.json",
            "--print-content",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('"ok": true', result.stdout)
        tampered = self.root / "sources" / "a.json"
        tampered.write_text('{"ok": false}\n', encoding="utf-8")
        failed = run_adapter(
            "retrieve",
            "--manifest", str(self.manifest),
            "--root", str(self.root),
            "--entry", "sources/a.json",
        )
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("sha256 mismatch", failed.stderr)

    def test_private_key_entry_is_rejected(self) -> None:
        private = self.root / "sources" / "private.json"
        private.write_text(json.dumps({"privateRecords": ["x"]}), encoding="utf-8")
        entries = json.loads(self.manifest.read_text())["entries"]
        entries.append({"path": "sources/private.json", "size": private.stat().st_size, "sha256": sha256(private)})
        self.manifest.write_text(json.dumps({"schema": "aift.living-genome.package.v1", "entries": entries, "source": {}, "authority": {}}), encoding="utf-8")
        result = run_adapter(
            "retrieve",
            "--manifest", str(self.manifest),
            "--root", str(self.root),
            "--entry", "sources/private.json",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("privateRecords", result.stderr)


if __name__ == "__main__":
    unittest.main()
