"""Edition / provenance-record policy tests for the Aetherion bootstrap (no network)."""

from __future__ import annotations

import copy
import hashlib
import http.client
import io
import json
import sys
import tarfile
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime" / "bootstrap"))

from aetherion_bootstrap import cli, gateway, hardware, manifest, records, service  # noqa: E402

CATALOG = ROOT / "runtime" / "bootstrap" / "manifests" / "aetherion-models.v1.json"
SHA = "b" * 64
REV = "c" * 40


def record(**over):
    rec = {
        "schema": records.SCHEMA_MODEL_RECORD, "edition": "community",
        "origin": {"host": "huggingface", "repo": "Org/Model-GGUF", "revision": REV, "file": "m.gguf"},
        "sha256": SHA, "size": 10,
        "license": {"id": "Apache-2.0", "url": "https://example.org/LICENSE", "text_url": "https://example.org/LICENSE",
                    "text_sha256": SHA, "text_size": 100},
        "permitted_purposes": ["commercial", "research", "evaluation", "education", "personal"],
        "redistribution_allowed": True,
        "attribution": {"notice_required": False, "notice_text": None},
        "training_provenance": {"base_model": "Org/Model", "developer": "Org"},
        "modifications": [], "release_eligible": True,
    }
    rec.update(over)
    return rec


def research_record(**over):
    base = record(edition="research", permitted_purposes=["research", "evaluation"],
                  license={"id": "qwen-research", "url": "https://example.org/L", "text_url": "https://example.org/L",
                           "text_sha256": SHA, "text_size": 100},
                  attribution={"notice_required": True, "notice_text": "Qwen is licensed under ..."})
    base.update(over)
    return base


def model(rec=None, **over):
    m = {"id": "m", "name": "M", "base_model": "Org/Model", "format": "gguf", "quantization": "Q4_K_M",
         "profile": "lightweight", "min_hardware": {"ram_mib": 512, "disk_mib": 10},
         "urls": ["https://example.org/m.gguf"], "sha256": SHA, "size": 10,
         "license": {"id": (rec or record())["license"]["id"], "redistribution": "allowed"},
         "record": rec if rec is not None else record()}
    m.update(over)
    return m


class RecordValidationTests(unittest.TestCase):
    def test_valid_community_and_research(self):
        self.assertEqual(records.eligible(model(), "community"), (True, "ok"))
        self.assertEqual(records.eligible(model(research_record()), "research"), (True, "ok"))

    def test_missing_or_invalid_records_are_refused(self):
        cases = {
            "missing": model(rec=None, record=None),
            "schema": model(record(schema="x")),
            "revision": model(record(origin={"repo": "a/b", "revision": "main", "file": "f"})),
            "sha mismatch": model(record(sha256="d" * 64)),
            "size mismatch": model(record(size=11)),
            "license id mismatch": model(record(), license={"id": "MIT", "redistribution": "allowed"}),
            "license text": model(record(license={"id": "Apache-2.0", "url": "https://x"})),
            "purposes": model(record(permitted_purposes=["anything"])),
            "training": model(record(training_provenance={})),
            "modifications": model(record(modifications=[{"by": "x"}])),
            "eligible flag": model(record(release_eligible="yes")),
            "community needs permissive": model(research_record(edition="community")),
            "community needs commercial": model(record(permitted_purposes=["research"])),
            "research is non-commercial": model(research_record(permitted_purposes=["commercial", "research"])),
            "research needs notice": model(research_record(attribution={"notice_required": False})),
        }
        for name, m in cases.items():
            if name == "missing":
                m.pop("record", None)
            with self.subTest(name):
                ok, reason = records.eligible(m, "community") if "research" not in name else records.eligible(m, "research")
                self.assertFalse(ok, reason)

    def test_edition_and_release_gates(self):
        self.assertFalse(records.eligible(model(research_record()), "community")[0])
        self.assertFalse(records.eligible(model(), "research")[0])
        ok, reason = records.eligible(model(record(release_eligible=False)), "community")
        self.assertFalse(ok)
        self.assertIn("not release-eligible", reason)
        self.assertFalse(records.eligible(model(record(edition="genesis", license={
            "id": "Apache-2.0", "url": "https://x", "text_url": "https://x", "text_sha256": SHA, "text_size": 1})),
            "genesis")[0])

    def test_notice_text(self):
        text = records.notice_file_text(model(research_record()))
        self.assertIn("Edition: research", text)
        self.assertIn("Qwen is licensed under", text)
        self.assertIn(REV, text)


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.doc = manifest.load(CATALOG)

    def test_every_record_valid_and_pinned(self):
        for m in self.doc["models"]:
            with self.subTest(m["id"]):
                rec = records.validate_record(m)
                self.assertTrue(all(u.startswith(f"https://huggingface.co/{rec['origin']['repo']}/resolve/{rec['origin']['revision']}/")
                                    for u in m["urls"]))

    def test_editions_partition(self):
        community, _ = manifest.edition_models(self.doc, "community")
        research, _ = manifest.edition_models(self.doc, "research")
        genesis, _ = manifest.edition_models(self.doc, "genesis")
        self.assertEqual({m["id"] for m in research}, {"qwen2.5-3b-instruct-q4km-research"})
        self.assertNotIn("qwen2.5-3b-instruct-q4km-research", {m["id"] for m in community})
        self.assertNotIn("olmo-3-7b-instruct-q4km", {m["id"] for m in community})  # third-party GGUF, approval pending
        self.assertEqual(genesis, [])
        for m in community:
            self.assertEqual(m["record"]["license"]["id"], "Apache-2.0")

    def test_research_model_is_current_aetherion_bytes(self):
        m = next(m for m in self.doc["models"] if m["record"]["edition"] == "research")
        self.assertEqual(m["sha256"], "626b4a6678b86442240e33df819e00132d3ba7dddfe1cdc4fbb18e0a9615c62d")
        self.assertEqual(m["size"], 2104932768)
        self.assertNotIn("commercial", m["record"]["permitted_purposes"])

    def test_hardware_selection_within_community(self):
        def hw(total, profile):
            return {"memory": {"total_mib": total}, "disk_free_mib": 100000, "arch": "arm64", "profile": profile}
        pick = lambda total, profile: manifest.pick_model(self.doc, hw(total, profile), edition="community")["id"]
        self.assertEqual(pick(3000, "lightweight"), "qwen2.5-0.5b-instruct-q4km")
        self.assertEqual(pick(6000, "mobile"), "olmo-2-0425-1b-instruct-q4km")
        self.assertEqual(pick(12000, "standard"), "qwen2.5-1.5b-instruct-q4km")
        self.assertEqual(pick(32000, "advanced"), "qwen2.5-1.5b-instruct-q4km")  # 7B tier not yet eligible
        self.assertIsNone(manifest.pick_model(self.doc, hw(512, "lightweight"), edition="community"))
        self.assertEqual(manifest.pick_model(self.doc, hw(6000, "mobile"), edition="research")["id"],
                         "qwen2.5-3b-instruct-q4km-research")

    def test_chat_template_and_merge(self):
        o3 = next(m for m in self.doc["models"] if m["id"] == "olmo-3-7b-instruct-q4km")
        self.assertEqual(o3["chat_template"], "chatml")
        bad = copy.deepcopy(self.doc)
        bad["models"][0]["chat_template"] = "{% evil %}"
        with self.assertRaises(manifest.ManifestError):
            manifest.validate(bad)
        with self.assertRaises(manifest.ManifestError):
            manifest.merge([self.doc, self.doc])
        cmd = service.build_command(Path("/b"), Path("/m"), 1, Path("/k"), extra=["--chat-template", "chatml"])
        self.assertIn("chatml", cmd)


class ResearchInstallTests(unittest.TestCase):
    """Full CLI install with local file:// fixtures (no network, no real model)."""

    def setUp(self):
        self.target = hardware.detect()["target"]
        if not manifest.TARGET_RE.match(self.target):
            self.skipTest(f"unsupported host target {self.target}")
        self.tmp = Path(tempfile.mkdtemp())
        rt = self.tmp / "rt.tar.gz"
        with tarfile.open(rt, "w:gz") as tar:
            data = b"#!/bin/sh\nexit 0\n"
            info = tarfile.TarInfo("rt/bin/llama-server")
            info.size = len(data)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(data))
        gguf = self.tmp / "m.gguf"
        gguf.write_bytes(b"GGUF\x03\x00\x00\x00" + b"\x00" * 120)
        lic = self.tmp / "LICENSE"
        lic.write_text("Qwen RESEARCH LICENSE AGREEMENT (test copy)\n")
        sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
        rec = research_record(sha256=sha(gguf), size=gguf.stat().st_size,
                              license={"id": "qwen-research", "url": "https://example.org/L", "text_url": lic.as_uri(),
                                       "text_sha256": sha(lic), "text_size": lic.stat().st_size})
        m = model(rec, urls=[gguf.as_uri()], sha256=sha(gguf), size=gguf.stat().st_size, profile="lightweight",
                  license={"id": "qwen-research", "redistribution": "conditional", "requires_acceptance": True})
        doc = {"schema": "aift.aetherion.release-manifest.v1", "version": "t", "channel": "test",
               "runtimes": [{"target": self.target, "format": "tar.gz", "entrypoint": "rt/bin/llama-server",
                             "urls": [rt.as_uri()], "sha256": sha(rt), "size": rt.stat().st_size,
                             "license": {"id": "MIT", "redistribution": "allowed"}}],
               "models": [m]}
        self.manifest = self.tmp / "manifest.json"
        self.manifest.write_text(json.dumps(doc))
        self.home = self.tmp / "home"

    def run_cli(self, *extra):
        return cli.main(["--home", str(self.home), "install", "--manifest", str(self.manifest), "--allow-file-urls", *extra])

    def test_research_requires_opt_in_and_acknowledgement(self):
        self.assertEqual(self.run_cli(), 3)  # default community edition: research model excluded
        self.assertEqual(self.run_cli("--edition", "research"), 4)  # no acknowledgement
        self.assertFalse((self.home / "state.json").exists())

    def test_research_install_places_license_and_notice(self):
        self.assertEqual(self.run_cli("--edition", "research", "--acknowledge-research-use"), 0)
        state = json.loads((self.home / "state.json").read_text())
        cur = state["current"]
        self.assertEqual(cur["edition"], "research")
        self.assertIsNotNone(cur["research_acknowledged_at"])
        self.assertIn("Qwen RESEARCH LICENSE", Path(cur["license_file"]).read_text())
        notice = Path(cur["notice_file"]).read_text()
        self.assertIn("Qwen is licensed under", notice)
        self.assertIn("Permitted purposes: research, evaluation", notice)

    def test_tampered_license_text_blocks_install(self):
        doc = json.loads(self.manifest.read_text())
        doc["models"][0]["record"]["license"]["text_sha256"] = "e" * 64
        self.manifest.write_text(json.dumps(doc))
        self.assertNotEqual(self.run_cli("--edition", "research", "--acknowledge-research-use"), 0)
        self.assertFalse((self.home / "state.json").exists())


class StatusAcceptanceTests(unittest.TestCase):
    def _status(self, acceptance):
        st = gateway.GatewayState(port=0, upstream_port=None, upstream_key="k", owner_token="o",
                                  allowed_origins=["https://aifreedomtrust.com"], acceptance=acceptance)
        srv = gateway.serve(st)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", st.port, timeout=5)
            conn.request("GET", "/aetherion/v1/status", headers={"Host": f"127.0.0.1:{st.port}",
                                                                 "Origin": "https://aifreedomtrust.com"})
            resp = conn.getresponse()
            return resp, json.loads(resp.read())
        finally:
            srv.shutdown()
            srv.server_close()

    def test_offline_without_upstream_even_if_accepted(self):
        resp, body = self._status({"model_verified": True, "self_test_passed": True, "edition": "community"})
        self.assertEqual(body["state"], "offline")
        self.assertTrue(body["accepted"])
        self.assertEqual(body["edition"], "community")
        self.assertEqual(body["protocol"], "aetherion-gateway/1")
        self.assertEqual(resp.getheader("Access-Control-Allow-Origin"), "https://aifreedomtrust.com")

    def test_not_accepted_without_evidence(self):
        _, body = self._status({})
        self.assertFalse(body["accepted"])


if __name__ == "__main__":
    unittest.main()
