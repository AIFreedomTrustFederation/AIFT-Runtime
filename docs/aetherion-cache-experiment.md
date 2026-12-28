# AIFT-RND-CACHE-35898 — synthetic mobile acceptance candidate

**Status:** implementation candidate; no deployment, production authorization, or physical benchmark.
**Owner:** AIFT-Runtime (local inference); AIFT-OS remains the control plane.

## Exact-source evidence (2026-12-28)

- [Upstream PR 35898](https://github.com/ggml-org/llama.cpp/pull/35898) merged at
  [25c79c8105606729c5539c8cb8150cd0354f1669](https://github.com/ggml-org/llama.cpp/commit/25c79c8105606729c5539c8cb8150cd0354f1669)
  (GitHub reports verified commit signature); sole parent
  [7635c1fd4ea1183536bbefe7bf1f2d5aafafdad9](https://github.com/ggml-org/llama.cpp/commit/7635c1fd4ea1183536bbefe7bf1f2d5aafafdad9).
  [b13744](https://github.com/ggml-org/llama.cpp/releases/tag/b13744) is a prerelease;
  its tag points to the candidate revision. Both LICENSE blobs are MIT, SHA
  e7dca554bcb802f98408383a864404e3aa4eacca.
- The scheduler adds last-user-message-end tracking and saves an outgoing slot
  when the new prefix drops that user message and at least 256 tokens would be
  lost (in addition to the prior less-than-half criterion). It is not a session
  identity or authorization system, and prompt caching is not persistent
  intelligence identity, durable memory, or Mysterion Living Genome state.
  Upstream contributor reports ~7,000 vs 25 reprocessed tokens and 2.7–4.1 vs
  1.2–1.7 seconds on 27B with a shared 14.5k system prompt; not mobile results.
  Exact [server documentation](https://github.com/ggml-org/llama.cpp/blob/25c79c8105606729c5539c8cb8150cd0354f1669/tools/server/README.md)
  documents RAM cap, opt-in disk cache and chat timings; the parent documents
  the same relevant flags. The existing bootstrap lock pins b12843
  (918fe468dbaae80bcdaf975c1b368023f2578ead); it is deliberately unchanged.
- Runtime base cea0af40f134e477ec179d20b7bff8faf3df9ac8: runtime/ai/start.sh uses
  loopback 8080 and 2048 context, contrasting with operator-reported mobile 1024.
  The checked-in GGUF is an LFS pointer, not physical inference evidence.
  Do not invoke existing stop/optimizer scripts, which use broad process kills.
- AIFT-OS base 8264b435560579c85a1b84f34d8614ee93270211:
  [UXI client](https://github.com/AIFreedomTrustFederation/AIFT-OS/blob/8264b435560579c85a1b84f34d8614ee93270211/internal/uxi/inference.go)
  uses bounded numeric-loopback requests, no redirects;
  [engine](https://github.com/AIFreedomTrustFederation/AIFT-OS/blob/8264b435560579c85a1b84f34d8614ee93270211/internal/uxi/engine.go)
  persists per-session exchanges and supplies up to 24 turns to the shared
  completer. Cache optimization does not replace that store or its locks.
  [Monolithic0de](https://github.com/AIFreedomTrustFederation/AIFT-OS/blob/8264b435560579c85a1b84f34d8614ee93270211/docs/monolithic0de-ulpl001.md)
  remains the mutation authority. This experiment cannot acquire or bypass
  leases, publish, deploy, or perform model-directed operations.
- [CDR-001](https://github.com/AIFreedomTrustFederation/AI-Freedom-Trust/blob/5c38e485c884936f614f37be14543d0fabba67da/docs/contextual-debt.md),
  domains 01/02/04 (SOP-ALOHA-001): this is a **proposed/implemented candidate**
  for a research gap, not a closed contextual-debt record. Runtime owns
  experiment source; OS owns authorization; doctrine owner retains the canonical
  register. Hermes independently verifies the candidate. Booksmith preserves
  accepted evidence; ALIA observes only after separate deployment authorization.
  No global lock or mandatory synchronous reviewer dependency is introduced.

## Operator procedure (Termux or approved ARM64 Linux)

Cloud Shell is a coordination and report relay, not proof of phone execution.
Use a separate trusted operator session, not a production worker. Verify
adequate storage, cooling, available memory and time. No swap changes, network
model calls, installations, service restarts, or production changes are made by
the harness. It fails closed on memory pressure and requires approximately
model size + 1 GiB free RAM before each arm; if unavailable, stop, do not kill
production, increase swap, or proceed on a resource-starved phone.

1. Review the exact candidate PR and run `bash qa-local.sh`. On a controlled
   build host obtain the two upstream source revisions above from their
   canonical repository, verify `git rev-parse HEAD` and clean source for each,
   preserve MIT notices, and build separate llama-server binaries using the
   same CPU-only build/toolchain/options. Keep both apart from production;
   verify rollback/recovery of the existing service separately before any
   future deployment. Do not fetch a new model: reuse the existing physical
   Aetherion GGUF. Record independently verified SHA-256 for the two binaries
   and existing model. The harness checks artifact digests and abbreviated
   build version; this does not replace signed build provenance.
2. On the target, after operator review and explicit approval, set the three
   absolute artifact paths and three independently recorded digests in the
   shell. Execute from the verified candidate checkout:

   ```bash
   umask 077
   mkdir -p "$HOME/aift-cache-reports"
   report="$HOME/aift-cache-reports/AIFT-RND-CACHE-35898-$(date -u +%Y%m%dT%H%M%SZ)-$$.json"
   python3 -B runtime/ai/cache_experiment.py \
     --baseline "$BASELINE_BIN" --baseline-sha256 "$BASELINE_SHA256" \
     --candidate "$CANDIDATE_BIN" --candidate-sha256 "$CANDIDATE_SHA256" \
     --model "$AETHERION_GGUF" --model-sha256 "$AETHERION_SHA256" \
     --threads 2 --report "$report" --approved-synthetic-run
   rc=$?
   printf 'Experiment exit=%s report=%s\n' "$rc" "$report"
   sha256sum "$report"
   ```

   The fixed experiment port is 18089 (never 8080), private fresh API key,
   no UI/slot inspection, no disk-cache flag or inherited LLAMA_ARG settings.
   Runs parent+128 MiB, candidate+128 MiB, candidate+cache disabled sequentially,
   101 requests per arm (100 switches, warmup excluded from performance).
   Before timing, each arm checks rejection of an invalid API key and uses
   the served model's /apply-template and /tokenize endpoints to measure all
   101 prompts. The shared prefix must exceed half of both adjacent prompts,
   and each discarded suffix must contain at least 256 tokens. Prompts must fit
   with 16 generation tokens reserved. All arms must report the same tokenized
   prompt digest. The cold control explicitly disables prompt caching and must
   report zero cached tokens. The same seed, greedy sampling, context, CPU
   settings, prompts and model apply to each arm.
   Each arm records best-effort thermal (`/sys/class/thermal/thermal_zone*/temp`),
   load average (`/proc/loadavg`), Linux PSI (`/proc/pressure/memory`,
   `/proc/pressure/cpu`), minimum `MemAvailable`, and `SwapUsed` telemetry
   (gracefully reporting `available: false` where restricted by OS policy), and
   post-run teardown confirms experiment port 18089 is released with `SwapTotal`
   unchanged and production port 8080 untouched.
   Per-arm deadline checks (one hour) and bounded request timeouts limit work;
   file hashing and cleanup are outside the arm budget. Run a second receipt
   with `--order candidate-first` to reverse the warm arms, keeping the cold
   arm last. Neither order alone eliminates thermal/file-cache bias.
   Synthetic labels only, no conversations, secrets, session IDs or real
   identities. A model that does not follow the labels or supply required
   timings is a failed/blocked experiment, not an acceptance pass.
   SIGINT/SIGTERM clean up only the owned child. A hard kill or Android process
   manager crash may interrupt cleanup: verify only the experiment PID and
   port before retry; never use pkill. No production change is needed to roll
   back; revert/remove the candidate and its isolated artifacts if desired.
3. Existing bridge: after verifying the already configured private rclone
   remote and intended folder belong to the Federation, copy **only** the
   generated redacted receipt (not binary, model, key, logs or source) using
   the established bridge. You can pass `--deliver-bridge` (and optionally
   `--bridge-remote aift-bridge:AIFT-Federation-Bridge`) to `cache_experiment.py`
   to run the redaction self-check, verify the existing configured remote,
   upload with `--immutable`, and verify SHA-256 readback automatically, or run
   the equivalent manual commands:

   ```bash
   rclone copyto "$report" "aift-bridge:AIFT-Federation-Bridge/$(basename "$report")" --immutable
   rclone cat "aift-bridge:AIFT-Federation-Bridge/$(basename "$report")" | sha256sum
   sha256sum "$report"
   ```

   Compare digests. On absent remote, permission failure, or mismatch retain
   local receipt; do not configure another account or create a public share.
   Cloud Shell may relay a receipt it has actually received using that same
   configured bridge. Verified report transport is strictly distinct from
   remote execution authority: no remote phone execution or current Drive
   delivery is asserted. Runs without `--deliver-bridge` remain local-only.
4. Hermes independently checks the report digest, source/build provenance,
   the executable harness digest, prompt geometry, same tokenization across arms,
   the per-turn synthetic hashes and metrics (not raw outputs),
   all 100 switches per arm, 50% token reduction, 20% median end-to-end
   latency improvement, all outputs equal to parent and cold controls,
   zero opposite-label disclosures, at most +128 MiB process peak RSS versus
   parent, no crash/oom, unchanged SwapTotal, thermal/resource-pressure
   telemetry, and post-run port release. Independently check mobile
   thermal/battery and OS pressure, repeat counterbalanced arm order to
   control for warm file cache and thermal bias, and verify existing runtime
   availability and recovery. Process RSS is not total node memory and the
   cache cap is not a hard whole-process allocation limit. A successful
   synthetic run does not prove tenant separation, Monolithic0de admission,
   durable memory, or restart persistence. Shared private contexts remain
   out of scope until an independent gateway/isolation threat model and
   adversarial tests pass. No production commissioning on this receipt.

## Verification

`PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p test_ai_cache_experiment.py -v`
runs offline measurement, geometry, cold-control, authentication, telemetry,
redaction, bridge delivery, preflight, cleanup and launch-argument tests
(mocked lifecycle, not physical inference). Standard `qa-local.sh` includes
the tests. Physical runs and full repository CI are separate evidence. No
service startup code or lockfile is changed.
