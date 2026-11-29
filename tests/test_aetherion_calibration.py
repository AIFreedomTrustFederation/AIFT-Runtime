"""Experimental adaptive resource calibration: shadow mode only, never authoritative."""
from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime" / "bootstrap"))
from aetherion_bootstrap import calibration, manifest  # noqa: E402

SHA = "74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db"
DAY = 86400
SLOT = {"model_sha256": SHA, "model_size": 491400032, "ctx_size": 4096, "min_ram_mib": 2048}
PHONE = {"os": "android", "memory": {"total_mib": 5628, "available_mib": 1500}}


def filled(n, peaks=None, days=2):
    state = {}
    for i in range(n):
        calibration.record(state, model_sha256=SHA, ctx=512, peak_hwm_mib=(peaks or [700])[i % len(peaks or [700])],
                           available_before_mib=1500, now=1_790_000_000 + (i % days) * DAY, source="test")
    return state


class CalibrationTests(unittest.TestCase):
    def test_invalid_measurements_are_never_recorded(self):
        state = {}
        for bad in (None, 0, -5, 700.5, "700"):
            self.assertIsNone(calibration.record(state, model_sha256=SHA, ctx=512, peak_hwm_mib=bad))
        self.assertIsNone(calibration.record(state, model_sha256="short", ctx=512, peak_hwm_mib=700))
        self.assertIsNone(calibration.record(state, model_sha256=SHA, ctx=0, peak_hwm_mib=700))
        self.assertEqual(calibration.samples(state, SHA, 512), [])

    def test_history_is_bounded(self):
        state = filled(40)
        self.assertEqual(len(calibration.samples(state, SHA, 512)), calibration.KEEP_SAMPLES)

    def test_evidence_bar(self):
        self.assertFalse(calibration.evidence(calibration.samples(filled(4), SHA, 512))["sufficient"])
        one_day = calibration.evidence(calibration.samples(filled(8, days=1), SHA, 512))
        self.assertFalse(one_day["sufficient"])
        self.assertIn("1 of 2 distinct days", one_day["insufficient_because"])
        noisy = calibration.evidence(calibration.samples(filled(6, peaks=[600, 800]), SHA, 512))
        self.assertFalse(noisy["sufficient"])
        self.assertTrue(calibration.evidence(calibration.samples(filled(6, peaks=[690, 710]), SHA, 512))["sufficient"])

    def test_shadow_reports_a_different_verdict_without_changing_production(self):
        state = filled(6, peaks=[690, 710])
        d = calibration.shadow_decision(SLOT, PHONE, state)
        self.assertEqual((d["mode"], d["authoritative"]), ("shadow", False))
        self.assertFalse(d["production"]["allowed"], "the 2048 MiB floor still refuses 1500 MiB")
        self.assertEqual(d["production"]["floor_mib"], 2048)
        self.assertEqual(d["calibrated"]["required_mib"], 888 + 281)  # ceil(710 * 1.25) + reserve(5628)
        self.assertTrue(d["calibrated"]["would_admit"])
        self.assertTrue(d["differs"])
        self.assertTrue(d["evidence"]["sufficient"])
        self.assertFalse(manifest.launch_admission(SLOT, PHONE)["allowed"], "production admission unchanged")

    def test_no_samples_means_no_calibrated_requirement(self):
        d = calibration.shadow_decision(SLOT, PHONE, {})
        self.assertIsNone(d["calibrated"]["required_mib"])
        self.assertIsNone(d["differs"])

    def test_admission_code_never_consults_calibration(self):
        pkg = ROOT / "runtime" / "bootstrap" / "aetherion_bootstrap"
        for name in ("manifest.py", "resources.py", "service.py", "gateway.py", "install.py"):
            tree = ast.parse((pkg / name).read_text())
            imported = {a.name for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
            self.assertNotIn("calibration", imported, f"{name} must not use calibration for decisions")


if __name__ == "__main__":
    unittest.main()
