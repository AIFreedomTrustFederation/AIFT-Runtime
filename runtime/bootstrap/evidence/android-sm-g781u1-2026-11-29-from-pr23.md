# Physical acceptance records preserved from PR #23 (operator-supplied)

These records were posted as comments on PR #23 (head `689c9e0249063832b0f580fd30fac7460a167340`,
closed as superseded by #22 on 2026-11-29 01:39 PST). They are copied here **verbatim** so the
evidence survives inside #22. They are operator-supplied Termux output summaries, they refer to
the #23 build and source (CI run 46244373499, source 689c9e0), and nothing in this file was
re-measured or added by the engine that copied it. They do **not** cover the #22 head: model
generation, managed gateway, APK, startup and browser acceptance on the device remain open.

| # | Comment | Posted | Scope | Result as recorded |
|---|---|---|---|---|
| 1 | [7253571526](https://github.com/AIFreedomTrustFederation/AIFT-Runtime/pull/23#issuecomment-7253571526) | 2026-11-29 01:09 PST | native llama-server binary, checksum, attestation | PASS (smoke only; no model load) |
| 2 | [7253669401](https://github.com/AIFreedomTrustFederation/AIFT-Runtime/pull/23#issuecomment-7253669401) | 2026-11-29 01:17 PST | Android plan/provision/reuse, Qwen2.5-0.5B, ctx=512 | PASS (provisioning only; no generation) |
| 3 | [7253796553](https://github.com/AIFreedomTrustFederation/AIFT-Runtime/pull/23#issuecomment-7253796553) | 2026-11-29 01:29 PST | owner-authorized suspend/restore of existing services | restore PASS; candidate launch blocked by 2048 MiB policy (not attempted) |

## Record 1: Native binary + attestation smoke

Source: https://github.com/AIFreedomTrustFederation/AIFT-Runtime/pull/23#issuecomment-7253571526 (posted 2026-11-29 01:09 PST), verbatim:

> Physical acceptance evidence, operator-supplied Termux output, 2026-11-29 UTC: Samsung SM-G781U1, Android 13, aarch64 kernel 4.19.113. Run 46244373499, android-arm64 archive SHA-256 cce686a87362589a79f568c259b5d54a96ef604eb3d97dc85b54f4c07fd3bd2f: sha256sum -c PASS; gh attestation verify --repo AIFreedomTrustFederation/AIFT-Runtime PASS, one SLSA provenance attestation matching refs/pull/23/merge. BUILD-INFO upstream llama.cpp b12843 / 918fe468dbaae80bcdaf975c1b368023f2578ead, CPU target android-arm64; native llama-server --version PASS (Clang 18.0.4 for Android aarch64). Existing :8080 and :8794 passed prior health checks; :8796 and :18080 refused connections before test. Available RAM 1.4 GiB, swap 2.4/4 GiB, 13 GB free storage. Native binary smoke acceptance only, not model load/generation, managed gateway, APK, startup or browser acceptance. Next: stage isolated lightweight Apache-2.0 fixture without launching a second model until resource headroom is confirmed. No model redistribution, deployment or merge.

## Record 2: Provisioning (plan/install/reuse)

Source: https://github.com/AIFreedomTrustFederation/AIFT-Runtime/pull/23#issuecomment-7253669401 (posted 2026-11-29 01:17 PST), verbatim:

> Physical Android provisioning acceptance update (operator-supplied native Termux output, 2026-11-29): exact bootstrap source 689c9e0249063832b0f580fd30fac7460a167340, sys.platform=android, Python 3.13.13; Samsung SM-G781U1 Android 13 ARM64, 8 cores, RAM total 5628 MiB/available 1358 MiB; mobile profile, target android-arm64, plan fits=true. Provisioning completed with both artifacts already-verified (0 bytes downloaded in this run): runtime archive cce686a87362589a79f568c259b5d54a96ef604eb3d97dc85b54f4c07fd3bd2f (49340255 bytes; previous device attestation PASS); Apache-2.0 Qwen2.5-0.5B-Instruct Q4_K_M 74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db (491400032 bytes), ctx=512. Android memory repair and installation planning/provisioning/reuse PASS. No fresh-download evidence from this run, no rollback slot, no managed generation or gateway acceptance yet. Post-install memory ~1.4 GiB available, swap 2.4/4 GiB; require fresh headroom and bounded isolated test without disrupting existing 8080/8794. No merges, model uploads, or production changes.

## Record 3: Owner-authorized suspension and restoration

Source: https://github.com/AIFreedomTrustFederation/AIFT-Runtime/pull/23#issuecomment-7253796553 (posted 2026-11-29 01:29 PST), verbatim:

> Physical acceptance update, 2026-11-29, operator-supplied native Android Termux logs: owner explicitly authorized temporary suspension. Existing aetherion-monitor and aetherion runit services stopped successfully. Available physical RAM after suspension was 1667 MiB (total 5628 MiB); the operator test's conservative 2048 MiB admission threshold blocked candidate startup before model loading. No new native generation attempted. EXIT recovery restored original aetherion (new PID 23616; initial HTTP 503 during initialization, subsequently /health status ok), aetherion-monitor (PID 23742), and confirmed MoBox 8794 /health pass. Controlled suspension and restoration to healthy status verified; post-restoration real generation not yet retested. Preserve both existing services. Next: sample actual available memory, investigate constrained-device admission with measured runtime overhead, and repeat candidate test only when sufficient headroom exists. The 2 GiB threshold is a conservative test policy, not a measured model minimum; do not bypass it or report candidate inference as passed. No production changes, model uploads or merge.

## #23 → #22 reconciliation (independent check, 2026-11-29)

Diff examined: `e759182..689c9e0` (all #23 changes). Compared against the #22 head that adds this file.

| #23 file | #23 change | Lines added in #23 | Present verbatim in #22 | Notes |
|---|---|---|---|---|
| `runtime/bootstrap/aetherion_bootstrap/gateway.py` | pairing/rate-limit/token/generation-option hardening | 64 | 59 | The other 5 are the same `_send(...)` error responses, now carrying a stable `code` field (`invalid_request`, `pairing_rate_limited`, `not_found`, `unauthorized`, `invalid_generation_options`); the behaviour and status codes are unchanged. Lines #23 removed are absent from #22. |
| `runtime/bootstrap/aetherion_bootstrap/hardware.py` | Android `/proc/meminfo` available memory, platform detection | 39 | 39 | File byte-identical to 689c9e0. |
| `tests/test_aetherion_bootstrap.py` | 82 regression-test lines | 82 | 82 | All 41 test functions from 689c9e0 exist in #22 (one test renamed in an earlier round, `test_install_requires_license_acceptance`, was restored). |
| PR #23 comments (3 physical records) | operator evidence | n/a | this file | Previously existed only as #23 comments. |

No #23 change is missing from #22. #23 was closed by the owner's assistant; it was not closed, reopened or commented on by this reconciliation.
