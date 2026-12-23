"""Model-agnostic identity + Fibonacci memory journal (aift.memory.fibonacci.v1 first slice)."""

from __future__ import annotations

import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime" / "bootstrap"))

from aetherion_bootstrap import cli, gateway, identity, install  # noqa: E402


class IdentityTests(unittest.TestCase):
    def test_identity_created_once_and_model_free(self):
        home = Path(tempfile.mkdtemp())
        a = identity.IdentityLayer(home)
        self.assertEqual(a.identity["schema"], identity.SCHEMA_IDENTITY)
        self.assertTrue(a.identity["charter"].startswith("You are Aetherion"))
        self.assertFalse(any("model" in k and k != "memory_contract" for k in a.identity))
        doc = json.loads((home / "identity" / "identity.json").read_text())
        doc["charter"] = "You are Aetherion (owner-edited)."
        (home / "identity" / "identity.json").write_text(json.dumps(doc))
        self.assertEqual(identity.IdentityLayer(home).identity["charter"], "You are Aetherion (owner-edited).")

    def test_prepare_adds_identity_only_when_no_system_message(self):
        layer = identity.IdentityLayer(Path(tempfile.mkdtemp()))
        out = layer.prepare({"messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(out["messages"][0]["role"], "system")
        mine = {"messages": [{"role": "system", "content": "caller"}, {"role": "user", "content": "hi"}]}
        self.assertEqual(layer.prepare(mine), mine)
        off = identity.IdentityLayer(Path(tempfile.mkdtemp()), inject=False)
        self.assertEqual(len(off.prepare({"messages": [{"role": "user", "content": "x"}]})["messages"]), 1)


class MemoryTests(unittest.TestCase):
    def test_lock_does_not_create_directory_through_memory_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            layer = identity.IdentityLayer(home, journal=True)
            target = home / "outside"
            target.mkdir()
            try:
                (home / "memory").symlink_to(target, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")
            with self.assertRaises(OSError):
                layer.append(None, "user", "synthetic")
            self.assertEqual(list(target.iterdir()), [])

    def test_checkpoint_does_not_follow_predictable_temp_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            layer = identity.IdentityLayer(home, journal=True)
            layer.append(None, "user", "first")
            scope = home / "memory" / "local-owner"
            target = home / "sentinel"
            target.write_text("unchanged")
            try:
                (scope / "branches.tmp").symlink_to(target)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")
            layer.append(None, "user", "second")
            self.assertEqual(target.read_text(), "unchanged")
            self.assertEqual(json.loads((scope / "branches.json").read_text())["latest_seq"], 2)

    def test_checkpoint_read_refuses_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            layer = identity.IdentityLayer(home, journal=True)
            layer.append(None, "user", "first")
            checkpoint = home / "memory" / "local-owner" / "branches.json"
            target = home / "sentinel"
            target.write_text('{"boundaries": []}')
            checkpoint.unlink()
            try:
                checkpoint.symlink_to(target)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")
            with self.assertRaises(OSError):
                layer._update_branches(checkpoint.parent, 2)
            self.assertTrue(checkpoint.is_symlink())
            self.assertEqual(target.read_text(), '{"boundaries": []}')

    def test_journal_off_by_default(self):
        layer = identity.IdentityLayer(Path(tempfile.mkdtemp()))
        self.assertIsNone(layer.append(None, "user", "hello"))
        self.assertEqual(layer.scopes(), [])

    def test_hash_chain_fibonacci_branches_and_tamper_detection(self):
        home = Path(tempfile.mkdtemp())
        model = {"model_id": "m1", "model_sha256": "a" * 64, "edition": "community"}
        layer = identity.IdentityLayer(home, journal=True, model_info=lambda: model)
        for i in range(14):
            layer.append(None, "user" if i % 2 == 0 else "assistant", f"turn {i}")
        self.assertEqual(layer.verify(None), {"ok": True, "records": 14, "head": layer.records(None)[-1]["hash"]})
        branches = json.loads((home / "memory" / "local-owner" / "branches.json").read_text())
        self.assertEqual([b["turns"] for b in branches["boundaries"]], [1, 2, 3, 5, 8, 13])
        self.assertTrue(all(b["status"] == "unsummarized" for b in branches["boundaries"]))
        roots = home / "memory" / "local-owner" / "roots.jsonl"
        lines = roots.read_text().splitlines()
        rec = json.loads(lines[4])
        rec["content"] = "rewritten history"
        lines[4] = json.dumps(rec, sort_keys=True)
        roots.write_text("\n".join(lines) + "\n")
        self.assertEqual(layer.verify(None)["broken_at"], 5)

    def test_verify_rejects_malformed_and_wrong_scope_records(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            layer = identity.IdentityLayer(home, journal=True)
            layer.append(None, "user", "synthetic")
            roots = home / "memory/local-owner/roots.jsonl"
            original = roots.read_bytes()
            record = json.loads(original)
            variants = [b"null\n", b"[]\n", original.rstrip(b"\n"), b"\n" + original]
            for key, value in (("scope", "other-scope"), ("schema", "other-schema"), ("seq", True)):
                changed = dict(record, **{key: value})
                changed["hash"] = layer._hash(changed)
                variants.append((json.dumps(changed) + "\n").encode())
            for raw in variants:
                with self.subTest(raw=raw[:60]):
                    roots.write_bytes(raw)
                    self.assertFalse(layer.verify(None)["ok"])
                    self.assertEqual(layer.verify(None)["broken_at"], 1)
            roots.write_bytes(original)
            self.assertTrue(layer.verify(None)["ok"])

    def test_verify_refuses_dangling_journal_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            layer = identity.IdentityLayer(home, journal=True)
            layer.append(None, "user", "synthetic")
            roots = home / "memory/local-owner/roots.jsonl"
            roots.unlink()
            try:
                roots.symlink_to(home / "missing")
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")
            self.assertFalse(layer.verify(None)["ok"])
            self.assertTrue(roots.is_symlink())
            self.assertIn("local-owner", layer.scopes())
            self.assertFalse(all(layer.verify_scope(sc)["ok"] for sc in layer.scopes()))

    def test_memory_survives_model_swap_and_records_provenance(self):
        home = Path(tempfile.mkdtemp())
        layout = install.Layout(home)
        layout.ensure()
        current = {"model_id": "qwen2.5-1.5b-instruct-q4km", "model_sha256": "1" * 64, "edition": "community"}
        layer = identity.IdentityLayer(home, journal=True, model_info=lambda: current)
        layer.append(None, "user", "remember: the garden is on the east side")
        install.activate(layout, dict(current))
        current = {"model_id": "olmo-2-0425-1b-instruct-q4km", "model_sha256": "2" * 64, "edition": "community"}
        install.activate(layout, dict(current))   # model switch
        install.rollback(layout)                  # and a rollback
        again = identity.IdentityLayer(home, journal=True, model_info=lambda: current)
        again.append(None, "user", "what side is the garden on?")
        recs = again.records(None)
        self.assertEqual(recs[0]["content"], "remember: the garden is on the east side")
        self.assertEqual([r["model"]["id"] for r in recs], ["qwen2.5-1.5b-instruct-q4km", "olmo-2-0425-1b-instruct-q4km"])
        self.assertTrue(again.verify(None)["ok"])
        self.assertEqual(again.identity, layer.identity)

    def test_trust_domains_are_separate(self):
        layer = identity.IdentityLayer(Path(tempfile.mkdtemp()), journal=True)
        layer.append("https://aifreedomtrust.com", "user", "a")
        layer.append("https://feat-x.aifreedomtrust.pages.dev", "user", "b")
        layer.append(None, "user", "c")
        self.assertEqual(len(layer.scopes()), 3)
        self.assertEqual([r["content"] for r in layer.records("https://aifreedomtrust.com")], ["a"])
        self.assertNotEqual(identity.scope_for("https://a.example"), identity.scope_for("https://a_example"))

    def test_budget_weights_and_minimums(self):
        b = identity.budget(8888)
        # 34:21:13:21:8 of 97 parts
        self.assertEqual((b["recent"], b["retrieved"], b["summaries"], b["output"], b["system"]),
                         (3115, 1924, 1191, 1924, 733))
        small = identity.budget(256)
        self.assertGreaterEqual(small["system"], 64)
        self.assertGreaterEqual(small["output"], 128)
        self.assertLessEqual(sum(small[k] for k in identity.BUDGET_WEIGHTS), 256)
        with self.assertRaises(ValueError):
            identity.budget(100)
        self.assertEqual(identity.fibonacci_boundaries(21), [1, 2, 3, 5, 8, 13, 21])

    def test_recall_scoped_and_verified(self):
        with tempfile.TemporaryDirectory() as directory:
            layer = identity.IdentityLayer(Path(directory), journal=True)
            layer.append(None, "user", "The garden is east.")
            layer.append(None, "assistant", "The garden is west.")
            layer.append("https://aifreedomtrust.com", "user", "The garden is north.")
            result = layer.recall(None, "garden")
            self.assertEqual(result["status"], "verified")
            self.assertEqual([m["excerpt"] for m in result["matches"]], ["The garden is east."])
            self.assertEqual(layer.recall("https://aifreedomtrust.com", "garden")["matches"][0]["excerpt"], "The garden is north.")
            self.assertEqual(layer.recall("https://other.example", "garden")["status"], "empty")
            roots = Path(directory) / "memory/local-owner/roots.jsonl"
            roots.write_text(roots.read_text().replace("east", "south"))
            self.assertEqual(layer.recall(None, "garden")["status"], "integrity_failed")
            self.assertEqual(layer.recall(None, "garden")["matches"], [])

    def test_recall_survives_case_folding_that_moves_word_boundaries(self):
        with tempfile.TemporaryDirectory() as directory:
            layer = identity.IdentityLayer(Path(directory), journal=True)
            layer.append(None, "user", "Ziyaret İstanbul next spring.")
            result = layer.recall(None, "i̇stanbul")  # scores via case folding, which splits "İ"
            self.assertEqual(result["status"], "verified")
            self.assertEqual(len(result["matches"]), 1)
            self.assertIn("stanbul", result["matches"][0]["excerpt"])

    def test_deeply_nested_tampered_line_is_an_integrity_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            layer = identity.IdentityLayer(Path(directory), journal=True)
            layer.append(None, "user", "The garden is east.")
            roots = Path(directory) / "memory/local-owner/roots.jsonl"
            roots.write_text("[" * 200000 + "]" * 200000 + "\n")
            self.assertEqual(layer.recall(None, "garden")["status"], "integrity_failed")

    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires POSIX FIFO support")
    def test_recall_verify_and_tail_refuse_fifo_without_blocking(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            layer = identity.IdentityLayer(home, journal=True)
            layer.append(None, "user", "fixture")
            roots = home / "memory/local-owner/roots.jsonl"
            roots.unlink()
            os.mkfifo(roots)
            code = (
                "import sys, json\n"
                "from pathlib import Path\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "from aetherion_bootstrap import identity\n"
                "layer = identity.IdentityLayer(Path(sys.argv[2]), journal=True)\n"
                "print(json.dumps(layer.recall(None, 'fixture')))\n"
                "print(json.dumps(layer.verify(None)))\n"
                "try:\n"
                "    layer.append(None, 'user', 'fixture')\n"
                "except OSError:\n"
                "    print('append refused')\n"
            )
            result = subprocess.run([sys.executable, "-I", "-c", code,
                                     str(ROOT / "runtime" / "bootstrap"), str(home)],
                                    capture_output=True, text=True, timeout=10, check=True)
            lines = result.stdout.splitlines()
            self.assertEqual(json.loads(lines[0])["status"], "unavailable")
            self.assertFalse(json.loads(lines[1])["ok"])
            self.assertEqual(lines[2], "append refused")

    def test_recall_verify_and_tail_refuse_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            layer = identity.IdentityLayer(home, journal=True)
            layer.append(None, "user", "fixture")
            roots = home / "memory/local-owner/roots.jsonl"
            target = home / "outside.txt"
            target.write_bytes(roots.read_bytes())
            original = target.read_bytes()
            roots.unlink()
            roots.symlink_to(target)
            self.assertEqual(layer.recall(None, "fixture")["status"], "unavailable")
            self.assertFalse(layer.verify(None)["ok"])
            with self.assertRaises(OSError):
                layer.append(None, "user", "must not write")
            self.assertEqual(target.read_bytes(), original)

    def test_append_refuses_replacement_after_tail_read(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            layer = identity.IdentityLayer(home, journal=True)
            layer.append(None, "user", "fixture")
            roots = home / "memory/local-owner/roots.jsonl"
            old = roots.with_name("original.jsonl")
            outside = home / "outside.txt"
            outside.write_bytes(b"must not modify\n")
            tail = layer._tail_stream

            def replace_after_read(stream):
                result = tail(stream)
                roots.rename(old)
                roots.symlink_to(outside)
                return result

            with patch.object(layer, "_tail_stream", side_effect=replace_after_read):
                with self.assertRaises(OSError):
                    layer.append(None, "user", "must not write")
            self.assertEqual(outside.read_bytes(), b"must not modify\n")
            self.assertEqual(len(old.read_bytes().splitlines()), 1)

    @unittest.skipUnless(hasattr(os, "link"), "requires hard-link support")
    def test_append_refuses_hardlinked_journal(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            layer = identity.IdentityLayer(home, journal=True)
            layer.append(None, "user", "fixture")
            roots = home / "memory/local-owner/roots.jsonl"
            outside = home / "outside.txt"
            try:
                os.link(roots, outside)
            except OSError:
                self.skipTest("filesystem does not support hard links")
            original = outside.read_bytes()
            with self.assertRaises(OSError):
                layer.append(None, "user", "must not write")
            self.assertEqual(outside.read_bytes(), original)
            self.assertEqual(layer.recall(None, "fixture")["status"], "unavailable")

    def test_recall_limit_and_no_write(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            layer = identity.IdentityLayer(home)
            self.assertEqual(layer.recall(None, "garden")["status"], "empty")
            self.assertFalse((home / "memory").exists())
            roots = home / "memory/local-owner/roots.jsonl"
            roots.parent.mkdir(parents=True)
            roots.write_bytes(b"x" * (4 * 1024 * 1024 + 1))
            self.assertEqual(layer.recall(None, "garden")["status"], "journal_limit")
            with self.assertRaises(ValueError):
                layer.recall(None, " ")

    def test_cli_memory_verify(self):
        home = Path(tempfile.mkdtemp())
        layer = identity.IdentityLayer(home, journal=True)
        layer.append(None, "user", "x")
        self.assertEqual(cli.main(["--home", str(home), "memory", "verify"]), 0)
        roots = home / "memory" / "local-owner" / "roots.jsonl"
        roots.write_text(roots.read_text().replace('"x"', '"y"'))
        self.assertEqual(cli.main(["--home", str(home), "memory", "verify"]), 8)

    def test_journal_continues_verified_across_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            first = identity.IdentityLayer(home, journal=True)
            first.append_turn(None, "My dog is called Orion.", "Noted.")
            head = first.verify(None)["head"]
            again = identity.IdentityLayer(home, journal=True)  # a new process after restart
            self.assertEqual(again.verify(None), {"ok": True, "records": 2, "head": head})
            again.append(None, "user", "Orion likes the river.")
            self.assertEqual(again.verify(None)["records"], 3)
            self.assertEqual(again.records(None)[2]["prev"], head)
            self.assertEqual(len(again.recall(None, "orion")["matches"]), 2)

    def test_withdrawn_consent_writes_nothing_and_keeps_existing_journal(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            identity.IdentityLayer(home, journal=True).append(None, "user", "Keep this.")
            withdrawn = identity.IdentityLayer(home, journal=False)
            self.assertIsNone(withdrawn.append(None, "user", "Do not keep this."))
            withdrawn.append_turn("https://aifreedomtrust.com", "nor this", "nor this reply")
            self.assertEqual(withdrawn.scopes(), ["local-owner"])
            self.assertEqual([r["content"] for r in withdrawn.records(None)], ["Keep this."])

    def test_forget_deletes_only_the_named_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            layer = identity.IdentityLayer(home, journal=True)
            layer.append_turn(None, "local fact", "ok")
            site = "https://aifreedomtrust.com"
            layer.append(site, "user", "site fact")
            site_scope = identity.scope_for(site)
            self.assertEqual(layer.forget_scope("local-owner"), {"scope": "local-owner", "status": "deleted", "deleted_records": 2})
            self.assertFalse((home / "memory" / "local-owner").exists())
            self.assertEqual(layer.recall(None, "fact")["status"], "empty")
            self.assertEqual(layer.scopes(), [site_scope])
            self.assertTrue(layer.verify_scope(site_scope)["ok"])
            self.assertEqual(layer.forget_scope("local-owner")["status"], "absent")
            for bad in ("", "..", "../identity", "a/b", "a\\b"):
                with self.assertRaises(ValueError):
                    layer.forget_scope(bad)
            self.assertTrue((home / "identity" / "identity.json").exists())
            # A new journal after deletion starts a fresh, valid chain.
            layer.append(None, "user", "new start")
            self.assertEqual(layer.verify(None), {"ok": True, "records": 1, "head": layer.records(None)[0]["hash"]})

    def test_forget_refuses_symlinks_and_special_files_without_reading_them(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            layer = identity.IdentityLayer(home, journal=True)
            layer.append(None, "user", "x")
            roots = home / "memory" / "local-owner" / "roots.jsonl"
            secret = home / "outside.txt"
            secret.write_text("not memory\n" * 3)
            roots.unlink()
            roots.symlink_to(secret)
            with self.assertRaises(ValueError):
                layer.forget_scope("local-owner")
            self.assertTrue(roots.is_symlink() and secret.read_text() == "not memory\n" * 3)
            roots.unlink()
            os.mkfifo(roots)  # would block a plain read() forever
            with self.assertRaises(ValueError):
                layer.forget_scope("local-owner")
            roots.unlink()
            other = home / "elsewhere"
            other.mkdir()
            (other / "roots.jsonl").write_text("{}\n")
            linked = home / "memory" / "linked-scope"
            linked.symlink_to(other, target_is_directory=True)
            with self.assertRaises(ValueError):
                layer.forget_scope("linked-scope")
            self.assertTrue((other / "roots.jsonl").exists())
            for bad in (".locks", ".hidden", "a\x00b"):
                with self.assertRaises(ValueError):
                    layer.forget_scope(bad)

    def test_forget_oversized_journal_deletes_without_counting(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            layer = identity.IdentityLayer(home, journal=True)
            layer.append(None, "user", "x")
            roots = home / "memory" / "local-owner" / "roots.jsonl"
            with roots.open("ab") as fh:
                fh.write(b"y\n" * (identity.MAX_JOURNAL_BYTES // 2 + 1))
            self.assertEqual(layer.forget_scope("local-owner"),
                             {"scope": "local-owner", "status": "deleted", "deleted_records": None})
            self.assertFalse(roots.exists())

    def test_forget_waits_for_another_instance_holding_the_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            writer = identity.IdentityLayer(home, journal=True)
            eraser = identity.IdentityLayer(home, journal=True)  # separate lock objects, like the CLI
            writer.append(None, "user", "first")
            held, done, result = threading.Event(), threading.Event(), {}

            def hold_and_write():
                with writer._scope_lock("local-owner"):
                    held.set()
                    time.sleep(0.4)
                    writer._append_locked(None, "user", "written while erase waits", None)

            def erase():
                held.wait(5)
                result["r"] = eraser.forget_scope("local-owner")
                done.set()

            threads = [threading.Thread(target=hold_and_write), threading.Thread(target=erase)]
            for t in threads:
                t.start()
            self.assertFalse(done.wait(0.2), "erase must wait for the in-flight write")
            for t in threads:
                t.join(10)
            self.assertEqual(result["r"]["deleted_records"], 2, "the waited-for record is erased too")
            self.assertEqual(writer.scopes(), [])

    def test_forget_and_append_across_processes(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            identity.IdentityLayer(home, journal=True).append(None, "user", "before")
            ready = home / "ready"
            code = (
                "import sys, time\n"
                "from pathlib import Path\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "from aetherion_bootstrap import identity\n"
                "home = Path(sys.argv[2])\n"
                "layer = identity.IdentityLayer(home, journal=True)\n"
                "with layer._scope_lock('local-owner'):\n"
                "    (home / 'ready').write_text('1')\n"
                "    time.sleep(0.5)\n"
                "    layer._append_locked(None, 'user', 'other process', None)\n"
                "deadline = time.monotonic() + 15\n"
                "while not (home / 'first-erase-done').exists():\n"
                "    if time.monotonic() >= deadline: raise TimeoutError('first erase not completed')\n"
                "    time.sleep(0.01)\n"
                "for i in range(150):\n"
                "    layer.append_turn(None, 'q%d' % i, 'a%d' % i)\n"
            )
            proc = subprocess.Popen([sys.executable, "-I", "-c", code, str(ROOT / "runtime" / "bootstrap"), str(home)],
                                    stderr=subprocess.PIPE)
            deadline = time.time() + 10
            while not ready.exists() and time.time() < deadline:
                time.sleep(0.01)
            eraser = identity.IdentityLayer(home, journal=False)
            first = eraser.forget_scope("local-owner")
            self.assertEqual(first["deleted_records"], 2, "waited for the other process's record")
            (home / "first-erase-done").touch()
            for _ in range(20):
                eraser.forget_scope("local-owner")
                time.sleep(0.005)
            _, err = proc.communicate(timeout=60)
            self.assertEqual(proc.returncode, 0, err.decode())
            result = eraser.verify(None)
            self.assertTrue(result["ok"], result)
            records = eraser.records(None)
            # Whatever survived is a complete, gap-free chain of whole question/answer turns.
            self.assertEqual([r["seq"] for r in records], list(range(1, len(records) + 1)))
            self.assertEqual([r["role"] for r in records], ["user", "assistant"] * (len(records) // 2))

    def test_cli_memory_forget(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            identity.IdentityLayer(home, journal=True).append(None, "user", "x")
            self.assertEqual(cli.main(["--home", str(home), "memory", "forget", "local-owner"]), 0)
            self.assertEqual(cli.main(["--home", str(home), "memory", "forget", "local-owner"]), 8)
            self.assertEqual(cli.main(["--home", str(home), "memory", "forget"]), 2)
            self.assertEqual(cli.main(["--home", str(home), "memory", "forget", "../identity"]), 2)
            self.assertTrue((home / "identity" / "identity.json").exists())


    def test_cli_memory_stats_reports_unsafe_scopes_without_crashing(self):
        import contextlib
        import io
        cases = ("dangling_roots", "loop_roots", "dangling_scope_dir", "scope_file_symlink")
        for case in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                home = Path(directory)
                layer = identity.IdentityLayer(home, journal=True)
                layer.append(None, "user", "synthetic")
                scope = home / "memory" / "local-owner"
                roots = scope / "roots.jsonl"
                try:
                    if case == "dangling_roots":
                        roots.unlink()
                        roots.symlink_to(home / "missing")
                    elif case == "loop_roots":
                        roots.unlink()
                        roots.symlink_to(roots)
                    else:
                        for child in scope.iterdir():
                            child.unlink()
                        scope.rmdir()
                        if case == "dangling_scope_dir":
                            scope.symlink_to(home / "missing-dir")
                        else:
                            target = home / "scope-is-a-file"
                            target.write_text("not a directory\n")
                            scope.symlink_to(target)
                except (OSError, NotImplementedError):
                    self.skipTest("symlinks unavailable")
                self.assertIn("local-owner", layer.scopes())
                self.assertIsNone(layer.scope_record_count("local-owner"))
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = cli.main(["--home", str(home), "memory", "stats"])
                self.assertEqual(code, 8)
                report = json.loads(out.getvalue())
                self.assertIsNone(report["journal_scopes"]["local-owner"])
                self.assertEqual(report["unreadable_scopes"], ["local-owner"])
                # memory verify still fails closed on the same state.
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(cli.main(["--home", str(home), "memory", "verify"]), 8)
                self.assertFalse(layer.verify_scope("local-owner")["ok"])
                # memory forget still refuses to delete through the link.
                with self.assertRaises(ValueError):
                    layer.forget_scope("local-owner")
                self.assertTrue(scope.is_symlink() or roots.is_symlink())

    def test_cli_memory_stats_healthy_and_missing_scopes_unchanged(self):
        import contextlib
        import io
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["--home", str(home), "memory", "stats"]), 0)
            self.assertEqual(json.loads(out.getvalue())["journal_scopes"], {})
            identity.IdentityLayer(home, journal=True).append(None, "user", "synthetic")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["--home", str(home), "memory", "stats"]), 0)
            report = json.loads(out.getvalue())
            self.assertEqual(report["journal_scopes"], {"local-owner": 1})
            self.assertNotIn("unreadable_scopes", report)


class GatewayIntegrationTests(unittest.TestCase):
    """Real gateway + fake loopback upstream: identity injection and consent-gated journaling."""

    def setUp(self):
        self.seen = []
        outer = self

        class Upstream(BaseHTTPRequestHandler):
            def log_message(self, *a):
                return

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.seen.append(body)
                if body.get("stream"):
                    data = (b'data: {"choices":[{"delta":{"content":"Can"}}]}\n\n'
                            b'data: {"choices":[{"delta":{"content":"berra"}}]}\n\ndata: [DONE]\n\n')
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    self.wfile.write(data)
                    return
                data = json.dumps({"choices": [{"message": {"role": "assistant", "content": "Canberra"}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.up = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        threading.Thread(target=self.up.serve_forever, daemon=True).start()
        self.addCleanup(self.up.server_close)
        self.addCleanup(self.up.shutdown)

    def gw(self, layer):
        st = gateway.GatewayState(port=0, upstream_port=self.up.server_address[1], upstream_key="k",
                                  owner_token="owner", allowed_origins=["https://aifreedomtrust.com"], identity=layer)
        srv = gateway.serve(st)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return st

    def chat(self, st, body):
        data = json.dumps(body).encode()
        conn = http.client.HTTPConnection("127.0.0.1", st.port, timeout=5)
        conn.request("POST", "/v1/chat/completions", body=data,
                     headers={"Host": f"127.0.0.1:{st.port}", "Authorization": "Bearer owner",
                              "Content-Type": "application/json", "Content-Length": str(len(data))})
        resp = conn.getresponse()
        return resp.status, resp.read()

    def test_identity_injected_and_journal_off(self):
        home = Path(tempfile.mkdtemp())
        st = self.gw(identity.IdentityLayer(home))
        status, _ = self.chat(st, {"messages": [{"role": "user", "content": "Capital of Australia?"}], "max_tokens": 4})
        self.assertEqual(status, 200)
        self.assertEqual(self.seen[-1]["messages"][0]["role"], "system")
        self.assertIn("Aetherion", self.seen[-1]["messages"][0]["content"])
        self.assertFalse((home / "memory").exists())

    def test_journal_with_consent_json_and_stream(self):
        home = Path(tempfile.mkdtemp())
        layer = identity.IdentityLayer(home, journal=True, model_info=lambda: {"model_id": "m", "model_sha256": "f" * 64})
        st = self.gw(layer)
        self.chat(st, {"messages": [{"role": "user", "content": "Capital of Australia?"}], "max_tokens": 4})
        self.chat(st, {"messages": [{"role": "user", "content": "Again, streamed"}], "max_tokens": 4, "stream": True})
        recs = layer.records(None)
        self.assertEqual([(r["role"], r["content"]) for r in recs],
                         [("user", "Capital of Australia?"), ("assistant", "Canberra"),
                          ("user", "Again, streamed"), ("assistant", "Canberra")])
        self.assertTrue(layer.verify(None)["ok"])


if __name__ == "__main__":
    unittest.main()
