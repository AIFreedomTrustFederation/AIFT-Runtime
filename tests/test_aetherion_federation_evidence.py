"""Public evidence must not invent results or leave its fixed scope."""
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime/bootstrap"))
from aetherion_bootstrap import federation_evidence
from aetherion_bootstrap.federation_evidence import PublicEvidence, REPOS, RateLimited, repository_evidence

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

class HardeningTest(unittest.TestCase):
    def test_cache_budget_fits_the_unauthenticated_quota(self):
        per_refresh = 3 * len(REPOS)
        self.assertLessEqual(per_refresh * (3600 / federation_evidence.DEFAULT_TTL), 60)

    def test_rate_limit_is_reported_and_backed_off(self):
        calls = []
        reset = 2_000_000_000

        def limited(path):
            calls.append(path)
            raise RateLimited(reset)

        wall = {"t": reset - 600}
        clock = {"t": 0.0}
        ev = PublicEvidence(limited, ttl=60, clock=lambda: clock["t"], wall=lambda: wall["t"])
        first = ev.report()
        self.assertEqual(first["rate_limited_until"], reset)
        for row in first["repositories"]:
            self.assertIsNone(row["main_sha"], "a refused request is never shown as data")
            self.assertIn("rate limit", row["errors"][0])
        self.assertEqual(len(calls), len(REPOS), "stop querying a repository once refused")
        clock["t"] = 120  # cache period over, but still before GitHub's reset
        self.assertTrue(ev.report()["cached"])
        self.assertEqual(len(calls), len(REPOS), "no requests before the reset")
        wall["t"] = reset + 1
        ev.report()
        self.assertEqual(len(calls), 2 * len(REPOS), "resumes after the reset")

    def test_deeply_nested_json_is_a_bounded_refusal(self):
        class Resp:
            status = 200

            def getheader(self, name):
                return None

            def read(self, n):
                return b"[" * 200000 + b"]" * 200000

        class Conn:
            def __init__(self, *a, **k):
                pass

            def request(self, *a, **k):
                pass

            def getresponse(self):
                return Resp()

            def close(self):
                pass

        real = federation_evidence.http.client.HTTPSConnection
        federation_evidence.http.client.HTTPSConnection = Conn
        try:
            row = repository_evidence(REPOS[0])
        finally:
            federation_evidence.http.client.HTTPSConnection = real
        self.assertIsNone(row["main_sha"])
        self.assertIn("main unavailable", row["errors"])

    def test_real_fetch_detects_rate_limit_headers(self):
        class Resp:
            status = 403
            headers = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1999999999"}

            def getheader(self, name):
                return self.headers.get(name)

        class Conn:
            def __init__(self, *a, **k):
                pass

            def request(self, *a, **k):
                pass

            def getresponse(self):
                return Resp()

            def close(self):
                pass

        real = federation_evidence.http.client.HTTPSConnection
        federation_evidence.http.client.HTTPSConnection = Conn
        try:
            with self.assertRaises(RateLimited) as ctx:
                federation_evidence.fetch("/repos/x")
        finally:
            federation_evidence.http.client.HTTPSConnection = real
        self.assertEqual(ctx.exception.reset_epoch, 1999999999)


class RouteTest(unittest.TestCase):
    """GET /aetherion/v1/federation/status is authenticated, origin-bound and never calls GitHub unasked."""

    def test_route_requires_an_origin_bound_token(self):
        import http.client as hc
        import threading
        from aetherion_bootstrap import gateway
        calls = []

        def counting(path):
            calls.append(path)
            return fake(path)

        st = gateway.GatewayState(port=0, upstream_port=None, upstream_key="k", owner_token="o" * 43,
                                  allowed_origins=["https://aifreedomtrust.com", "https://www.aifreedomtrust.com"],
                                  announce=lambda m: None)
        st.public_evidence = PublicEvidence(counting)
        pid = st.start_pairing("https://aifreedomtrust.com")["pairing_id"]
        tok = st.complete_pairing("https://aifreedomtrust.com", pid, st.pending[pid]["code"])
        self.assertIsNotNone(tok)
        srv = gateway.serve(st)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            def get(token=None, origin=None):
                c = hc.HTTPConnection("127.0.0.1", st.port, timeout=10)
                h = {"Host": f"127.0.0.1:{st.port}"}
                if token:
                    h["Authorization"] = "Bearer " + token
                if origin:
                    h["Origin"] = origin
                c.request("GET", "/aetherion/v1/federation/status", headers=h)
                r = c.getresponse()
                body = r.read()
                c.close()
                return r.status, body

            self.assertEqual(get()[0], 401)
            self.assertEqual(get(origin="https://aifreedomtrust.com")[0], 401)
            self.assertEqual(calls, [], "no GitHub request for unauthorized callers")
            self.assertEqual(get(tok, "https://www.aifreedomtrust.com")[0], 401, "token is bound to its origin")
            status, body = get(tok, "https://aifreedomtrust.com")
            self.assertEqual(status, 200)
            self.assertIn(b"aift.federation.public-evidence.v1", body)
            self.assertEqual(get("o" * 43)[0], 200, "owner token (native caller) is allowed")
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
