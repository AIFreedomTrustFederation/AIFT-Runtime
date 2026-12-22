"""Model-agnostic Aetherion identity and persistent memory (first slice of aift.memory.fibonacci.v1).

What this is aligned with (existing, not invented here):
* AIFT-OS docs/platform/fibonacci-intelligence-memory-training.md, contract ``aift.memory.fibonacci.v1``
  (proposed 2026-11-22): append-only "roots", scoped "trunk", rolling "branches" at Fibonacci
  boundaries 1, 2, 3, 5, 8, 13, ..., heuristic budget weights 34:21:13:21:8, originals stay
  authoritative and derived summaries/indexes are disposable and rebuildable.
* AIFT-OS internal/uxi/engine.go systemPrompt() and AIFT-Runtime runtime/ai/chat.sh: the existing
  "You are Aetherion ..." identity wording and its truthfulness rules.
* mobox federation/ index (federation.manifest.json, knowledge-base/): Federation knowledge sources,
  referenced by path, not copied.

What is new here: one storage layout under ``$AETHERION_HOME`` that lives *outside* models/ and
runtimes/, so installs, model switches and rollbacks never touch it, plus:

* ``identity/identity.json`` (aift.aetherion.identity.v1): name, charter, knowledge source pointers.
  It has no model fields, and the same identity is applied to whichever model is active.
* ``memory/<scope>/roots.jsonl``: an append-only, SHA-256 hash-chained journal, one scope per
  trust domain (browser origin or "local-owner"), so different origins are never conflated. Each
  record carries the model id/digest that produced it as provenance only.
* ``memory/<scope>/branches.json``: Fibonacci checkpoint boundaries over the journal. Summaries
  are NOT generated in this slice (status "unsummarized"), so no model output is fabricated or presented as
  memory.
* ``budget()``: the 34:21:13:21:8 planner with system and output minimums enforced first.

Journaling is OFF unless the owner enables it explicitly (consent). Identity injection only fills
in a system message when a request has none. It never overrides one the caller sent.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

try:  # POSIX
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt

SCHEMA_IDENTITY = "aift.aetherion.identity.v1"
SCHEMA_ROOT = "aift.memory.fibonacci.v1#root"
GENESIS_HASH = "0" * 64
BUDGET_WEIGHTS = {"recent": 34, "retrieved": 21, "summaries": 13, "output": 21, "system": 8}
MAX_JOURNAL_BYTES = 4 * 1024 * 1024  # recall and erase never read more than this
LOCKS_DIR = ".locks"  # never a scope name: scope_for() output cannot start with "."

DEFAULT_CHARTER = (
    "You are Aetherion, the local, sovereign assistant of the AI Freedom Trust Federation, running on "
    "this person's own device. Be truthful, local-first, concise and evidence-aware. Do not claim that an "
    "action ran unless an execution result proves it. Distinguish observed, inferred, planned and blocked "
    "states. Recommend plans; humans consent and act."
)
DEFAULT_KNOWLEDGE = [
    {"repo": "AIFreedomTrustFederation/mobox", "path": "federation/federation.manifest.json",
     "role": "Federation repository/concept/agent index"},
    {"repo": "AIFreedomTrustFederation/mobox", "path": "federation/knowledge-base/mysterion-seed.md",
     "role": "Mysterion knowledge seed"},
    {"repo": "AIFreedomTrustFederation/AIFT-OS", "path": "docs/platform/fibonacci-intelligence-memory-training.md",
     "role": "aift.memory.fibonacci.v1 contract"},
]
_SCOPE_RE = re.compile(r"[^a-z0-9._-]+")


def fibonacci_boundaries(limit: int) -> list[int]:
    out, a, b = [], 1, 2
    while a <= limit:
        out.append(a)
        a, b = b, a + b
    return out


def scope_for(origin: str | None) -> str:
    """Trust-domain scope directory name: 'local-owner' for no Origin, else a sanitized origin."""
    if not origin:
        return "local-owner"
    name = _SCOPE_RE.sub("_", origin.lower().replace("://", "__"))
    return name[:120] + "-" + hashlib.sha256(origin.encode()).hexdigest()[:8]


def budget(context_tokens: int, *, system_min: int = 64, output_min: int = 128) -> dict:
    """Split one request's observed usable context with the contract's heuristic weights."""
    if context_tokens < system_min + output_min + 1:
        raise ValueError(f"context {context_tokens} cannot hold the system ({system_min}) and output ({output_min}) minimums")
    total = sum(BUDGET_WEIGHTS.values())
    raw = {k: context_tokens * w // total for k, w in BUDGET_WEIGHTS.items()}
    raw["system"] = max(raw["system"], system_min)
    raw["output"] = max(raw["output"], output_min)
    over = sum(raw.values()) - context_tokens
    for k in ("summaries", "retrieved", "recent"):  # take any excess from derived material first
        if over <= 0:
            break
        cut = min(over, raw[k])
        raw[k] -= cut
        over -= cut
    raw["context_tokens"] = context_tokens
    return raw


class IdentityLayer:
    def __init__(self, home: Path, *, journal: bool = False, inject: bool = True, model_info=None):
        self.home = Path(home)
        self.identity_dir = self.home / "identity"
        self.memory_dir = self.home / "memory"
        self.journal_enabled = journal
        self.inject = inject
        self.model_info = model_info or (lambda: {})
        self._lock = threading.RLock()  # re-entrant: append_turn holds it across both records
        self.identity = self._load_or_create_identity()

    # --- identity -------------------------------------------------------------------------------
    def _load_or_create_identity(self) -> dict:
        path = self.identity_dir / "identity.json"
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("schema") != SCHEMA_IDENTITY or not isinstance(data.get("charter"), str):
                raise ValueError(f"{path}: not an {SCHEMA_IDENTITY} document")
            return data
        data = {"schema": SCHEMA_IDENTITY, "name": "Aetherion", "created_at": int(time.time()),
                "charter": DEFAULT_CHARTER, "knowledge_sources": DEFAULT_KNOWLEDGE,
                "memory_contract": "aift.memory.fibonacci.v1 (AIFT-OS, proposed)",
                "note": "Model-agnostic: no model id or weights are part of the identity."}
        self.identity_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        return data

    def prepare(self, body: dict) -> dict:
        """Add the identity as the system message if (and only if) the caller sent none."""
        msgs = body.get("messages")
        if not self.inject or not isinstance(msgs, list):
            return body
        if any(isinstance(m, dict) and m.get("role") == "system" for m in msgs):
            return body
        return {**body, "messages": [{"role": "system", "content": self.identity["charter"]}] + msgs}

    # --- memory ---------------------------------------------------------------------------------
    def _scope_dir(self, origin: str | None) -> Path:
        d = self.memory_dir / scope_for(origin)
        d.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.memory_dir, 0o700)
        except OSError:
            pass
        return d

    @staticmethod
    def _hash(record: dict) -> str:
        body = {k: v for k, v in record.items() if k != "hash"}
        return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    @contextmanager
    def _open_roots(self, roots: Path, *, append=False):
        """Open a regular journal; read and append use the same descriptor.

        POSIX directory-relative no-follow opens prevent symlink traversal at
        the memory and scope directory boundaries. O_NONBLOCK prevents FIFO
        opens from hanging. The checked fallback rejects nonregular paths.
        This is not protection from arbitrary same-UID filesystem mutation.
        """
        scope = roots.parent.name
        if roots.parent.parent != self.memory_dir or scope in ("", ".", ".."):
            raise OSError("invalid journal scope")
        flags = (os.O_RDWR | os.O_APPEND if append else os.O_RDONLY)
        flags |= getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)

        def open_regular(path, **kwargs):
            if append:
                try:
                    return os.open(path, flags, **kwargs)
                except FileNotFoundError:
                    return os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o600, **kwargs)
            return os.open(path, flags, **kwargs)

        if os.open in os.supports_dir_fd and hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW"):
            dirflags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            memory_fd = os.open(self.memory_dir, dirflags)
            try:
                scope_fd = os.open(scope, dirflags, dir_fd=memory_fd)
                try:
                    fd = open_regular(roots.name, dir_fd=scope_fd)
                finally:
                    os.close(scope_fd)
            finally:
                os.close(memory_fd)
        else:
            for directory in (self.memory_dir, roots.parent):
                if not stat.S_ISDIR(os.lstat(directory).st_mode):
                    raise OSError("unsafe journal directory")
            try:
                before = os.lstat(roots)
            except FileNotFoundError:
                if not append:
                    raise
                before = None
            if before is not None and not stat.S_ISREG(before.st_mode):
                raise OSError("journal is not a regular file")
            fd = (os.open(roots, flags | os.O_CREAT | os.O_EXCL, 0o600)
                  if before is None else os.open(roots, flags))
            try:
                after = os.lstat(roots)
                current = os.fstat(fd)
                if (not stat.S_ISREG(after.st_mode) or not os.path.samestat(after, current)
                        or (before is not None and not os.path.samestat(before, current))):
                    raise OSError("journal changed during open")
            except BaseException:
                os.close(fd)
                raise
        try:
            current = os.fstat(fd)
            if not stat.S_ISREG(current.st_mode) or current.st_nlink != 1:
                raise OSError("journal is not a singly linked regular file")
            with os.fdopen(fd, "r+b" if append else "rb", closefd=False) as stream:
                yield stream
        finally:
            os.close(fd)

    @contextmanager
    def _open_roots_read(self, roots: Path):
        with self._open_roots(roots) as stream:
            yield stream

    def _tail_stream(self, stream) -> tuple[int, str]:
        stream.seek(0)
        last = None
        for line in stream:
            if line.strip():
                last = line
        if not last:
            return 0, GENESIS_HASH
        rec = json.loads(last)
        return rec["seq"], rec["hash"]

    def _tail(self, roots: Path) -> tuple[int, str]:
        try:
            with self._open_roots_read(roots) as stream:
                return self._tail_stream(stream)
        except FileNotFoundError:
            return 0, GENESIS_HASH

    @contextmanager
    def _scope_lock(self, scope: str):
        """Exclusive lock on one scope, shared by every process using this home.

        Append, checkpoint, verified read and erase of a scope all hold it, so a CLI ``memory
        forget`` cannot interleave with a running gateway's journal write. The lock file lives in
        ``memory/.locks/``, which erase never removes, so a waiter never holds a deleted inode.
        """
        with self._lock:
            locks = self.memory_dir / LOCKS_DIR
            if not scope or scope in (".", "..") or Path(scope).name != scope or "/" in scope or "\\" in scope:
                raise OSError("invalid lock scope")
            flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            if os.open in os.supports_dir_fd and hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW"):
                dirflags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                self.memory_dir.mkdir(mode=0o700, exist_ok=True)
                memory_fd = os.open(self.memory_dir, dirflags)
                try:
                    try:
                        os.mkdir(LOCKS_DIR, mode=0o700, dir_fd=memory_fd)
                    except FileExistsError:
                        pass
                    locks_fd = os.open(LOCKS_DIR, dirflags, dir_fd=memory_fd)
                    try:
                        fd = os.open(f"{scope}.lock", flags, 0o600, dir_fd=locks_fd)
                    finally:
                        os.close(locks_fd)
                finally:
                    os.close(memory_fd)
            else:
                self.memory_dir.mkdir(mode=0o700, exist_ok=True)
                if not stat.S_ISDIR(os.lstat(self.memory_dir).st_mode):
                    raise OSError("unsafe memory directory")
                locks.mkdir(mode=0o700, exist_ok=True)
                if not stat.S_ISDIR(os.lstat(locks).st_mode):
                    raise OSError("unsafe memory lock directory")
                fd = os.open(locks / f"{scope}.lock", flags, 0o600)
            try:
                current = os.fstat(fd)
                if not stat.S_ISREG(current.st_mode) or current.st_nlink != 1:
                    raise OSError("scope lock is not a singly linked regular file")
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                else:
                    while True:
                        try:
                            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                            break
                        except OSError:
                            continue  # LK_LOCK gives up after ~10 s; keep waiting
                try:
                    yield
                finally:
                    if fcntl is not None:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    else:
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            finally:
                os.close(fd)

    def append_turn(self, origin: str | None, user: str | None, reply: str | None) -> None:
        """Append a user turn and its reply adjacently, even with concurrent requests or processes."""
        if not self.journal_enabled or not (user or reply):
            return
        with self._scope_lock(scope_for(origin)):
            if user:
                self._append_locked(origin, "user", user, None)
            if reply:
                self._append_locked(origin, "assistant", reply, None)

    def append(self, origin: str | None, role: str, content: str, session: str | None = None) -> dict | None:
        if not self.journal_enabled:
            return None
        with self._scope_lock(scope_for(origin)):
            return self._append_locked(origin, role, content, session)

    def _append_locked(self, origin: str | None, role: str, content: str, session: str | None) -> dict:
        """Write one record; the caller holds ``_scope_lock(scope_for(origin))``."""
        d = self._scope_dir(origin)
        roots = d / "roots.jsonl"
        with self._open_roots(roots, append=True) as fh:
            seq, prev = self._tail_stream(fh)
            info = self.model_info() or {}
            rec = {"schema": SCHEMA_ROOT, "seq": seq + 1, "at": int(time.time()), "scope": scope_for(origin),
                   "session": session, "role": role, "content": content,
                   "content_sha256": hashlib.sha256(content.encode()).hexdigest(),
                   "model": {"id": info.get("model_id"), "sha256": info.get("model_sha256"),
                             "edition": info.get("edition")},
                   "prev": prev}
            rec["hash"] = self._hash(rec)
            # Check the currently named file before writing; a later rename
            # cannot redirect this already-open descriptor to a replacement.
            current = os.lstat(roots)
            opened = os.fstat(fh.fileno())
            if (not stat.S_ISREG(current.st_mode) or opened.st_nlink != 1
                    or not os.path.samestat(current, opened)):
                raise OSError("journal replaced during append")
            fh.seek(0, os.SEEK_END)
            fh.write((json.dumps(rec, sort_keys=True) + "\n").encode("utf-8"))
            fh.flush()
            os.fsync(fh.fileno())
        self._update_branches(d, rec["seq"])
        return rec

    def _update_branches(self, d: Path, seq: int) -> None:
        path = d / "branches.json"
        # Use the same checked descriptor admission as journal reads. A
        # checkpoint is derived data, not permission to read arbitrary files.
        try:
            with self._open_roots_read(path) as stream:
                raw = stream.read(MAX_JOURNAL_BYTES + 1)
                if len(raw) > MAX_JOURNAL_BYTES:
                    raise OSError("checkpoint exceeds size limit")
                data = json.loads(raw)
        except FileNotFoundError:
            data = {"boundaries": []}
        known = {b["turns"] for b in data["boundaries"]}
        for f in fibonacci_boundaries(seq):
            if f not in known:
                data["boundaries"].append({"turns": f, "span": [1, f], "status": "unsummarized"})
        data["boundaries"].sort(key=lambda b: b["turns"])
        data["latest_seq"] = seq
        # Checkpoints are derived from the journal; never write through a predictable temp path.
        fd, name = tempfile.mkstemp(prefix=".branches-", suffix=".tmp", dir=d)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(json.dumps(data, indent=2) + "\n")
            os.replace(name, path)
        finally:
            try:
                os.unlink(name)
            except FileNotFoundError:
                pass

    def records(self, origin: str | None) -> list[dict]:
        return self.scope_records(scope_for(origin))

    def scope_records(self, scope: str) -> list[dict]:
        roots = self.memory_dir / scope / "roots.jsonl"
        try:
            with self._open_roots_read(roots) as stream:
                return [json.loads(line) for line in stream if line.strip()]
        except FileNotFoundError:
            return []

    def scope_record_count(self, scope: str) -> int | None:
        """Records in one listed scope, or None when the journal cannot be read safely.

        `scopes()` also lists symlinked or dangling scopes so `verify` can fail closed on
        them. Reading those (or a malformed journal) raises `OSError`/`ValueError`; report
        them as unreadable instead of letting inspection commands crash.
        """
        try:
            return len(self.scope_records(scope))
        except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
            return None

    def verify(self, origin: str | None) -> dict:
        return self.verify_scope(scope_for(origin))

    def verify_scope(self, scope: str) -> dict:
        """Verify one journal's record structure, scope and hash chain."""
        empty = {"ok": True, "records": 0, "head": GENESIS_HASH}
        broken = {"ok": False, "records": 0, "broken_at": 1}
        if (not isinstance(scope, str) or not scope or scope.startswith(".")
                or "/" in scope or "\\" in scope or "\x00" in scope):
            return broken
        d = self.memory_dir / scope
        roots = d / "roots.jsonl"
        try:
            # lstat distinguishes a missing journal from a dangling symlink.
            for directory in (self.memory_dir, d):
                if not stat.S_ISDIR(os.lstat(directory).st_mode):
                    return broken
            if not stat.S_ISREG(os.lstat(roots).st_mode):
                return broken
        except FileNotFoundError:
            return empty
        except OSError:
            return broken
        prev, n = GENESIS_HASH, 0
        try:
            with self._scope_lock(scope), self._open_roots_read(roots) as stream:
                for n, line in enumerate(stream, 1):
                    rec = json.loads(line)
                    if (not line.endswith(b"\n") or not isinstance(rec, dict)
                            or rec.get("schema") != SCHEMA_ROOT or rec.get("scope") != scope
                            or type(rec.get("seq")) is not int or rec["seq"] != n
                            or rec.get("prev") != prev or not isinstance(rec.get("content"), str)
                            or self._hash(rec) != rec.get("hash")
                            or hashlib.sha256(rec["content"].encode()).hexdigest() != rec.get("content_sha256")):
                        return {"ok": False, "records": n, "broken_at": n}
                    prev = rec["hash"]
        except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
            return {"ok": False, "records": n, "broken_at": max(n, 1)}
        return {"ok": True, "records": n, "head": prev}

    def recall(self, origin: str | None, query: str) -> dict:
        """Explicit, bounded recall of verified user statements in one trust domain.

        Historical statements are not proof of current facts. No model summaries,
        cross-origin search, journal writes, or network requests are performed. When a journal
        exists, the read holds the scope lock so it never sees a half-written record.
        """
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 256:
            raise ValueError("recall query must contain 1–256 characters")
        words = set(re.findall(r"\w+", query.casefold())) - {"the", "a", "an", "is", "of", "to", "what", "was"}
        if not words:
            raise ValueError("recall requires a meaningful search term")
        scope = scope_for(origin)
        roots = self.memory_dir / scope / "roots.jsonl"
        result = {"scope": scope, "status": "empty", "records": 0, "matches": [],
                  "note": "Historical user statements only; not independently verified facts."}
        with self._lock:
            try:
                if roots.is_symlink() or roots.parent.is_symlink() or self.memory_dir.is_symlink():
                    return {**result, "status": "unavailable"}
                if not roots.exists():
                    return result
                with self._scope_lock(scope), self._open_roots_read(roots) as stream:
                    raw = stream.read(MAX_JOURNAL_BYTES + 1)
            except FileNotFoundError:
                return result
            except OSError:
                return {**result, "status": "unavailable"}
            if len(raw) > MAX_JOURNAL_BYTES:
                return {**result, "status": "journal_limit"}
            prev = GENESIS_HASH
            best = []
            try:
                if raw and not raw.endswith(b"\n"):
                    raise ValueError("incomplete journal")
                for n, line in enumerate(raw.splitlines(), 1):
                    rec = json.loads(line)
                    content = rec["content"]
                    if (rec["schema"] != SCHEMA_ROOT or rec["scope"] != scope or
                            type(rec["seq"]) is not int or rec["seq"] != n or rec["prev"] != prev or
                            not isinstance(content, str) or self._hash(rec) != rec["hash"] or
                            hashlib.sha256(content.encode()).hexdigest() != rec["content_sha256"]):
                        raise ValueError("invalid record")
                    prev = rec["hash"]
                    result["records"] = n
                    if rec["role"] != "user":
                        continue
                    tokens = set(re.findall(r"\w+", content.casefold()))
                    score = len(words & tokens)
                    if score:
                        # Select an excerpt near the first matching term.
                        # Match on the case-folded text (the same text the score used), so
                        # characters whose case folding changes word boundaries (e.g. "İ")
                        # cannot leave a scored record without an excerpt position.
                        folded = content.casefold()
                        hit = next((m for m in re.finditer(r"\w+", folded) if m.group() in words), None)
                        pos = hit.start() * len(content) // max(len(folded), 1) if hit else 0
                        start = max(0, pos - 100)
                        best.append((score, n, {"seq": n, "at": rec["at"], "hash": rec["hash"],
                                                "excerpt": content[start:start+320],
                                                "truncated": start > 0 or start+320 < len(content)}))
                        best = sorted(best, key=lambda x: (x[0], x[1]), reverse=True)[:3]
            except (ValueError, KeyError, TypeError, AttributeError, UnicodeError, RecursionError):
                # RecursionError: a tampered line with deeply nested JSON is an integrity failure.
                return {**result, "status": "integrity_failed", "matches": []}
            return {**result, "status": "verified", "head": prev, "matches": [x[2] for x in best]}

    def scopes(self) -> list[str]:
        try:
            if not stat.S_ISDIR(os.lstat(self.memory_dir).st_mode):
                raise OSError("unsafe memory directory")
        except FileNotFoundError:
            return []
        scopes = []
        for p in self.memory_dir.iterdir():
            if p.name == LOCKS_DIR:
                continue
            try:
                mode = os.lstat(p).st_mode
                if stat.S_ISLNK(mode):
                    scopes.append(p.name)
                elif stat.S_ISDIR(mode):
                    os.lstat(p / "roots.jsonl")
                    scopes.append(p.name)
            except FileNotFoundError:
                continue
        return sorted(scopes)

    def forget_scope(self, scope: str) -> dict:
        """Delete one trust domain's journal and checkpoints at the owner's explicit request.

        Only a scope name (as listed by ``scopes()``) is accepted, so a caller cannot reach outside
        ``memory/``. The erase holds the same interprocess scope lock as append, so it cannot
        interleave with a running gateway's write. Symbolic links and non-regular files are refused
        rather than followed or read. The record count is reported only when the journal is a
        regular file within MAX_JOURNAL_BYTES; otherwise ``deleted_records`` is None (unknown).
        Other scopes, the identity and consent settings are untouched; turning the journal off is a
        separate choice and deletes nothing.
        """
        if (not isinstance(scope, str) or not scope or scope.startswith(".") or "/" in scope
                or "\\" in scope or "\x00" in scope):
            raise ValueError("forget requires a scope name listed by `memory stats`")
        if self.memory_dir.is_symlink():
            raise ValueError("memory directory is a symbolic link; refusing to delete through it")
        d = self.memory_dir / scope
        try:
            mode = os.lstat(d).st_mode
        except FileNotFoundError:
            return {"scope": scope, "status": "absent", "deleted_records": 0}
        if not stat.S_ISDIR(mode):
            raise ValueError(f"memory/{scope} is not a directory; refusing to delete it")
        with self._scope_lock(scope):
            names = ("roots.jsonl", "branches.json", "branches.tmp")
            kinds = {}
            for name in names:
                try:
                    kinds[name] = os.lstat(d / name).st_mode
                except FileNotFoundError:
                    continue
                if not stat.S_ISREG(kinds[name]):
                    raise ValueError(f"memory/{scope}/{name} is not a regular file; refusing to delete it")
            count = 0 if "roots.jsonl" not in kinds else self._bounded_count(d / "roots.jsonl")
            for name in kinds:
                try:
                    (d / name).unlink()
                except FileNotFoundError:
                    pass
            try:
                d.rmdir()  # only if nothing else was placed there
            except OSError:
                pass
            return {"scope": scope, "status": "deleted", "deleted_records": count}

    @staticmethod
    def _bounded_count(roots: Path):
        """Non-empty lines in a regular journal of at most MAX_JOURNAL_BYTES, else None."""
        try:
            fd = os.open(roots, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        except OSError:
            return None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_JOURNAL_BYTES:
                return None
            with os.fdopen(fd, "rb", closefd=False) as stream:
                data = stream.read(MAX_JOURNAL_BYTES + 1)
            if len(data) > MAX_JOURNAL_BYTES:
                return None
            return sum(1 for line in data.splitlines() if line.strip())
        finally:
            os.close(fd)

def extract_reply(payload: bytes, stream: bool) -> str:
    """Assistant text from an OpenAI-style response (JSON) or SSE stream, best effort."""
    try:
        if not stream:
            data = json.loads(payload)
            return data["choices"][0]["message"].get("content") or ""
        parts = []
        for line in payload.decode("utf-8", "replace").splitlines():
            if line.startswith("data: ") and line[6:].strip() != "[DONE]":
                delta = json.loads(line[6:])["choices"][0].get("delta") or {}
                parts.append(delta.get("content") or "")
        return "".join(parts)
    except (ValueError, KeyError, IndexError, TypeError):
        return ""
