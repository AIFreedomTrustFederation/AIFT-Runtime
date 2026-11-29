"""Static guards for the draft-release job: main-only (fail closed), draft-only, attests what it ships.

Plain-text parsing on purpose: the Source Validation job runs without third-party packages.
"""

from __future__ import annotations

import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "aetherion-runtime-build.yml"


def job_block(text: str, job: str) -> str:
    lines = text.splitlines()
    start = lines.index(f"  {job}:")
    end = next((i for i in range(start + 1, len(lines)) if re.match(r"^  [A-Za-z0-9_-]+:\s*$", lines[i])), len(lines))
    return "\n".join(lines[start:end])


def steps(block: str) -> list[str]:
    parts = re.split(r"(?m)^      - name: ", block)
    return ["- name: " + p for p in parts[1:]]


class DraftReleaseWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text()
        cls.job = job_block(cls.text, "draft-release")
        cls.steps = steps(cls.job)

    def test_only_one_release_creation_and_it_is_draft(self):
        creates = re.findall(r"gh release create[^\n]*(?:\\\n[^\n]*)*", self.text)
        self.assertEqual(len(creates), 1, creates)
        self.assertIn("--draft", creates[0])
        self.assertNotIn("--draft=false", creates[0])
        for forbidden in ("gh release edit", "--latest", "gh release upload", "softprops/action-gh-release",
                          "--draft=false", "draft: false"):
            self.assertNotIn(forbidden, self.text, forbidden)
        self.assertIn('--json isDraft --jq .isDraft)" = "true"', self.job)

    def test_creation_lives_only_in_the_draft_job(self):
        for job in ("build", "release-bundle"):
            block = job_block(self.text, job)
            self.assertNotIn("gh release", block, job)
            self.assertNotIn("contents: write", block, job)
        self.assertEqual(self.text.count("contents: write"), 1)

    def test_main_ref_guard_is_first_and_fails_closed(self):
        first = self.steps[0]
        self.assertIn("fail closed", first)
        self.assertIn("REF: ${{ github.ref }}", first)
        self.assertIn('if [ "$REF_TYPE" != "branch" ] || [ "$REF" != "refs/heads/main" ]; then', first)
        self.assertIn("exit 1", first)
        self.assertIn("set -euo pipefail", first)
        self.assertIn('test "$EVENT" = "workflow_dispatch"', first)
        # The job runs (and therefore fails visibly) for any dispatch that asks for a draft; it is not
        # silently skipped when the tag is empty or the ref is wrong.
        cond = re.search(r"(?m)^    if: (.*)$", self.job).group(1)
        self.assertEqual(cond, "github.event_name == 'workflow_dispatch' && inputs.publish_draft")

    def test_guard_logic_rejects_every_ref_but_main(self):
        first = self.steps[0]
        script = first.split("run: |", 1)[1]
        script = "\n".join(line[10:] for line in script.splitlines())
        cases = [
            ("workflow_dispatch", "refs/heads/main", "branch", "aetherion-runtime-v0.1.0", 0),
            ("workflow_dispatch", "refs/heads/feat/aetherion-bootstrap-engine", "branch", "aetherion-runtime-v0.1.0", 1),
            ("workflow_dispatch", "refs/tags/main", "tag", "aetherion-runtime-v0.1.0", 1),
            ("workflow_dispatch", "refs/heads/main-evil", "branch", "aetherion-runtime-v0.1.0", 1),
            ("workflow_dispatch", "refs/pull/22/merge", "branch", "aetherion-runtime-v0.1.0", 1),
            ("workflow_dispatch", "", "", "aetherion-runtime-v0.1.0", 1),
            ("pull_request", "refs/heads/main", "branch", "aetherion-runtime-v0.1.0", 1),
            ("workflow_dispatch", "refs/heads/main", "branch", "", 1),
            ("workflow_dispatch", "refs/heads/main", "branch", "v1; rm -rf /", 1),
            ("workflow_dispatch", "refs/heads/main", "branch", "aetherion-runtime-v0.1.0-rc.1", 0),
        ]
        for event, ref, ref_type, tag, want in cases:
            with self.subTest(ref=ref, event=event, tag=tag):
                env = {"PATH": "/usr/bin:/bin", "EVENT": event, "REF": ref, "REF_TYPE": ref_type, "TAG": tag}
                res = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
                self.assertEqual(res.returncode != 0, bool(want), res.stderr)

    def test_attests_the_actual_draft_manifest_and_checksums_before_creating(self):
        names = [s.splitlines()[0] for s in self.steps]
        attest = next(i for i, s in enumerate(self.steps) if "attest-build-provenance" in s)
        assemble = next(i for i, s in enumerate(self.steps) if "assemble-release-bundle.py" in s)
        create = next(i for i, s in enumerate(self.steps) if "gh release create" in s)
        self.assertLess(assemble, attest, names)
        self.assertLess(attest, create, names)
        self.assertIn("bundle/aetherion-release-manifest.json", self.steps[attest])
        self.assertIn("bundle/SHA256SUMS", self.steps[attest])
        self.assertNotIn("if:", self.steps[attest])
        # Same --out directory is attested and uploaded.
        self.assertIn("--out bundle", self.steps[assemble])
        self.assertIn("bundle/*", self.steps[create])
        for perm in ("id-token: write", "attestations: write"):
            self.assertIn(perm, self.job)

    def test_runtime_archives_are_verified_from_main_before_assembly(self):
        verify = next(i for i, s in enumerate(self.steps) if "gh attestation verify" in s)
        assemble = next(i for i, s in enumerate(self.steps) if "assemble-release-bundle.py" in s)
        self.assertLess(verify, assemble)
        v = self.steps[verify]
        for flag in ('--source-digest "$GITHUB_SHA"', "--source-ref refs/heads/main", "--deny-self-hosted-runners",
                     "--signer-workflow"):
            self.assertIn(flag, v)

    def test_existing_release_is_never_modified(self):
        refuse = next(i for i, s in enumerate(self.steps) if "already exists" in s)
        create = next(i for i, s in enumerate(self.steps) if "gh release create" in s)
        self.assertLess(refuse, create)

    def test_inputs_reach_shell_only_through_env(self):
        for s in self.steps:
            run = s.split("run: |", 1)[1] if "run: |" in s else ""
            self.assertNotIn("${{", run, s.splitlines()[0])


if __name__ == "__main__":
    unittest.main()
