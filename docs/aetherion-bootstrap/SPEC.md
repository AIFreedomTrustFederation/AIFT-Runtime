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
| **Genesis** (in development) | self-trained Aetherion weights | development authorized; nothing installable, release-eligible or default until verified with real evidence (§15.4) |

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

**Locked Community defaults (owner-approved 2026-11-29),** recorded in the catalog's
`defaults` table and enforced by tests:

| Device profile | Default model |
| --- | --- |
| lightweight | `qwen2.5-0.5b-instruct-q4km` |
| mobile | `olmo-2-0425-1b-instruct-q4km` |
| standard, advanced, professional, workstation | `qwen2.5-1.5b-instruct-q4km` (until a 7B model is approved) |

Olmo 3 7B was **not approved** and stays `release_eligible: false`. Any `defaults` entry must name
a release-eligible model of that edition whose profile does not exceed the table's profile, so
an ineligible model cannot become a default. The Research table maps mobile and above to
`qwen2.5-3b-instruct-q4km-research` (opt-in only). Evidence: [`MODEL-EVALUATION.md`](MODEL-EVALUATION.md).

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

**These are engineering targets, not verified hardware requirements.** Selection: if the model
catalog has a `defaults` table for the edition, use the **locked default** for the device profile.
If that model does not fit (`min_hardware` RAM, disk, arch) or is not eligible, step down one
profile at a time. Without a table, use the largest model that fits. Then a measured load + generation self-test must pass before the model is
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
tokens/second, and `measured_overhead_mib` per model SHA-256: peak RSS (`VmHWM`) minus weights
minus KV cache, recorded after a real self-test on this device). `identity/` and `memory/` hold
the identity layer (§15).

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
* Release signing: owner-held key, CI wiring behind a disabled gate, unsigned/debug acceptance
  first. See [ANDROID-SIGNING.md](ANDROID-SIGNING.md). No APK exists yet.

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

## 8. Gateway contract — `aetherion-gateway/1` (authoritative)

This section is the normative contract that desktop connectors (www PR #69 `/os/`, the Android
WebView and native shells) implement against. The implementation is
`runtime/bootstrap/aetherion_bootstrap/gateway.py` in AIFT-Runtime PR #22. Its tests are
`tests/test_aetherion_bootstrap.py::GatewayTests` and `tests/test_aetherion_editions.py`
(`StatusAcceptanceTests`, `OriginPolicyTests`). If the code and this section disagree, that is a
bug; fix whichever one is wrong in the same PR.

### 8.1 Listeners and ports

| Listener | Address | Who may call | Auth |
| --- | --- | --- | --- |
| llama-server | `127.0.0.1:18080` | the gateway only | API key file. CORS is `localhost`, so browser cross-origin reads are rejected |
| **Gateway** | `http://127.0.0.1:8796` | desktop (browser/WebView), CLI, native shell | bearer token |

* The gateway binds `127.0.0.1` only and refuses any other bind address.
* Port `8796` is fixed for `aetherion-gateway/1`.
* **Reserved ports.** `8080` (the existing Aetherion llama.cpp service), `8794` (the existing
  MoBox/`aiftd` companion, PR #69 `aift-companion/0.1`), `8787` (Federation Console) and `8788`
  (AIFT-OS Console) are **reserved for the existing services until their replacements pass
  physical acceptance**. The bootstrap never binds, stops, restarts or rebinds them, and the CLI
  refuses them as `--gateway-port`/`--upstream-port` (exit 2). Retiring any of them needs a recorded
  physical acceptance of the replacement on the owner's device and a separate owner decision.
* Connectors call `http://127.0.0.1:8796`. `localhost:8796` is also accepted as a Host.

### 8.2 Request rules (every request, checked in this order)

1. **Host.** It must be exactly `127.0.0.1:8796` or `localhost:8796`. Otherwise the gateway
   returns `421 host_not_allowed` and closes the connection, as a DNS-rebinding defence.
2. **Origin.** If the header is present, it must be allowlisted (§8.3). Otherwise the gateway
   returns `403 origin_not_allowed` with **no** CORS headers and closes the connection. Requests
   with no `Origin` header (CLI, native shells) pass this step, but browser session tokens never
   work without their Origin.
3. **Body** (POST). It needs exactly one `Content-Length`, made of ASCII digits (at most 10),
   and at most 1 MiB. `Transfer-Encoding` is not supported. The body must be complete and be a
   JSON **object** (an empty body counts as `{}`). Otherwise: `400 invalid_request`.

Every response carries `Content-Type: application/json` (or `text/event-stream` for streams) and
`Cache-Control: no-store`. Gateway-generated JSON also carries `X-Content-Type-Options: nosniff`. For an allowlisted Origin it also carries `Access-Control-Allow-Origin: <that exact origin>`
and `Vary: Origin`. The value comes from the allowlist, never copied from the request.
`Access-Control-Allow-Credentials` is never sent: auth is a bearer header, not cookies.

### 8.3 Origin allowlist

* **Always allowed (built in):** `https://aifreedomtrust.com` and `https://www.aifreedomtrust.com`.
  Extra origins are *added*; they never replace these. `--no-default-origins` exists for
  development only.
* **Extra exact origins:** add them with `serve --allow-origin https://host` (repeatable) or
  `$AETHERION_HOME/gateway.json` `{"allowed_origins": ["https://…"]}`. Each entry is parsed
  strictly (`parse_origin`) and must already be in canonical form, otherwise startup fails:
  * scheme `https`, or `http` only for `127.0.0.1`/`localhost` (local development);
  * lowercase ASCII host made of valid DNS labels, or `127.0.0.1`/`localhost`; optional numeric
    port 1–65535; nothing else;
  * refused: `*` anywhere, userinfo (`user@`), any path (including a trailing `/`), query,
    fragment, uppercase, non-ASCII/IDN, whitespace, and bad or empty ports.
  Matching is an exact string match on the canonical origin.
* **Wildcard and pattern origins are DISABLED (owner decision, 2026-11-29).** There is no pattern
  option in code. `gateway.json` `allowed_origin_patterns` is **refused** at startup (not
  silently ignored), and the former `--allow-origin-pattern` flag was removed.
* **Previews (e.g. Cloudflare Pages `https://<branch>.aifreedomtrust.pages.dev`).** Allowed only as
  exact HTTPS origins that the owner adds explicitly for the preview being tested
  (`--allow-origin https://<branch>.aifreedomtrust.pages.dev`), with explicit user consent: the
  preview still has to pair with the code shown on the device (§8.6), it receives its own token
  bound to that exact origin (a token from `pr-1…` does not work from `pr-2…`), and the token is
  revocable (`DELETE /aetherion/v1/pair`, or a gateway restart revokes all sessions). Remove the
  origin when the preview is done.
* The `/os/` CSP must include `connect-src http://127.0.0.1:8796`.

### 8.4 Endpoints

| Method + path | Auth | Request | Success response |
| --- | --- | --- | --- |
| `OPTIONS *` | none | CORS preflight | `204`. For an allowlisted Origin: `Access-Control-Allow-Methods: GET, POST, DELETE, OPTIONS`, `Access-Control-Allow-Headers: Authorization, Content-Type`, `Access-Control-Max-Age: 600`, and `Access-Control-Allow-Private-Network: true` if the request carried `Access-Control-Request-Private-Network: true` |
| `GET /aetherion/v1/status` | optional bearer | — | `200` status object (§8.5) |
| `POST /aetherion/v1/pair/start` | none; **Origin required** | `{}` | `200 {"pairing_id": "<16 chars>", "expires_in": 120}` |
| `POST /aetherion/v1/pair/complete` | pairing code | `{"pairing_id": "…", "code": "<6 ASCII digits>"}` | `200 {"token": "<43 chars>", "expires_in": 2592000}` |
| `DELETE /aetherion/v1/pair` | session bearer, same Origin | — | `204`, empty body; the session is revoked |
| `GET /v1/models` | bearer | — | proxied llama-server JSON (OpenAI list shape; model id `aetherion`) |
| `POST /v1/chat/completions` | bearer | OpenAI chat body | proxied llama-server JSON, or SSE when `stream: true` (§8.7) |

Any other path returns `404 not_found`. `/v1/*` paths are checked for auth after the path, so
unknown `/v1/*` paths also return `404`.

### 8.5 Status object

```json
{"service": "aetherion-gateway", "protocol": "aetherion-gateway/1", "version": "0.1.0",
 "state": "ready", "health": true, "accepted": true, "edition": "community",
 "authorized": false, "pairing": "code-confirmation"}
```

| Field | Type | Meaning |
| --- | --- | --- |
| `protocol` | string | `aetherion-gateway/1`. Connectors must check it, and treat an unknown major version as incompatible |
| `state` | `"ready"` \| `"live"` \| `"idle"` \| `"offline"` | `ready` = `health` and `accepted`. `live` = upstream healthy but not accepted. `idle` = the model was unloaded after inactivity (`serve --idle-unload-minutes`); the next authorized `/v1/*` request reloads it (SHA-256, admission and self-test re-run) and may take seconds. `offline` = upstream unreachable. **Show "online" only for `ready`; show `idle` as "sleeping, wakes on first message".** |
| `health` | bool | llama-server `/health` returned 200 just now (2 s probe) |
| `accepted` | bool | at startup the installed model's SHA-256 matched the record, the authenticated model listing succeeded, and a real self-test generation passed |
| `edition` | `"community"` \| `"research"` \| `null` | edition of the running model. `research` means non-commercial research/evaluation use only, and the UI must show that notice |
| `authorized` | bool | the presented bearer is valid **for this Origin** |
| `pairing` | string | `code-confirmation` (the only method in v1) |

No model file, device or path details are exposed.

### 8.6 Pairing and tokens

1. `POST /aetherion/v1/pair/start` with the page Origin. The device (console, notification or
   native UI) shows a 6-digit code valid for **120 s**. The page never sees the code.
2. The user types the code into the page, which sends `POST /aetherion/v1/pair/complete` from
   the **same Origin**. The code allows **5 attempts**, and a pairing is single-use. On
   success the page gets a session token valid for **30 days**, bound to that exact Origin.
   Keep it in that origin's storage and send `Authorization: Bearer <token>`.
3. Limits: one `pair/start` per Origin every **2 s**, at most **64** pending pairings and
   **128** active sessions. Over a limit, `pair/start` returns
   `429 pairing_rate_limited` with `Retry-After: 2`. When session capacity is full,
   `pair/complete` returns `403 pairing_failed`.
4. `DELETE /aetherion/v1/pair` revokes the presented session, and only from its own Origin.
   Sessions are held in memory, so restarting the gateway revokes all of them. The page then
   gets `401` and must pair again.
5. The **owner token** (`$AETHERION_HOME/run/gateway-token`, 0600; it persists across restarts, and deleting the file before `serve` rotates it) is for
   the CLI and native shells, and works with or without an Origin. A web page must never
   receive it. The Android WebView may receive it only through a bridge restricted to the
   bundled origin.

### 8.7 Generation and streaming

* `max_tokens` (or `max_completion_tokens`) must be a positive integer and is capped at 1024 by
  default. `stream` must be a boolean. Otherwise the gateway returns
  `400 invalid_generation_options`. Other OpenAI fields pass through to llama-server unchanged.
* **Non-stream:** the gateway relays llama-server's status and JSON body (up to 16 MiB).
* **Stream (`stream: true`):** on upstream `200` the gateway returns `200`,
  `Content-Type: text/event-stream` and `Connection: close`, then passes the SSE chunks
  (`data: {…}` lines, OpenAI `chat.completion.chunk` deltas) through unchanged until
  `data: [DONE]`. If upstream returns anything other than `200`, the gateway relays that status
  as plain JSON, not SSE.
* **Stop:** abort the fetch (`AbortController`); the gateway closes the upstream request.
* **Truncation:** the gateway ends the stream without `[DONE]` when the total time budget runs
  out or the upstream stalls past the idle limit (§9). Connectors must show a stream that ends
  without `[DONE]` as **interrupted**, not complete.
* **Timeouts** come from the measured tokens/second (§9). `504 runtime_timeout` means
  llama-server did not answer within the first-token budget.

### 8.8 Error codes

Every gateway-generated error body is `{"error": "<human text>", "code": "<code>"}`. Match on
`code`, never on `error` text.

| HTTP | `code` | When |
| --- | --- | --- |
| 400 | `invalid_request` | bad Content-Length, Transfer-Encoding, incomplete or non-object JSON, body > 1 MiB |
| 400 | `invalid_generation_options` | `max_tokens` not a positive integer, or `stream` not a boolean |
| 400 | `origin_required` | `pair/start` without an Origin header |
| 401 | `unauthorized` | missing, invalid or expired bearer, or a session token used from another Origin (`WWW-Authenticate: Bearer` on `/v1/*`); also a failed `DELETE /pair` |
| 403 | `origin_not_allowed` | Origin not allowlisted (no CORS headers, so a browser sees only a network error) |
| 403 | `pairing_failed` | unknown, expired or used pairing, wrong code, attempts exhausted, Origin mismatch, or session capacity full |
| 404 | `not_found` | unknown path |
| 421 | `host_not_allowed` | Host is not `127.0.0.1:8796` / `localhost:8796` |
| 429 | `pairing_rate_limited` | `pair/start` throttled (`Retry-After: 2`) |
| 503 | `runtime_offline` | gateway is up but has no llama-server (or an idle reload failed) |
| 503 | `insufficient_resources` | an idle reload was refused by launch admission (§14): not enough available memory now |
| 504 | `runtime_timeout` | llama-server did not respond in time |
| other | (llama-server body) | relayed llama-server statuses on `/v1/*` (e.g. 400 for a bad chat body) keep llama-server's OpenAI-style error JSON, which has no `code` from the gateway |

A browser cannot read a `403 origin_not_allowed` (it has no CORS headers) or a failure blocked
by Local Network Access. Treat a `TypeError` from fetch as "unreachable or not permitted" and
go to the truthful offline state.

### 8.9 Browser permission flow (public HTTPS page → loopback)

Chrome 142+ gates this with the **Local Network Access** permission `loopback-network`. The
older Private Network Access preflight is deprecated, but the gateway still answers it for
allowlisted origins only, which is harmless for older Chromium/WebView builds. The desktop must:

1. Call `navigator.permissions.query({name: "loopback-network"})` and catch unknown-name errors.
2. If `granted`, connect. If `prompt`, show an explanation and connect **only from a user
   gesture** ("Connect to Aetherion on this device"). If `denied`, show how to re-enable it in
   site settings and stay in the truthful offline mode.
3. Use `fetch("http://127.0.0.1:8796/…", {targetAddressSpace: "loopback"})` (mixed-content exemption).
4. `GET /aetherion/v1/status` → check `protocol`. If `authorized` is false: `pair/start`, the
   user reads the code on the device, then `pair/complete`. Show "online" only for
   `state == "ready"`.

**Coordination with PR #69.** The desktop at `b92ca89` expected `aift-companion/0.1` on
`127.0.0.1:8794`. A separate worker is switching that connector to this contract on 8796.
The existing services on 8080 and 8794 are preserved (§8.1): 8080 stays a legacy-detect fallback
and 8794 remains the companion until their replacements pass physical acceptance.

## 9. Streaming and adaptive timeouts

* Readiness timeout = `30 s + 25 s × model GiB`, ×2 under 6 GB RAM, ×1.5 at ≤ 4 cores,
  clamped 30–900 s.
* After the self-test the measured tokens/second (llama.cpp `timings.predicted_per_second`) is
  stored. Per request: connect 5 s; first token `clamp(200/tps, 20–300 s)`; idle gap between
  stream chunks `clamp(20/tps, 15–120 s)`; total `clamp(1.5 × max_tokens/tps + 30, 60–1800 s)`.
* Streaming passes SSE chunks through unchanged (§8.7). The desktop shows tokens as they arrive
  and offers Stop, which closes the connection. A stream that ends without `[DONE]` is shown as interrupted.

## 10. Updates and rollback

* Side-by-side install: new runtime directory + content-addressed model; `state.json` keeps
  `current` and `previous`.
* `install --verify` is **transactional**: the candidate is started on a free ephemeral loopback
  port with its own PID file (`llama-server-verify.pid`), next to (not instead of) a running
  service, and must pass launch admission (§14) and one real generation. Only then is it
  activated (`current` → `previous`). On failure nothing changes (exit 7). A running `serve`
  picks up the new slot at its next (re)load. `rollback` swaps manually.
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
   Qwen2.5-3B stays an opt-in Research Edition (§2.1). OLMo 2 1B is the mobile default. The
   third-party Olmo 3 7B GGUF is not approved, so it stays `release_eligible: false`.
2. **Publishing:** draft-only bundle tooling exists (§16). Still open: whether to create a draft
   release after review (the manual job needs the workflow on the default branch), and later
   whether to publish it.
3. **Signing:** GitHub artifact attestations are free and keyless. Android release signing: the
   owner generates the key offline and decides on Play App Signing, secrets and enabling the gate
   ([ANDROID-SIGNING.md](ANDROID-SIGNING.md)). Nothing is configured.
4. **Preview origins: decided (2026-11-29).** Wildcards stay disabled; exact HTTPS preview origins
   only (§8.3).
5. **Reserved ports:** when to retire 8080/8794 after a replacement passes physical acceptance.
6. **Constrained-device admission:** the conservative Android floor (2048 MiB available, ctx 512,
   2 threads) blocks launches the measured estimate would admit (≈0.9 GiB for Qwen2.5-0.5B at
   ctx 1024 on the 5628 MiB phone). Lower it only after a measured device run (§14).
7. **Memory journal:** off by default. Whether the desktop may offer it (per-origin consent UI).
8. **Genesis:** authorized for development; never release-eligible, a default or "ready" without
   independently verified evidence (§15.4).

## 14. Adaptive resource manager

Implementation: `runtime/bootstrap/aetherion_bootstrap/resources.py` plus the launch policy in
`manifest.launch_admission` (both in PR #22). Tests: `tests/test_aetherion_resources.py`.

* **Selection starts from the catalog `defaults` table** for the edition and the *effective*
  profile, then steps down. `--model` (named selection) goes through exactly the same edition,
  licence, profile, RAM, disk, arch, context and memory checks; it never bypasses them.
* **Estimate** (MiB) = weights + KV cache + runtime overhead.
  * KV cache = `kv_bytes_per_token × ctx` with `kv_bytes_per_token = 2 × block_count ×
    head_count_kv × (embedding_length / head_count) × 2` (f16 K and V), read from the GGUF headers
    and stored per model in the catalog `resources` block.
  * Overhead, first available: measured on this device × 1.10 → catalog evidence × 1.25 →
    `0.8 × weights + 128` (conservative fallback). Catalog values are peak RSS measurements from
    the linux-x64 evaluation box ([MODEL-EVALUATION.md](MODEL-EVALUATION.md#runtime-overhead)), not
    phone measurements.
* **Admission uses AVAILABLE memory, never total and never swap:** estimate ≤ available −
  reserve, reserve = max(256 MiB, 5 % of total). Unknown available memory fails closed.
  Context is halved (to a 1024 floor) before stepping down a model, unless `--ctx` requires a
  minimum.
* **Launch policy (conservative, from the :19 engine):** on Android, at least 2048 MiB available
  (or model bytes + 1024 MiB, or the declared minimum, if higher), ctx ≤ 512 and ≤ 2 threads for
  initial acceptance. **Both gates must pass at every launch**; the stricter one wins.
* **Provisioning is separate from launch.** On Android, when nothing is launch-admissible now,
  the smallest compatible default may be staged (`launch_admissible_now: false`) without starting.
* **Thermal / battery** (sysfs `/sys/class/thermal`, `/sys/class/power_supply`, Termux
  `termux-battery-status`): ≥ 75 °C hot → one profile down, half the threads; ≥ 85 °C critical →
  lightweight only, quarter threads; discharging ≤ 30 % → one profile down; ≤ 15 % → lightweight
  only. Missing sensors are reported as `unknown` and cause no penalty.
* **Idle unload:** `serve --idle-unload-minutes N` (default 10 on Android, off elsewhere) stops
  llama-server after N minutes with no request in flight; status becomes `idle`. The next
  authorized request reloads it, re-checking SHA-256, admission (`503 insufficient_resources` if it
  no longer fits) and the self-test.
* **Switching** is transactional (§10).
* Not done: GPU/VRAM accounting, macOS available-memory detection (launch deferred), live
  pressure monitoring while a model is loaded.

## 15. Model-agnostic identity, Fibonacci memory and Federation knowledge

Implementation: `runtime/bootstrap/aetherion_bootstrap/identity.py` (PR #22), CLI
`aetherion-bootstrap memory identity|stats|verify`. Tests: `tests/test_aetherion_identity.py`.

### 15.1 What already existed (reused)

| Existing design | Where | Reused as |
| --- | --- | --- |
| Fibonacci memory contract `aift.memory.fibonacci.v1` (roots/trunk/branches/leaves/flowers/fruits, boundaries 1, 2, 3, 5, 8 …, budget 34:21:13:21:8, context ladder 512 × F(n)) | AIFT-OS `docs/platform/fibonacci-intelligence-memory-training.md` (proposal, no implementation) | roots journal schema, boundaries and token budget |
| UXI system prompt | AIFT-OS `internal/uxi/engine.go` | default charter text (adapted) |
| Aetherion identity line | AIFT-Runtime `runtime/ai/chat.sh` | default charter text |
| Federation knowledge index | mobox `federation/` manifest and knowledge base, mysterion seed | knowledge pointers (paths only; nothing is copied) |
| Agent task/performance memory | AIFT-Runtime `runtime/core/install-aetherion-memory-v51/v65.sh` | not reused: it is task history in `$HOME/AIFT/registry`, not conversation memory |

### 15.2 What is new

* `identity/identity.json` (`aift.aetherion.identity.v1`): charter + knowledge pointers. It is
  independent of the model weights, so it survives model swaps and rollbacks. The gateway
  injects the charter only when a chat request has no system message (`--no-identity` disables).
* `memory/<scope>/roots.jsonl` (`aift.memory.fibonacci.v1#root`): append-only, SHA-256
  hash-chained, fsynced records of the last user turn and the reply, each with model provenance.
  One scope per trust domain (one per paired origin, `local-owner` for the CLI/owner token).
  `branches.json` marks Fibonacci boundaries as `unsummarized`.
* **Off by default.** Enabled only by `serve --memory-journal` or `gateway.json`
  `"memory_journal": true`. `memory verify` detects tampering (exit 8).
* **Explicit recall.** `memory recall "<text>"` searches only the `local-owner` scope, only user
  statements, after verifying the whole chain; at most 3 excerpts, a 4 MiB journal bound, and
  `integrity_failed` (exit 8) instead of results when any record fails verification. Recalled
  statements are historical, not verified facts, and nothing is written.
* **Erase per scope.** `memory forget <scope>` (a name from `memory stats`) deletes that scope's
  journal and checkpoints and nothing else. Symbolic links and non-regular files are refused, the
  record count is reported only for a regular journal within 4 MiB (otherwise `null`), and erase
  holds the same interprocess scope lock (`memory/.locks/<scope>.lock`) as append, verify and
  recall, so it cannot interleave with a running gateway's write. Turning the journal off stops new writes; it does
  not delete what was kept. These are four separate capabilities: ephemeral session context
  (native app, never saved), persistent journal (opt-in), verified recall (explicit) and
  training (not implemented).

### 15.3 Not done

Summaries for trunk/branches/leaves, automatic injection of recalled memory into prompts, a
consent UI in the desktop, per-scope export, recall across paired-browser scopes, and training
(fruits).

### 15.4 Genesis

Genesis model development is authorized. No Genesis model, weights or results exist in these PRs.
A Genesis model can enter the catalog only with independently produced, verifiable evidence
(provenance, licence, checksums, evaluation runs); until then it cannot be `release_eligible`, a
catalog default, or shown as `ready` (manifest validation already requires `release_eligible`
for defaults, and `ready` requires a real self-test of the installed bytes).

## 16. Release bundle (draft only)

* `third-party-notices.py` writes `THIRD-PARTY-NOTICES.txt` into every runtime archive: llama.cpp
  and ggml, nlohmann/json, cpp-httplib, stb_image, miniaudio, sheredom/subprocess.h, xxHash, sha1,
  sha256 and rotate-bits, with their licence texts. It fails if an expected component disappears.
* `assemble-release-bundle.py` produces: archives + `.sha256`, `aetherion-release-manifest.json`
  (runtimes only), `SHA256SUMS`, `LICENSE` (MIT), `NOTICE.md`, `THIRD-PARTY-NOTICES.txt`. It
  refuses any `.gguf` name or GGUF magic, stray files and checksum mismatches. **No model weights.**
* CI job "release bundle (dry run, no release)" assembles it on every build, attests the manifest
  and `SHA256SUMS`, and uploads a workflow artifact. The manual `draft-release` job (dispatch only,
  `--draft`) reuses the same assembler. Nothing is published.
