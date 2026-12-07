# Aetherion Bootstrap Engine — first slice

Specification: `docs/aetherion-bootstrap/SPEC.md` (separate docs PR). This directory is
the first working implementation of the bootstrap engine. It uses only the Python standard
library (3.9+), so it runs unchanged in Termux, Linux, macOS and Windows Python.

| Piece | File | Status |
| --- | --- | --- |
| Hardware / OS detection, profile selection (engineering targets) | `aetherion_bootstrap/hardware.py` | built, unit-tested |
| Existing-install discovery (managed state, legacy `~/Aetherion/llama.cpp`, LFS-pointer detection, port 8080 probe) | `aetherion_bootstrap/install.py` | built, unit-tested; read-only |
| Release manifest `aift.aetherion.release-manifest.v1` validation + model fit | `aetherion_bootstrap/manifest.py` | built, unit-tested |
| Resumable download with exact size + SHA-256, atomic install | `aetherion_bootstrap/download.py` | built, unit-tested, resume verified over real HTTPS |
| Loopback llama-server lifecycle, API-key file, CORS locked to same-origin, adaptive readiness timeout, PID-scoped stop | `aetherion_bootstrap/service.py` | built, unit-tested, real inference verified on linux-x64 |
| Browser gateway: 127.0.0.1 only, exact origin allowlist, Host check, bearer token, pairing code, streaming, max_tokens cap | `aetherion_bootstrap/gateway.py` | built, unit-tested, real streaming verified |
| Update with verify + automatic rollback | `cli.py install --verify`, `rollback` | built, verified on box |
| systemd / launchd / Windows per-user task templates (printed, never auto-installed) | `aetherion_bootstrap/units.py` | built; not installed on any host |
| llama.cpp build for linux-x64 / linux-arm64 / android-arm64 + attestations | `build-llama-cpp.sh`, `.github/workflows/aetherion-runtime-build.yml` | linux-x64 built on box; others built only in CI |
| Android APK, native installers, WebGPU/WASM in-browser | — | **planned** |

## Commands

```sh
B=runtime/bootstrap/aetherion-bootstrap
$B detect                       # hardware, target, profile (engineering target)
$B discover [--hash-models]     # existing installs; never modifies them
$B plan    --manifest M.json    # what would be installed on this device
$B install --manifest M.json [--accept-license ID] [--verify]
$B serve   [--allow-origin https://example]   # foreground: llama-server + gateway (for service managers)
$B start | status | selftest | stop | rollback
$B unit systemd|launchd|windows # print a service definition for review
$B update --manifest R --manifest M  # install what the manifests now choose; always verified, kept on failure
$B doctor [--repair]             # check current + previous slots; --repair switches back to a healthy previous one
$B acceptance [--archive F --attest] [--idle-seconds 20] [--memory-write-test]
                                # device acceptance of the installed slot → evidence record
```

`serve` supervises the llama-server it starts: if that process exits unexpectedly (crash, OOM
kill) the gateway records it (`recovered_crashes` in `/aetherion/v1/status`), reports `idle`, and
the next authorized model request reloads it with the same SHA-256, admission and self-test checks
as an idle reload. Only the recorded PID running the recorded binary is ever signalled.

**Updates, recovery, rollback.** `update` compares the manifests' choice for this device with the
installed model and runtime digests; if either differs it runs `install --verify`, so the new slot
is activated only after a real load and generation, and the current one stays active if that
fails. `doctor` re-hashes the current and previous slots' model bytes and checks the runtime
binary and licence file; `doctor --repair` (or `serve --auto-recover` before starting) switches
back to the previous slot when the current one is damaged and the previous one verifies. Neither
command stops a running runtime (they refuse with exit 9), and nothing is ever deleted: damaged
files are kept for inspection. `rollback` remains the manual one-step switch. Normal startup and reload
also check the executable digest before launch. Slots installed before executable digests were
recorded require an explicit verified reinstall; the launcher neither backfills trust nor changes state.

Device acceptance: see `runtime/android/acceptance/README.md`.

**Experimental calibration (shadow mode).** Every successful load records the llama-server's peak
resident memory (VmHWM), context and the memory available before it started, per model digest
(newest 21 kept). `$B calibration` reports what a calibrated requirement (largest observed peak ×
1.25 + the OS/service reserve) *would* decide next to what production admission *did* decide.
Evidence counts as sufficient only with ≥ 5 samples on ≥ 2 days whose peaks agree within 20 %.
The report is advisory: no start, serve, install or gateway path reads it, and the 2048 MiB
Android floor stays authoritative until an approved, reviewed change backed by physical
acceptance records replaces it.

Ports: llama-server `127.0.0.1:18080` (API key required, browser CORS disabled); gateway
`127.0.0.1:8796` (the only browser-facing endpoint). The legacy `127.0.0.1:8080` server
started by `runtime/ai/start.sh` is detected, not touched.

Install root: `$AETHERION_HOME`, else `~/.aetherion` (Termux), `~/.local/share/aetherion`
(Linux), `~/Library/Application Support/Aetherion` (macOS), `%LOCALAPPDATA%\Aetherion`.

## Not done here

No model weights are published or uploaded. `aetherion.gguf` (byte-identical to
Qwen2.5-3B-Instruct Q4_K_M, Qwen Research License) is not in any manifest until the owner
decides on license and redistribution. Release publishing is manual and draft-only: the draft job refuses any ref but `refs/heads/main`,
verifies the runtime attestations from the same run, attests the exact manifest and SHA256SUMS it
uploads, refuses existing releases, and confirms the result is a draft. A human publishes.

## Resource admission (initial policy)

Disk provisioning and inference admission are separate. Named selections must satisfy static hardware requirements. Android defaults prefer a launch-admissible smaller model when memory is constrained; if none can launch, the smallest compatible default may be staged without starting it. Plan and install report a separate launch admission result. Before managed launch the engine rechecks actual available physical RAM, fails closed on unknown or insufficient RAM, and never includes swap. Initial Android floor is 2048 MiB; model bytes plus 1024 MiB provisional overhead and declared minimum RAM may raise it. Android context is capped at 512 and CPU threads at 2 for initial acceptance. These are conservative engineering policies, not measured peak-memory requirements. No automatic termination of existing services or production switching is authorized. macOS available RAM detection remains incomplete, so launch is deferred until evidence is available.

The adaptive resource manager (`resources.py`) runs **in addition to** this policy, never instead
of it: launch requires both the policy floor above and the estimate weights + KV cache (from GGUF
geometry) + runtime overhead (measured on this device when available, else catalog evidence ×1.25)
+ reserve to fit in currently available memory. Thermal/battery state can only lower the selection.
On Android, if nothing is launch-admissible now, the smallest compatible default is staged
(`launch_admissible_now: false`) and `start`/`serve` re-check at launch time.

### Sustained memory pressure and measured context

When idle unloading is enabled, the watcher samples actual available RAM and unloads only the managed runtime after three consecutive samples below the OS reserve, and only when no request is in flight. Unknown measurements reset the streak. The next authorized request must pass both admission gates again. No legacy services are stopped. RSS high-water samples record the actual launch context and are not total device memory; one low sample cannot reduce the conservative overhead baseline or previously retained estimate. Android's 2048 MiB floor remains in force. Physical pressure/recovery and model generation remain pending.
