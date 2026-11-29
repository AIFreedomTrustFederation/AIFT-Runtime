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
```

Ports: llama-server `127.0.0.1:18080` (API key required, browser CORS disabled); gateway
`127.0.0.1:8796` (the only browser-facing endpoint). The legacy `127.0.0.1:8080` server
started by `runtime/ai/start.sh` is detected, not touched.

Install root: `$AETHERION_HOME`, else `~/.aetherion` (Termux), `~/.local/share/aetherion`
(Linux), `~/Library/Application Support/Aetherion` (macOS), `%LOCALAPPDATA%\Aetherion`.

## Not done here

No model weights are published or uploaded. `aetherion.gguf` (byte-identical to
Qwen2.5-3B-Instruct Q4_K_M, Qwen Research License) is not in any manifest until the owner
decides on license and redistribution. Release publishing is manual and draft-only.
