# Aetherion model evaluation — Community default candidates (2026-11-29)

**Scope:** choose the Apache-2.0 Community Edition default per hardware profile, and record the
Research Edition (Qwen2.5-3B) for comparison. All numbers below are from real CPU inference
runs on one machine on 2026-11-29 (America/Los_Angeles). Nothing here was estimated. The weights were
downloaded from upstream Hugging Face to the test machine only, checked against the SHA-256s
in the catalog, and not uploaded anywhere.

* Harness: [`eval/bench.py`](eval/bench.py). Raw results: [`eval/results/`](eval/results/).
* Runtime: the bootstrap's own llama.cpp `b12843` linux-x64 CPU build (`llama-server`), started through
  `aetherion_bootstrap.service`, 4 threads, ctx 2048, temperature 0, max_tokens 160.
* Machine: linux-x64 VM, 8 vCPU "Intel Xeon Processor", 16 GB RAM (profile `standard`), otherwise idle.
* Memory = `VmRSS` after load / `VmHWM` peak of the llama-server process (mmap'd weights count).
* Quality = 12 short sanity prompts with exact automated checks: arithmetic, capital, strict
  JSON, syllogism, EN→ES translation, code, primes, word problem, 9.9 vs 9.11, planet, spelling
  backwards, exact instruction-following. **This is a smoke test that catches broken or very weak
  models. It is not a benchmark, and a one-prompt difference is not significant.**

## Licenses and artifacts verified

| Candidate | GGUF source (pinned revision) | File SHA-256 / bytes | License evidence |
| --- | --- | --- | --- |
| Qwen2.5-0.5B-Instruct Q4_K_M | `Qwen/Qwen2.5-0.5B-Instruct-GGUF@9217f5db79a2…` (official) | `74a4da8c…a9db` / 491,400,032 | `LICENSE` in that repo at that revision: Apache-2.0 text (sha `832dd9e0…e92e`, 11,343 bytes) |
| Qwen2.5-1.5B-Instruct Q4_K_M | `Qwen/Qwen2.5-1.5B-Instruct-GGUF@91cad51170dc…` (official) | `6a1a2eb6…407e` / 1,117,320,736 | same Apache-2.0 `LICENSE` text (sha `832dd9e0…`) |
| OLMo 2 0425 1B Instruct Q4_K_M | `allenai/OLMo-2-0425-1B-Instruct-GGUF@62f8c1995384…` (official Ai2) | `abd81879…3cc6` / 935,515,296 | GGUF repo has no LICENSE file; model card + base repo declare Apache-2.0; text pinned to `allenai/OLMo@090253da…/LICENSE` (sha `62fb8a3a…1be3`, 11,359 bytes). Ai2 also states the models are "intended for research and educational use" (responsible-use guidance, not a license restriction). |
| Olmo 3 7B Instruct Q4_K_M | `lmstudio-community/Olmo-3-7B-Instruct-GGUF@893e8b40befa…` (**third-party conversion**, llama.cpp b7112) | `a87e1057…0d70` / 4,471,601,152 | Base model Apache-2.0 (Ai2). No official public allenai GGUF was found (`allenai/Olmo-3-7B-Instruct-GGUF` is not publicly readable). |
| Qwen2.5-3B-Instruct Q4_K_M (**Research**) | `Qwen/Qwen2.5-3B-Instruct-GGUF@7dabda4d13d5…` (official) | `626b4a66…c62d` / 2,104,932,768 (= current `aetherion.gguf`) | Qwen Research License `LICENSE` text (sha `ef52482b…`, 7,388 bytes): non-commercial; NOTICE + "Built with Qwen" attribution |

All SHA-256s were computed by the bootstrap downloader over the full downloaded file. Only GGUF
headers were inspected to confirm `file_type` = Q4_K_M before downloading.

## Results (real runs)

| Model | Load | RSS / peak | Generation tok/s, median (min–max over 12 prompts) | Prompt tok/s | Sanity | Native ctx |
| --- | --- | --- | --- | --- | --- | --- |
| Qwen2.5-0.5B Q4_K_M | 1.0 s | 586 / 597 MiB | **55.88** (51.14–58.27) | 257.3 | 8/12 | 32k |
| OLMo 2 1B Q4_K_M | 1.0 s | 1,683 / 1,758 MiB | **29.90** (26.39–30.64) | 174.5 | 9/12 | 4k |
| Qwen2.5-1.5B Q4_K_M | 1.5 s | 1,784 / 1,806 MiB | **23.78** (22.43–24.36) | 138.1 | 9/12 | 32k |
| Qwen2.5-3B Q4_K_M (Research) | 2.0 s | 3,411 / 3,437 MiB | **11.92** (11.23–12.56) | 66.4 | 11/12 | 32k |
| Olmo 3 7B Q4_K_M (third-party GGUF, `chatml` template forced) | 5.0 s | 8,281 / 8,569 MiB | **5.78** (5.49–6.02) | 26.3 | 10/12 | 64k (8k original) |

Failures: Qwen 0.5B: capital ("Sydney"), translate, speed ("12"), backwards. OLMo 2 1B: logic,
translate ("¡Buena mañana, amigo!"), backwards. Qwen 1.5B: logic ("No."), translate ("Hola
amiga."), backwards. Qwen 3B: backwards. Olmo 3 7B: logic ("No."), backwards.

Bootstrap self-test (`install --verify`, default threads = all 8 cores, "Count from 1 to 20"):
Qwen 1.5B 41.9 tok/s (38.7 tok/s on a later `serve` run); Qwen 0.5B 87.9 tok/s; Qwen 3B (Research) 19.4 tok/s. All passed.

<a id="runtime-overhead"></a>
### Runtime overhead and KV cache (input to the resource manager, SPEC §14)

Overhead = peak RSS (`VmHWM`, above) − weights − KV cache at the benchmark context 2048, rounded
up to whole MiB. KV bytes/token = `2 × block_count × head_count_kv × (embedding_length /
head_count) × 2` (f16), read from each GGUF header. These are linux-x64 measurements (llama.cpp
b12843, CPU), stored in the catalog `resources` block; the bootstrap prefers an overhead measured
on the user's own device and multiplies catalog values by 1.25 otherwise. **They are not phone
measurements.**

| Model | Weights MiB | KV bytes/token | KV @2048 MiB | Peak RSS MiB | Overhead MiB | Context max |
| --- | --- | --- | --- | --- | --- | --- |
| Qwen2.5-0.5B | 469 | 12,288 | 24 | 597 | 104 | 32,768 |
| OLMo 2 0425 1B | 893 | 131,072 | 256 | 1,758 | 610 | 4,096 |
| Qwen2.5-1.5B | 1,066 | 28,672 | 56 | 1,806 | 684 | 32,768 |
| Qwen2.5-3B (Research) | 2,008 | 36,864 | 72 | 3,437 | 1,358 | 32,768 |
| Olmo 3 7B (not eligible) | 4,265 | 524,288 | 1,024 | 8,569 | 3,281 | 65,536 |

Bootstrap measurement on the same box (2026-11-29, transactional `install --verify` of
Qwen2.5-0.5B): measured overhead 101 MiB, 90.5 tok/s self-test.

**Olmo 3 7B compatibility issue:** with its embedded chat template, `llama-server` b12843 fails to
load it ("chat template parsing error … Unknown (built-in) filter 'tojson' for type
Undefined"). It loads and answers correctly with `--chat-template chatml`. The manifest supports a
per-model `chat_template` override for this reason.

Not measured: Android/ARM devices (no device run in this cycle), GPU offload, long-context
quality, and multilingual or safety evaluation.

## Community Edition defaults — approved and locked (owner, 2026-11-29)

The owner approved the recommendation below without changes. It is locked in the catalog's
`defaults` table (`runtime/bootstrap/manifests/aetherion-models.v1.json`) and enforced by
`tests/test_aetherion_editions.py::LockedDefaultsTests`. **Olmo 3 7B was not approved**, so it
stays `release_eligible: false` and cannot appear in a defaults table.

| Profile (total RAM) | Default | Why |
| --- | --- | --- |
| lightweight (< 4 GB) | **Qwen2.5-0.5B-Instruct** | Only candidate under 600 MiB RSS, and fastest. Weakest on facts. |
| mobile (4–8 GB) | **OLMo 2 0425 1B Instruct** | About 25% faster than Qwen 1.5B (29.9 vs 23.8 tok/s) at a similar footprint, with the same sanity score, and fully open data and training provenance. Its 4k context is the trade-off. |
| standard (8–16 GB) | **Qwen2.5-1.5B-Instruct** | 32k context and multilingual. This box's installer picked it automatically. |
| advanced+ (≥ 16 GB) | **Qwen2.5-1.5B-Instruct** until a 7B model is approved (Olmo 3 7B not approved) | Olmo 3 7B scored best among the Apache-2.0 models (10/12), but the only public GGUF is a third-party conversion that needs a template override. It is listed with `release_eligible: false` until the owner approves it, or until we produce our own attested conversion from `allenai/Olmo-3-7B-Instruct`. |

The Research Edition (Qwen2.5-3B, 11/12, 11.9 tok/s) remains **opt-in only**: `--edition research
--acknowledge-research-use`. It is non-commercial research/evaluation use only, and its LICENSE and NOTICE are installed beside the model.
