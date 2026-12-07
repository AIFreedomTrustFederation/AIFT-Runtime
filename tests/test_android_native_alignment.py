"""Android runtime must be 16 KiB page compatible (hosted run 46309025363 failed with 0x1000 LOADs)."""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "runtime" / "bootstrap" / "build-llama-cpp.sh"
CHECK = ROOT / "runtime" / "android" / "aetherion-app" / "check-native-elf.py"


class BuildConfigTests(unittest.TestCase):
    def test_android_build_requests_16k_pages_and_gates_the_result(self):
        text = BUILD.read_text()
        android = text[text.index("  android-arm64)"):text.index("  *)")]
        self.assertIn("-DANDROID_SUPPORT_FLEXIBLE_PAGE_SIZES=ON", android)
        self.assertIn("-Wl,-z,max-page-size=16384", android)
        self.assertIn('export LDFLAGS=', android, "flag must come after the NDK's own via LDFLAGS")
        self.assertIn('check-native-elf.py" "$stage/bin/llama-server"', text, "build must gate on the checker")
        self.assertIn('"elf_load_alignment"', text)


@unittest.skipUnless(shutil.which("clang") and shutil.which("ld.lld") and shutil.which("readelf"),
                     "needs clang, ld.lld and readelf to link AArch64 test binaries")
class CheckerTests(unittest.TestCase):
    def link(self, d: Path, *flags) -> Path:
        src = d / "t.c"
        src.write_text("void _start(void){ for(;;){} }\n")
        obj = d / "t.o"
        subprocess.run(["clang", "--target=aarch64-linux-android28", "-fPIE", "-c", str(src), "-o", str(obj)], check=True)
        out = d / ("bin" + "".join(f.replace("=", "") for f in flags))
        subprocess.run(["ld.lld", "-pie", "-e", "_start", *flags, str(obj), "-o", str(out)], check=True)
        return out

    def check(self, path: Path):
        return subprocess.run([sys.executable, str(CHECK), str(path)], capture_output=True, text=True)

    def test_ndk_default_4k_is_rejected_and_the_override_is_accepted(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            bad = self.check(self.link(d, "-zmax-page-size=4096"))
            self.assertEqual(bad.returncode, 1)
            self.assertIn("0x1000", bad.stderr)
            good = self.check(self.link(d, "-zmax-page-size=4096", "-zmax-page-size=16384"))
            self.assertEqual(good.returncode, 0, good.stderr)


if __name__ == "__main__":
    unittest.main()
