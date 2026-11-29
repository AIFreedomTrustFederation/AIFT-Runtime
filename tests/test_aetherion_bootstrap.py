"""Unit tests for runtime/bootstrap/aetherion_bootstrap (stdlib only, no network)."""

from __future__ import annotations

import hashlib
import http.client
import io
import json
import os
import socket
import stat
import sys
import tarfile
import tempfile
import threading
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime" / "bootstrap"))

from aetherion_bootstrap import cli, download, gateway, hardware, install, manifest, service, units  # noqa: E402

SHA_A = "a" * 64


def model_entry(**over):
    entry = {
        "id": "test-model", "name": "Test", "base_model": "Org/Base", "format": "gguf",
        "quantization": "Q4_K_M", "profile": "lightweight", "min_hardware": {"ram_mib": 512, "disk_mib": 100},
        "urls": ["https://example.org/m.gguf"], "sha256": SHA_A, "size": 10,
        "license": {"id": "Apache-2.0", "redistribution": "allowed"},
    }
    entry.update(over)
    return entry


def runtime_entry(**over):
    entry = {"target": "linux-x64", "format": "tar.gz", "entrypoint": "rt/bin/llama-server",
             "urls": ["https://example.org/rt.tar.gz"], "sha256": SHA_A, "size": 10,
             "license": {"id": "MIT", "redistribution": "allowed"}}
    entry.update(over)
    return entry


def doc(**over):
    d = {"schema": "aift.aetherion.release-manifest.v1", "version": "1", "channel": "test",
         "runtimes": [runtime_entry()], "models": [model_entry()]}
    d.update(over)
    return d


class HardwareTests(unittest.TestCase):
    def test_parse_meminfo(self):
        mem = hardware.parse_meminfo("MemTotal:       16386048 kB\nMemFree: 1000 kB\nMemAvailable:    8193024 kB\n")
        self.assertEqual(mem, {"total_mib": 16002, "available_mib": 8001})

    def test_native_android_python_reads_meminfo(self):
        with mock.patch.object(hardware.sys, "platform", "android"), \
             mock.patch.object(hardware.Path, "read_text", return_value=(
                 "MemTotal: 5767168 kB\nMemAvailable: 1468006 kB\n")), \
             mock.patch.object(hardware.subprocess, "run") as run:
            self.assertEqual(hardware.memory(),
                             {"total_mib": 5632, "available_mib": 1433})
            run.assert_not_called()

    def test_android_meminfo_denied_falls_back_to_free_kib(self):
        output = ("              total used free shared buff/cache available\n"
                  "Mem: 5767168 3984588 135168 27648 1647412 1468006\n"
                  "Swap: 4194304 2516582 1677722\n")
        with mock.patch.object(hardware.sys, "platform", "android"), \
             mock.patch.object(hardware.Path, "read_text", side_effect=PermissionError), \
             mock.patch.object(hardware.shutil, "which", return_value="/termux/bin/free"), \
             mock.patch.object(hardware.subprocess, "run",
                               return_value=mock.Mock(stdout=output)) as run:
            self.assertEqual(hardware.memory(),
                             {"total_mib": 5632, "available_mib": 1433})
            self.assertEqual(run.call_args.args[0], ["/termux/bin/free", "-k"])

    def test_free_parser_rejects_unknown_or_invalid_memory(self):
        unknown = {"total_mib": None, "available_mib": None}
        for output in ("", "total free\nMem: 100 10",
                       "total available\nMem: 100 101",
                       "total available\nMem: 100 -1",
                       "total available\nSwap: 100 50"):
            self.assertEqual(hardware.parse_free_kib(output), unknown)
        self.assertEqual(hardware.parse_free_kib(
            "total available\nMem: 1024 0"),
            {"total_mib": 1, "available_mib": 0})

    def test_android_memory_unknown_stays_unknown(self):
        with mock.patch.object(hardware.sys, "platform", "android"), \
             mock.patch.object(hardware.Path, "read_text", side_effect=PermissionError), \
             mock.patch.object(hardware.shutil, "which", return_value=None):
            self.assertEqual(hardware.memory(),
                             {"total_mib": None, "available_mib": None})

    def test_profile_boundaries(self):
        self.assertEqual(hardware.select_profile(None), "lightweight")
        self.assertEqual(hardware.select_profile(3 * 1024), "lightweight")
        self.assertEqual(hardware.select_profile(4 * 1024), "mobile")
        self.assertEqual(hardware.select_profile(8 * 1024), "standard")
        self.assertEqual(hardware.select_profile(16 * 1024), "advanced")
        self.assertEqual(hardware.select_profile(64 * 1024), "workstation")

    def test_arch_and_android(self):
        self.assertEqual(hardware.normalize_arch("aarch64"), "arm64")
        self.assertEqual(hardware.normalize_arch("AMD64"), "x64")
        self.assertTrue(hardware.is_android({"TERMUX_VERSION": "0.118"}, Path("/nonexistent")))
        self.assertFalse(hardware.is_android({}, Path("/nonexistent")))

    def test_detect_shape(self):
        info = hardware.detect()
        for key in ("os", "arch", "target", "memory", "profile", "profile_note"):
            self.assertIn(key, info)


class ManifestTests(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(manifest.validate(doc())["version"], "1")

    def test_rejections(self):
        bad = [
            doc(schema="other"),
            doc(models=[model_entry(sha256="XYZ")]),
            doc(models=[model_entry(size=0)]),
            doc(models=[model_entry(urls=["http://example.org/m.gguf"])]),
            doc(models=[model_entry(urls=["file:///tmp/m.gguf"])]),
            doc(models=[model_entry(license={"id": "x"})]),
            doc(models=[model_entry(quantization="")]),
            doc(models=[model_entry(profile="huge")]),
            doc(models=[model_entry(), model_entry()]),
            doc(models=[model_entry(format="safetensors")]),
            doc(runtimes=[runtime_entry(target="linux-mips")]),
            doc(runtimes=[runtime_entry(entrypoint="../../bin/sh")]),
            doc(runtimes=[runtime_entry(entrypoint="/bin/sh")]),
            doc(runtimes=[], models=[]),
        ]
        for i, d in enumerate(bad):
            with self.subTest(i=i), self.assertRaises(manifest.ManifestError):
                manifest.validate(d)

    def test_android_launch_admission_real_device_samples(self):
        model = model_entry(size=491400032, context_default=4096,
                            min_hardware={"ram_mib": 1024, "disk_mib": 600})
        for available in (1358, 1568, 1667, 1914, 2047, 2048):
            hw = {"os": "android", "memory": {"total_mib": 5628, "available_mib": available}}
            result = manifest.launch_admission(model, hw)
            self.assertEqual(result["allowed"], available >= 2048)
            self.assertEqual(result["required_mib"], 2048)
            self.assertEqual(result["context"], 512)
            self.assertEqual(result["default_threads"], 2)
        self.assertFalse(manifest.launch_admission(model, {"os": "android", "memory": {}})["allowed"])
        self.assertFalse(manifest.launch_admission(model, {"os": "android", "memory":
                         {"total_mib": 5628, "available_mib": 6000}})["allowed"])

    def test_file_urls_only_when_allowed(self):
        d = doc(models=[model_entry(urls=["file:///tmp/m.gguf"])])
        self.assertTrue(manifest.validate(d, allow_file_urls=True))

    def test_pick_model_fits_hardware(self):
        d = manifest.validate(doc(models=[
            model_entry(id="small", profile="lightweight", min_hardware={"ram_mib": 512, "disk_mib": 10}),
            model_entry(id="mid", profile="mobile", min_hardware={"ram_mib": 4096, "disk_mib": 10}),
            model_entry(id="big", profile="advanced", min_hardware={"ram_mib": 16384, "disk_mib": 10}),
        ]))
        hw = {"memory": {"total_mib": 6000}, "disk_free_mib": 1000, "arch": "arm64", "profile": "mobile"}
        self.assertEqual(manifest.pick_model(d, hw)["id"], "mid")
        hw_small = dict(hw, memory={"total_mib": 2000}, profile="lightweight")
        self.assertEqual(manifest.pick_model(d, hw_small)["id"], "small")
        self.assertIsNone(manifest.pick_model(d, dict(hw, disk_free_mib=1)))
        self.assertIsNone(manifest.pick_model(d, hw, "big"))
        self.assertIsNone(manifest.pick_model(d, dict(hw, disk_free_mib=1), "small"))
        self.assertEqual(manifest.pick_runtime(d, "linux-x64")["target"], "linux-x64")
        self.assertIsNone(manifest.pick_runtime(d, "android-arm64"))


class _RangeHandler(BaseHTTPRequestHandler):
    payload = b""
    honor_range = True
    requests = []

    def log_message(self, *a):
        return

    def do_GET(self):
        type(self).requests.append(self.headers.get("Range"))
        data = type(self).payload
        rng = self.headers.get("Range")
        if rng and type(self).honor_range:
            start = int(rng.split("=")[1].split("-")[0])
            if start >= len(data):
                self.send_response(416)
                self.end_headers()
                return
            body = data[start:]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
        else:
            body = data
            self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.data = os.urandom(3 * 1024 * 1024 + 17)
        self.sha = hashlib.sha256(self.data).hexdigest()
        handler = type("H", (_RangeHandler,), {"payload": self.data, "honor_range": True, "requests": []})
        self.handler = handler
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/blob"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_fresh_download_verifies(self):
        ev = download.fetch([self.url], self.tmp / "f", self.sha, len(self.data), retries=0)
        self.assertEqual(ev["status"], "downloaded-verified")
        self.assertEqual((self.tmp / "f").read_bytes(), self.data)
        self.assertFalse((self.tmp / "f.part").exists())
        again = download.fetch([self.url], self.tmp / "f", self.sha, len(self.data), retries=0)
        self.assertEqual(again["status"], "already-verified")

    def test_resume_from_partial(self):
        dest = self.tmp / "r"
        half = len(self.data) // 2
        (self.tmp / "r.part").write_bytes(self.data[:half])
        (self.tmp / "r.part.json").write_text(json.dumps({"sha256": self.sha, "size": len(self.data)}))
        ev = download.fetch([self.url], dest, self.sha, len(self.data), retries=0)
        self.assertEqual(ev["resumed_from"], half)
        self.assertEqual(ev["bytes_downloaded"], len(self.data) - half)
        self.assertEqual(self.handler.requests[-1], f"bytes={half}-")
        self.assertEqual(dest.read_bytes(), self.data)

    def test_server_ignoring_range_restarts_cleanly(self):
        self.handler.honor_range = False
        (self.tmp / "n.part").write_bytes(self.data[:1000])
        (self.tmp / "n.part.json").write_text(json.dumps({"sha256": self.sha, "size": len(self.data)}))
        ev = download.fetch([self.url], self.tmp / "n", self.sha, len(self.data), retries=0)
        self.assertEqual(ev["bytes_downloaded"], len(self.data))
        self.assertEqual((self.tmp / "n").read_bytes(), self.data)

    def test_stale_partial_for_other_artifact_is_discarded(self):
        (self.tmp / "s.part").write_bytes(b"x" * 1000)
        (self.tmp / "s.part.json").write_text(json.dumps({"sha256": SHA_A, "size": 5}))
        download.fetch([self.url], self.tmp / "s", self.sha, len(self.data), retries=0)
        self.assertEqual((self.tmp / "s").read_bytes(), self.data)

    def test_sha_mismatch_removes_partial(self):
        with self.assertRaises(download.DownloadError):
            download.fetch([self.url], self.tmp / "m", SHA_A, len(self.data), retries=0)
        self.assertFalse((self.tmp / "m").exists())
        self.assertFalse((self.tmp / "m.part").exists())

    def test_oversize_rejected(self):
        with self.assertRaises(download.DownloadError):
            download.fetch([self.url], self.tmp / "o", self.sha, len(self.data) - 1, retries=0)
        self.assertFalse((self.tmp / "o").exists())

    def test_existing_mismatched_file_not_overwritten(self):
        (self.tmp / "e").write_bytes(b"other")
        with self.assertRaises(download.DownloadError):
            download.fetch([self.url], self.tmp / "e", self.sha, len(self.data), retries=0)
        self.assertEqual((self.tmp / "e").read_bytes(), b"other")

    def test_plain_http_to_non_loopback_is_skipped(self):
        with self.assertRaises(download.DownloadError):
            download.fetch(["http://example.org/x"], self.tmp / "h", self.sha, 10, retries=0)


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.layout = install.Layout(self.tmp / "home")
        self.layout.ensure()

    def test_secret_is_owner_only_and_stable(self):
        value = install.write_secret(self.layout.gateway_token)
        self.assertGreaterEqual(len(value), 32)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(self.layout.gateway_token.stat().st_mode), 0o600)
        self.assertEqual(install.write_secret(self.layout.gateway_token), value)

    def test_activate_and_rollback(self):
        with self.assertRaises(RuntimeError):
            install.rollback(self.layout)
        install.activate(self.layout, {"manifest_version": "1"})
        state = install.activate(self.layout, {"manifest_version": "2"})
        self.assertEqual(state["previous"]["manifest_version"], "1")
        state = install.rollback(self.layout)
        self.assertEqual(state["current"]["manifest_version"], "1")
        self.assertEqual(state["previous"]["manifest_version"], "2")

    def _tar(self, members):
        path = self.tmp / "rt.tar.gz"
        with tarfile.open(path, "w:gz") as tar:
            for name, data, kind in members:
                info = tarfile.TarInfo(name)
                if kind == "sym":
                    info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
                    tar.addfile(info)
                else:
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
        return path

    def test_unpack_runtime(self):
        archive = self._tar([("rt/bin/llama-server", b"#!/bin/sh\n", "file")])
        binary = install.unpack_runtime(archive, "tar.gz", self.tmp / "out", "rt/bin/llama-server")
        self.assertTrue(os.access(binary, os.X_OK))

    def test_unpack_rejects_traversal_and_links(self):
        for members in ([("../evil", b"x", "file")], [("rt/bin/llama-server", b"", "sym")]):
            archive = self._tar(members)
            with self.subTest(members=members[0][0]), self.assertRaises(RuntimeError):
                install.unpack_runtime(archive, "tar.gz", self.tmp / "out2", "rt/bin/llama-server")

    def test_classify_and_discover_legacy(self):
        home = self.tmp / "user"
        model = home / "AIFT" / "runtime" / "ai" / "models" / "aetherion.gguf"
        model.parent.mkdir(parents=True)
        model.write_bytes(b"version https://git-lfs.github.com/spec/v1\noid sha256:" + b"0" * 64 + b"\nsize 1\n")
        binary = home / "Aetherion" / "llama.cpp" / "build" / "bin" / "llama-server"
        binary.parent.mkdir(parents=True)
        binary.write_text("#!/bin/sh\n")
        binary.chmod(0o755)
        found = install.discover_existing(self.layout, environ={"HOME": str(home), "PATH": ""}, probe_ports=())
        self.assertEqual(found["legacy_binaries"][0]["path"], str(binary))
        kinds = {m["path"]: m.get("kind") for m in found["legacy_models"]}
        self.assertEqual(kinds[str(model)], "git-lfs-pointer")
        gguf = self.tmp / "x.gguf"
        gguf.write_bytes(b"GGUF\x03\x00\x00\x00" + b"\x00" * 64)
        self.assertEqual(install.classify_model_file(gguf)["kind"], "gguf")

    def test_default_home_respects_env(self):
        self.assertEqual(install.default_home({"AETHERION_HOME": "/x/y"}), Path("/x/y"))
        self.assertEqual(install.default_home({"TERMUX_VERSION": "1", "HOME": "/t"}), Path("/t/.aetherion"))


class ServiceTests(unittest.TestCase):
    def test_command_is_loopback_authenticated_and_cors_locked(self):
        cmd = service.build_command(Path("/bin/llama-server"), Path("/m.gguf"), 18080, Path("/k"))
        self.assertEqual(cmd[cmd.index("--host") + 1], "127.0.0.1")
        self.assertEqual(cmd[cmd.index("--cors-origins") + 1], "localhost")
        self.assertIn("--api-key-file", cmd)
        for bad in (["--host", "0.0.0.0"], ["--cors-origins", "*"], ["--api-key", "x"]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                service.build_command(Path("/b"), Path("/m"), 1, Path("/k"), extra=bad)

    def test_adaptive_timeouts(self):
        small = service.readiness_timeout(500 * 2**20, 16000, 8)
        phone = service.readiness_timeout(2 * 2**30, 5000, 4)
        self.assertGreater(phone, small)
        self.assertLessEqual(service.readiness_timeout(200 * 2**30, 1000, 1), 900)
        fast = service.generation_timeouts(80.0, 256)
        slow = service.generation_timeouts(2.0, 256)
        self.assertGreater(slow["first_token"], fast["first_token"])
        self.assertGreater(slow["total"], fast["total"])

    def test_refuses_busy_port(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen(1)
            port = sock.getsockname()[1]
            self.assertFalse(service.port_free(port))
            tmp = Path(tempfile.mkdtemp())
            (tmp / "k").write_text("key\n")
            with self.assertRaises(RuntimeError):
                service.start(Path("/bin/true"), Path("/m"), port, tmp / "k", tmp / "l", tmp / "p", 1)

    def test_stop_ignores_stale_pid(self):
        tmp = Path(tempfile.mkdtemp())
        pid_file = tmp / "pid"
        pid_file.write_text(json.dumps({"pid": 1, "binary": "/nonexistent"}))
        self.assertFalse(service.stop(pid_file)["stopped"])
        self.assertFalse(pid_file.exists())


class _FakeLlama(BaseHTTPRequestHandler):
    key = "upstream-key"
    seen = []

    def log_message(self, *a):
        return

    def _ok(self):
        return self.headers.get("Authorization") == f"Bearer {self.key}"

    def do_GET(self):
        if self.path == "/health":
            body = b'{"status":"ok"}'
        elif self.path == "/v1/models" and self._ok():
            body = b'{"data":[{"id":"aetherion"}]}'
        else:
            self.send_response(401)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).seen.append(req)
        if not self._ok():
            self.send_response(401)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if req.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for word in ("Red", ", Blue"):
                self.wfile.write(f'data: {{"choices":[{{"delta":{{"content":"{word}"}}}}]}}\n\n'.encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            return
        body = json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class GatewayTests(unittest.TestCase):
    ORIGIN = "https://aifreedomtrust.com"

    def setUp(self):
        _FakeLlama.seen = []
        self.up = ThreadingHTTPServer(("127.0.0.1", 0), _FakeLlama)
        threading.Thread(target=self.up.serve_forever, daemon=True).start()
        self.codes = []
        self.state = gateway.GatewayState(port=0, upstream_port=self.up.server_address[1], upstream_key="upstream-key",
                                          owner_token="owner", allowed_origins=[self.ORIGIN], max_tokens_cap=64,
                                          announce=self.codes.append)
        self.gw = gateway.serve(self.state)
        threading.Thread(target=self.gw.serve_forever, daemon=True).start()

    def tearDown(self):
        for s in (self.gw, self.up):
            s.shutdown()
            s.server_close()

    def req(self, method, path, headers=None, body=None, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.state.port, timeout=10)
        hdrs = {"Host": host or f"127.0.0.1:{self.state.port}"}
        hdrs.update(headers or {})
        data = json.dumps(body).encode() if body is not None else None
        if data is not None:
            hdrs["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=hdrs)
        resp = conn.getresponse()
        out = resp.read()
        conn.close()
        return resp, out

    def test_allowlist_rejects_wildcard_and_non_loopback_bind(self):
        with self.assertRaises(ValueError):
            gateway.GatewayState(port=0, upstream_port=1, upstream_key="k", owner_token="o", allowed_origins=["*"])
        with self.assertRaises(ValueError):
            gateway.serve(self.state, host="0.0.0.0")

    def test_origin_host_and_pna(self):
        resp, _ = self.req("GET", "/aetherion/v1/status", {"Origin": self.ORIGIN})
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.getheader("Access-Control-Allow-Origin"), self.ORIGIN)
        resp, _ = self.req("GET", "/aetherion/v1/status", {"Origin": "https://evil.example"})
        self.assertEqual(resp.status, 403)
        self.assertIsNone(resp.getheader("Access-Control-Allow-Origin"))
        resp, _ = self.req("GET", "/aetherion/v1/status", host="evil.example:80")
        self.assertEqual(resp.status, 421)
        resp, _ = self.req("OPTIONS", "/v1/chat/completions", {"Origin": self.ORIGIN,
                           "Access-Control-Request-Method": "POST", "Access-Control-Request-Private-Network": "true"})
        self.assertEqual(resp.status, 204)
        self.assertEqual(resp.getheader("Access-Control-Allow-Private-Network"), "true")
        resp, _ = self.req("OPTIONS", "/v1/chat/completions", {"Origin": "https://evil.example",
                           "Access-Control-Request-Private-Network": "true"})
        self.assertEqual(resp.status, 403)
        self.assertIsNone(resp.getheader("Access-Control-Allow-Private-Network"))

    def test_token_required_and_cap_applied(self):
        resp, _ = self.req("GET", "/v1/models", {"Origin": self.ORIGIN})
        self.assertEqual(resp.status, 401)
        resp, body = self.req("GET", "/v1/models", {"Authorization": "Bearer owner"})
        self.assertEqual(json.loads(body)["data"][0]["id"], "aetherion")
        resp, _ = self.req("POST", "/v1/chat/completions", {"Authorization": "Bearer owner"},
                           {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 9999})
        self.assertEqual(resp.status, 200)
        self.assertEqual(_FakeLlama.seen[-1]["max_tokens"], 64)
        resp, _ = self.req("GET", "/v1/other", {"Authorization": "Bearer owner"})
        self.assertEqual(resp.status, 404)

    def test_pairing_flow_binds_token_to_origin(self):
        resp, body = self.req("POST", "/aetherion/v1/pair/start", {"Origin": self.ORIGIN}, {})
        pairing_id = json.loads(body)["pairing_id"]
        code = self.codes[-1].split("Code: ")[1].split()[0]
        resp, _ = self.req("POST", "/aetherion/v1/pair/complete", {"Origin": self.ORIGIN},
                           {"pairing_id": pairing_id, "code": "999999" if code != "999999" else "000000"})
        self.assertEqual(resp.status, 403)
        resp, body = self.req("POST", "/aetherion/v1/pair/complete", {"Origin": self.ORIGIN},
                              {"pairing_id": pairing_id, "code": code})
        token = json.loads(body)["token"]
        resp, _ = self.req("GET", "/v1/models", {"Origin": self.ORIGIN, "Authorization": f"Bearer {token}"})
        self.assertEqual(resp.status, 200)
        resp, _ = self.req("GET", "/v1/models", {"Authorization": f"Bearer {token}"})
        self.assertEqual(resp.status, 401)  # session tokens only work from their origin
        resp, _ = self.req("POST", "/aetherion/v1/pair/complete", {"Origin": self.ORIGIN},
                           {"pairing_id": pairing_id, "code": code})
        self.assertEqual(resp.status, 403)  # single use

    def test_pairing_attempt_limit(self):
        _, body = self.req("POST", "/aetherion/v1/pair/start", {"Origin": self.ORIGIN}, {})
        pairing_id = json.loads(body)["pairing_id"]
        code = self.codes[-1].split("Code: ")[1].split()[0]
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(gateway.PAIR_MAX_ATTEMPTS):
            self.req("POST", "/aetherion/v1/pair/complete", {"Origin": self.ORIGIN},
                     {"pairing_id": pairing_id, "code": wrong})
        resp, _ = self.req("POST", "/aetherion/v1/pair/complete", {"Origin": self.ORIGIN},
                           {"pairing_id": pairing_id, "code": code})
        self.assertEqual(resp.status, 403)

    def test_pairing_rate_limit_and_revocation(self):
        origin = {"Origin": self.ORIGIN}
        resp, body = self.req("POST", "/aetherion/v1/pair/start", origin, {})
        self.assertEqual(resp.status, 200)
        pairing_id = json.loads(body)["pairing_id"]
        code = self.codes[-1].split("Code: ")[1].split()[0]
        resp, _ = self.req("POST", "/aetherion/v1/pair/start", origin, {})
        self.assertEqual(resp.status, 429)
        self.assertEqual(len(self.codes), 1)
        resp, body = self.req("POST", "/aetherion/v1/pair/complete", origin,
                              {"pairing_id": pairing_id, "code": code})
        self.assertEqual(resp.status, 200)
        token = json.loads(body)["token"]
        auth = {"Authorization": f"Bearer {token}", **origin}
        resp, _ = self.req("DELETE", "/aetherion/v1/pair", {"Authorization": f"Bearer {token}"})
        self.assertEqual(resp.status, 401)
        resp, _ = self.req("GET", "/v1/models", auth)
        self.assertEqual(resp.status, 200)
        resp, _ = self.req("DELETE", "/aetherion/v1/pair", auth)
        self.assertEqual(resp.status, 204)
        resp, _ = self.req("GET", "/v1/models", auth)
        self.assertEqual(resp.status, 401)
        resp, _ = self.req("DELETE", "/aetherion/v1/pair",
                           {"Authorization": "Bearer owner", **origin})
        self.assertEqual(resp.status, 401)

    def test_invalid_generation_options_never_reach_provider(self):
        auth = {"Authorization": "Bearer owner"}
        for body in ([], {"max_tokens": -1}, {"max_tokens": True},
                     {"max_tokens": "bad"}, {"max_tokens": 1.5},
                     {"stream": "true"}):
            with self.subTest(body=body):
                resp, _ = self.req("POST", "/v1/chat/completions", auth, body)
                self.assertEqual(resp.status, 400)
        self.assertEqual(_FakeLlama.seen, [])

    def test_negative_content_length_is_rejected(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.state.port, timeout=5)
        try:
            conn.request("POST", "/v1/chat/completions", headers={
                "Content-Length": "-1", "Authorization": "Bearer owner"})
            resp = conn.getresponse()
            self.assertEqual(resp.status, 400)
            resp.read()
        finally:
            conn.close()
        self.assertEqual(_FakeLlama.seen, [])

    def test_streaming_passthrough(self):
        resp, body = self.req("POST", "/v1/chat/completions", {"Authorization": "Bearer owner"},
                              {"messages": [{"role": "user", "content": "hi"}], "stream": True})
        self.assertEqual(resp.status, 200)
        text = body.decode()
        self.assertIn('"Red"', text)
        self.assertIn("[DONE]", text)


class UnitAndCliTests(unittest.TestCase):
    def test_systemd_unit_is_sandboxed(self):
        text = units.render("systemd", Path("/h"))
        self.assertIn("IPAddressDeny=any", text)
        self.assertIn("NoNewPrivileges=yes", text)
        self.assertIn("aetherion_bootstrap serve", text)
        self.assertIn("org.aift.aetherion", units.render("launchd", Path("/h")))

    def test_install_refuses_model_without_record(self):
        tmp = Path(tempfile.mkdtemp())
        target = hardware.detect()["target"]
        if not manifest.TARGET_RE.match(target):
            self.skipTest(f"unsupported host target {target}")
        d = doc(runtimes=[runtime_entry(target=target)], models=[model_entry()])
        path = tmp / "m.json"
        path.write_text(json.dumps(d))
        code = cli.main(["--home", str(tmp / "h"), "install", "--manifest", str(path)])
        self.assertEqual(code, 3)
        self.assertFalse((tmp / "h" / "state.json").exists())


    def test_install_requires_license_acceptance(self):
        """Regression preserved from the first slice: requires_acceptance still gates installs."""
        tmp = Path(tempfile.mkdtemp())
        target = hardware.detect()["target"]
        if not manifest.TARGET_RE.match(target):
            self.skipTest(f"unsupported host target {target}")
        from aetherion_bootstrap import records
        m = model_entry(license={"id": "Apache-2.0", "redistribution": "allowed", "requires_acceptance": True})
        m["record"] = {
            "schema": records.SCHEMA_MODEL_RECORD, "edition": "community",
            "origin": {"repo": "Org/M-GGUF", "revision": "c" * 40, "file": "m.gguf"},
            "sha256": m["sha256"], "size": m["size"],
            "license": {"id": "Apache-2.0", "url": "https://example.org/L", "text_url": "https://example.org/L",
                        "text_sha256": "d" * 64, "text_size": 10},
            "permitted_purposes": ["commercial", "research", "evaluation", "education", "personal"],
            "redistribution_allowed": True, "attribution": {"notice_required": False},
            "training_provenance": {"base_model": "Org/M", "developer": "Org"}, "modifications": [],
            "release_eligible": True}
        d = doc(runtimes=[runtime_entry(target=target)], models=[m])
        path = tmp / "m.json"
        path.write_text(json.dumps(d))
        code = cli.main(["--home", str(tmp / "h"), "install", "--manifest", str(path)])
        self.assertEqual(code, 4)
        self.assertFalse((tmp / "h" / "state.json").exists())

if __name__ == "__main__":
    unittest.main()
