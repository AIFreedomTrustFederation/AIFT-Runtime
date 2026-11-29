"""Resumable HTTP(S) downloads with exact-size and SHA-256 verification.

Partial data lives in <dest>.part with a <dest>.part.json sidecar recording the
expected digest and size, so a resume never mixes bytes from different
artifacts. The final file only appears (atomic rename) after the full SHA-256
matches. A mismatch deletes the partial data.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

CHUNK = 1024 * 1024
USER_AGENT = "aetherion-bootstrap/0.1 (+https://github.com/AIFreedomTrustFederation/AIFT-Runtime)"


class DownloadError(RuntimeError):
    pass


def sha256_file(path: Path, limit: int | None = None) -> str:
    digest = hashlib.sha256()
    remaining = limit
    with open(path, "rb") as handle:
        while True:
            want = CHUNK if remaining is None else min(CHUNK, remaining)
            if want == 0:
                break
            block = handle.read(want)
            if not block:
                break
            digest.update(block)
            if remaining is not None:
                remaining -= len(block)
    return digest.hexdigest()


def _sidecar_ok(sidecar: Path, sha: str, size: int) -> bool:
    try:
        meta = json.loads(sidecar.read_text())
    except (OSError, ValueError):
        return False
    return meta.get("sha256") == sha and meta.get("size") == size


def fetch(urls: list[str], dest: Path, sha256: str, size: int, *, retries: int = 4,
          timeout: float = 30.0, progress=None, opener=None) -> dict:
    """Download to dest, resuming if possible. Returns a small evidence dict."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        if dest.stat().st_size == size and sha256_file(dest) == sha256:
            return {"path": str(dest), "status": "already-verified", "bytes_downloaded": 0}
        raise DownloadError(f"{dest} exists but does not match the manifest; refusing to overwrite")

    part = dest.with_name(dest.name + ".part")
    sidecar = dest.with_name(dest.name + ".part.json")
    if part.exists() and not _sidecar_ok(sidecar, sha256, size):
        part.unlink()
    if part.exists() and part.stat().st_size > size:
        part.unlink()
    sidecar.write_text(json.dumps({"sha256": sha256, "size": size}))
    opener = opener or urllib.request.build_opener()
    downloaded = 0
    resumed_from = part.stat().st_size if part.exists() else 0
    last_error = None

    for attempt in range(retries + 1):
        for url in urls:
            parsed = urlparse(url)
            if parsed.scheme not in ("https", "file", "http"):
                continue
            if parsed.scheme == "http" and parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
                continue  # plain HTTP only for loopback test fixtures
            have = part.stat().st_size if part.exists() else 0
            if have == size:
                break
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            if have and urlparse(url).scheme != "file":
                req.add_header("Range", f"bytes={have}-")
            try:
                with opener.open(req, timeout=timeout) as resp:
                    status = getattr(resp, "status", 200) or 200
                    mode = "ab"
                    if have and status != 206:
                        # Server ignored Range (or file://): restart cleanly.
                        mode, have = "wb", 0
                    if status == 206:
                        crange = resp.headers.get("Content-Range", "")
                        if not crange.startswith(f"bytes {have}-"):
                            raise DownloadError(f"unexpected Content-Range {crange!r}")
                    with open(part, mode) as out:
                        written = have
                        while True:
                            block = resp.read(CHUNK)
                            if not block:
                                break
                            written += len(block)
                            if written > size:
                                raise DownloadError("server sent more bytes than the manifest size")
                            out.write(block)
                            downloaded += len(block)
                            if progress:
                                progress(written, size)
            except urllib.error.HTTPError as exc:
                if exc.code == 416 and have == size:
                    break
                last_error = exc
                continue
            except (urllib.error.URLError, OSError, TimeoutError) as exc:
                last_error = exc
                continue
            if part.exists() and part.stat().st_size == size:
                break
        if part.exists() and part.stat().st_size == size:
            break
        time.sleep(min(2 ** attempt, 30) if attempt < retries else 0)

    if not part.exists() or part.stat().st_size != size:
        raise DownloadError(f"incomplete download after retries: {last_error}")
    actual = sha256_file(part)
    if actual != sha256:
        part.unlink()
        sidecar.unlink(missing_ok=True)
        raise DownloadError(f"SHA-256 mismatch: expected {sha256}, got {actual}; partial data removed")
    os.replace(part, dest)
    sidecar.unlink(missing_ok=True)
    return {"path": str(dest), "status": "downloaded-verified", "bytes_downloaded": downloaded,
            "resumed_from": resumed_from, "sha256": actual, "size": size}
