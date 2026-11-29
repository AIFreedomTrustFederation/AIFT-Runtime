#!/usr/bin/env python3
"""Collect the license texts of everything compiled into the Aetherion llama-server runtime.

Usage: third-party-notices.py LLAMA_CPP_SRC OUT_FILE

Fails if an expected component or license block is missing, so a llama.cpp bump that changes
vendored code forces a human review of this list instead of silently shipping without notices.
"""

import sys
from pathlib import Path

# (component, relative path, how to extract) -- vendored code linked into llama-server (+ mtmd).
FILES = [
    ("llama.cpp and ggml (MIT)", "LICENSE", "whole"),
    ("nlohmann/json (MIT)", "licenses/LICENSE-jsonhpp", "whole"),
    ("cpp-httplib (MIT)", "vendor/cpp-httplib/LICENSE", "whole"),
    ("rotate-bits (MIT)", "vendor/hash/rotate-bits/LICENSE.md", "whole"),
    ("sha256 (public domain)", "vendor/hash/sha256/LICENSE", "whole"),
    ("xxHash (BSD-2-Clause)", "vendor/hash/xxhash/LICENSE", "whole"),
    ("sha1 (public domain)", "vendor/hash/sha1/sha1.c", "first-comment"),
    ("sheredom/subprocess.h (Unlicense)", "vendor/sheredom/subprocess.h", "first-comment"),
    ("stb_image (MIT or public domain)", "vendor/stb/stb_image.h", "from:This software is available under 2 licenses"),
    ("miniaudio (MIT-0 or public domain)", "vendor/miniaudio/miniaudio.h", "from:This software is available as a choice of the following licenses"),
]


def extract(text: str, how: str, where: str) -> str:
    if how == "whole":
        return text.strip()
    if how == "first-comment":
        start = text.find("/*")
        end = text.find("*/", start)
        if start < 0 or end < 0:
            raise SystemExit(f"{where}: no leading license comment")
        return text[start:end + 2].strip()
    marker = how.split(":", 1)[1]
    idx = text.find(marker)
    if idx < 0:
        raise SystemExit(f"{where}: license marker not found: {marker!r}")
    block = text[idx:]
    end = block.find("*/")
    return (block[:end] if end > 0 else block).strip()


def main() -> int:
    src, out = Path(sys.argv[1]), Path(sys.argv[2])
    parts = ["THIRD-PARTY NOTICES for the Aetherion runtime (llama-server)",
             "This archive contains NO model weights. Models are downloaded by the user from their upstream",
             "publishers under their own licenses (see the model's LICENSE/NOTICE files installed beside it).", ""]
    for name, rel, how in FILES:
        path = src / rel
        if not path.is_file():
            raise SystemExit(f"missing expected third-party file: {rel}")
        parts += ["=" * 78, name, f"Source: llama.cpp/{rel}", "=" * 78,
                  extract(path.read_text(encoding="utf-8", errors="replace"), how, rel), ""]
    out.write_text("\n".join(parts) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
