# Local capability credential foundation

Status: isolated source implementation; not a deployed identity provider or a replacement for existing authentication.

The bootstrap capabilities module provides an in-process broker for opaque, random, short-lived bearer credentials. Each configured grant binds an exact principal, audience, capability and resource. No wildcard, automatic privilege inheritance, external API credential, or implicit delegation is supported. The default is deny.

Only a trusted embedding service may configure grants, issue leases, or revoke them. It must independently authenticate the requesting principal before calling issue. A bearer lease is transferable if copied; it is not proof of possession of an individual identity key. The broker stores token digests and monotonic expirations in bounded volatile memory, supports individual and grant-level revocation, and invalidates all leases on process restart. Maximum lifetime is 900 seconds. There is no persistence, network endpoint, renewal service, hardware key storage, encrypted vault or signed approval mechanism in this slice.

Existing Aetherion gateway and execution scripts are unchanged. Do not use the broker to bypass established authorization, human approval or deployment gates. Ordinary SHA-256 approval record digests are integrity fingerprints, not signatures of human authorization. Before integration, require authenticated principal enrollment, verified authority, explicit consent for sensitive capabilities, replay-resistant signed approval records and exact-resource authorization at the point of execution. Review identity ownership, recovery and delegation separately.

Offline test: python -B -m unittest discover -s tests -p 'test_capability_credentials.py'. No real secrets are required.
