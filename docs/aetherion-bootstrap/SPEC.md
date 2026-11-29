# Aetherion Universal Intelligence Bootstrap Engine — specification v0.2

**Status:** draft for owner review. First implementation slice: AIFT-Runtime PR
`feat/aetherion-bootstrap-engine` (`runtime/bootstrap/`). Evidence for every statement about
existing code: [`DISCOVERY.md`](DISCOVERY.md).

**Goal:** a person opens or installs AIFT-OS and their own Aetherion starts on their own
hardware. They never open Termux, build llama.cpp, choose ports or download weights by hand.
GitHub provides source, runtime builds, release manifests, CI and updates. Inference is
local; there is no mandatory cloud inference, subscription or third-party AI key.

**Invariants (all platforms)**

1. Inference binds to loopback only (`127.0.0.1`). Nothing is ever exposed on a LAN or the internet.
2. No OpenAI or other external AI keys. Cloud/VPS inference is optional and opt-in (VPS repo).
3. Every downloaded byte is checked against an exact size and SHA-256 from a release manifest before use.
4. Browsers reach Aetherion only through the gateway: exact origin allowlist, bearer token, no wildcard CORS.
5. Never report "online" or "installed" without evidence: readiness = `/health` ok **and** an
   authenticated model listing; acceptance = the installed model's SHA-256 re-verified at start **and**
   one real generation. The gateway reports `ready` only when both hold (§8).
6. Legacy installs are detected and reported, never modified or deleted.
7. Model weights are not published until license and redistribution are confirmed and the owner approves.
   Manifests point at upstream Hugging Face URLs pinned to a commit revision and SHA-256.
8. No model is installed without a valid provenance/licensing record that is release-eligible for the
   selected edition (§2.1).

## 1. Ownership

| Piece | Owner repo | This cycle |
| --- | --- | --- |
| Universal installer, first-run flow, app lifecycle, desktop integration | **AIFT-OS** | planned |
| Bootstrap engine: detection, manifests, downloads, service lifecycle, gateway, streaming, updates | **AIFT-Runtime** | **first slice built** |
| Android native runtime and service supervision (APK, foreground service) | **mobox** (Android integration; upstream Wine/Box64 untouched) with the existing VPS `android/aift-cloud-runtime` as prior art | planned |
| Cross-platform builds, hardware lab verification, device matrix | **AIFT-Forge** | planned (CI matrix lives in AIFT-Runtime for now) |
| Optional private/federated inference host | **VPS** | existing Ollama candidate, unchanged |
| Browser-native inference + Universal Desktop panel + companion connector | **www.aifreedomtrust.com** (`/os/`) | Phase II worker on PR #69; contract below |
| Org-wide release, compatibility and provenance policy (reusable workflows) | **.github** | planned |

## 2. Release manifest — `aift.aetherion.release-manifest.v1`

JSON Schema: [`release-manifest.schema.json`](release-manifest.schema.json). Published as a
release asset `aetherion-release-manifest.json` next to the artifacts it describes.

```json
{
  "schema": "aift.aetherion.release-manifest.v1",
  "version": "aetherion-runtime-v0.1.0",
  "channel": "preview",
  "runtimes": [{
    "target": "linux-x64", "format": "tar.gz",
    "entrypoint": "aetherion-runtime-linux-x64/bin/llama-server",
    "urls": ["https://github.com/AIFreedomTrustFederation/AIFT-Runtime/releases/download/<tag>/aetherion-runtime-linux-x64.tar.gz"],
    "sha256": "<64 hex>", "size": 7331472,
    "license": {"id": "MIT", "redistribution": "allowed"},
    "upstream": {"repo": "https://github.com/ggml-org/llama.cpp", "tag": "b12843", "commit": "918fe468…"},
    "provenance": {"type": "github-attestation", "repository": "AIFreedomTrustFederation/AIFT-Runtime"}
  }],
  "models": [{
    "id": "qwen2.5-0.5b-instruct-q4km", "name": "…", "base_model": "Qwen/Qwen2.5-0.5B-Instruct",
    "format": "gguf", "quantization": "Q4_K_M", "profile": "lightweight", "context_default": 2048,
    "min_hardware": {"ram_mib": 1024, "disk_mib": 600, "arch": ["x64", "arm64"]},
    "urls": ["https://…"], "sha256": "<64 hex>", "size": 491400032,
    "license": {"id": "Apache-2.0", "redistribution": "allowed", "url": "…",
                "requires_acceptance": false, "commercial_use": true, "notice": null},
    "provenance": {"type": "none"}
  }]
}
```

Rules enforced by the client (`manifest.py`): HTTPS URLs only; lowercase 64-hex SHA-256;
exact positive byte size; license `id` and `redistribution` ∈ {allowed, conditional,
forbidden, unknown}; models must be GGUF with a quantization, profile and minimum hardware;
runtime entrypoints must be relative paths inside the archive. A model whose license sets
`requires_acceptance: true` is installed only with `--accept-license <id>` (UI: an explicit
"I have read the license" step).

Multiple manifests can be combined (`--manifest` is repeatable; duplicate model ids are rejected),
so the runtime release manifest and the model catalog
[`runtime/bootstrap/manifests/aetherion-models.v1.json`](../../runtime/bootstrap/manifests/aetherion-models.v1.json)
are versioned separately. A model may set `chat_template` (a llama.cpp built-in template name) when
its embedded template cannot be parsed by the pinned runtime.

### 2.1 Editions and model records — `aift.aetherion.model-record.v1`

| Edition | Models | Rules |
| --- | --- | --- |
| **Community** (default) | Apache-2.0 (or MIT/BSD-3-Clause): Qwen2.5-0.5B/1.5B-Instruct, OLMo 2 0425 1B Instruct; Olmo 3 7B Instruct listed but not yet eligible | license must be permissive, permit commercial use and allow redistribution |
| **Research** (opt-in) | Qwen2.5-3B-Instruct (current `aetherion.gguf` bytes) under the Qwen Research License | `--edition research --acknowledge-research-use`; non-commercial research/evaluation only; LICENSE + NOTICE + "Built with Qwen" attribution |
| **Genesis** (future) | self-trained Aetherion weights | reserved; nothing installable yet |

Every model carries a `record` (schema in `release-manifest.schema.json`, enforced by
`records.py`): `edition`; `origin` {repo, 40-hex `revision`, file}; `sha256` and `size` (must
equal the artifact); `license` {id (must equal the artifact license id), url, `text_url`,
`text_sha256`, `text_size`}; `permitted_purposes` ⊆ {commercial, research, evaluation,
education, personal}; `redistribution_allowed`; `attribution` {notice_required, notice_text,
display}; `training_provenance` {base_model, developer, data, card_url}; `modifications`
[{by, change}]; `release_eligible`.

Enforcement in `install`:

1. Candidates are filtered to the selected edition. A model whose record is missing or invalid,
   belongs to another edition, or has `release_eligible: false` is excluded. `plan` lists each
   exclusion with its reason. If nothing fits, the exit code is 3 and the reasons are printed.
2. `--edition research` without `--acknowledge-research-use` exits 4 and prints the
   acknowledgement text: "I will use the Aetherion Research Edition only for non-commercial
   research or evaluation, as its model license requires." The acknowledgement time is stored in
   `state.json`. For research models, the acknowledgement also satisfies `requires_acceptance`.
3. Hardware selection runs **within** the edition (largest profile that fits RAM, disk and arch).
4. The license text is downloaded from `text_url`, checked against `text_sha256`/`text_size`, and
   installed as `models/<sha>.LICENSE.txt`, with a generated `models/<sha>.NOTICE.txt`
   containing origin, revision, SHA-256, license, purposes, attribution and modifications. A
   mismatched license text aborts the install.
5. A defence-in-depth eligibility check runs again just before activation. `serve` re-hashes the
   model before starting it and refuses to start on a mismatch.

The evaluation behind the Community defaults is in [`MODEL-EVALUATION.md`](MODEL-EVALUATION.md):
lightweight → Qwen2.5-0.5B, mobile → OLMo 2 1B, standard → Qwen2.5-1.5B, advanced+ → Qwen2.5-1.5B
until a 7B tier is approved.

**Provenance and signatures.**

* Runtime archives are built in GitHub Actions and attested with
  `actions/attest-build-provenance` (Sigstore-backed SLSA provenance stored by GitHub).
  Verify: `gh attestation verify <file> --repo AIFreedomTrustFederation/AIFT-Runtime`.
* The manifest is generated in the same workflow run from the attested archives (it records
  each archive's SHA-256), so verifying the archives and matching their digests to the
  manifest closes the chain.
* **Client side in v0.1:** SHA-256 + size against the manifest fetched over HTTPS from
  GitHub Releases. **Planned:** the manifest itself gets its own attestation, and clients verify
  a Sigstore bundle offline (`sigstore-python` on desktop; `sigstore-java` in the APK) before
  trusting any digest. Until then the trust root is TLS + the GitHub release, which the spec
  records as a known gap.
* Releases are created **draft-only** by a manual `workflow_dispatch`; a human publishes them.

## 3. Hardware detection and profiles

`detect` reports OS family (android detected via `TERMUX_VERSION`/`ANDROID_ROOT`/
`/system/build.prop`), architecture (`x64`/`arm64`), CPU count and features
(avx/avx2/avx512f/fma/f16c, asimd/asimddp/sve/i8mm), total and available RAM
(`/proc/meminfo`, `sysctl hw.memsize`, `GlobalMemoryStatusEx`), free disk, GPU hints
(nvidia-smi, `/dev/dri`, Adreno `/dev/kgsl-3d0`, Apple Silicon) and the runtime target
`<os>-<arch>`.

| Total RAM | Profile | Parameter range |
| --- | --- | --- |
| < 4 GB | lightweight | 0.5B–1B |
| 4–8 GB | mobile | 1B–3.4B |
| 8–16 GB | standard | 3B–8B |
| 16–32 GB | advanced | 7B–14B |
| 32–64 GB | professional | 14B–32B |
| ≥ 64 GB | workstation | 32B+ |

**These are engineering targets, not verified hardware requirements.** Selection = the largest
manifest model whose `min_hardware` (RAM, disk, arch) fits and whose profile does not exceed
the device profile; then a measured load + generation self-test must pass before the model is
marked active. Quantization, context size, GPU offload and thermals can move a device up or
down; acceptance numbers from real devices (starting with the owner's phone) go into the
AIFT-Forge device matrix.

## 4. Downloads

* Partial data in `<dest>.part` with a `<dest>.part.json` sidecar (expected SHA-256 + size);
  a partial for a different artifact is discarded, never mixed.
* Resume with `Range: bytes=N-`; a `206` must carry a matching `Content-Range`; a `200` restarts
  cleanly; more bytes than the manifest size aborts.
* Retries with exponential backoff (max 30 s) across all listed mirrors.
* Full SHA-256 before an atomic rename; mismatch deletes the partial. An existing file that
  does not match is never overwritten.
* Models are stored content-addressed (`models/<sha256>.gguf`), so updates and rollbacks never
  re-download identical weights.
* Planned: Android `DownloadManager`/WorkManager with the same sidecar contract, and a
  bandwidth/metered-network prompt before multi-GB downloads.

## 5. Existing installations

`discover` (read-only) reports: managed state (`state.json` current/previous); legacy binaries
(`~/Aetherion/llama.cpp/build/bin/llama-server`, `~/llama.cpp/build/bin/llama-server`,
`llama-server` on `PATH`); legacy models (`~/AIFT/runtime/ai/models/aetherion.gguf` and
AIFT-Runtime checkouts) classified as real GGUF vs **Git LFS pointer** (the 135-byte pointer
file that appears when LFS was never pulled), optional SHA-256; and an OpenAI-compatible probe
of `127.0.0.1:8080/v1/models`. If a legacy GGUF hashes to a manifest model's SHA-256, the
installer may import it by copy (planned) instead of downloading 2 GB again.

## 6. Install layout and state

`$AETHERION_HOME` or platform default (`~/.aetherion` on Termux, `~/.local/share/aetherion`,
`~/Library/Application Support/Aetherion`, `%LOCALAPPDATA%\Aetherion`):
`runtimes/<version>-<target>/…`, `models/<sha256>.gguf`, `run/` (0700: `llama-api-key`,
`gateway-token`, PID file; secrets 0600), `logs/`, `state.json`
(`aift.aetherion.install-state.v1`: `current`, `previous`, last 20 events, measured
tokens/second).

## 7. Service lifecycle

`serve` is the single foreground entrypoint every service manager runs: start llama-server
→ wait ready (adaptive timeout) → self-test → start gateway → on SIGTERM stop the gateway and
exactly the recorded llama-server PID (binary verified via `/proc/<pid>/exe`; never `pkill`).

llama-server flags fixed by the engine: `--host 127.0.0.1 --port 18080 --api-key-file
run/llama-api-key --cors-origins localhost --no-webui --alias aetherion`. Extra args cannot
override host, CORS or auth.

### 7.1 Android (planned — APK)

* One APK (mobox-owned Android integration) that bundles `llama-server` for arm64-v8a as a
  native library (`lib/arm64-v8a/libllama-server.so`, executed from `nativeLibraryDir`), because
  Android 10+ forbids executing files written to app data (W^X). No Termux dependency.
* A **foreground service** with a persistent notification, started from a user action (app open
  or "Start Aetherion"). Type: `specialUse` with a declared subtype (local on-device AI
  inference) — not `dataSync`, which on Android 15 has a daily time limit and cannot start from
  `BOOT_COMPLETED`. Auto-start at boot is **off** by default; Play policy review is needed for
  `specialUse`.
* Model downloads through `DownloadManager`/WorkManager into app-specific storage, same SHA-256
  contract. Respect battery saver/thermal status: lower threads, pause on critical thermal.
* The WebView desktop talks to the gateway on loopback with the owner token injected via a
  JavaScript bridge restricted to the bundled origin.
* Acceptance device: the owner's phone (previous manual inference observation, DISCOVERY §2).

### 7.2 Linux — systemd user unit (template built, not installed)

`aetherion-bootstrap unit systemd` prints a user unit with `NoNewPrivileges`, `ProtectSystem=strict`,
`ReadWritePaths=$AETHERION_HOME`, `IPAddressDeny=any` + `IPAddressAllow=localhost`,
`Restart=on-failure`. The future installer installs it only after the user agrees.

### 7.3 macOS — launchd agent (template built, not installed)

`~/Library/LaunchAgents/org.aift.aetherion.plist`, `RunAtLoad`, `KeepAlive` on failure.
Apple Silicon uses Metal in a later runtime build (planned target `macos-arm64`).

### 7.4 Windows — per-user logon task (template built, not installed)

`schtasks /SC ONLOGON /RL LIMITED` (no admin, no LocalSystem). A proper Windows service via an
MSI/MSIX installer is planned (`windows-x64` runtime target not yet built).

## 8. Local API and desktop connection

Two loopback listeners:

| Listener | Address | Who may call | Auth |
| --- | --- | --- | --- |
| llama-server | `127.0.0.1:18080` | the gateway only | API key file; CORS `localhost` (browser cross-origin reads rejected) |
| **Gateway** | `127.0.0.1:8796` | desktop (browser/WebView), CLI, native shell | bearer token |

Gateway rules (`gateway.py`): bind `127.0.0.1` only; `Host` must be `127.0.0.1:8796` or
`localhost:8796` (421 otherwise, DNS-rebinding defence); `Origin`, when present, must exactly
match the allowlist (403, no CORS headers otherwise; the echoed value is the canonical allowlist
entry); allowlist entries must be `https://…` (or
loopback for development) and `*` is rejected at startup; default allowlist
`https://aifreedomtrust.com`, `https://www.aifreedomtrust.com`; previews are added explicitly
(`--allow-origin` or `gateway.json`). Body ≤ 1 MiB with exactly one ASCII-decimal
`Content-Length` and no `Transfer-Encoding`; JSON object bodies only; `max_tokens` must be a positive
integer (capped, default 1024) and `stream` a boolean. Pairing is bounded (≤ 64 pending, ≤ 128 active
sessions, one `pair/start` per 2 s → 429 with `Retry-After`). Hardening from PR #23, folded into #22.

Endpoints:

| Method + path | Auth | Purpose |
| --- | --- | --- |
| `GET /aetherion/v1/status` | none (allowlisted origin) | `{service, protocol: "aetherion-gateway/1", version, state, health, accepted, edition, authorized, pairing}`. `state` is `ready` (upstream healthy **and** accepted: model SHA re-verified, listed and self-test passed), `live` (healthy, not accepted) or `offline`. No device details |
| `DELETE /aetherion/v1/pair` | session bearer | revokes that browser session (origin-bound) |
| `POST /aetherion/v1/pair/start` | none (allowlisted origin) | creates a 6-digit code shown **on the device** (console/notification), valid 120 s |
| `POST /aetherion/v1/pair/complete` | code | `{pairing_id, code}` → session token bound to that origin (30 days); 5 attempts, single use |
| `GET /v1/models` | bearer | proxied |
| `POST /v1/chat/completions` | bearer | proxied, `stream:true` supported |

Tokens: the owner token in `run/gateway-token` (CLI, native shells) or per-origin session
tokens from pairing. Session tokens are rejected from any other origin, and from requests with no Origin.

**Browser permission flow (public HTTPS page → loopback).** Chrome 142+ gates this with the
**Local Network Access** permission `loopback-network` (the older Private Network Access
preflight is deprecated; the gateway still answers `Access-Control-Allow-Private-Network: true`
for allowlisted origins only, which is harmless for older Chromium/WebView builds). The desktop must:

1. `navigator.permissions.query({name: "loopback-network"})` (catch unknown-name errors).
2. If `granted` → connect. If `prompt` → show an explanation and connect **only from a user
   gesture** ("Connect to Aetherion on this device"). If `denied` → show how to re-enable it in
   site settings and stay in the truthful offline mode.
3. Use `fetch("http://127.0.0.1:8796/…", {targetAddressSpace: "loopback"})` (mixed-content exemption).
4. First connection: `pair/start` → user reads the code on the device → `pair/complete` →
   keep the session token in origin storage; send `Authorization: Bearer …`.

**Port note.** PR #69's desktop at `b92ca89` expects an `aift-companion/0.1` protocol on
`127.0.0.1:8794`, and its comment says the owner's live `aiftd` already occupies 8794. The
bootstrap gateway therefore stays on **8796** (`aetherion-gateway/1`). Converging the two protocols
on 8796 is a decision listed in §13.

Coordination with PR #69: today `docs/aift-os/runtime-app-contracts.md` §5 points the
Aetherion panel at `http://127.0.0.1:8080`. The proposed change, for the Phase II worker to
adopt in its own PR, is gateway `127.0.0.1:8796` with the flow above, keeping 8080 only as a
legacy-detect fallback, and adding `http://127.0.0.1:8796` to the planned `/os/` CSP `connect-src`.

## 9. Streaming and adaptive timeouts

* Readiness timeout = `30 s + 25 s × model GiB`, ×2 under 6 GB RAM, ×1.5 at ≤ 4 cores,
  clamped 30–900 s.
* After the self-test the measured tokens/second (llama.cpp `timings.predicted_per_second`) is
  stored. Per request: connect 5 s; first token `clamp(200/tps, 20–300 s)`; idle gap between
  stream chunks `clamp(20/tps, 15–120 s)`; total `clamp(1.5 × max_tokens/tps + 30, 60–1800 s)`.
* Streaming passes SSE chunks through unchanged; the desktop shows tokens as they arrive and
  offers Stop (closes the connection).

## 10. Updates and rollback

* Side-by-side install: new runtime directory + content-addressed model; `state.json` keeps
  `current` and `previous`.
* `install --verify`: activate, start the new slot, run one real generation, stop. On failure
  roll back automatically to `previous` (exit 7). `rollback` swaps manually.
* Update checks: fetch the newest **published** (never draft) release manifest for the channel;
  user consent before large downloads. Planned: staged rollout percentage, keep-N garbage
  collection of old runtimes/models, signed-manifest check before any update.

## 11. Browser-native track (WebGPU / WASM) — evaluation

| Option | Model format | Fit for Aetherion | Constraints |
| --- | --- | --- | --- |
| **wllama** (llama.cpp → WebAssembly, optional WebGPU) | **GGUF as-is** | Best parity with the native runtime; same quantizations. Good for 0.5B–1.5B on phones/laptops, 3B on desktops | Multithreading needs cross-origin isolation (COOP `same-origin` + COEP `require-corp`) on `/os/`, which affects embedding third-party resources; v4 handles >4 GB via in-memory shards/RPC workers (older guidance: split ≤ 512 MB with `llama-gguf-split`); a 2 GB model is a 2 GB browser download cached in OPFS/Cache Storage |
| **WebLLM** (MLC, WebGPU) | MLC-compiled weights (e.g. `q4f16_1`) + compiled model library, **not GGUF** | Faster on WebGPU GPUs; conversion needed (`mlc_llm convert_weight` + `gen_config` + compile) from the original safetensors, not from the GGUF | WebGPU required (Chrome/Edge desktop and recent Android; Safari partial); separate artifacts to host and verify |
| transformers.js / ONNX Runtime Web | ONNX | Possible, but another conversion path | Larger runtime, different quantization |

Recommendation: start with **wllama + a small Apache-2.0 GGUF** (Qwen2.5-0.5B/1.5B-Instruct) as
the installation-free tier in `/os/`, loaded only after an explicit user action with a size
warning, verified by SHA-256 in a Web Worker. Evaluate WebLLM later for WebGPU devices. Do not
ship the 3B Qwen Research weights to browsers until the license decision is made.

## 12. Acceptance evidence (per release candidate)

Exact head SHA; CI run IDs; per-target archive SHA-256 + attestation verification output;
unit test counts; linux-x64 end-to-end bootstrap with real generation (CI); manual device
runs recorded with device model, RAM, tokens/second and logs. "Built in CI" ≠ "ran on a
device"; Android/arm64 binaries are inspected, not executed, until a device run is recorded.

## 13. Decisions needed from the owner

1. **Aetherion model license: decided (2026-11-29).** Default to Apache-2.0 Community models.
   Qwen2.5-3B stays an opt-in Research Edition (§2.1). Still open: (a) approve the
   third-party Olmo 3 7B GGUF for the advanced tier, or have CI produce our own attested
   conversion; (b) confirm OLMo 2 1B (vs Qwen2.5-1.5B) as the mobile default; (c) review the
   `release_eligible` flags in the catalog.
2. **Publishing:** whether to publish runtime draft releases (no weights) after review.
3. **Signing:** GitHub artifact attestations are free and keyless; Android release signing
   needs an owner-held keystore (never in CI logs; GitHub encrypted secret or offline signing).
4. **Gateway port** `8796` and the pairing UX for the desktop; convergence with PR #69's
   `aift-companion/0.1` on 8794.
