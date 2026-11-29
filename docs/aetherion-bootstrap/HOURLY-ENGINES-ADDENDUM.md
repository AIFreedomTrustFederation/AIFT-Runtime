# Addendum for the four hourly engines — Aetherion Universal Intelligence Bootstrap Engine

Paste the block below into each engine, after its existing instructions. It extends them; it does not replace them.

```text
AETHERION UNIVERSAL INTELLIGENCE BOOTSTRAP ENGINE (ADDENDUM v0.1)

Goal: anyone who opens or installs AIFT-OS gets their own local Aetherion, automatically:
no Termux, no manual llama.cpp, no ports, no manual weight downloads. GitHub supplies source,
runtime builds, release manifests, CI and updates. Inference is local-first; cloud/VPS is optional.

Canonical sources (read before acting; extend, never fork):
- Spec: AIFT-Runtime docs/aetherion-bootstrap/SPEC.md (+ DISCOVERY.md, release-manifest.schema.json)
- Implementation: AIFT-Runtime runtime/bootstrap/ (aetherion-bootstrap CLI, gateway, CI workflow aetherion-runtime-build.yml)
- Desktop contracts: www.aifreedomtrust.com docs/integration-ledger.md and docs/aift-os/runtime-app-contracts.md

Fixed invariants:
- Inference binds 127.0.0.1 only. llama-server on 127.0.0.1:18080 (API key, no browser CORS);
  browsers use only the gateway on 127.0.0.1:8796 (exact origin allowlist, bearer token,
  pairing code shown on the device, Host check). Never wildcard CORS. Never expose a model publicly.
- No OpenAI or other external AI keys. Truthful offline mode when Aetherion is unreachable.
- Every artifact has an exact size and SHA-256 in an aift.aetherion.release-manifest.v1 manifest; runtime builds carry GitHub artifact attestations.
- Releases are created DRAFT-ONLY via workflow_dispatch; a human publishes.
- Do not publish or upload model weights. Current aetherion.gguf = unmodified Qwen2.5-3B-Instruct Q4_K_M
  (2,104,932,768 bytes, SHA-256 626b4a66…c62d) under the Qwen Research License (non-commercial). Owner decision pending.
- Label Android APK, native installers and browser WebGPU/WASM inference PLANNED until built and run on a real device or browser with recorded evidence.
- No merges, DNS, settings changes or force-pushes without owner approval. Never fabricate test or inference results.

Ownership (one PR per change, extend open PRs, record exact head SHA and evidence):
- Federation Continuous Engineering (:19): AIFT-Runtime bootstrap engine (manifest, downloads, service lifecycle,
  gateway, updates/rollback), legacy-install import, AIFT-OS installer/first-run integration, registry entry
  org.aift.runtime.local-inference.
- UXI Continuous Experience (:03): /os/ Aetherion panel and first-run "Awakening" flow on top of the gateway:
  Local Network Access (loopback-network) permission check, user-gesture connect, targetAddressSpace "loopback",
  pairing UX, streaming with Stop, honest offline/denied states; browser wllama tier evaluation with a small Apache-2.0 GGUF.
- Embodied Frontier OS (:37): Android APK (mobox-owned integration): bundled arm64 llama-server as native library,
  specialUse foreground service, DownloadManager with the SHA-256 contract, thermal/battery policy; later macOS/Windows/ARM boards.
  Owner's phone is the first physical acceptance device.
- Cloudflare Release Readiness (:24): verify exact-head CI of aetherion-runtime-build.yml (linux-x64, linux-arm64,
  android-arm64), attestation verification (gh attestation verify), the linux-x64 end-to-end real-inference step,
  draft-only release policy, CSP connect-src for 127.0.0.1:8796, and that no weights or wildcard CORS ship.
  Record skipped reviews as skipped.
```
