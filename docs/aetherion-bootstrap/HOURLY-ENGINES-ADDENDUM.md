# Addendum for the four hourly engines — Aetherion Universal Intelligence Bootstrap Engine

Paste the block below into each engine, after its existing instructions. It extends them; it does not replace them.

```text
AETHERION UNIVERSAL INTELLIGENCE BOOTSTRAP ENGINE (ADDENDUM v0.3)

Goal: anyone who opens or installs AIFT-OS gets their own local Aetherion, automatically:
no Termux, no manual llama.cpp, no ports, no manual weight downloads. GitHub supplies source,
runtime builds, release manifests, CI and updates. Inference is local-first; cloud/VPS is optional.

Canonical sources (read before acting; extend, never fork):
- Spec: AIFT-Runtime docs/aetherion-bootstrap/SPEC.md (+ DISCOVERY.md, MODEL-EVALUATION.md, release-manifest.schema.json)
- Implementation: AIFT-Runtime runtime/bootstrap/ (aetherion-bootstrap CLI, gateway, records.py, manifests/aetherion-models.v1.json, CI workflow aetherion-runtime-build.yml)
- Desktop contracts: www.aifreedomtrust.com docs/integration-ledger.md and docs/aift-os/runtime-app-contracts.md

Fixed invariants:
- Inference binds 127.0.0.1 only. llama-server on 127.0.0.1:18080 (API key, no browser CORS);
  browsers use only the gateway on 127.0.0.1:8796 (exact origin allowlist, bearer token,
  pairing code shown on the device, Host check). Never wildcard CORS. Never expose a model publicly.
  Port 8794 belongs to the owner's existing aiftd/companion: do not bind it. Converge the desktop on
  aetherion-gateway/1 at 8796 (owner decision pending for PR #69's aift-companion/0.1).
- Gateway contract = SPEC.md §8 "Gateway contract — aetherion-gateway/1 (authoritative)": endpoints, pairing,
  status schema, streaming, error codes ({error, code}; match on code), and the origin allowlist. Connectors
  (www PR #69 /os/, Android WebView) implement exactly that. Extend the contract in SPEC.md and gateway.py
  together, never in a connector alone.
- Origins: https://aifreedomtrust.com and https://www.aifreedomtrust.com are always allowed. Allow previews
  by exact origin (--allow-origin https://<branch>.aifreedomtrust.pages.dev). The pattern
  https://*.aifreedomtrust.pages.dev is OFF by default; enable it only when the owner explicitly asks,
  with --allow-origin-pattern or gateway.json allowed_origin_patterns. Never add "*" or bare shared suffixes.
- Readiness: report "ready" only when GET /aetherion/v1/status says state "ready" (upstream healthy AND
  accepted = model SHA-256 re-verified at start + authenticated listing + real self-test generation).
  "live" means not accepted yet; "offline" means unreachable. Never show online for anything less.
- No OpenAI or other external AI keys. Truthful offline mode when Aetherion is unreachable.
- Every artifact has an exact size and SHA-256 in an aift.aetherion.release-manifest.v1 manifest; runtime builds carry GitHub artifact attestations.
- Releases are created DRAFT-ONLY via workflow_dispatch; a human publishes.
- Do not publish or upload model weights. Manifests point at upstream Hugging Face URLs pinned to a commit
  revision + SHA-256.
- Editions (decided 2026-11-29). COMMUNITY (default) = Apache-2.0 only. LOCKED defaults (owner-approved, in the
  catalog "defaults" table and tests): lightweight Qwen2.5-0.5B, mobile OLMo 2 0425 1B, standard/advanced/
  professional/workstation Qwen2.5-1.5B until a 7B model is approved. Olmo 3 7B was NOT approved: keep it
  release_eligible=false. Do not change the defaults table or any release_eligible flag without owner approval. RESEARCH (opt-in) = Qwen2.5-3B (current aetherion.gguf, SHA-256 626b4a66…c62d),
  Qwen Research License, non-commercial research/eval only. It needs --edition research
  --acknowledge-research-use and installs LICENSE + NOTICE ("Built with Qwen"). GENESIS = future self-trained, reserved.
- Every model needs an aift.aetherion.model-record.v1 record (origin repo + 40-hex revision, sha256/size,
  license id/url/text sha, permitted purposes, redistribution, attribution/NOTICE, training provenance,
  modifications, release_eligible). The bootstrap refuses missing, invalid or ineligible records. Never weaken
  this check or mark a model release_eligible without owner approval. Never present Research output as
  commercially usable.
- Label Android APK, native installers and browser WebGPU/WASM inference PLANNED until built and run on a real device or browser with recorded evidence.
- No merges, DNS, settings changes or force-pushes without owner approval. Never fabricate test or inference results.

Ownership (one PR per change, extend open PRs, record exact head SHA and evidence):
- Federation Continuous Engineering (:19): AIFT-Runtime bootstrap engine (manifest, downloads, service lifecycle,
  gateway, updates/rollback), legacy-install import, AIFT-OS installer/first-run integration, registry entry
  org.aift.runtime.local-inference.
- UXI Continuous Experience (:03): /os/ Aetherion panel and first-run "Awakening" flow on top of the gateway:
  Local Network Access (loopback-network) permission check, user-gesture connect, targetAddressSpace "loopback",
  pairing UX, streaming with Stop, honest offline/live/ready states, and an edition badge (Research shows its
  non-commercial notice); browser wllama tier evaluation with a small Apache-2.0 GGUF.
- Embodied Frontier OS (:37): Android APK (mobox-owned integration): bundled arm64 llama-server as native library,
  specialUse foreground service, DownloadManager with the SHA-256 contract, thermal/battery policy; later macOS/Windows/ARM boards.
  Owner's phone is the first physical acceptance device.
- Cloudflare Release Readiness (:24): verify exact-head CI of aetherion-runtime-build.yml (linux-x64, linux-arm64,
  android-arm64), attestation verification (gh attestation verify), the linux-x64 end-to-end real-inference step
  (Community catalog install + the Research no-acknowledgement refusal),
  draft-only release policy, CSP connect-src for 127.0.0.1:8796, and that no weights or wildcard CORS ship.
  Record skipped reviews as skipped.
```
