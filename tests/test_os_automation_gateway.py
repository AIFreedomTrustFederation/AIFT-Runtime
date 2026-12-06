"""Real HTTP regression for the opt-in paired desktop status adapter."""
import http.client
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime" / "bootstrap"))
from aetherion_bootstrap import gateway, os_automation

ORIGIN = "https://aifreedomtrust.com"
OTHER = "https://example.org"
PATH = "/aetherion/v1/os/automation"
TOKEN = "x" * 40


class Upstream(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.hits.append((self.path, self.headers.get("Authorization")))
        data = json.dumps(self.server.payload).encode()
        self.send_response(200)
        mode = getattr(self.server, "response_mode", "normal")
        self.send_header("Content-Length", str(len(data) + (5 if mode == "truncated" else 0)))
        self.end_headers()
        try:
            if mode == "slow":
                for offset in range(0, len(data), 15):
                    self.wfile.write(data[offset:offset + 15])
                    self.wfile.flush()
                    time.sleep(0.45)
            else:
                self.wfile.write(data)
        except OSError:
            # Expected when the gateway terminates this request at its deadline.
            pass

    def log_message(self, *_args):
        pass


class DesktopStatusTests(unittest.TestCase):
    def setUp(self):
        self.up = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        self.up.hits = []
        self.up.payload = {"protocol": os_automation.PROTOCOL, "automation": {
            "state": "observed", "identity_verified": False, "paused": False,
            "jobs": {"queued": 3}, "private": "do not forward"}}
        self.codes = []
        self.state = gateway.GatewayState(port=0, upstream_port=None, upstream_key=None,
                                          owner_token="owner", allowed_origins=[ORIGIN, OTHER],
                                          announce=self.codes.append)
        self.gw = gateway.serve(self.state)
        for server in (self.up, self.gw):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        self.tmp = tempfile.TemporaryDirectory()
        self.key = Path(self.tmp.name) / "key"
        self.key.write_text(TOKEN)
        self.key.chmod(0o600)
        self.env = {"AIFT_OS_DESKTOP_ORIGIN": ORIGIN,
                    "AIFT_OS_STATUS_PORT": str(self.up.server_address[1]),
                    "AIFT_OS_STATUS_TOKEN_FILE": str(self.key)}
        pair = self.state.start_pairing(ORIGIN)
        code = self.codes[-1].split("Code: ")[1].split()[0]
        self.token = self.state.complete_pairing(ORIGIN, pair["pairing_id"], code)
        self.assertTrue(self.token)

    def tearDown(self):
        for server in (self.gw, self.up):
            server.shutdown()
            server.server_close()
        self.tmp.cleanup()

    def req(self, origin=ORIGIN, token=None, method="GET"):
        conn = http.client.HTTPConnection("127.0.0.1", self.state.port, timeout=5)
        headers = {"Content-Length": "0"}
        if origin:
            headers["Origin"] = origin
        if token:
            headers["Authorization"] = "Bearer " + token
        try:
            conn.request(method, PATH, headers=headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def test_opt_in_and_paired_origin_only(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(self.req(token=self.token)[0], 404)
        with mock.patch.dict(os.environ, self.env, clear=True):
            for origin, token, want in [(ORIGIN, None, 401), (OTHER, self.token, 403),
                                        (None, self.token, 403), (ORIGIN, "owner", 401),
                                        ("https://bad.example", self.token, 403)]:
                self.assertEqual(self.req(origin, token)[0], want)
            self.assertEqual(self.req(token=self.token, method="POST")[0], 404)
            self.assertEqual(self.up.hits, [])
            code, body = self.req(token=self.token)
            self.assertEqual(code, 200)
            self.assertEqual(body["automation"]["jobs"], {"queued": 3})
            self.assertNotIn("private", body["automation"])
            self.assertEqual(self.up.hits, [("/v1/automation/status", "Bearer " + TOKEN)])
            self.assertTrue(self.state.revoke_session(self.token, ORIGIN))
            self.assertEqual(self.req(token=self.token)[0], 401)
            self.assertEqual(len(self.up.hits), 1)

    def test_invalid_credential_and_response(self):
        with mock.patch.dict(os.environ, self.env, clear=True):
            self.key.chmod(0o644)
            self.assertEqual(self.req(token=self.token)[1]["automation"]["state"], "invalid_configuration")
            self.assertEqual(self.up.hits, [])
            self.key.chmod(0o600)
            self.up.payload["automation"]["identity_verified"] = True
            self.assertEqual(self.req(token=self.token)[1]["automation"]["state"], "invalid_response")
            self.up.payload["automation"]["identity_verified"] = False
            self.up.payload["automation"]["jobs"] = {"queued": -1}
            self.assertEqual(self.req(token=self.token)[1]["automation"]["state"], "invalid_response")


    def test_total_deadline_and_truncated_response_recovery(self):
        with mock.patch.dict(os.environ, self.env, clear=True):
            self.up.response_mode = "slow"
            start = time.monotonic()
            code, body = self.req(token=self.token)
            self.assertEqual(code, 200)
            self.assertEqual(body["automation"]["state"], "unavailable")
            self.assertLess(time.monotonic() - start, 3)
            self.up.response_mode = "truncated"
            self.assertEqual(self.req(token=self.token)[1]["automation"]["state"], "invalid_response")
            self.up.response_mode = "normal"
            self.assertEqual(self.req(token=self.token)[1]["automation"]["state"], "observed")


if __name__ == "__main__":
    unittest.main()
