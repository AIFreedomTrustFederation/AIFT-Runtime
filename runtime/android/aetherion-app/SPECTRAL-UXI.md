# Aetherion Spectral UXI

Presentation-only first native design slice. The spectrum runs **Blackshift → Redshift → Sacral → Solar → Greenshift → Blueshift → Indigo → Violet → Whiteshift**, bottom to top. Seven chakra-inspired movements sit between the two endpoints. These proposed functional labels are not a new Federation doctrinal definition.

| Phase | Deep pigment | Proposed movement |
| --- | --- | --- |
| Blackshift | #000000 | Origin |
| Redshift | #B00020 | Foundation |
| Sacral | #D94A00 | Creation |
| Solar | #E5B900 | Sovereignty |
| Greenshift | #00852C | Federation |
| Blueshift | #0047CC | Expression |
| Indigo | #24118F | Intelligence |
| Violet | #7900B8 | Emergence |
| Whiteshift | #FFFFFF | Unity |

The Java core enum owns the palette and maps actual service state. The tree is a static Canvas drawing: no animation loop, GPU dependency, network access or new service. Its ring updates on actual state transitions; the native text status remains authoritative. Calm mode removes optional geometry and persists locally. White is the crown, not a claim of successful inference. Indigo/Violet/Whiteshift are currently vocabulary only, not fake memory, integration or completion signals.

The control screen retains setup/license acceptance, start, stop, inference test, actual diagnostics, pairing expiry and destructive-delete confirmation. The design does not add remote memory, chat or Federation operations that the native service cannot yet execute. No identity, permissions, signing, admission, storage or gateway changes.

## Acceptance

- Exact-head hosted JVM tests (including palette ordering, complete state projection, nonfabrication and 4.5:1 text contrast on panel surface) and Android APK build.
- Install only the test-signed artifact on a physical ARM64 phone; record source SHA, artifact digest, OS, screen size, and evidence. No production signing.
- Inspect 320dp and typical phone widths, portrait/landscape, large fonts, TalkBack focus/order, system bars/cutouts, 48dp controls, and calm-mode persistence after restart.
- Verify license/setup, start, stop, real inference test, diagnostics, pairing expiration, and delete confirmation remain functional; use disposable data when checking deletion.
- Verify resting/ready/generating/error/degraded/offline labels and rings reflect service reports, not an animation timer. Confirm no extra network requests and no changes to resource admission or protected local services.
- Follow-up: native chat, authorized recall, Federation evidence and desktop shared tokens require their real underlying contracts and separate integration tests. Reconcile the movement names with canonical documentation before promoting them as Federation-wide terminology.

## Phase II: native local chat

The composer sends a single user message via the existing non-exported service, serialized on its worker. The supervisor uses the installed model and authenticated loopback endpoint, with no system proxy or redirects, and acquires/releases the same runtime admission counter as the gateway. The request has a conservative UTF-8 byte ceiling (at most half the configured context, capped at 1024 bytes), and a bounded output allowance (at most 128 tokens). The byte ceiling is not a tokenizer. No automatic retry or cloud fallback.

Only the latest exchange is held in app-process status, and can be cleared when the request completes. This is not a persistent memory or a multi-turn context engine. Diagnostics do not export the chat fields. Existing runtime logging remains unchanged. Replies stream (`core/…/NativeStream.java`, server-sent events over a plain loopback socket to the owned runtime) and appear incrementally. Each request has an unguessable id; **Stop this reply** closes only that request's socket, at once, even while the model produces no output — browser-gateway inference, the runtime process and every other service keep running. The Runtime **Stop / rest** control also stops the active reply first instead of queueing behind it. Bounds: 16 KiB reply, 64 KiB per stream line, 30 s without output, 120 s total (enforced by a deadline watchdog); model loading and its admission self-test may take additional time. Outcomes are reported as they are — complete, stopped by you, timed out, cut off at the reply limit, failed, not admitted — and a stream that ends without `[DONE]` is never shown as complete. `core/…/ChatTurn.java` releases an admitted turn exactly once on every path, never releases a refused one, and adds only a complete reply (planned against the current, not since-cleared, session) to session context; a stopped or partial reply is shown but not remembered. If the app process ends mid-reply, nothing is replayed on restart, so no duplicate reply can appear. Token-accurate context sizing (the runtime's tokenizer), authenticated recall and Federation retrieval require separate integration and acceptance.

Acceptance: verify escaped UTF-8 prompt encoding, context refusal, authenticated fixture reply, balanced in-flight accounting and idle-unload protection in JVM CI. On physical Android, verify actual model response, admission refusal, keyboard/insets, clear exchange, app rotation, TalkBack, no cloud fallback, and Stop behavior. Test-only signing and no production deployment.

## Phase III: optional in-process conversation context

The native composer now exposes an explicit, off-by-default session context switch. With consent, completed successful user/assistant exchanges are retained in a bounded in-process buffer (at most eight pairs, 2048 UTF-8 bytes including reserve per pair). The request includes only the newest contiguous complete pairs that fit the actual runtime's conservative input budget, in chronological order. The current prompt takes priority. Oversized pairs clear the buffer rather than producing discontinuous history. UI reports how many previous complete exchanges were actually included. The byte ceiling is a conservative heuristic, not tokenizer evidence.

Turning context off clears the buffer; clearing the exchange clears it too. Setup, explicit stop, deletion and service destruction disable and clear session context. Automatic idle model unload is not explicit stop. No session data is added to preferences, diagnostics, gateway, or persistent journal. Existing runtime logging is unchanged. The native context does not read browser-origin memory and is not a verified persistent identity implementation. Failed requests are not appended. No new permissions, credentials, network targets, admission changes or production signing.

Acceptance: verify default single-turn behavior, opt-in complete-pair ordering, byte/retention bounds, current prompt priority, clearing and fixture round trip; on physical Android verify opt-in, actual model continuation, incremental streaming, Stop during a stalled or long reply (other browser requests continue), stop/clear/rotation/relaunch, admission refusal and no accidental cross-origin or persistent recall. Persistent Fibonacci journal and verified recall require separate owner-approved trust integration.
