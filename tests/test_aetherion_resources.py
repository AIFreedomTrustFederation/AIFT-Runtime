"""Adaptive Resource Manager, idle unload, transactional switching, origin parsing, reserved ports."""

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

from aetherion_bootstrap import cli, gateway, hardware, install, manifest, resources  # noqa: E402

CATALOG = ROOT / "runtime" / "bootstrap" / "manifests" / "aetherion-models.v1.json"
NORMAL = {"thermal": {"level": "normal"}, "battery": {"level": "ok"}}


def hw(total, avail, profile, disk=100000, arch="arm64", cpus=8):
    return {"memory": {"total_mib": total, "available_mib": avail}, "disk_free_mib": disk, "arch": arch,
            "profile": profile, "cpu_count": cpus}


class SensorTests(unittest.TestCase):
    def fake_root(self, zones=(), battery=None):
        root = Path(tempfile.mkdtemp())
        for i, (kind, milli) in enumerate(zones):
            z = root / f"sys/class/thermal/thermal_zone{i}"
            z.mkdir(parents=True)
            (z / "type").write_text(kind)
            (z / "temp").write_text(str(milli))
        if battery:
            b = root / "sys/class/power_supply/battery"
            b.mkdir(parents=True)
            (b / "type").write_text("Battery\n")
            (b / "capacity").write_text(f"{battery[0]}\n")
            (b / "status").write_text(f"{battery[1]}\n")
            ac = root / "sys/class/power_supply/ac"
            ac.mkdir(parents=True)
            (ac / "type").write_text("Mains\n")
        return root

    def test_unknown_when_os_exposes_nothing(self):
        root = Path(tempfile.mkdtemp())
        self.assertEqual(resources.thermal_state(root)["level"], "unknown")
        self.assertEqual(resources.battery_state(root)["level"], "unknown")
        self.assertEqual(resources.effective_profile("standard", resources.sense(root, use_termux=False)),
                         ("standard", []))

    def test_thermal_levels_and_bogus_zones(self):
        self.assertEqual(resources.thermal_state(self.fake_root([("cpu", 45000), ("x", -273000), ("y", 999000)]))["level"], "normal")
        self.assertEqual(resources.thermal_state(self.fake_root([("cpu", 45000), ("soc", 78000)]))["max_c"], 78.0)
        self.assertEqual(resources.thermal_state(self.fake_root([("cpu", 78000)]))["level"], "hot")
        self.assertEqual(resources.thermal_state(self.fake_root([("cpu", 91000)]))["level"], "critical")

    def test_battery_levels(self):
        lvl = lambda pct, st: resources.battery_state(self.fake_root(battery=(pct, st)))["level"]
        self.assertEqual(lvl(80, "Discharging"), "ok")
        self.assertEqual(lvl(25, "Discharging"), "low")
        self.assertEqual(lvl(10, "Discharging"), "critical")
        self.assertEqual(lvl(10, "Charging"), "ok")

    def test_termux_fallback(self):
        termux = {"percentage": 12, "status": "DISCHARGING", "temperature": 41.5}
        root = Path(tempfile.mkdtemp())
        self.assertEqual(resources.battery_state(root, termux)["source"], "termux-battery-status")
        self.assertEqual(resources.battery_state(root, termux)["level"], "critical")
        self.assertEqual(resources.thermal_state(root, termux)["max_c"], 41.5)

        class Done:
            stdout = json.dumps(termux)
        calls = []
        orig = resources.shutil.which
        resources.shutil.which = lambda name: "/usr/bin/" + name
        try:
            out = resources.sense(root, run=lambda *a, **k: calls.append(a) or Done(), use_termux=True)
        finally:
            resources.shutil.which = orig
        self.assertEqual(out["battery"]["level"], "critical")
        self.assertTrue(calls)

    def test_policy(self):
        hot = {"thermal": {"level": "hot"}, "battery": {"level": "ok"}}
        self.assertEqual(resources.effective_profile("standard", hot)[0], "mobile")
        both = {"thermal": {"level": "hot"}, "battery": {"level": "low"}}
        self.assertEqual(resources.effective_profile("standard", both)[0], "lightweight")
        self.assertEqual(resources.effective_profile("workstation", {"thermal": {"level": "critical"}})[0], "lightweight")
        self.assertEqual(resources.effective_profile("mobile", {"battery": {"level": "critical"}})[0], "lightweight")
        self.assertEqual(resources.threads_for(8, hot), 4)
        self.assertEqual(resources.threads_for(8, {"thermal": {"level": "critical"}}), 2)
        self.assertIsNone(resources.threads_for(8, NORMAL))


class EstimateTests(unittest.TestCase):
    def setUp(self):
        self.doc = manifest.load(CATALOG)
        self.m = {m["id"]: m for m in self.doc["models"]}

    def test_kv_cache_scales_with_context(self):
        olmo = self.m["olmo-2-0425-1b-instruct-q4km"]
        self.assertEqual(round(resources.kv_mib(olmo, 4096)), 512)   # 16 layers x 16 kv heads x 128 x 2 x f16
        self.assertEqual(round(resources.kv_mib(self.m["qwen2.5-1.5b-instruct-q4km"], 2048)), 56)
        self.assertEqual(round(resources.kv_mib({"size": 1}, 1024)), 128)  # unknown model -> pessimistic

    def test_overhead_basis_preference(self):
        q = self.m["qwen2.5-1.5b-instruct-q4km"]
        self.assertEqual(resources.estimate(q, 2048)["overhead_basis"], "catalog-evidence")
        self.assertEqual(resources.estimate(q, 2048, 500)["overhead_basis"], "measured-on-device")
        self.assertEqual(resources.estimate(q, 2048, 500)["overhead_mib"], 550)
        bare = {k: v for k, v in q.items() if k != "resources"}
        self.assertEqual(resources.estimate(bare, 2048)["overhead_basis"], "conservative-formula")

    def test_estimates_cover_measured_peaks(self):
        # MODEL-EVALUATION.md peak RSS at ctx 2048 on linux-x64: the admission estimate must not be below it.
        peaks = {"qwen2.5-0.5b-instruct-q4km": 597, "olmo-2-0425-1b-instruct-q4km": 1758,
                 "qwen2.5-1.5b-instruct-q4km": 1806, "qwen2.5-3b-instruct-q4km-research": 3437,
                 "olmo-3-7b-instruct-q4km": 8569}
        for mid, peak in peaks.items():
            with self.subTest(mid):
                self.assertGreaterEqual(resources.estimate(self.m[mid], 2048)["required_mib"], peak)

    def test_measured_overhead_roundtrip(self):
        q = self.m["qwen2.5-1.5b-instruct-q4km"]
        self.assertEqual(resources.measured_overhead(1806, q, 2048), 684)


class ChooseTests(unittest.TestCase):
    def setUp(self):
        self.doc = manifest.load(CATALOG)

    def choose(self, h, **kw):
        kw.setdefault("sensors", NORMAL)
        return resources.choose(self.doc, h, kw.pop("edition", "community"), **kw)

    def test_defaults_table_is_the_starting_point(self):
        d = self.choose(hw(16000, 12000, "standard"))
        self.assertEqual((d["selection"], d["model"]["id"]), ("catalog-default", "qwen2.5-1.5b-instruct-q4km"))
        self.assertEqual(self.choose(hw(6000, 4000, "mobile"))["model"]["id"], "olmo-2-0425-1b-instruct-q4km")
        self.assertEqual(self.choose(hw(3000, 2000, "lightweight"))["model"]["id"], "qwen2.5-0.5b-instruct-q4km")

    def test_admits_on_available_not_total_memory(self):
        # The owner's phone: 5628 MiB total ("mobile") but ~1358-1667 MiB available.
        d = self.choose(hw(5628, 1358, "mobile"))
        self.assertEqual(d["model"]["id"], "qwen2.5-0.5b-instruct-q4km")
        self.assertEqual(d["rejected"][0]["id"], "olmo-2-0425-1b-instruct-q4km")
        self.assertIn("available 1358 MiB", d["rejected"][0]["reason"])
        self.assertIsNone(self.choose(hw(5628, 300, "mobile"))["model"])

    def test_context_requirement(self):
        olmo_ctx = self.choose(hw(6000, 2300, "mobile"))
        self.assertEqual(olmo_ctx["model"]["id"], "olmo-2-0425-1b-instruct-q4km")
        self.assertLess(olmo_ctx["estimate"]["ctx_size"], 4096)  # context reduced before stepping down
        d = self.choose(hw(6000, 2300, "mobile"), requested_ctx=4096)
        self.assertEqual(d["model"]["id"], "qwen2.5-0.5b-instruct-q4km")  # required ctx is honoured, not shrunk
        d = self.choose(hw(16000, 12000, "standard"), model_id="olmo-2-0425-1b-instruct-q4km", requested_ctx=8192)
        self.assertIsNone(d["model"])
        self.assertIn("exceeds the model maximum", d["rejected"][0]["reason"])

    def test_unknown_available_memory_fails_closed(self):
        self.assertIsNone(self.choose(hw(16000, None, "standard"))["model"])

    def test_thermal_and_battery_step_down(self):
        hot = {"thermal": {"level": "hot"}, "battery": {"level": "ok"}}
        d = self.choose(hw(16000, 12000, "standard"), sensors=hot)
        self.assertEqual((d["effective_profile"], d["model"]["id"]), ("mobile", "olmo-2-0425-1b-instruct-q4km"))
        self.assertEqual(d["threads"], 4)
        crit = {"thermal": {"level": "normal"}, "battery": {"level": "critical"}}
        self.assertEqual(self.choose(hw(16000, 12000, "standard"), sensors=crit)["model"]["id"], "qwen2.5-0.5b-instruct-q4km")

    def test_explicit_model_never_bypasses_checks(self):
        cases = {
            "olmo-3-7b-instruct-q4km": hw(64000, 60000, "workstation"),            # not release-eligible
            "qwen2.5-3b-instruct-q4km-research": hw(16000, 12000, "standard"),    # wrong edition
            "qwen2.5-1.5b-instruct-q4km": hw(16000, 900, "standard"),             # not enough available RAM
            "olmo-2-0425-1b-instruct-q4km": hw(16000, 12000, "standard", disk=100),  # disk
            "no-such-model": hw(16000, 12000, "standard"),
        }
        for mid, h in cases.items():
            with self.subTest(mid):
                d = self.choose(h, model_id=mid)
                self.assertIsNone(d["model"])
                self.assertEqual(d["rejected"][0]["id"], mid)
        hot = {"thermal": {"level": "critical"}, "battery": {"level": "ok"}}
        self.assertIsNone(self.choose(hw(16000, 12000, "standard"), model_id="qwen2.5-1.5b-instruct-q4km", sensors=hot)["model"])
        ok = self.choose(hw(16000, 12000, "standard"), model_id="qwen2.5-0.5b-instruct-q4km")
        self.assertEqual(ok["model"]["id"], "qwen2.5-0.5b-instruct-q4km")

    def test_research_needs_its_edition(self):
        d = self.choose(hw(16000, 12000, "standard"), edition="research")
        self.assertEqual(d["model"]["id"], "qwen2.5-3b-instruct-q4km-research")

    def test_android_plan_respects_both_admission_gates(self):
        d = self.choose(dict(hw(5628, 1667, "mobile"), os="android"))
        self.assertEqual(d["model"]["id"], "qwen2.5-0.5b-instruct-q4km")
        self.assertFalse(d["launch_admissible_now"])

    def test_invalid_memory_fails_closed(self):
        self.assertIsNone(self.choose(hw(5628, 6000, "mobile"))["model"])
        self.assertIsNone(self.choose(hw(5628, True, "mobile"))["model"])

    def test_admission_at_start(self):
        q = next(m for m in self.doc["models"] if m["id"] == "qwen2.5-1.5b-instruct-q4km")
        slot = {"model_size": q["size"], "model_sha256": q["sha256"], "ctx_size": 2048, "resources": q["resources"]}
        self.assertTrue(resources.admit(slot, hw(16000, 8000, "standard"), {})[0])
        ok, reason, _ = resources.admit(slot, hw(5628, 1667, "mobile"), {})
        self.assertFalse(ok)
        self.assertIn("insufficient memory headroom", reason)
        self.assertFalse(resources.admit(slot, hw(16000, None, "standard"), {})[0])


class CombinedLaunchGateTests(unittest.TestCase):
    """The :19 engine's conservative launch policy and the resource estimate are BOTH enforced."""

    def setUp(self):
        self.doc = manifest.load(str(CATALOG))
        self.q05 = next(m for m in self.doc["models"] if m["id"] == "qwen2.5-0.5b-instruct-q4km")

    def test_android_stages_without_launch_when_memory_is_short(self):
        android = dict(hw(5628, 300, "mobile"), os="android")
        d = resources.choose(self.doc, android, "community", sensors=NORMAL)
        self.assertEqual(d["model"]["id"], "qwen2.5-0.5b-instruct-q4km")
        self.assertFalse(d["launch_admissible_now"])
        self.assertTrue(any("staged only" in n for n in d["notes"]))
        self.assertIsNone(resources.choose(self.doc, hw(5628, 300, "mobile"), "community", sensors=NORMAL)["model"])
        named = resources.choose(self.doc, android, "community", model_id="olmo-3-7b-instruct-q4km", sensors=NORMAL)
        self.assertIsNone(named["model"])  # staging never relaxes licence/eligibility checks

    def test_start_refuses_below_policy_floor_even_if_estimate_fits(self):
        home = Path(tempfile.mkdtemp())
        layout = install.Layout(home)
        layout.ensure()
        model = home / "m.gguf"
        model.write_bytes(b"GGUF" + b"\0" * 60)
        cur = {"model_path": str(model), "model_size": model.stat().st_size,
               "model_sha256": hashlib.sha256(model.read_bytes()).hexdigest(), "ctx_size": 4096,
               "min_ram_mib": 1024, "resources": self.q05["resources"], "runtime_bin": "/bin/false",
               "runtime_binary_sha256": hashlib.sha256(Path("/bin/false").read_bytes()).hexdigest()}
        args = cli.build_parser().parse_args(["start"])
        orig_detect, orig_start = hardware.detect, cli.service.start
        started = []
        try:
            cli.service.start = lambda *a, **k: started.append(k) or {"ready": True}
            for avail, allowed in ((1667, False), (2048, True)):
                hardware.detect = lambda _h, a=avail: dict(hw(5628, a, "mobile"), os="android")
                res = cli._start_upstream(args, layout, cur)
                self.assertEqual(bool(res.get("ready")), allowed, res)
                self.assertEqual(res["launch_admission"]["required_mib"], 2048)
        finally:
            hardware.detect, cli.service.start = orig_detect, orig_start
        self.assertEqual(len(started), 1)
        self.assertEqual(started[0]["ctx_size"], 512)   # Android context cap for initial acceptance
        self.assertLessEqual(started[0]["threads"], 2)

    def test_start_requires_recorded_runtime_digest_before_launch(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            layout = install.Layout(home)
            layout.ensure()
            model = home / "m.gguf"
            model.write_bytes(b"GGUF" + b"\0" * 60)
            binary = home / "runtime-test-data"
            binary.write_bytes(b"not executable code; only a byte integrity fixture")
            binary.chmod(0o700)
            digest = hashlib.sha256(binary.read_bytes()).hexdigest()
            cur = {"model_path": str(model), "model_size": model.stat().st_size,
                   "model_sha256": hashlib.sha256(model.read_bytes()).hexdigest(),
                   "ctx_size": 4096, "min_ram_mib": 1024, "resources": self.q05["resources"],
                   "runtime_bin": str(binary)}
            args = cli.build_parser().parse_args(["start"])
            android = dict(hw(5628, 2048, "mobile"), os="android")

            with patch.object(hardware, "detect", return_value=android), \
                    patch.object(cli.service, "start", return_value={"ready": True}) as start:
                for unverified, reason in ((cur, "digest not recorded"),
                                           (dict(cur, runtime_binary_sha256="0" * 64), "do not match")):
                    with self.subTest(reason=reason):
                        result = cli._start_upstream(args, layout, unverified)
                        self.assertFalse(result["ready"], result)
                        self.assertFalse(result["runtime_verified"], result)
                        self.assertIn(reason, result["reason"])
                        start.assert_not_called()
                result = cli._start_upstream(args, layout, dict(cur, runtime_binary_sha256=digest))
                self.assertTrue(result["ready"], result)
                self.assertTrue(result["runtime_verified"], result)
                start.assert_called_once()
                self.assertEqual(start.call_args.args[0], binary)


class FakeRuntime:
    def __init__(self, ok=True):
        self.loaded, self.ok, self.loads, self.unloads = True, ok, 0, 0

    def load(self):
        self.loads += 1
        if not self.ok:
            return {"ready": False, "reason": "insufficient memory headroom: need 2000 MiB"}
        self.loaded = True
        return {"ready": True, "tps": 10.0, "acceptance": {"model_verified": True, "self_test_passed": True,
                                                            "edition": "community"}}

    def unload(self):
        self.unloads += 1
        self.loaded = False


class IdleUnloadTests(unittest.TestCase):
    def state(self, rt):
        return gateway.GatewayState(port=0, upstream_port=None, upstream_key="k", owner_token="o",
                                    allowed_origins=["https://aifreedomtrust.com"], runtime=rt, idle_unload_seconds=60,
                                    acceptance={"model_verified": True, "self_test_passed": True})

    def test_unload_only_when_idle_and_not_in_flight(self):
        rt = FakeRuntime()
        st = self.state(rt)
        now = st.last_activity
        self.assertFalse(st.maybe_unload(now + 30))
        st.runtime_acquire()
        self.assertFalse(st.maybe_unload(now + 3600))  # a request is in flight
        st.runtime_release()
        self.assertTrue(st.maybe_unload(st.last_activity + 61))
        self.assertTrue(st.idle)
        self.assertEqual(st.runtime_acquire(), (True, "ok"))  # reload on demand
        self.assertEqual(rt.loads, 1)
        self.assertFalse(st.idle)

    def test_pressure_requires_consecutive_samples_and_no_inflight(self):
        p = resources.IdlePressure()
        low = {"total_mib": 5628, "available_mib": 200}
        self.assertFalse(p.observe(low))
        self.assertFalse(p.observe(low))
        self.assertFalse(p.observe({"total_mib": 5628, "available_mib": None}))
        self.assertFalse(p.observe(low))
        self.assertFalse(p.observe(low))
        self.assertTrue(p.observe(low))
        rt = FakeRuntime()
        st = self.state(rt)
        st.runtime_acquire()
        self.assertFalse(st.maybe_unload(pressure=True))
        st.runtime_release()
        self.assertTrue(st.maybe_unload(pressure=True))
        self.assertEqual(rt.unloads, 1)
        self.assertFalse(p.observe({"total_mib": 5628, "available_mib": 400}))

    def test_failed_reload_reports_reason(self):
        rt = FakeRuntime(ok=False)
        st = self.state(rt)
        st.maybe_unload(st.last_activity + 61)
        ok, reason = st.runtime_acquire()
        self.assertFalse(ok)
        self.assertIn("headroom", reason)

    def test_status_reports_idle(self):
        rt = FakeRuntime()
        st = self.state(rt)
        st.maybe_unload(st.last_activity + 61)
        srv = gateway.serve(st)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", st.port, timeout=5)
            conn.request("GET", "/aetherion/v1/status", headers={"Host": f"127.0.0.1:{st.port}"})
            self.assertEqual(json.loads(conn.getresponse().read())["state"], "idle")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_disabled_by_default(self):
        st = gateway.GatewayState(port=0, upstream_port=None, upstream_key="k", owner_token="o",
                                  allowed_origins=["https://aifreedomtrust.com"])
        self.assertFalse(st.maybe_unload(st.last_activity + 10 ** 6))
        self.assertFalse(st.idle)


class CrashRecoveryTests(unittest.TestCase):
    """A managed llama-server that dies while loaded is detected and reloaded on the next request."""

    class Crashable(FakeRuntime):
        def __init__(self, ok=True):
            super().__init__(ok)
            self.running = True

        def alive(self):
            return self.running

        def load(self):
            res = super().load()
            if res.get("ready"):
                self.running = True
            return res

    def state(self, rt, idle=0):
        return gateway.GatewayState(port=0, upstream_port=None, upstream_key="k", owner_token="o",
                                    allowed_origins=["https://aifreedomtrust.com"], runtime=rt,
                                    idle_unload_seconds=idle, announce=lambda _m: None,
                                    acceptance={"model_verified": True, "self_test_passed": True})

    def test_no_crash_while_alive(self):
        rt = self.Crashable()
        st = self.state(rt)
        self.assertFalse(st.detect_crash())
        self.assertEqual((st.crashes, rt.unloads), (0, 0))

    def test_crash_is_recorded_cleaned_and_reloaded_on_next_request(self):
        rt = self.Crashable()
        st = self.state(rt)  # idle unload disabled: recovery must still work
        rt.running = False
        self.assertTrue(st.detect_crash())
        self.assertTrue(st.idle)
        self.assertEqual((st.crashes, rt.unloads), (1, 1))
        self.assertFalse(st.detect_crash(), "one crash is counted once")
        ok, _ = st.runtime_acquire()
        self.assertTrue(ok)
        self.assertEqual(rt.loads, 1)
        self.assertFalse(st.idle)
        st.runtime_release()

    def test_acquire_detects_crash_itself(self):
        rt = self.Crashable()
        st = self.state(rt)
        rt.running = False
        ok, _ = st.runtime_acquire()
        self.assertTrue(ok)
        self.assertEqual((st.crashes, rt.loads), (1, 1))
        st.runtime_release()

    def test_failed_recovery_reload_is_reported_not_hidden(self):
        rt = self.Crashable(ok=False)
        st = self.state(rt)
        rt.running = False
        ok, reason = st.runtime_acquire()
        self.assertFalse(ok)
        self.assertIn("headroom", reason)
        self.assertTrue(st.idle)

    def test_runtime_without_alive_probe_is_never_declared_crashed(self):
        rt = FakeRuntime()
        st = self.state(rt)
        self.assertFalse(st.detect_crash())

    def test_status_reports_idle_and_crash_count_after_crash(self):
        rt = self.Crashable()
        st = self.state(rt)
        srv = gateway.serve(st)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            rt.running = False
            conn = http.client.HTTPConnection("127.0.0.1", st.port, timeout=5)
            conn.request("GET", "/aetherion/v1/status", headers={"Host": f"127.0.0.1:{st.port}"})
            body = json.loads(conn.getresponse().read())
            self.assertEqual((body["state"], body["recovered_crashes"]), ("idle", 1))
        finally:
            srv.shutdown()
            srv.server_close()


class OwnedProcessTests(unittest.TestCase):
    def test_alive_only_for_recorded_running_binary(self):
        import shutil
        import subprocess
        import tempfile
        from aetherion_bootstrap import service
        sleep = shutil.which("sleep")
        with tempfile.TemporaryDirectory() as d:
            pid_file = Path(d) / "llama-server.pid"
            self.assertFalse(service.owned_process_alive(pid_file), "no pid file")
            proc = subprocess.Popen([sleep, "30"])
            try:
                pid_file.write_text(json.dumps({"pid": proc.pid, "binary": sleep}))
                self.assertTrue(service.owned_process_alive(pid_file))
                pid_file.write_text(json.dumps({"pid": proc.pid, "binary": "/nonexistent/llama-server"}))
                self.assertFalse(service.owned_process_alive(pid_file), "a PID running another binary is not ours")
                pid_file.write_text(json.dumps({"pid": proc.pid, "binary": sleep}))
            finally:
                proc.kill()
                proc.wait()
            self.assertFalse(service.owned_process_alive(pid_file), "exited process")


class DeferredStartupTests(unittest.TestCase):
    REFUSED = {"ready": False, "reason": "insufficient_available_memory", "model_verified": True,
               "launch_admission": {"allowed": False, "reason": "insufficient_available_memory",
                                    "available_mib": 1400, "required_mib": 2048}}

    class Clock:
        def __init__(self):
            self.t, self.sleeps = 0.0, []

        def now(self):
            return self.t

        def sleep(self, d):
            self.sleeps.append(d)
            self.t += d

    def test_schedule_is_fibonacci_then_capped(self):
        it = resources.readiness_delays()
        self.assertEqual([next(it) for _ in range(9)], [5, 8, 13, 21, 34, 55, 60, 60, 60])

    def test_only_memory_refusals_are_retryable(self):
        self.assertTrue(resources.is_resource_refusal(self.REFUSED))
        self.assertTrue(resources.is_resource_refusal({"ready": False, "model_verified": True,
                                                       "reason": "insufficient memory headroom: need ~900 MiB"}))
        self.assertFalse(resources.is_resource_refusal({"ready": False, "model_verified": False,
                                                        "reason": "installed model bytes do not match the recorded SHA-256"}))
        self.assertFalse(resources.is_resource_refusal({"ready": False, "reason": "server exited with code 1"}))
        self.assertFalse(resources.is_resource_refusal({"ready": False, "model_verified": True, "reason": "x",
                                                        "launch_admission": {"allowed": False,
                                                                             "reason": "invalid_model_resource_metadata"}}))

    def test_waits_and_starts_once_memory_is_free(self):
        clock = self.Clock()
        seq = [self.REFUSED, self.REFUSED, {"ready": True, "pid": 1}]
        events = []
        res = resources.wait_until_admitted(lambda: seq.pop(0), 600, sleep=clock.sleep, clock=clock.now,
                                            on_wait=lambda r, d, n: events.append((d, n)))
        self.assertTrue(res["ready"])
        self.assertEqual(clock.sleeps, [5, 8])
        self.assertEqual(events, [(5, 1), (8, 2)])
        self.assertEqual(res["attempts"], 3)

    def test_gives_up_at_the_deadline_without_overshooting(self):
        clock = self.Clock()
        calls = []
        res = resources.wait_until_admitted(lambda: calls.append(1) or self.REFUSED, 30, sleep=clock.sleep, clock=clock.now)
        self.assertFalse(res["ready"])
        self.assertEqual(res["gave_up"], "deadline")
        self.assertEqual(clock.sleeps, [5, 8, 13, 4], "bounded by the remaining time")
        self.assertLessEqual(clock.t, 30)
        self.assertEqual(len(calls), 5)

    def test_integrity_failure_is_not_retried(self):
        clock = self.Clock()
        bad = {"ready": False, "model_verified": False, "reason": "installed model bytes do not match the recorded SHA-256"}
        res = resources.wait_until_admitted(lambda: bad, 600, sleep=clock.sleep, clock=clock.now)
        self.assertEqual(clock.sleeps, [])
        self.assertFalse(res["ready"])

    def test_serve_without_wait_fails_at_once(self):
        args = cli.build_parser().parse_args(["serve"])
        self.assertEqual(args.wait_for_resources, 0)
        args = cli.build_parser().parse_args(["serve", "--wait-for-resources", "15"])
        self.assertEqual(args.wait_for_resources, 15.0)


class TransactionalSwitchTests(unittest.TestCase):
    def setUp(self):
        self.target = hardware.detect()["target"]
        if not manifest.TARGET_RE.match(self.target):
            self.skipTest("unsupported host")
        self.tmp = Path(tempfile.mkdtemp())
        rt = self.tmp / "rt.tar.gz"
        with tarfile.open(rt, "w:gz") as tar:
            data = b"#!/bin/sh\nexit 3\n"  # a runtime that never becomes ready
            info = tarfile.TarInfo("rt/bin/llama-server")
            info.size, info.mode = len(data), 0o755
            tar.addfile(info, io.BytesIO(data))
        lic = self.tmp / "LICENSE"
        lic.write_text("Apache License 2.0 (test copy)\n")
        sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
        models = []
        for name in ("a", "b"):
            g = self.tmp / f"{name}.gguf"
            g.write_bytes(b"GGUF" + name.encode() * 64)
            rec = {"schema": "aift.aetherion.model-record.v1", "edition": "community",
                   "origin": {"repo": "Org/M", "revision": "c" * 40, "file": g.name},
                   "sha256": sha(g), "size": g.stat().st_size,
                   "license": {"id": "Apache-2.0", "url": "https://example.org/L", "text_url": lic.as_uri(),
                               "text_sha256": sha(lic), "text_size": lic.stat().st_size},
                   "permitted_purposes": ["commercial", "research", "evaluation", "education", "personal"],
                   "redistribution_allowed": True, "attribution": {"notice_required": False},
                   "training_provenance": {"base_model": "Org/M", "developer": "Org"}, "modifications": [],
                   "release_eligible": True}
            models.append({"id": f"model-{name}", "name": name, "base_model": "Org/M", "format": "gguf",
                           "quantization": "Q4_K_M", "profile": "lightweight", "min_hardware": {"ram_mib": 1, "disk_mib": 1},
                           "urls": [g.as_uri()], "sha256": sha(g), "size": g.stat().st_size,
                           "license": {"id": "Apache-2.0", "redistribution": "allowed"}, "record": rec,
                           "resources": {"kv_bytes_per_token": 1, "context_max": 4096, "overhead_mib": 1}})
        doc = {"schema": "aift.aetherion.release-manifest.v1", "version": "t", "channel": "test",
               "runtimes": [{"target": self.target, "format": "tar.gz", "entrypoint": "rt/bin/llama-server",
                             "urls": [rt.as_uri()], "sha256": sha(rt), "size": rt.stat().st_size,
                             "license": {"id": "MIT", "redistribution": "allowed"}}], "models": models}
        self.manifest = self.tmp / "m.json"
        self.manifest.write_text(json.dumps(doc))
        self.home = self.tmp / "home"

    def run_cli(self, *extra):
        out = io.StringIO()
        from contextlib import redirect_stdout
        with redirect_stdout(out):
            code = cli.main(["--home", str(self.home), "install", "--manifest", str(self.manifest),
                             "--allow-file-urls", *extra])
        return code, out.getvalue()

    def test_failed_verify_leaves_current_untouched(self):
        self.assertEqual(self.run_cli("--model", "model-a")[0], 0)
        before = json.loads((self.home / "state.json").read_text())["current"]
        code, out = self.run_cli("--model", "model-b", "--verify", "--timeout", "5")
        self.assertEqual(code, 7)
        self.assertFalse(json.loads(out)["activated"])
        state = json.loads((self.home / "state.json").read_text())
        self.assertEqual(state["current"]["model_id"], before["model_id"])
        self.assertIsNone(state.get("previous"))
        self.assertFalse((self.home / "run" / "llama-server.pid").exists())  # the service pid file is never touched


class OriginParsingTests(unittest.TestCase):
    def test_canonical_https_only(self):
        good = ["https://aifreedomtrust.com", "https://feat-x.aifreedomtrust.pages.dev", "https://a.example:8443",
                "http://127.0.0.1:5173", "http://localhost:3000"]
        for o in good:
            self.assertEqual(gateway.parse_origin(o), o)
        bad = ["https://A.com", "https://a.com/", "https://u@a.com", "https://a.com?x", "https://a.com#f",
               "https://*.a.com", "http://evil.example", "https://a.com:0", "https://a.com:99999", " https://a.com",
               "https://a.com:", "https://a_b.com", "null", "https://[::1]", "https://a.com:08443", "file:///x",
               "https://bücher.example", "", None, 5]
        for o in bad:
            with self.subTest(o=o), self.assertRaises(ValueError):
                gateway.parse_origin(o)


class ReservedPortTests(unittest.TestCase):
    def test_existing_services_ports_are_never_bound(self):
        home = tempfile.mkdtemp()
        for argv in (["serve", "--gateway-port", "8794"], ["serve", "--upstream-port", "8080"],
                     ["start", "--upstream-port", "8080"], ["serve", "--gateway-port", "8787"],
                     ["install", "--manifest", str(CATALOG), "--verify", "--upstream-port", "8794"]):
            with self.subTest(argv=argv):
                self.assertEqual(cli.main(["--home", home] + argv), 2)
        self.assertEqual(set(cli.RESERVED_PORTS), {8080, 8794, 8787, 8788})
        self.assertNotIn(cli.DEFAULT_GATEWAY_PORT, cli.RESERVED_PORTS)
        self.assertNotIn(cli.DEFAULT_UPSTREAM_PORT, cli.RESERVED_PORTS)


if __name__ == "__main__":
    unittest.main()
