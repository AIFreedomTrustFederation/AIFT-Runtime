#!/usr/bin/env python3
"""Check that the packaged runtime can run as an Android app executable.

Reads `readelf` output for ELF: every NEEDED library must be one Android exposes to apps, and every
LOAD segment must be aligned to at least 16 KiB (Android 15+ devices may use 16 KiB pages).
Prints the NEEDED list; exits 1 with a reason on any violation.

    python3 check-native-elf.py lib/arm64-v8a/libllama_server.so
"""
import re
import subprocess
import sys

ALLOWED = {"libc.so", "libm.so", "libdl.so", "liblog.so", "libandroid.so"}


def main(path: str) -> int:
    dyn = subprocess.run(["readelf", "-dW", path], capture_output=True, text=True, check=True).stdout
    prog = subprocess.run(["readelf", "-lW", path], capture_output=True, text=True, check=True).stdout
    needed = sorted(set(re.findall(r"\(NEEDED\)\s+Shared library: \[([^\]]+)\]", dyn)))
    bad = [lib for lib in needed if lib not in ALLOWED]
    if bad:
        print(f"runtime needs {bad}, which Android does not provide to apps", file=sys.stderr)
        return 1
    aligns = [int(line.split()[-1], 16) for line in prog.splitlines() if line.strip().startswith("LOAD")]
    if not aligns:
        print("no LOAD segments found", file=sys.stderr)
        return 1
    small = [hex(a) for a in aligns if a < 16384]
    if small:
        print(f"LOAD segments aligned below 16 KiB: {small} (not 16 KiB page compatible)", file=sys.stderr)
        return 1
    print(" ".join(needed))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
