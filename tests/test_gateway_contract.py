"""The aetherion-gateway/1 black-box contract (tests/gateway_contract.py) against the Python gateway.

The Android app's Java gateway runs the same checker from its core tests, so both implementations
are held to one contract. Upstream is the fake llama-server fixture (no model)."""
from __future__ import annotations

import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime" / "bootstrap"))
sys.path.insert(0, str(ROOT / "tests"))
from aetherion_bootstrap import gateway  # noqa: E402
import gateway_contract  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class PythonGatewayContractTests(unittest.TestCase):
    def test_python_gateway_meets_the_contract(self):
        tmp = Path(tempfile.mkdtemp())
        key = tmp / "key"
        key.write_text("upstream-test-key\n")
        up = free_port()
        fake = subprocess.Popen([sys.executable, str(ROOT / "tests/fixtures/fake_llama_server.py"), "--port", str(up),
                                 "--api-key-file", str(key)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (fake.kill(), fake.wait()))
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", up), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.05)
        code_file = tmp / "code"

        def announce(msg):
            m = re.search(r"\b(\d{6})\b", msg)
            if m:
                code_file.write_text(m.group(1))

        st = gateway.GatewayState(port=0, upstream_port=up, upstream_key="upstream-test-key", owner_token="o" * 43,
                                  allowed_origins=["https://aifreedomtrust.com", "https://www.aifreedomtrust.com"],
                                  announce=announce, acceptance={"model_verified": True, "self_test_passed": True,
                                                                 "edition": "community"})
        srv = gateway.serve(st)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        results = gateway_contract.run(st.port, code_file, "o" * 43)
        failed = [(n, d) for n, ok, d in results if not ok]
        self.assertEqual(failed, [])
        self.assertGreaterEqual(len(results), 29)


if __name__ == "__main__":
    unittest.main()
