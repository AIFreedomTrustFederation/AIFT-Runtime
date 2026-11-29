"""Aetherion Universal Intelligence Bootstrap Engine (first slice).

Local-first provisioning for the Aetherion runtime: hardware detection,
existing-install discovery, release-manifest validation, resumable verified
downloads, loopback-only llama.cpp service lifecycle and a token/origin
guarded local gateway. Standard library only, so it runs on Termux, Linux,
macOS and Windows Python without extra packages.
"""

__version__ = "0.1.0"
SCHEMA_RELEASE_MANIFEST = "aift.aetherion.release-manifest.v1"
SCHEMA_STATE = "aift.aetherion.install-state.v1"
