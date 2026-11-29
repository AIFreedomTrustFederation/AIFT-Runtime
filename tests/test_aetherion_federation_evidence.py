"""Public evidence must not invent results or leave its fixed scope."""
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime/bootstrap"))
from aetherion_bootstrap.federation_evidence import PublicEvidence, REPOS, repository_evidence

SHA = "a" * 40

def fake(path):
    if path.endswith("/branches/main"):
        return {"commit": {"sha": SHA}}
    if "/pulls?" in path:
        return [{"number": 5}]
    if "/actions/runs?" in path and "head_sha=" + SHA in path:
        return {"total_count": 1, "workflow_runs": [{"head_sha": SHA, "head_branch": "main",
                "id": 123, "status": "completed", "conclusion": "failure"}]}
    raise AssertionError(path)

class FederationEvidenceTest(unittest.TestCase):
    def test_exact_head_and_negative_conclusion(self):
        result = repository_evidence(REPOS[0], fake)
        self.assertEqual(result["main_sha"], SHA)
        self.assertEqual(result["pull_requests"]["numbers"], [5])
        self.assertEqual(result["workflow_runs"]["runs"][0]["conclusion"], "failure")
        self.assertEqual(result["errors"], [])

    def test_unavailable_is_not_zero(self):
        def unavailable(path):
            raise OSError("offline")
        row = repository_evidence(REPOS[0], unavailable)
        self.assertIsNone(row["main_sha"])
        self.assertIsNone(row["pull_requests"])
        self.assertIsNone(row["workflow_runs"])
        self.assertTrue(row["errors"])

    def test_wrong_head_rejected(self):
        def wrong(path):
            result = fake(path)
            if "/actions/runs?" in path:
                result["workflow_runs"][0]["head_sha"] = "b" * 40
            return result
        self.assertIsNone(repository_evidence(REPOS[0], wrong)["workflow_runs"])

    def test_scope_and_cache(self):
        with self.assertRaises(ValueError):
            repository_evidence("../other", fake)
        evidence = PublicEvidence(fake)
        first = evidence.report()
        second = evidence.report()
        self.assertEqual(len(first["repositories"]), len(REPOS))
        self.assertFalse(first["cached"])
        self.assertTrue(second["cached"])
        self.assertEqual(first["observed_at"], second["observed_at"])

    def test_pagination_is_not_exact_count(self):
        def many(path):
            return [{"number": i+1} for i in range(100)] if "/pulls?" in path else fake(path)
        self.assertTrue(repository_evidence(REPOS[0], many)["pull_requests"]["possibly_truncated"])

if __name__ == "__main__":
    unittest.main()
