"""Public evidence must not invent results or leave its fixed scope."""
import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime/bootstrap"))
from aetherion_bootstrap import federation_evidence
from aetherion_bootstrap.federation_evidence import (MAX_HOLD, PublicEvidence, REPOS, RateLimited,
                                                     parse_reset, parse_retry_after, repository_evidence)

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

    @staticmethod
    def _fetch_with(status, headers):
        class Resp:
            def getheader(self, name):
                return headers.get(name)

            def read(self, n):
                return b"{}"
        Resp.status = status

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
            return federation_evidence.fetch("/repos/x")
        finally:
            federation_evidence.http.client.HTTPSConnection = real

    def test_real_fetch_detects_rate_limit_headers(self):
        reset = int(time.time()) + 600
        with self.assertRaises(RateLimited) as ctx:
            self._fetch_with(403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(reset)})
        self.assertEqual((ctx.exception.reset_epoch, ctx.exception.kind), (reset, "primary"))

    def test_malformed_or_out_of_range_reset_headers_fall_back(self):
        now = int(time.time())
        for bad in ("9" * 400, "99999999999", str(now - 5), str(now + MAX_HOLD + 60), "-5", "",
                    "1.5e9", " 1999999999", "\u0661\u0662\u0663", "0x7fffffff"):
            with self.subTest(reset=bad):
                with self.assertRaises(RateLimited) as ctx:
                    self._fetch_with(403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": bad})
                self.assertIsNone(ctx.exception.reset_epoch)

    def test_secondary_limit_uses_bounded_retry_after(self):
        before = int(time.time())
        with self.assertRaises(RateLimited) as ctx:
            self._fetch_with(403, {"x-ratelimit-remaining": "41", "retry-after": "60"})
        self.assertEqual(ctx.exception.kind, "secondary")
        self.assertTrue(before + 60 <= ctx.exception.reset_epoch <= int(time.time()) + 60)
        for bad in ("0", "99999", "Wed, 21 Oct 2026 07:28:00 GMT", "60s"):
            with self.subTest(retry_after=bad):
                with self.assertRaises(RateLimited) as ctx:
                    self._fetch_with(429, {"retry-after": bad})
                self.assertIsNone(ctx.exception.reset_epoch)
        with self.assertRaises(RateLimited) as ctx:
            self._fetch_with(429, {})
        self.assertEqual((ctx.exception.reset_epoch, ctx.exception.kind), (None, "secondary"))
        with self.assertRaises(ValueError) as ctx:  # an ordinary 403 is not a rate limit
            self._fetch_with(403, {"x-ratelimit-remaining": "41"})
        self.assertNotIsInstance(ctx.exception, RateLimited)

    def test_parsers_bound_values(self):
        now = 1_800_000_000
        self.assertEqual(parse_reset(str(now + 1), now), now + 1)
        self.assertEqual(parse_reset(str(now + MAX_HOLD), now), now + MAX_HOLD)
        self.assertIsNone(parse_reset(str(now), now))
        self.assertIsNone(parse_reset(None, now))
        self.assertEqual(parse_retry_after("1", now), now + 1)
        self.assertIsNone(parse_retry_after(str(MAX_HOLD + 1), now))

    def test_out_of_range_reset_never_aborts_the_report(self):
        for value in (10 ** 30, -1, 2 ** 63, 1.5e9, "2000000000"):
            with self.subTest(reset=value):
                def limited(path, value=value):
                    raise RateLimited(value)
                wall = {"t": 1_800_000_000.0}
                ev = PublicEvidence(limited, ttl=60, clock=lambda: 0.0, wall=lambda: wall["t"])
                report = ev.report()  # must not raise OverflowError/OSError/ValueError
                self.assertEqual(len(report["repositories"]), len(REPOS))
                for row in report["repositories"]:
                    self.assertIsNone(row["rate_limited_until"])
                    self.assertIn("resets unknown", row["errors"][0])
                self.assertEqual(report["rate_limited_until"], int(wall["t"]) + 60, "TTL fallback")

    def test_far_future_reset_is_capped_by_the_report(self):
        wall = 1_800_000_000

        def limited(path):
            raise RateLimited(wall + 10 * MAX_HOLD)
        ev = PublicEvidence(limited, ttl=60, clock=lambda: 0.0, wall=lambda: wall)
        self.assertEqual(ev.report()["rate_limited_until"], wall + 60)

    def test_mixed_valid_short_and_untrusted_resets_honour_both_deadlines(self):
        now = 1_800_000_000
        calls = []

        def mixed(path):
            calls.append(path)
            if f"/{REPOS[0]}/" in path:
                raise RateLimited(now + 30)  # valid, shorter than one cache period
            raise RateLimited(None)  # missing or untrusted reset: back off one cache period
        wall = {"t": now}
        clock = {"t": 0.0}
        ev = PublicEvidence(mixed, ttl=60, clock=lambda: clock["t"], wall=lambda: wall["t"])
        report = ev.report()
        self.assertEqual(report["rate_limited_until"], now + 60, "fallback is not dropped by a short reset")
        self.assertEqual(len(calls), len(REPOS))
        clock["t"], wall["t"] = 120, now + 45  # past the short reset, before the fallback
        self.assertTrue(ev.report()["cached"])
        self.assertEqual(len(calls), len(REPOS), "no requests before the later deadline")
        wall["t"] = now + 61
        ev.report()
        self.assertEqual(len(calls), 2 * len(REPOS), "resumes once both deadlines have passed")

    def test_mixed_long_valid_reset_outlasts_the_fallback(self):
        now = 1_800_000_000

        def mixed(path):
            if f"/{REPOS[0]}/" in path:
                raise RateLimited(now + 900)
            raise RateLimited(None)
        ev = PublicEvidence(mixed, ttl=60, clock=lambda: 0.0, wall=lambda: now)
        self.assertEqual(ev.report()["rate_limited_until"], now + 900)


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
