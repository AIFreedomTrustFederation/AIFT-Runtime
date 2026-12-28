import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("cache_experiment", Path(__file__).resolve().parents[1] / "runtime/ai/cache_experiment.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def arm(tokens=100, elapsed=2, peak=1000, changed=False, disclosure=False):
    return {"peak_rss_kib": peak, "rows": [
        {"tokens": tokens, "seconds": elapsed, "output_sha256": str(i) + ("x" if changed else ""),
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


if __name__ == "__main__":
    unittest.main()
