import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch, MagicMock
import tempfile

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


if __name__ == "__main__":
    unittest.main()
