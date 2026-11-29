# Independent artifact verification, PR #22 head `edfed3d` (2026-11-29)

**Scope:** an independent operator-box check of the hosted build artifacts for one exact head. It downloads, hashes, verifies the attestations and runs a native linux-x64 smoke test. This is **not** physical Android acceptance, not an APK, not signing, and not release readiness. No evidence from earlier heads is reused here.

| Item | Value |
|---|---|
| PR #22 head | `edfed3df9bb1d14ff1b0b58dedd33965bf0d4986` |
| Build run | [Aetherion runtime build 46278028519](https://github.com/AIFreedomTrustFederation/AIFT-Runtime/actions/runs/46278028519) (pull_request, success) |
| Source run | [Runtime Source Validation 46278028542](https://github.com/AIFreedomTrustFederation/AIFT-Runtime/actions/runs/46278028542) (success) |
| Built source | `refs/pull/22/merge` = `16dab933aa6db3240007c522d425e9735eb50372`, the merge commit of `edfed3d` into main `b0655433fa6d1aa0ea218c8aa4918dd895a7a358` (its parents were checked with the API) |
| Verified | 2026-11-29 ~08:40 PST, `gh` 2.103.0, Linux x86_64 operator box |

## 1. Artifact zips: GitHub-listed digest compared with an independent hash

Each zip was downloaded through `GET /actions/artifacts/{id}/zip` and hashed locally with `sha256sum`.

| Artifact | id | bytes | listed = local SHA-256 |
|---|---|---|---|
| aetherion-runtime-linux-x64 | 15316483485 | 7263939 | `4a3aa963f6865f65620f9c37ff592b1468c3dff6ab99ab9975560113796efed7` ✅ |
| aetherion-runtime-linux-arm64 | 15317325373 | 6640232 | `87542ce51cd0e8374ffea9a8716165a1d83068060dd183de109c3287a1bda1ba` ✅ |
| aetherion-runtime-android-arm64 | 15317375407 | 49065314 | `c5d5581b0327bdc58a4b9e7fb7cd7389bcf59904b23d93e082ba90e9f4243940` ✅ |
| aetherion-release-bundle-dry-run | 15317167085 | 62975294 | `38d701a52ffaeb026d4bf84c52525fa44d20b0e1c1c49a5a681eb3f2242912b8` ✅ |

## 2. Archives, sidecars, SHA256SUMS and manifest

- **Sidecars:** `sha256sum -c` on each archive's `.sha256` file: all three OK.
- **Bundle:** `sha256sum -c SHA256SUMS` in the dry-run bundle: all 10 entries OK.
- **Archives:** the archives in the bundle are byte-identical (`cmp`) to the per-target artifacts.
- **Manifest:** `aetherion-release-manifest.json` (version `dry-run-16dab933aa6d`) has a `sha256` and `size` for each runtime, and both match the files. `models: []`, so no weights are present.

| Archive | SHA-256 | bytes |
|---|---|---|
| aetherion-runtime-linux-x64.tar.gz | `431f33afdd15861f8c7157325d52a331955488799759ac30f16f11879d6c72a0` | 7283623 |
| aetherion-runtime-linux-arm64.tar.gz | `882c0137a90f60a52d61d29c23a4c22428a7fe8f5831b4cea3eff64bc2477236` | 6660776 |
| aetherion-runtime-android-arm64.tar.gz | `ebaffc6a0280fe95b6ccf8b7d174d3f0aa2142cf1bb96f63b553574c93876b77` | 49342922 |
| aetherion-release-manifest.json | `2bcab7019c5404f4329b4c49e0c969e1d518828d50d39f195d19bf91cd57a453` | |
| SHA256SUMS | (attested; see section 3) | |

## 3. Attestations (`gh attestation verify`)

The command used:

```
gh attestation verify <file> --repo AIFreedomTrustFederation/AIFT-Runtime \
  --source-digest 16dab933aa6db3240007c522d425e9735eb50372 --source-ref refs/pull/22/merge \
  --signer-workflow AIFreedomTrustFederation/AIFT-Runtime/.github/workflows/aetherion-runtime-build.yml \
  --deny-self-hosted-runners
```

| Subject | Result | Predicate | Run in certificate | Rekor time (PST) |
|---|---|---|---|---|
| linux-x64 archive | ✅ verified | SLSA provenance v1 | 46278028519/attempts/1 | 07:27:16 |
| linux-arm64 archive | ✅ verified | SLSA provenance v1 | 46278028519/attempts/1 | 07:25:35 |
| android-arm64 archive | ✅ verified | SLSA provenance v1 | 46278028519/attempts/1 | 07:27:10 |
| release manifest | ✅ verified | SLSA provenance v1 (subjects: manifest + SHA256SUMS) | 46278028519/attempts/1 | 07:27:34 |
| SHA256SUMS | ✅ verified | same attestation as the manifest | 46278028519/attempts/1 | 07:27:34 |

- **Runner and issuer:** the runner was `github-hosted` and the issuer was `token.actions.githubusercontent.com`.
- **Source digest:** pinning `--source-digest edfed3d…` fails as expected, because pull_request builds sign the merge ref. The attested source is the merge commit above, whose second parent is `edfed3d`.

## 4. Native smoke test (linux-x64, operator box)

- **Binary:** `llama-server --version` → `1.1.0-dev (build 1, commit 918fe46)`, GNU 13.3.0, Linux x86_64. The `ldd` output lists only system libc/libstdc++/libgomp. BUILD-INFO says llama.cpp b12843 / `918fe468…`, cpu backend.
- **Loopback inference:**
  - Setup: bound to 127.0.0.1:18091 with a random API key, model Qwen2.5-0.5B-Instruct Q4_K_M (Apache-2.0, `74a4da8c…`, hash re-verified).
  - `/health` returned ok, and an unauthenticated `/v1/models` returned 401.
  - The chat completion answered "2+2 equals 4." at about 305 tok/s for the prompt and about 58 tok/s for generation, on an x86_64 VM (not representative of Android).
  - The server was stopped afterwards.

## 5. Remaining blockers (not covered by this record)

- **Physical Android, this head:** controlled 0.5B benchmarks, managed generation, gateway pairing, streaming and cancellation, idle unload, reload and recovery. The android-arm64 binary was cross-compiled and attested only; it has not been executed on a device from this build.
- **Standalone APK:** not built or physically tested.
- **Signing:** Federation-owned offline signing and recovery are not established. No keys were generated, and `AETHERION_ANDROID_SIGNING` is not set.
- **Android memory floor:** stays at 2048 MiB pending benchmarks.
- **Draft-release path:** main-only and attested-manifest hardening landed in the commit after this record. It has never run, because no dispatch was made and no release was created.
- **Merge and release:** #22 is unmerged, and production release is NO-GO.
