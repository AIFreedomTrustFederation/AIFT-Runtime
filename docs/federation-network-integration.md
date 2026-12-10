# Federation Network V46 — repository integration

Status: documentation candidate only; no implementation, deployment, governance change or acceptance implied. Canonical infrastructure design: [V46 architecture (pinned)](https://github.com/AIFreedomTrustFederation/VPS/blob/d2a0b03fc21d631eb5a93170c9842f69fe441576/docs/federation-network-architecture.md). Coordination: [ledger #82](https://github.com/AIFreedomTrustFederation/www.aifreedomtrust.com/issues/82). Existing V45 authority, protected integration and release holds remain binding.

## Existing evidence

Main runtime/bootstrap/aetherion_bootstrap/identity.py implements scoped opt-in memory journal, model-independent identity, provenance and budget boundaries; existing OS automation tests. Native chat/reliability PRs remain under review. No distributed inference accepted.

## Repository responsibility and next acceptance

Own local-first Aetherion inference adapter, model artifact verification, privacy-scoped routing, streaming/Stop, offline and safe recovery. Reuse AIFT-OS Hermes and VPS peer fabric. P6 acceptance: two real eligible devices, local and authorized remote inference, per-request cancellation, no cross-scope memory leak, latency/memory/energy measurements, failure recovery. No arbitrary workloads or private training without consent; do not introduce competing identity or scheduler.

## Integration requirements

Use existing interfaces and avoid competing orchestration, identity or storage services. Signed scoped grants; least privilege; finite resource ceilings; independent acceptance at exact commit; negative tests; real physical-node proof before claiming distributed operation. No secrets, personal data or private topology in public evidence. Spending, incentives and reserved release decisions remain A3. No new PR or deploy authorized. Reconcile this note against the current branch before integration. Existing PR checks and reviews must be refreshed at the new head. Rollback: revert this documentation-only commit using the normal protected workflow.
