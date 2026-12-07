"""APK certificate verification parses every apksigner output format and stays strict.

Hosted run 46324084599 showed build tools printing scheme-prefixed lines ("V2 Signer: certificate
DN: ...") instead of "Signer #1 certificate DN: ...". Both formats must verify; disagreement or a
wrong certificate must not.
"""
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERIFY = ROOT / "runtime/android/signing/verify-apk.sh"
WORKFLOW = ROOT / ".github/workflows/aetherion-android-app.yml"
PIN = "365bbb520515343a52635b7ab4564a4571ca610b4705a711ac567d501907adc4"
OTHER = "a" * 64

# Exactly what the hosted runner's apksigner printed (public debug-certificate metadata).
SCHEME_PREFIXED = f"""V2 Signer: certificate DN: C=US, O=Android, CN=Android Debug
V2 Signer: certificate SHA-256 digest: {PIN}
V2 Signer: certificate SHA-1 digest: 16c438a49340fdcdeb38839abba857b27ae01ee1
V2 Signer: certificate MD5 digest: 8705b72905de37b227ce0c9a807acdb8
"""
NUMBERED = f"""Verified using v2 scheme (APK Signature Scheme v2): true
Number of signers: 1
Signer #1 certificate DN: C=US, O=Android, CN=Android Debug
Signer #1 certificate SHA-256 digest: {PIN}
"""


def fake_apksigner(directory, output):
    tool = Path(directory) / "apksigner"
    (Path(directory) / "out.txt").write_text(output)
    tool.write_text(f'#!/usr/bin/env bash\ncat "{directory}/out.txt"\n')
    tool.chmod(0o755)


def run_verify(output, want=PIN):
    with tempfile.TemporaryDirectory() as d:
        fake_apksigner(d, output)
        env = {**os.environ, "PATH": d + os.pathsep + os.environ["PATH"]}
        return subprocess.run(["bash", str(VERIFY), "app.apk", want], env=env,
                              capture_output=True, text=True, timeout=30)


def workflow_parse(output):
    """Run the workflow's own DN check and fingerprint extraction against captured output."""
    text = WORKFLOW.read_text()
    signer = re.search(r"^ +(signer=.*)$", text, re.M).group(1)
    dn = re.search(r'^ +(grep -Eq "\$signer DN: .*)$', text, re.M).group(1)
    fp = re.search(r'^ +(fp="\$\(sed -nE .*)$', text, re.M).group(1)
    script = f'set -Eeuo pipefail\ncerts="$(cat)"\n{signer}\n{dn}\n{fp}\nprintf "%s" "$fp"\n'
    return subprocess.run(["bash", "-c", script], input=output, capture_output=True,
                          text=True, timeout=30)


class VerifyApkTest(unittest.TestCase):
    def test_scheme_prefixed_format_verifies(self):
        r = run_verify(SCHEME_PREFIXED)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("OK:", r.stdout)

    def test_numbered_format_verifies(self):
        self.assertEqual(run_verify(NUMBERED).returncode, 0)

    def test_wrong_certificate_rejected(self):
        r = run_verify(SCHEME_PREFIXED, want=OTHER)
        self.assertEqual(r.returncode, 1)
        self.assertIn("certificate mismatch", r.stderr)

    def test_schemes_disagreeing_rejected(self):
        both = SCHEME_PREFIXED + f"V3 Signer: certificate SHA-256 digest: {OTHER}\n"
        r = run_verify(both)
        self.assertEqual(r.returncode, 1)
        self.assertIn("exactly one signing certificate", r.stderr)

    def test_no_signer_rejected(self):
        r = run_verify("Verified using v2 scheme (APK Signature Scheme v2): true\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("found 0", r.stderr)


class WorkflowParseTest(unittest.TestCase):
    def test_both_formats_yield_the_fingerprint(self):
        for output in (SCHEME_PREFIXED, NUMBERED):
            r = workflow_parse(output)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout, PIN)

    def test_non_debug_certificate_fails_the_dn_check(self):
        r = workflow_parse(SCHEME_PREFIXED.replace("CN=Android Debug", "CN=Someone"))
        self.assertNotEqual(r.returncode, 0)

    def test_no_pipe_into_grep_q_in_verification(self):
        step = WORKFLOW.read_text().split("name: Verify the APKs", 1)[1].split("\n      - name:", 1)[0]
        self.assertNotRegex(step, r"\|\s*grep -E?q")


if __name__ == "__main__":
    unittest.main()
