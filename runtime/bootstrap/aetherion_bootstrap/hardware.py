"""Hardware and operating-system detection (read-only)."""

from __future__ import annotations

import ctypes
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

MIB = 1024 * 1024

# Engineering targets, NOT verified hardware requirements. Selection must
# still be confirmed by a measured load + inference self-test on the device.
PROFILES = (
    # (id, min_total_ram_mib, label, parameter range)
    ("lightweight", 0, "Lightweight", "0.5B-1B"),
    ("mobile", 4 * 1024, "Mobile", "1B-3.4B"),
    ("standard", 8 * 1024, "Standard", "3B-8B"),
    ("advanced", 16 * 1024, "Advanced", "7B-14B"),
    ("professional", 32 * 1024, "Professional", "14B-32B"),
    ("workstation", 64 * 1024, "Workstation", "32B+"),
)
PROFILE_ORDER = [p[0] for p in PROFILES]


def normalize_arch(machine: str) -> str:
    m = machine.lower()
    if m in ("x86_64", "amd64", "x64"):
        return "x64"
    if m in ("aarch64", "arm64", "armv8l", "armv8b"):
        return "arm64"
    return m or "unknown"


def is_android(environ: dict | None = None, root: Path = Path("/")) -> bool:
    env = os.environ if environ is None else environ
    if env.get("TERMUX_VERSION") or env.get("ANDROID_ROOT") or env.get("ANDROID_DATA"):
        return True
    return (root / "system" / "build.prop").exists()


def os_family(environ: dict | None = None) -> str:
    if is_android(environ):
        return "android"
    if sys.platform.startswith("linux"):
        return "linux"
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("win"):
        return "windows"
    return sys.platform


def parse_meminfo(text: str) -> dict:
    values = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        parts = rest.split()
        if parts and parts[0].isdigit():
            kib = int(parts[0])
            values[key.strip()] = kib * 1024 if (len(parts) > 1 and parts[1].lower() == "kb") else kib
    total = values.get("MemTotal")
    avail = values.get("MemAvailable", values.get("MemFree"))
    return {
        "total_mib": total // MIB if total else None,
        "available_mib": avail // MIB if avail is not None else None,
    }


def parse_free_kib(text: str) -> dict:
    """Parse the explicit KiB output of free -k; never count swap as RAM."""
    unknown = {"total_mib": None, "available_mib": None}
    lines = [line.split() for line in text.splitlines() if line.strip()]
    for i, fields in enumerate(lines):
        if not fields or fields[0] != "Mem:" or i == 0:
            continue
        header = lines[i - 1]
        try:
            total = int(fields[header.index("total") + 1])
            available = int(fields[header.index("available") + 1])
        except (ValueError, IndexError):
            return unknown
        if total <= 0 or not 0 <= available <= total:
            return unknown
        return {"total_mib": total // 1024, "available_mib": available // 1024}
    return unknown


def memory() -> dict:
    if sys.platform.startswith(("linux", "android")) or is_android():
        try:
            mem = parse_meminfo(Path("/proc/meminfo").read_text())
            if mem["total_mib"] is not None and mem["total_mib"] > 0 and mem["available_mib"] is not None:
                return mem
        except (OSError, ValueError):
            mem = {"total_mib": None, "available_mib": None}
        # Android Python 3.13 reports sys.platform == "android", and some
        # Android environments restrict direct reads of /proc/meminfo.
        # Use the device's free command if present; fail closed if unknown.
        try:
            binary = shutil.which("free")
            if binary:
                out = subprocess.run([binary, "-k"], capture_output=True, text=True,
                                     timeout=5, check=True, env={**os.environ, "LC_ALL": "C"})
                fallback = parse_free_kib(out.stdout)
                if fallback["total_mib"] is not None:
                    return fallback
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        return mem
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=5)
            total = int(out.stdout.strip())
            return {"total_mib": total // MIB, "available_mib": None}
        if sys.platform.startswith("win"):
            class MemStatus(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            stat = MemStatus()
            stat.dwLength = ctypes.sizeof(MemStatus)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))  # type: ignore[attr-defined]
            return {"total_mib": stat.ullTotalPhys // MIB, "available_mib": stat.ullAvailPhys // MIB}
    except (OSError, ValueError, subprocess.SubprocessError, AttributeError):
        pass
    return {"total_mib": None, "available_mib": None}


def cpu_features() -> list[str]:
    try:
        text = Path("/proc/cpuinfo").read_text(errors="replace")
    except OSError:
        return []
    for line in text.splitlines():
        key = line.split(":", 1)[0].strip().lower()
        if key in ("flags", "features"):
            have = set(line.split(":", 1)[1].split())
            wanted = ("avx", "avx2", "avx512f", "f16c", "fma", "asimd", "asimddp", "sve", "i8mm")
            return [w for w in wanted if w in have]
    return []


def gpu_hints(family: str, arch: str) -> list[str]:
    hints = []
    if shutil.which("nvidia-smi"):
        hints.append("nvidia-smi-present")
    if Path("/dev/dri").exists():
        hints.append("dri-render-node")
    if Path("/dev/kgsl-3d0").exists():
        hints.append("adreno-kgsl")
    if family == "macos" and arch == "arm64":
        hints.append("apple-silicon-metal")
    return hints


def select_profile(total_mib: int | None) -> str:
    if not total_mib:
        return "lightweight"
    chosen = PROFILES[0][0]
    for pid, minimum, _label, _range in PROFILES:
        if total_mib >= minimum:
            chosen = pid
    return chosen


def runtime_target(family: str, arch: str) -> str:
    return f"{family}-{arch}"


def detect(home: Path | None = None) -> dict:
    family = os_family()
    arch = normalize_arch(platform.machine())
    mem = memory()
    disk_path = home if home and home.exists() else Path.home()
    try:
        free_mib = shutil.disk_usage(disk_path).free // MIB
    except OSError:
        free_mib = None
    return {
        "os": family,
        "arch": arch,
        "target": runtime_target(family, arch),
        "python": platform.python_version(),
        "cpu_count": os.cpu_count(),
        "cpu_features": cpu_features(),
        "memory": mem,
        "disk_free_mib": free_mib,
        "gpu_hints": gpu_hints(family, arch),
        "profile": select_profile(mem.get("total_mib")),
        "profile_note": "engineering target only; confirm with a measured self-test",
    }
