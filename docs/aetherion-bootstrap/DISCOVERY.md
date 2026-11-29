# Aetherion bootstrap — discovery audit (2026-11-29)

Read-only audit of the code that runs Aetherion today. Every claim cites a file at a
commit. "Not found" means not found in these repositories, not that it does not exist on a
device.

| Repository | Commit audited (default branch) |
| --- | --- |
| AIFT-Runtime | `b0655433fa6d1aa0ea218c8aa4918dd895a7a358` |
| AIFT-OS | `4c423dc03d191d7b2743406d59667593f89ed65a` |
| mobox | `e7efaa053d2e5ee0353fcb6b4a6c71909511eaae` |
| VPS | `41bbc057f6264e3183cccdbadcb35000572206e3` |
| AIFT-Forge | `518fb500e923f086379ac0cc2d0695f3e61985e7` |
| www.aifreedomtrust.com PR #69 (read-only) | `21aa27ef5e7d66884baa75c0f8d5c28609f670d3` |

## 1. What `aetherion.gguf` actually is

| Fact | Value | Evidence |
| --- | --- | --- |
| Location | `runtime/ai/models/aetherion.gguf` in AIFT-Runtime, stored with Git LFS (`*.gguf filter=lfs` in `.gitattributes`) | added in `742d177` (2026-07-12) |
| LFS oid (SHA-256) | `626b4a6678b86442240e33df819e00132d3ba7dddfe1cdc4fbb18e0a9615c62d` | LFS pointer at HEAD |
| Exact size | **2,104,932,768 bytes** (1.960 GiB; 2.105 GB). Under GitHub's 2 GiB per-release-asset limit by about 42.5 MiB | LFS pointer |
| GGUF header (read from the first 24 MiB via the LFS download URL; full weights not downloaded) | GGUF v3, `general.architecture=qwen2`, `general.name=qwen2.5-3b-instruct`, `general.size_label=3.4B`, 36 blocks, embedding 2048, context_length 32768, `general.file_type=15` (**Q4_K_M**), 435 tensors, chat template with the stock line "You are Qwen, created by Alibaba Cloud" | header parse |
| Upstream identity | **Byte-identical to `qwen2.5-3b-instruct-q4_k_m.gguf` in `Qwen/Qwen2.5-3B-Instruct-GGUF`**: same size 2,104,932,768 and same LFS SHA-256 | Hugging Face API, repo revision `7dabda4d13d513e3e842b20f0d435c732f172cbe` |
| Fine-tuning | None. The file is the unmodified official quantization; "Aetherion" is a name and system context, not different weights | identical hash |
| Upstream license | **Qwen RESEARCH LICENSE AGREEMENT** (HF `license: other`, `license_name: qwen-research`), release date 2024-09-19 | `LICENSE` in the HF repo |

### License terms that matter (quoted/paraphrased from the Qwen Research License)

* §2(a): use, reproduce, distribute, modify **for non-commercial purposes only**
  ("Non-Commercial" = research or evaluation purposes only). §2(b): commercial use requires
  a separate license from Alibaba Cloud.
* §3: redistribution **is permitted** if you (a) give recipients a copy of the agreement,
  (b) mark modified files, and (c) ship a "Notice" text file containing: "Qwen is licensed
  under the Qwen RESEARCH LICENSE AGREEMENT, Copyright (c) Alibaba Cloud. All Rights Reserved."
* §4(b): models trained or improved with Qwen outputs must display "Built with Qwen" or
  "Improved using Qwen".
* §5(b): no trademark license. §8: governed by PRC law, Hangzhou courts.

**Conclusion:** redistributing the file through GitHub Releases is *conditionally* allowed
(license copy + Notice file), but only for **research/evaluation, non-commercial** use. Any
AIFT-OS distribution that is commercial, or that serves a commercial service, needs a
separate license from Alibaba Cloud or a different model. Note that other Qwen2.5 sizes
(0.5B, 1.5B, 7B, 14B, 32B) are Apache-2.0; 3B and 72B are not. This is a reading of the
license text, not legal advice; the owner must decide.

## 2. How llama.cpp is built and started today

* **Build:** no build script exists in these repositories. AIFT-Runtime expects a manual build
  at `$HOME/Aetherion/llama.cpp/build/bin/llama-server` (`runtime/ai/start.sh` line 6,
  `verify-aetherion-runtime.sh` line 12, `fix-aetherion-paths.sh` line 22). Version and build
  flags are not recorded anywhere.
* **Start:** `runtime/ai/start.sh` (Termux shebang `#!/data/data/com.termux/files/usr/bin/bash`)
  runs `nohup llama-server -m runtime/ai/models/aetherion.gguf --host 127.0.0.1 --port 8080
  --ctx-size 2048 --threads 6 --threads-batch 8 --batch-size 128 --ubatch-size 64
  --flash-attn off --mlock`, writes `aetherion.pid`, prints "STARTING (API readiness not yet
  verified)".
* **No API key and no CORS restriction** are passed. With current llama.cpp (`b12843`
  `common/arg.cpp`) the default `--cors-origins` is `*`, so any web page the device visits could
  try to read `127.0.0.1:8080` (Chrome's Local Network Access prompt is then the only barrier).
* **Status/stop:** `runtime/ai/status.sh` requires a valid `/v1/models` listing;
  `runtime/ai/stop.sh` uses `pkill llama-server` (kills any llama-server owned by the user).
* **Bootstrap:** `bootstrap.sh` needs `git-lfs`, runs `git lfs pull` (downloads the whole
  2.1 GB model through LFS bandwidth), then `start.sh`.
* **Consumers of 127.0.0.1:8080:** AIFT-OS `internal/uxi/inference.go` (`defaultInferenceEndpoint
  = "http://127.0.0.1:8080/v1"`, 90 s timeout, `stream:false`); AIFT-OS
  `registry/apps/mobox-uxi.json` (Federation Console on `127.0.0.1:8787`, model endpoint 8080);
  AIFT-Forge provider registry `llama-cpp-localhost` (`packages/forge-core/src/providers/registry.mjs`);
  the www PR #69 Aetherion panel (`os/js/aetherion-core.mjs`, per
  `docs/aift-os/runtime-app-contracts.md` §5).
* **Observed once:** AIFT-OS `docs/platform/fibonacci-intelligence-memory-training.md` records an
  operator observation (2026-11-22) of a 3.397B GGUF answering through llama.cpp on 8080. Time-bound,
  not re-verified here.

## 3. "mobox-active on 127.0.0.1:8794"

**Not found** in AIFT-OS, AIFT-Runtime, mobox, VPS or AIFT-Forge source, nor by GitHub code
search across the organization. What exists: the AIFT-OS **Federation Console** (legacy id
`mobox-uxi`, `cmd/aiftd`) on `127.0.0.1:8787`, and the separate AIFT-OS Console observation on
`8788`. The mobox repository itself is an upstream-derived fork of `olegos2/mobox`
(Wine/Box64 in Termux) with federation metadata only; it has no inference or HTTP service.
Whatever listens on 8794 on the phone is device-local and undocumented. Ports 8794, 8787,
8788 and 8080 are reserved for the existing services until their replacements pass physical
acceptance; the bootstrap engine never binds, stops or rebinds them (SPEC §8.1).

**Update (2026-11-29, from PR #69 comments, read-only and not verified by me):** the desktop at `b92ca89`
expects an `aift-companion/0.1` protocol on `127.0.0.1:8794`. The other assistant reports that
the owner's live `aiftd` already occupies 8794, and that the phone's `:8080` llama.cpp produced
`AIFT_READY` at about 0.31 tok/s. Neither claim was re-measured here. The gateway stays on 8796.

## 4. Release workflows and Android packaging

| Repo | Workflow | What it does | Concern |
| --- | --- | --- | --- |
| AIFT-Runtime | `qa.yml` | source validation only | no build/release |
| VPS | `aift-android-runtime-apk.yml` | builds a **debug** APK of `android/aift-cloud-runtime` (WebView + foreground service + Termux bridge) | no llama.cpp inside |
| VPS | `aift-android-runtime-release.yml` | on every push to `main` touching the app, publishes a **non-draft** pre-release `aift-cloud-runtime-latest` (debug APK, 12,430 bytes, + `.sha256`) with `make_latest: true` | not draft-only, debug-signed, no attestation |
| AIFT-OS | `cloudflare-pages-release.yml` | Pages deploy | unrelated to runtime |

The VPS Android app (`AndroidManifest.xml`) declares `FOREGROUND_SERVICE`,
`FOREGROUND_SERVICE_DATA_SYNC` and `RECEIVE_BOOT_COMPLETED`, and drives Termux at
`/data/data/com.termux/files/...`. On Android 15, `dataSync` foreground services have a daily
time limit and cannot be started from `BOOT_COMPLETED`, so this is not a sound base for an
always-available inference service (see SPEC §7.1).

No repository builds llama.cpp, packages it for Android, or produces signed/attested
runtime artifacts. VPS `ops/aetherion/compose.yml` is a separate, digest-pinned Ollama
candidate on `127.0.0.1:11434` for an operator-provisioned VPS (not deployed).

## 5. Model license and artifact verification (2026-11-29)

The license files and GGUF artifacts for the Community candidates were checked at pinned Hugging Face revisions. Full
table and benchmark numbers: [`MODEL-EVALUATION.md`](MODEL-EVALUATION.md).

* **Qwen2.5-0.5B / 1.5B-Instruct-GGUF (official `Qwen/…`):** each repo has an Apache-2.0
  `LICENSE` (identical text, sha `832dd9e0…`). Q4_K_M files confirmed by GGUF header (`file_type` 15).
* **OLMo 2 0425 1B Instruct GGUF (official `allenai/…`):** Apache-2.0 on the model card and the base model,
  but there is no LICENSE file in the GGUF repo. The text is pinned to `allenai/OLMo` at a fixed commit. Ai2's
  "intended for research and educational use" wording is responsible-use guidance, not a
  license term.
* **Olmo 3 7B Instruct:** there is no public official GGUF. The only usable Q4_K_M is the third-party
  `lmstudio-community` conversion. Its embedded chat template fails to parse in llama.cpp b12843,
  and it works with the `chatml` override. It is listed as `release_eligible: false`.
* **Qwen2.5-3B-Instruct-GGUF:** its file is byte-identical (sha `626b4a66…c62d`) to the current
  `aetherion.gguf`. Qwen Research License (non-commercial), now the opt-in Research Edition.
