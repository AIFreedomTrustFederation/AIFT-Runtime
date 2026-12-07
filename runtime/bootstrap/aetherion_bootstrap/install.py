"""Install layout, install state (current/previous for rollback) and discovery
of existing Aetherion installations. Discovery is read-only: legacy installs
are reported, never moved, rewritten or deleted.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import stat
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from . import SCHEMA_STATE
from .download import fetch, sha256_file

GGUF_MAGIC = b"GGUF"
LFS_POINTER_PREFIX = b"version https://git-lfs.github.com/spec/v1"


def default_home(environ: dict | None = None) -> Path:
    env = os.environ if environ is None else environ
    if env.get("AETHERION_HOME"):
        return Path(env["AETHERION_HOME"]).expanduser()
    if env.get("TERMUX_VERSION") or env.get("PREFIX", "").startswith("/data/data/com.termux"):
        return Path(env.get("HOME", "~")).expanduser() / ".aetherion"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Aetherion"
    if sys.platform.startswith("win"):
        return Path(env.get("LOCALAPPDATA", str(Path.home()))) / "Aetherion"
    base = env.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "aetherion"


class Layout:
    def __init__(self, home: Path):
        self.home = Path(home)
        self.runtimes = self.home / "runtimes"
        self.models = self.home / "models"
        self.logs = self.home / "logs"
        self.run = self.home / "run"
        self.state_file = self.home / "state.json"
        self.upstream_key = self.run / "llama-api-key"
        self.gateway_token = self.run / "gateway-token"
        self.gateway_config = self.home / "gateway.json"

    def ensure(self) -> None:
        for d in (self.home, self.runtimes, self.models, self.logs, self.run):
            d.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.run, 0o700)
        except OSError:
            pass

    def model_path(self, sha256: str) -> Path:
        return self.models / f"{sha256}.gguf"


def write_secret(path: Path, value: str | None = None) -> str:
    """Create (or reuse) an owner-only secret file and return its value."""
    if path.exists():
        existing = path.read_text().strip()
        if existing:
            return existing
    value = value or secrets.token_urlsafe(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(value + "\n")
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass
    return value


def read_state(layout: Layout) -> dict:
    try:
        state = json.loads(layout.state_file.read_text())
    except FileNotFoundError:
        return {"schema": SCHEMA_STATE, "current": None, "previous": None, "history": []}
    except (OSError, ValueError) as exc:
        raise RuntimeError("installation state unreadable; preserve it for recovery") from exc
    if not isinstance(state, dict) or state.get("schema") != SCHEMA_STATE:
        raise RuntimeError("installation state schema invalid; preserve it for recovery")
    return state


def write_state(layout: Layout, state: dict) -> None:
    """Durable atomic replacement on POSIX; callers still need transaction locking."""
    layout.home.mkdir(parents=True, exist_ok=True)
    data = json.dumps(state, indent=2, sort_keys=True)
    # Exclusive unique temporary file: concurrent writers cannot overwrite one another's staging.
    # A failed write/replace leaves the staging evidence rather than deleting it automatically.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=layout.home,
                                     prefix=".state-", suffix=".tmp", delete=False) as handle:
        tmp = Path(handle.name)
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, layout.state_file)
    if os.name == "posix":
        directory = os.open(layout.home, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def activate(layout: Layout, slot: dict) -> dict:
    """Make slot current, keep the old current as previous (one-step rollback)."""
    state = read_state(layout)
    if state.get("current") and state["current"] != slot:
        state["previous"] = state["current"]
    state["current"] = slot
    state.setdefault("history", []).append({"at": int(time.time()), "event": "activate", "slot": slot})
    state["history"] = state["history"][-20:]
    write_state(layout, state)
    return state


def rollback(layout: Layout) -> dict:
    state = read_state(layout)
    if not state.get("previous"):
        raise RuntimeError("no previous installation recorded; nothing to roll back to")
    state["current"], state["previous"] = state["previous"], state["current"]
    state.setdefault("history", []).append({"at": int(time.time()), "event": "rollback", "slot": state["current"]})
    write_state(layout, state)
    return state


def _safe_members(names: list[str]) -> None:
    for name in names:
        norm = Path(name)
        if norm.is_absolute() or ".." in norm.parts:
            raise RuntimeError(f"archive member escapes the install directory: {name}")


def unpack_runtime(archive: Path, fmt: str, dest: Path, entrypoint: str) -> Path:
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    if fmt == "tar.gz":
        with tarfile.open(archive, "r:gz") as tar:
            members = tar.getmembers()
            _safe_members([m.name for m in members])
            for m in members:
                if m.issym() or m.islnk():
                    raise RuntimeError(f"links are not allowed in runtime archives: {m.name}")
            tar.extractall(dest)
    elif fmt == "zip":
        with zipfile.ZipFile(archive) as zf:
            _safe_members(zf.namelist())
            zf.extractall(dest)
    else:
        target = dest / entrypoint
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(archive, target)
    binary = dest / entrypoint
    if not binary.is_file():
        raise RuntimeError(f"entrypoint {entrypoint} not found in runtime archive")
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    return binary


def classify_model_file(path: Path) -> dict:
    """Describe a candidate model file without trusting its name."""
    info = {"path": str(path), "exists": path.exists()}
    if not path.is_file():
        return info
    info["size"] = path.stat().st_size
    with open(path, "rb") as handle:
        head = handle.read(64)
    if head.startswith(GGUF_MAGIC):
        info["kind"] = "gguf"
    elif head.startswith(LFS_POINTER_PREFIX):
        info["kind"] = "git-lfs-pointer"
        info["note"] = "Git LFS pointer only; model bytes were never pulled"
    else:
        info["kind"] = "unknown"
    return info


def probe_openai_models(url: str, timeout: float = 2.0) -> dict:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            raw = resp.read(65537)
        if len(raw) > 65536:
            return {"url": url, "reachable": True, "valid": False}
        data = json.loads(raw)
        ids = [m.get("id") for m in data.get("data", []) if isinstance(m, dict)]
        return {"url": url, "reachable": True, "valid": bool(ids), "model_ids": ids[:5]}
    except urllib.error.HTTPError as exc:
        return {"url": url, "reachable": True, "valid": False, "http_status": exc.code}
    except (OSError, ValueError):
        return {"url": url, "reachable": False}


def discover_existing(layout: Layout, environ: dict | None = None, probe_ports=(8080,),
                      hash_models: bool = False) -> dict:
    env = os.environ if environ is None else environ
    home = Path(env.get("HOME", str(Path.home())))
    found = {"managed": None, "legacy_binaries": [], "legacy_models": [], "listening": []}
    state = read_state(layout)
    if state.get("current"):
        cur = state["current"]
        found["managed"] = {
            "state_file": str(layout.state_file),
            "current": cur,
            "runtime_present": Path(cur.get("runtime_bin", "")).is_file(),
            "model_present": Path(cur.get("model_path", "")).is_file(),
        }
    candidates_bin = [
        home / "Aetherion" / "llama.cpp" / "build" / "bin" / "llama-server",  # AIFT-Runtime start.sh
        home / "llama.cpp" / "build" / "bin" / "llama-server",
    ]
    which = shutil.which("llama-server", path=env.get("PATH"))
    if which:
        candidates_bin.append(Path(which))
    seen = set()
    for b in candidates_bin:
        if b.is_file() and str(b) not in seen:
            seen.add(str(b))
            found["legacy_binaries"].append({"path": str(b), "executable": os.access(b, os.X_OK)})
    candidates_model = [
        home / "AIFT" / "runtime" / "ai" / "models" / "aetherion.gguf",
        home / "AIFT-Runtime" / "runtime" / "ai" / "models" / "aetherion.gguf",
        home / "AIFT" / "AIFT-Runtime" / "runtime" / "ai" / "models" / "aetherion.gguf",
        Path(__file__).resolve().parents[2] / "ai" / "models" / "aetherion.gguf",
    ]
    seen = set()
    for m in candidates_model:
        key = str(m.resolve()) if m.exists() else str(m)
        if m.exists() and key not in seen:
            seen.add(key)
            info = classify_model_file(m)
            if hash_models and info.get("kind") == "gguf":
                info["sha256"] = sha256_file(m)
            found["legacy_models"].append(info)
    for port in probe_ports:
        found["listening"].append(probe_openai_models(f"http://127.0.0.1:{port}/v1/models"))
    return found


def install_legal_files(layout: Layout, model: dict) -> dict:
    """Place the verified license text and a NOTICE next to the model file."""
    from .records import notice_file_text
    rec = model["record"]
    base = layout.models / model["sha256"]
    lic_path = base.with_name(base.name + ".LICENSE.txt")
    lic = rec["license"]
    if not lic_path.exists():
        fetch([lic["text_url"]], lic_path, lic["text_sha256"], _license_size(lic), retries=2)
    notice_path = base.with_name(base.name + ".NOTICE.txt")
    notice_path.write_text(notice_file_text(model), encoding="utf-8")
    return {"license": str(lic_path), "notice": str(notice_path)}


def _license_size(lic: dict) -> int:
    size = lic.get("text_size")
    if not isinstance(size, int) or size <= 0:
        raise RuntimeError("record.license.text_size is required to verify the license text")
    return size
