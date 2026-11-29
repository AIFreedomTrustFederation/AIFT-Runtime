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
        self.assertEqual(pick(32000, "advanced"), "qwen2.5-1.5b-instruct-q4km")  # 7B tier not approved
        self.assertEqual(pick(65536, "workstation"), "qwen2.5-1.5b-instruct-q4km")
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


class LockedDefaultsTests(unittest.TestCase):
    """Owner-approved Community defaults (2026-11-29): 0.5B / OLMo 2 1B / 1.5B; Olmo 3 7B not approved."""

    LOCKED = {"lightweight": "qwen2.5-0.5b-instruct-q4km", "mobile": "olmo-2-0425-1b-instruct-q4km",
              "standard": "qwen2.5-1.5b-instruct-q4km", "advanced": "qwen2.5-1.5b-instruct-q4km",
              "professional": "qwen2.5-1.5b-instruct-q4km", "workstation": "qwen2.5-1.5b-instruct-q4km"}

    def setUp(self):
        self.doc = manifest.load(CATALOG)

    @staticmethod
    def hw(total, profile, disk=100000, arch="arm64"):
        return {"memory": {"total_mib": total}, "disk_free_mib": disk, "arch": arch, "profile": profile}

    def test_catalog_locks_the_approved_table(self):
        self.assertEqual(self.doc["defaults"]["community"], self.LOCKED)
        o3 = next(m for m in self.doc["models"] if m["id"] == "olmo-3-7b-instruct-q4km")
        self.assertIs(o3["record"]["release_eligible"], False)
        self.assertNotIn("olmo-3-7b-instruct-q4km", self.doc["defaults"]["community"].values())

    def test_every_profile_gets_its_locked_default(self):
        totals = {"lightweight": 3000, "mobile": 6000, "standard": 12000, "advanced": 24000,
                  "professional": 48000, "workstation": 131072}
        for profile, total in totals.items():
            with self.subTest(profile):
                for arch in ("x64", "arm64"):
                    got = manifest.pick_model(self.doc, self.hw(total, profile, arch=arch), edition="community")
                    self.assertEqual(got["id"], self.LOCKED[profile])

    def test_steps_down_when_the_default_does_not_fit(self):
        pick = lambda **kw: manifest.pick_model(self.doc, self.hw(**kw), edition="community")
        self.assertEqual(pick(total=12000, profile="standard", disk=1300)["id"], "olmo-2-0425-1b-instruct-q4km")
        self.assertEqual(pick(total=6000, profile="mobile", disk=1000)["id"], "qwen2.5-0.5b-instruct-q4km")
        self.assertIsNone(pick(total=6000, profile="mobile", disk=100))

    def test_locked_default_beats_largest_fit(self):
        doc = copy.deepcopy(self.doc)
        olmo3 = next(m for m in doc["models"] if m["id"] == "olmo-3-7b-instruct-q4km")
        olmo3["record"]["release_eligible"] = True  # even if someone flips the flag...
        got = manifest.pick_model(doc, self.hw(32000, "advanced"), edition="community")
        self.assertEqual(got["id"], "qwen2.5-1.5b-instruct-q4km")  # ...the locked table still decides
        del doc["defaults"]
        self.assertEqual(manifest.pick_model(doc, self.hw(32000, "advanced"), edition="community")["id"],
                         "olmo-3-7b-instruct-q4km")  # legacy largest-fit only without a table

    def test_defaults_validation(self):
        def bad(mutate):
            doc = copy.deepcopy(self.doc)
            mutate(doc["defaults"])
            with self.assertRaises(manifest.ManifestError):
                manifest.validate(doc)
        bad(lambda d: d["community"].__setitem__("advanced", "olmo-3-7b-instruct-q4km"))  # not release-eligible
        bad(lambda d: d["community"].__setitem__("mobile", "qwen2.5-3b-instruct-q4km-research"))  # wrong edition
        bad(lambda d: d["community"].__setitem__("lightweight", "qwen2.5-1.5b-instruct-q4km"))  # too big
        bad(lambda d: d["community"].__setitem__("huge", "qwen2.5-1.5b-instruct-q4km"))
        bad(lambda d: d["community"].__setitem__("standard", "missing-model"))
        bad(lambda d: d.__setitem__("enterprise", {}))

    def test_merge_keeps_defaults_and_rejects_conflicts(self):
        runtime_only = {"schema": "aift.aetherion.release-manifest.v1", "version": "r", "channel": "test",
                        "runtimes": [{"target": "linux-x64", "format": "tar.gz", "entrypoint": "a/b",
                                      "urls": ["https://example.org/a.tar.gz"], "sha256": SHA, "size": 1,
                                      "license": {"id": "MIT", "redistribution": "allowed"}}]}
        merged = manifest.merge([manifest.validate(runtime_only), self.doc])
        self.assertEqual(merged["defaults"]["community"], self.LOCKED)
        twin = copy.deepcopy(self.doc)
        twin["models"] = []
        twin["defaults"] = {"community": {}}
        twin["runtimes"] = runtime_only["runtimes"]
        with self.assertRaises(manifest.ManifestError):
            manifest.merge([self.doc, twin])

    def test_plan_reports_locked_selection(self):
        target = hardware.detect()["target"]
        if not manifest.TARGET_RE.match(target):
            self.skipTest("unsupported host")
        out = io.StringIO()
        from contextlib import redirect_stdout
        with redirect_stdout(out):
            cli.main(["--home", tempfile.mkdtemp(), "plan", "--manifest", str(CATALOG)])
        plan = json.loads(out.getvalue())
        self.assertEqual(plan["selection"], "catalog-default")
        self.assertEqual(plan["model"]["id"], self.LOCKED.get(hardware.detect()["profile"], plan["model"]["id"]))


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


class OriginPolicyTests(unittest.TestCase):
    def _gw(self, **kw):
        st = gateway.GatewayState(port=0, upstream_port=None, upstream_key="k", owner_token="owner",
                                  announce=lambda m: setattr(self, "announced", m), **kw)
        srv = gateway.serve(st)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return st

    def _req(self, st, method, path, origin=None, body=None, token=None):
        conn = http.client.HTTPConnection("127.0.0.1", st.port, timeout=5)
        headers = {"Host": f"127.0.0.1:{st.port}"}
        if origin:
            headers["Origin"] = origin
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(data))
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        return resp, (json.loads(raw) if raw else None)

    def test_production_origins_always_present(self):
        class A:
            allow_origin = ["https://preview.example.org"]
            allow_origin_pattern = None
            no_default_origins = False
        home = Path(tempfile.mkdtemp())
        layout = cli.install.Layout(home) if hasattr(cli.install, "Layout") else None
        if layout is None:
            self.skipTest("layout helper unavailable")
        got = cli._origins(A, layout)
        self.assertIn("https://aifreedomtrust.com", got)
        self.assertIn("https://www.aifreedomtrust.com", got)
        self.assertIn("https://preview.example.org", got)
        self.assertEqual(cli._origin_patterns(A, layout), [])

    def test_wildcards_rejected_in_exact_allowlist_and_broad_patterns(self):
        for bad in ("*", "https://*.aifreedomtrust.pages.dev", "https://aifreedomtrust.com/", "http://evil.example"):
            with self.assertRaises(ValueError):
                gateway.GatewayState(port=0, upstream_port=None, upstream_key="k", owner_token="o", allowed_origins=[bad])
        for bad in ("https://*.pages.dev", "https://*.github.io", "https://*.*.aifreedomtrust.pages.dev",
                    "http://*.aifreedomtrust.pages.dev", "https://*.aifreedomtrust.pages.dev:443", "*"):
            with self.assertRaises(ValueError):
                gateway.OriginPattern(bad)

    def test_preview_pattern_is_off_by_default(self):
        st = self._gw(allowed_origins=["https://aifreedomtrust.com"])
        resp, body = self._req(st, "GET", "/aetherion/v1/status", origin="https://abc123.aifreedomtrust.pages.dev")
        self.assertEqual((resp.status, body["code"]), (403, "origin_not_allowed"))
        self.assertIsNone(resp.getheader("Access-Control-Allow-Origin"))

    def test_explicit_preview_pattern(self):
        st = self._gw(allowed_origins=["https://aifreedomtrust.com"],
                      allowed_origin_patterns=["https://*.aifreedomtrust.pages.dev"])
        good = "https://feat-desktop.aifreedomtrust.pages.dev"
        resp, body = self._req(st, "GET", "/aetherion/v1/status", origin=good)
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.getheader("Access-Control-Allow-Origin"), good)
        self.assertEqual(resp.getheader("Vary"), "Origin")
        for bad in ("https://a.b.aifreedomtrust.pages.dev", "https://x.aifreedomtrust.pages.dev.evil.example",
                    "http://x.aifreedomtrust.pages.dev", "https://other.pages.dev"):
            with self.subTest(bad):
                resp, body = self._req(st, "GET", "/aetherion/v1/status", origin=bad)
                self.assertEqual(resp.status, 403)
        # pairing from a preview origin yields a session bound to exactly that origin
        resp, start = self._req(st, "POST", "/aetherion/v1/pair/start", origin=good, body={})
        code = self.announced.split("Code: ")[1].split()[0]
        resp, done = self._req(st, "POST", "/aetherion/v1/pair/complete", origin=good,
                               body={"pairing_id": start["pairing_id"], "code": code})
        self.assertEqual(resp.status, 200)
        self.assertTrue(st.authorized(done["token"], good))
        self.assertFalse(st.authorized(done["token"], "https://other.aifreedomtrust.pages.dev"))

    def test_error_codes_are_stable(self):
        st = self._gw(allowed_origins=["https://aifreedomtrust.com"])
        o = "https://aifreedomtrust.com"
        cases = [
            (("GET", "/v1/models", o, None, None), 401, "unauthorized"),
            (("GET", "/v1/models", o, None, "owner"), 503, "runtime_offline"),
            (("GET", "/nope", o, None, "owner"), 404, "not_found"),
            (("POST", "/aetherion/v1/pair/start", None, {}, None), 400, "origin_required"),
            (("POST", "/aetherion/v1/pair/complete", o, {"pairing_id": "x", "code": "123456"}, None), 403, "pairing_failed"),
            (("DELETE", "/aetherion/v1/pair", o, None, "nope"), 401, "unauthorized"),
        ]
        for (method, path, origin, body, token), status, code in cases:
            with self.subTest(path=path, status=status):
                resp, payload = self._req(st, method, path, origin=origin, body=body, token=token)
                self.assertEqual((resp.status, payload["code"]), (status, code))
        st.upstream_port = 9  # nothing listens on the discard port
        resp, payload = self._req(st, "POST", "/v1/chat/completions", origin=o,
                                  body={"messages": [], "max_tokens": "9"}, token="owner")
        self.assertEqual((resp.status, payload["code"]), (400, "invalid_generation_options"))
        conn = http.client.HTTPConnection("127.0.0.1", st.port, timeout=5)
        conn.request("GET", "/aetherion/v1/status", headers={"Host": "evil.example"})
        resp = conn.getresponse()
        self.assertEqual((resp.status, json.loads(resp.read())["code"]), (421, "host_not_allowed"))


if __name__ == "__main__":
    unittest.main()
