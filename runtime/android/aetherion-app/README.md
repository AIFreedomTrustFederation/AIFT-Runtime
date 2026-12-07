# Aetherion for Android (standalone app) — first slice

An installable app that runs Aetherion on the phone without Termux, Ubuntu, terminal sessions or
manual downloads. **Status: implemented, built by hosted CI, not yet installed or accepted on a
physical device.** No production signature exists yet.

## What this slice does

| Area | Implementation |
|---|---|
| First run | Checks the device (ARM64, `/proc/meminfo` MemTotal/MemAvailable like the bootstrap engine, free storage, thermal status, battery), chooses a Community model from the bundled catalog, asks for that model's licence acceptance, then downloads it. |
| Model choice and admission | `core/…/Admission.java` is a port of the bootstrap engine's policy and is tested against 196 vectors generated from the Python code (`core/src/test/generate_parity.py`; CI fails if they drift). The **2048 MiB Android available-memory floor**, context ≤ 512 and two threads are unchanged. On a busy phone the model is downloaded for later and not started. |
| Verified acquisition | HTTPS only, resumable (`Range`), size-bounded, full SHA-256 check against the catalog, atomic rename. Corrupt or oversized downloads are discarded. A verified file is reused. |
| Native runtime | The pinned llama.cpp `llama-server` (built by `runtime/bootstrap/build-llama-cpp.sh android-arm64`) is shipped as `lib/arm64-v8a/libllama_server.so` and executed from the app's native library directory, on 127.0.0.1:18080 with a random API key file. Model bytes are re-verified before every load. |
| Lifecycle | States: Uninitialized, Discovering, Provisioning, Idle, Loading, Ready, Generating, Cancelling, Recovering, Degraded, Offline, Error. Memory is re-admitted at every start; nothing else is ever closed to make room. Severe thermal status refuses to load. 10 idle minutes unload the model; the next request reloads it automatically. |
| Recovery | The supervisor only signals the process it started. A runtime crash restarts it (at most 3 times in 10 minutes, then Degraded until you act). A busy port is reported, never taken over. |
| Browser gateway | `core/…/Gateway.java`: `aetherion-gateway/1` on **127.0.0.1:8796**, a port of the bootstrap gateway held to the same black-box contract (`tests/gateway_contract.py`, 29 checks, run against both): loopback bind, Host check, exact Origin allowlist (`https://aifreedomtrust.com`, `https://www.aifreedomtrust.com`), 6-digit pairing code shown **only on the phone** (high-priority notification and app screen) → origin-bound session token → revocation, owner token for native callers, `max_tokens` cap, adaptive timeouts, streaming pass-through, and cancellation when the browser disconnects. The private runtime (18080, API key) is never reachable without a token. If 8796 is already used (for example by the Termux runtime) the app's gateway stays off and nothing is stopped. |
| Lifecycle on request | `core/…/SupervisedRuntime.java`: a gateway or in-app request to an idle model re-admits memory (2048 MiB floor), re-verifies the model's SHA-256, loads it and re-runs the self-test before serving; a refused reload answers `503 insufficient_resources` and stays Idle. In-flight requests block idle unload. |
| Deferred startup | If memory or temperature refuses a start, the app re-checks at 5, 8, 13, 21, 34, 55 and then every 60 s for up to 30 minutes (`core/…/Readiness.java`, same schedule as the bootstrap engine), shows each wait on screen, and starts on its own once admitted. Stop or Delete cancels the wait. Nothing else is closed to make room. |
| Your data | Everything stays in the app's private storage (`allowBackup=false`). "Export diagnostics" shares a JSON status summary; "Delete all Aetherion data" removes the model, keys, logs and settings. |

Not in this slice (next milestones): persistent Fibonacci memory journal (the Termux gateway's
identity layer is not ported yet), streaming chat UI, in-app upgrades and rollback, F-Droid
metadata, an emulator or device run in CI.

## Build and test

```sh
bash runtime/android/aetherion-app/run-core-tests.sh   # plain JVM, no SDK or network needed
```

Universal Desktop interoperability: `run-desktop-interop.sh <website checkout>` runs the website's
own Phase II browser acceptance suite (real-gateway mode) against this app's Java gateway stack on
127.0.0.1:8796 with the fake llama-server as the model. 2026-11-29 against website PR #69
`05c3a29`: **48/48** (pairing with a refused wrong code, Ready only on health + acceptance,
streaming and Stop, full reply, idle → Idle → reload on the next message, gateway-only access with
8794/8080/18080 never contacted, revocation). This proves protocol and UI interoperability on a
desktop JVM and Chrome, not on-device behaviour or inference quality.

CI also checks the packaged runtime with `check-native-elf.py`: AArch64 PIE, `/system/bin/linker64`,
only Android-provided libraries, and 16 KiB-aligned LOAD segments.

APKs are built by `.github/workflows/aetherion-android-app.yml`: an **unsigned release APK**
(artifact `aetherion-android-unsigned-apk`, the input of the owner-only signing workflow) and a
**test-only debug APK** (`org.aift.aetherion.test`, signed with the runner's throwaway debug key).
A local build needs the Android SDK (compileSdk 35) and the runtime binary copied to
`src/main/jniLibs/arm64-v8a/libllama_server.so`; `preBuild` refuses to package an app without it.

## Application ID `org.aift.aetherion` — compatibility check (2026-11-29)

* **Syntax:** valid Android application ID (`core/…/AppId.java`, tested).
* **Collisions:** no listing was found for it on F-Droid or Google Play (both pages returned
  not-found client errors), and no other Federation code uses it as an Android package. The
  Universal Desktop uses the same string as its *desktop app registry* ID, which is a separate
  namespace and does not conflict.
* **Domain:** reverse-domain IDs conventionally use a domain the publisher controls.
  **`aift.org` is not a Federation domain** (it currently redirects to a domain-for-sale page), and
  "AIFT" is also used by an unrelated company. This is not a technical blocker and F-Droid does not
  require domain ownership, but it is a naming decision to make deliberately.
* **Permanence:** Android's developer verification (enforced in some regions since 2026-09-30,
  globally from 2027 on certified devices) registers a package name to a developer by proving
  ownership **with the APK signed by the production key**. The application ID and the production
  signing key therefore become permanent together at first registration.

**Migration to `com.aifreedomtrust.aetherion` (prepared, not adopted — needs the owner's explicit
identity approval).** It matches the Federation's domain `aifreedomtrust.com` and passes the
syntax check. Adopting it is one line, `aetherion.applicationId=com.aifreedomtrust.aetherion`; the
CI package checks, build evidence and app diagnostics all derive the ID from that property, and the
test build becomes `com.aifreedomtrust.aetherion.test`. The Java packages and Gradle `namespace`
stay `org.aift.aetherion` (Android allows them to differ from the application ID), so no source
moves. Because no production-signed build or developer-verification registration exists yet,
switching now has no migration cost for users; after the first production release it would be a
different app that cannot update the old one.

The ID is set in one place (`gradle.properties` → `aetherion.applicationId`). Test builds use
`org.aift.aetherion.test` so they can never upgrade or be confused with a production install.
**Owner decision before the first production-signed build:** keep `org.aift.aetherion` (optionally
acquire `aift.org`), or switch to an ID under a Federation-controlled domain such as
`com.aifreedomtrust.aetherion`.


## Automatic application updates (source candidate; release activation pending)

The Android Application registers foreground lifecycle callbacks and checks the stable update channel on cold launch and foreground entry, coalescing rapid resumes. The installed app remains usable when the network, signature, storage or package checks fail. The updater stages only an authenticated newer APK in its own private cache, reuses a fully verified staged APK, and never downloads a model or stops another service. It offers Android installation confirmation only while the native runtime is uninitialized/offline and its gateway is off. No silent installation. Interrupted partial downloads restart; byte-range resume and persistent progress UI remain follow-ups. Test/debug builds do not contact the stable channel.

The release owner must separately approve and provision a persistent APK signing identity, metadata signing key and canonical HTTPS publication path. Set Gradle properties `aetherion.versionCode` (strictly increasing), `aetherion.versionName` and `aetherion.updatePublicKey` (base64 DER/SPKI RSA public key, >=2048 bits). Without the public key, the updater performs no network activity. The canonical endpoint is proposed as `https://aifreedomtrust.com/updates/aetherion/stable/` and must be approved and published before activation. The immutable APK filename is its lower-case SHA-256 plus `.apk`. No redirects or arbitrary URLs are accepted.

`manifest.v1` contains exactly nine LF-terminated ASCII lines followed by a base64 SHA256withRSA signature over those nine lines, then a final LF. In order: `aift.android.update.v1`, `stable`, installed package ID, positive versionCode, APK size in bytes, APK SHA-256, APK certificate SHA-256, exact source commit SHA, Unix expiry (seconds, at most seven days in the future). Metadata signing and APK signing are separate trust responsibilities. The app verifies the installed and staged APK signer, package and version, and persists the highest observed version/digest. Publish only after the exact build attestation and release approval have been independently verified; the client does not independently verify GitHub attestation. Never place private keys in Git, logs or chat. No endpoint publication, key creation, signing activation or deployment is part of this source candidate.

Run `bash run-core-tests.sh` for signed metadata and corrupt/oversize/downgrade/replay cases. Hosted Android compile, physical in-place upgrade, interrupted download, permission/installer handling and data preservation remain required acceptance gates.

### Update preparation interlock

The app can check and download updates while the runtime is in use. To
continue to the Android installer, stop the runtime first. Preparation
holds one exclusive in-process lease through final APK re-verification
and handing the request to Android. Runtime service work, outstanding
gateway requests, and model-licence writes cannot overlap that preparation.
Canceling or failing preparation releases its lease. Dispatch is not
installation success: this build does not yet recover a durable installer
session or verify a completed in-place upgrade.
