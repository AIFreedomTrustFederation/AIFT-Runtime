# Aetherion device acceptance (physical Android ARM64 first)

One command checks the **installed** Aetherion slot on this device through its whole lifecycle
and writes a hash-stamped evidence record. It is the reusable procedure for physical Android
acceptance; the same command runs on Linux hosts, where it is always reported as non-physical.

## One command: install, accept, collect evidence

```sh
# the android-arm64 runtime archive of the exact commit under test (a CI artifact)
gh run download <run-id> -R AIFreedomTrustFederation/AIFT-Runtime -n aetherion-runtime-android-arm64
bash runtime/android/acceptance/install-and-accept.sh aetherion-runtime-android-arm64.tar.gz
```

It pins the archive's SHA-256 in a local runtime manifest, installs the Community model chosen
for this device (downloaded and verified, **not started**), runs the acceptance harness with
`--archive` (and `--attest` when `gh` is installed), and writes `SHA256SUMS` plus
`<run>.evidence.tar.gz`. Model licences that require acceptance are never accepted for you: pass
`--accept-license <id>` after reading the licence. Extra options go to the harness. Exit code is
the harness verdict; `5` means the install was refused and nothing was started.

## Run it (Termux on the device, already installed)

```sh
# once: install the Community model with the bootstrap (see runtime/bootstrap/README.md)
runtime/bootstrap/aetherion-bootstrap install --manifest runtime/bootstrap/manifests/aetherion-models.v1.json \
  --accept-license Apache-2.0

# acceptance (optionally re-check the downloaded runtime archive and its build attestation)
bash runtime/android/acceptance/aetherion-android-acceptance.sh \
  --archive ~/Downloads/aetherion-runtime-android-arm64.tar.gz --attest
```

The record lands in `~/.aetherion/acceptance/<UTC timestamp>/record.json` and `record.md`; the
Markdown file names the SHA-256 of the JSON. Post `record.md` (or attach `record.json`) to the PR
being accepted.

Exit codes: `0` physical PASS · `4` INCOMPLETE (physical and working, but `--archive --attest` provenance not fully verified) · `10` PASS on non-physical hardware · `1` FAIL · `3` BLOCKED.

## What it checks

| Check | How |
|---|---|
| Physical device | `getprop` model/hardware/fingerprint; qemu, goldfish/ranchu, `sdk_gphone`, generic fingerprints are emulators. Only Android + arm64 + known properties + no emulator marker is physical. |
| Provenance | Model bytes re-hashed against the slot; `--archive` re-hashed against the installed archive digest, and the installed `llama-server` must be byte-identical to the one inside it; `--attest` runs `gh attestation verify --repo AIFreedomTrustFederation/AIFT-Runtime`. License file present. A physical run without all four is **INCOMPLETE**, never PASS. |
| Admission | The same two gates `serve` uses: the 2048 MiB Android available-memory floor and the weights + KV + overhead + reserve estimate. If either fails the result is **BLOCKED** and nothing is launched. |
| Startup | Its own `serve` child on free ports (startup self-test included). |
| Inference | Real chat completion; prompt and generation tokens/second from llama.cpp `timings`. |
| Context | `n_ctx` reported by the runtime equals the admitted context. |
| Streaming / cancellation | SSE ends with `[DONE]`; a stream closed after 3 tokens leaves the runtime serving. |
| Authentication | Unauthenticated `/v1/*` → 401. Pairing code (read from the gateway's own terminal output) → origin-bound token → works only from that origin → revoked → 401. |
| Idle unload / reload | Short idle timeout (`--idle-seconds`, default 20): status becomes `idle`, the runtime process is gone, the next request reloads it, status returns to `ready`. |
| Crash recovery | SIGKILL to the llama-server **this run's gateway started** (PID file + binary + parent PID all checked); status shows `recovered_crashes`, the next request recovers. |
| Restart persistence | Identity unchanged, memory-journal hash chains verify, record counts never shrink across a clean restart; inference works after restart. `--memory-write-test` additionally writes one test turn and confirms it survives (this adds that turn to the device journal). |
| Shutdown | Both ports released, runtime process gone. |
| Existing services | `127.0.0.1:8080` and `:8794` are probed (read-only GET) before and after; they must be unchanged. |
| Resources | Minimum MemAvailable, peak runtime RSS / high-water, thermal zones and battery (`termux-battery-status` when installed) sampled throughout. |
| Universal Desktop | **Manual**: open `https://aifreedomtrust.com/os/` in the device browser, allow loopback, pair, send one message, disconnect & revoke. |

## Calibration evidence

Every record includes `admission.calibration_shadow`: the production decision (2048 MiB floor),
what an experimental calibrated requirement would decide, and whether the evidence is sufficient.
A run that really generated also stores its measured runtime peak as a calibration sample
(`acceptance-physical` on a phone, `acceptance-non-physical` elsewhere). Several physical runs on
different days are the evidence a future, separately approved floor change would need; the
harness never changes admission itself.

## Waiting for memory instead of failing

On a busy phone, `--wait-for-resources MINUTES` (harness, `install-and-accept.sh` and `serve`)
re-checks admission at 5, 8, 13, 21, 34, 55 and then every 60 seconds until the model fits or the
time is up. Only memory refusals are retried; the 2048 MiB floor is unchanged and nothing else is
stopped. Every check is recorded (`admission.waited` in the record, JSON events from `serve`).

```sh
bash runtime/android/acceptance/install-and-accept.sh aetherion-runtime-android-arm64.tar.gz --wait-for-resources 30
```

## Process ownership

The harness never stops, restarts or kills a process it did not start, and never frees memory by
terminating other services. If `8796`/`18080` are already in use it reports BLOCKED; choose other
ports with `--gateway-port` / `--upstream-port` or stop that process yourself. If a runtime
started from the same install root is already running (its PID record is live), the run is
BLOCKED too, so the harness never takes over that service's records.

Signals go only to the llama-server whose PID record, binary and parent PID (this run's gateway)
all match, through a pidfd where the kernel supports it. On Ctrl-C, an exception or a gateway
crash, the harness still stops its own gateway, stops any llama-server that gateway started and
left behind (reported as a FAIL), and writes the record.

## What a record is not

A record from an emulator, a cross-compiled build, a desktop host or hosted CI is never physical
acceptance. A record covers exactly the source commit and installed slot it names; a newer commit
needs a new record. The CI suite exercises this harness end-to-end against a fake llama-server
(`tests/test_aetherion_acceptance.py`), which proves the harness logic, not any device.
