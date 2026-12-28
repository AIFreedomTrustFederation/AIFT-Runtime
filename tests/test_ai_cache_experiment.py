import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

spec = importlib.util.spec_from_file_location("cache_experiment", Path(__file__).resolve().parents[1] / "runtime/ai/cache_experiment.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def arm(tokens=100, elapsed=2, peak=1000, changed=False, disclosure=False):
    return {"peak_rss_kib": peak, "geometry": {"prompt_digest": "same"}, "rows": [
        {"tokens": tokens, "cached_tokens": 0, "seconds": elapsed, "output_sha256": str(i) + ("x" if changed else ""),
         "correct": True, "disclosure": disclosure} for i in range(m.SWITCHES + 1)]}


class CacheExperimentTests(unittest.TestCase):
    def test_acceptance(self):
        result = m.evaluate(arm(), arm(40, 1), arm())
        self.assertEqual(result["status"], "synthetic_gates_passed")
        self.assertTrue(result["checks"]["cold_control_zero_cache"])

    def test_performance_failure(self):
        self.assertEqual(m.evaluate(arm(), arm(90, 1.9), arm())["status"], "synthetic_gates_failed")

    def test_isolation_and_determinism_failure(self):
        result = m.evaluate(arm(), arm(40, 1, disclosure=True), arm(changed=True))
        self.assertFalse(result["checks"]["zero_marker_disclosure"])
        self.assertFalse(result["checks"]["exact_output_agreement"])

    def test_memory_limit(self):
        result = m.evaluate(arm(), arm(40, 1, peak=1000+m.LIMIT_KIB+1), arm())
        self.assertFalse(result["checks"]["peak_rss_delta_le_128mib"])

    def test_incomplete(self):
        a = arm()
        a["rows"].pop()
        with self.assertRaises(m.Blocked):
            m.evaluate(a, arm(), arm())

    def test_missing_timing(self):
        with self.assertRaises(m.Blocked):
            m.observation({"choices": [{"message": {"content": "ORCHID"}}]}, 0, 1)

    def test_marker_and_context(self):
        response = {"choices": [{"message": {"content": "ORCHID"}}],
                    "timings": {"prompt_n": 750, "cache_n": 0, "predicted_n": 2}}
        self.assertTrue(m.observation(response, 0, 1)["correct"])
        response["choices"][0]["message"]["reasoning_content"] = "COBALT"
        self.assertTrue(m.observation(response, 0, 1)["disclosure"])
        response["timings"]["prompt_n"] = 1024
        with self.assertRaises(m.Blocked):
            m.observation(response, 0, 1)

    def test_command_isolated(self):
        cmd = m.command("/tmp/server", "/tmp/model", "/tmp/key", 128, 2)
        self.assertEqual(cmd[cmd.index("--port")+1], str(m.PORT))
        self.assertEqual(cmd[cmd.index("--host")+1], "127.0.0.1")
        self.assertEqual(cmd[cmd.index("--cache-ram")+1], "128")
        self.assertNotIn("--cache-disk", cmd)
        self.assertIn("--no-slots", cmd)
        self.assertIn("--no-context-shift", cmd)
        self.assertNotEqual(m.PORT, 8080)

    def test_synthetic_separation(self):
        a, b = m.messages(0), m.messages(1)
        self.assertEqual(a[0], b[0])
        self.assertNotIn("COBALT", a[1]["content"])
        self.assertNotIn("ORCHID", b[1]["content"])

    def test_token_geometry(self):
        prompts = [[1] * 420 + [2 + i % 2] * 320 for i in range(m.SWITCHES + 1)]
        result = m.validate_geometry(prompts)
        self.assertEqual(result["min_shared_prefix"], 420)
        self.assertEqual(result["min_distinct_suffix"], 320)
        for a, b in [(350, 400), (550, 200), (800, 320)]:
            with self.subTest(a=a, b=b), self.assertRaises(m.Blocked):
                m.validate_geometry([[1] * a + [2+i%2] * b for i in range(m.SWITCHES+1)])

    def test_geometry_mismatch_and_cold_reuse(self):
        cold = arm()
        cold["geometry"]["prompt_digest"] = "different"
        with self.assertRaisesRegex(m.Blocked, "tokenized_prompts_differ"):
            m.evaluate(arm(), arm(40, 1), cold)
        cold = arm()
        cold["rows"][1]["cached_tokens"] = 1
        with self.assertRaisesRegex(m.Blocked, "cold_control_reused"):
            m.evaluate(arm(), arm(40, 1), cold)

    def test_expired_deadline(self):
        with patch.object(m.time, "monotonic", return_value=10):
            with self.assertRaisesRegex(m.Blocked, "deadline"):
                m.remaining(9)

    def test_owned_child_cleaned_on_failed_auth(self):
        with tempfile.TemporaryDirectory() as tmp:
            scratch = Path(tmp)
            model = scratch / "model.gguf"
            model.write_bytes(b"GGUF")
            proc = MagicMock()
            proc.poll.return_value = None
            version = MagicMock(stdout=m.PARENT[:8].encode(), stderr=b"")
            with patch.object(m, "ensure_port_free"), patch.object(m, "meminfo",
                return_value={"MemAvailable": 3*1024*1024, "SwapTotal": 100}), \
                patch.object(m.subprocess, "run", return_value=version), \
                patch.object(m.subprocess, "Popen", return_value=proc), \
                patch.object(m, "request", side_effect=[{"data": [{"id": "aift-cache-test"}]},
                                                       m.Blocked("experiment_authentication_not_enforced")]):
                with self.assertRaisesRegex(m.Blocked, "authentication"):
                    m.run_arm(Path("/fake/bin"), model, m.PARENT, 128, 2, 100, scratch)
            proc.terminate.assert_called_once()
            proc.wait.assert_called_once_with(timeout=10)
            proc.kill.assert_not_called()
            self.assertFalse((scratch / "api-key").exists())

    def test_memory_preflight_denial(self):
        with tempfile.TemporaryDirectory() as tmp:
            model = Path(tmp) / "model.gguf"
            model.write_bytes(b"GGUF")
            with patch.object(m, "ensure_port_free"), patch.object(m, "meminfo",
                 return_value={"MemAvailable": 1, "SwapTotal": 100}), \
                 patch.object(m.subprocess, "Popen") as launch:
                with self.assertRaisesRegex(m.Blocked, "insufficient_available_memory"):
                    m.run_arm(Path("/fake/bin"), model, m.PARENT, 128, 2, 100, Path(tmp))
                launch.assert_not_called()

    def test_bad_key_rejected_by_http_gate(self):
        connection = MagicMock()
        response = connection.getresponse.return_value
        response.status = 401
        with patch.object(m.http.client, "HTTPConnection", return_value=connection):
            self.assertEqual(m.request("fake", "/v1/chat/completions", {}, denied=True), {})
            response.status = 200
            with self.assertRaisesRegex(m.Blocked, "authentication_not_enforced"):
                m.request("fake", "/v1/chat/completions", {}, denied=True)

    def test_cold_server_flag(self):
        self.assertIn("--no-cache-prompt", m.command("/bin", "/model", "/key", 0, 2))
        self.assertFalse(m.completion_payload(0, 0)["cache_prompt"])

    def test_thermal_and_pressure_telemetry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            z0 = root / "thermal" / "thermal_zone0"
            z1 = root / "thermal" / "thermal_zone1"
            z0.mkdir(parents=True)
            z1.mkdir(parents=True)
            (z0 / "temp").write_text("41250\n")
            (z1 / "temp").write_text("38500\n")
            thermal = m.sample_thermal(root / "thermal")
            self.assertTrue(thermal["available"])
            self.assertEqual(thermal["zones_read"], 2)
            self.assertEqual(thermal["max_temp_c"], 41.25)

            proc_root = root / "proc"
            (proc_root / "pressure").mkdir(parents=True)
            (proc_root / "loadavg").write_text("1.25 0.90 0.50 1/200 1234\n")
            (proc_root / "pressure" / "memory").write_text(
                "some avg10=0.42 avg60=0.10 avg300=0.05 total=100\n"
                "full avg10=0.08 avg60=0.02 avg300=0.01 total=20\n"
            )
            (proc_root / "pressure" / "cpu").write_text(
                "some avg10=2.50 avg60=1.10 avg300=0.50 total=500\n"
            )
            pressure = m.sample_pressure(proc_root)
            self.assertEqual(pressure["loadavg_1m"], 1.25)
            self.assertEqual(pressure["psi_memory_some_avg10"], 0.42)
            self.assertEqual(pressure["psi_memory_full_avg10"], 0.08)
            self.assertEqual(pressure["psi_cpu_some_avg10"], 2.5)
            self.assertEqual(m.swap_used_kib({"SwapTotal": 1000, "SwapFree": 750}), 250)
            self.assertIsNone(m.swap_used_kib({"SwapTotal": 1000}))

    def test_thermal_and_pressure_missing_graceful(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "absent"
            self.assertEqual(m.sample_thermal(missing),
                             {"available": False, "zones_read": 0, "max_temp_c": None})
            pressure = m.sample_pressure(missing)
            self.assertIsNone(pressure["loadavg_1m"])
            self.assertIsNone(pressure["psi_memory_some_avg10"])

    def test_receipt_redaction_guard(self):
        clean = json.dumps({"work": m.WORK, "status": "synthetic_gates_passed"})
        m.assert_receipt_redacted(clean)
        for sample in (
            "/home/operator/secret/report.json",
            "/data/data/com.termux/files/home/model.gguf",
            "Authorization: Bearer abcdef123456",
            "https://user:pass@example.test/api",
        ):
            with self.subTest(sample=sample), self.assertRaisesRegex(m.Blocked, "receipt_redaction"):
                m.assert_receipt_redacted(sample)

    def test_deliver_receipt_verified_and_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            receipt = Path(tmp) / "AIFT-RND-CACHE-35898-20261228T200000Z-123.json"
            payload = (json.dumps({"work": m.WORK, "status": "synthetic_gates_passed"}) + "\n").encode()
            receipt.write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()

            ok_calls = [
                MagicMock(returncode=0, stdout="aift-bridge:\n"),
                MagicMock(returncode=0, stdout=""),
                MagicMock(returncode=0, stdout=payload),
            ]
            with patch.object(m.shutil, "which", return_value="/usr/bin/rclone"), \
                 patch.object(m.subprocess, "run", side_effect=ok_calls) as run_mock:
                result = m.deliver_receipt(receipt)
            self.assertTrue(result["delivered"])
            self.assertTrue(result["sha256_verified"])
            self.assertEqual(result["local_sha256"], digest)
            self.assertEqual(result["remote_sha256"], digest)
            self.assertEqual(result["transport_authority"], "report_transport_only_not_remote_execution")
            self.assertIn("--immutable", run_mock.call_args_list[1].args[0])

            # Mismatched SHA-256 readback must fail closed.
            bad_readback = [
                MagicMock(returncode=0, stdout="aift-bridge:\n"),
                MagicMock(returncode=0, stdout=""),
                MagicMock(returncode=0, stdout=b"corrupted"),
            ]
            with patch.object(m.shutil, "which", return_value="/usr/bin/rclone"), \
                 patch.object(m.subprocess, "run", side_effect=bad_readback):
                with self.assertRaisesRegex(m.Blocked, "bridge_readback_sha256_mismatch"):
                    m.deliver_receipt(receipt)

            # Unconfigured remote must fail closed without creating a remote.
            with patch.object(m.shutil, "which", return_value="/usr/bin/rclone"), \
                 patch.object(m.subprocess, "run", return_value=MagicMock(returncode=0, stdout="other:\n")):
                with self.assertRaisesRegex(m.Blocked, "bridge_remote_not_configured"):
                    m.deliver_receipt(receipt)

            # Invalid remote syntax rejected before invoking rclone.
            with self.assertRaisesRegex(m.Blocked, "invalid_bridge_remote"):
                m.deliver_receipt(receipt, remote="bad remote;rm -rf /")


if __name__ == "__main__":
    unittest.main()
