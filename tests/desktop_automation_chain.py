"""Cross-repository acceptance: real local worker queue + aiftd + gateway + desktop client.
No App authentication, real jobs, model, external provider or production access.
"""
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer

RUNTIME = Path(__file__).resolve().parents[1]
OS = Path(sys.argv[1]).resolve()
DESKTOP = Path(sys.argv[2]).resolve()
BINARY = Path(sys.argv[3]).resolve()
sys.path[:0] = [str(RUNTIME / "runtime/bootstrap"), str(OS)]
from aetherion_bootstrap import gateway
from federation_automation.core import Queue
from federation_automation.service import make_handler

ORIGIN = "https://aifreedomtrust.com"

def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]

def get(port, path, token=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
    try:
        c.request("GET", path, headers={"Authorization": "Bearer " + token} if token else {})
        r = c.getresponse()
        return r.status, r.read()
    finally:
        c.close()

def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        db = root / "jobs.db"
        q = Queue(str(db))
        assert q.enqueue("fixture-audit", "audit", {"repo": "AIFreedomTrustFederation/AIFT-OS"})
        assert q.status()["jobs"] == {"queued": 1}
        malformed_health = threading.Event()

        class WorkerHandler(make_handler(str(db), b"fixture-only-secret")):
            def do_GET(self):
                if self.path == "/healthz" and malformed_health.is_set():
                    return self.reply(200, {"service": "aift-automation", "status": {
                        "paused": False, "jobs": {"queued": None}}})
                return super().do_GET()

        worker = ThreadingHTTPServer(("127.0.0.1", 0), WorkerHandler)
        thread = threading.Thread(target=worker.serve_forever, daemon=True)
        thread.start()
        status_token, owner_token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        key = root / "status-token"
        key.write_text(status_token)
        key.chmod(0o600)
        os_port = port()
        env = dict(os.environ, AIFT_ROOT=str(OS), AIFT_UXI_TOKEN=owner_token,
                   AIFT_OS_STATUS_TOKEN=status_token,
                   AIFT_AUTOMATION_URL="http://127.0.0.1:" + str(worker.server_address[1]))
        daemon = subprocess.Popen([str(BINARY), "-addr", "127.0.0.1:" + str(os_port),
                                   "-data", str(root / "uxi")], env=env, cwd=OS)
        gw = None
        try:
            for _ in range(100):
                if daemon.poll() is not None:
                    raise RuntimeError("aiftd exited before readiness")
                try:
                    if get(os_port, "/health")[0] == 200:
                        break
                except OSError:
                    pass
                time.sleep(0.1)
            else:
                raise RuntimeError("aiftd health timeout")
            assert get(os_port, "/v1/automation/status")[0] == 401
            assert get(os_port, "/v1/automation/status", owner_token)[0] == 401
            assert get(os_port, "/v1/system", status_token)[0] == 401
            code, body = get(os_port, "/v1/automation/status", status_token)
            assert code == 200 and json.loads(body)["automation"]["jobs"] == {"queued": 1}
            os.environ.update(AIFT_OS_DESKTOP_ORIGIN=ORIGIN, AIFT_OS_STATUS_PORT=str(os_port),
                              AIFT_OS_STATUS_TOKEN_FILE=str(key))
            notices = []
            state = gateway.GatewayState(port=0, upstream_port=None, upstream_key=None,
                                         owner_token=secrets.token_urlsafe(32),
                                         allowed_origins=[ORIGIN], announce=notices.append)
            gw = gateway.serve(state)
            threading.Thread(target=gw.serve_forever, daemon=True).start()
            pair = state.start_pairing(ORIGIN)
            code = notices[-1].split("Code: ")[1].split()[0]
            token = state.complete_pairing(ORIGIN, pair["pairing_id"], code)
            assert token
            # Node executes the actual desktop gateway module at the pinned
            # revision. The transport supplies the browser Origin explicitly;
            # the existing Playwright suite separately verifies browser CSP.
            js = """
import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';
const { createGateway } = await import(pathToFileURL(process.argv[1]).href);
const gateway = createGateway((url, init) => fetch(url, { ...init, headers: {
  ...init.headers, Origin: process.env.TEST_ORIGIN,
}}), process.env.TEST_GATEWAY);
const snapshot = await gateway.automationStatus(process.env.TEST_PAIR_TOKEN);
assert.equal(snapshot.state, process.env.EXPECTED);
assert.equal(snapshot.identity_verified, false);
if (snapshot.state === 'observed') {
  assert.equal(snapshot.jobs.queued, 1);
  assert.equal(snapshot.jobs.running, 0);
}
console.log('Desktop observation:', snapshot.state);
"""
            def desktop(expected):
                subprocess.run(["node", "--input-type=module", "-e", js,
                                str(DESKTOP / "os/js/gateway.mjs")], check=True, timeout=15,
                               env=dict(os.environ, TEST_ORIGIN=ORIGIN, TEST_PAIR_TOKEN=token,
                                        TEST_GATEWAY="http://127.0.0.1:" + str(state.port),
                                        EXPECTED=expected))
            desktop("observed")
            malformed_health.set()
            code, body = get(os_port, "/v1/automation/status", status_token)
            assert code == 200
            invalid = json.loads(body)["automation"]
            assert invalid["state"] == "invalid_response" and "jobs" not in invalid
            desktop("invalid_response")
            malformed_health.clear()
            desktop("observed")
            assert state.revoke_session(token, ORIGIN)
            desktop("not_paired")
            assert q.status()["jobs"] == {"queued": 1}
            print("PASS: real queue, aiftd, gateway and desktop client; authorization and revocation; no job mutation")
        finally:
            if gw:
                gw.shutdown()
                gw.server_close()
            daemon.terminate()
            try:
                daemon.wait(timeout=15)
            except subprocess.TimeoutExpired:
                daemon.kill()
                daemon.wait()
            worker.shutdown()
            worker.server_close()
            q.db.close()

if __name__ == "__main__":
    main()
