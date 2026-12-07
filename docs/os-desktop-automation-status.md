# Optional AIFT-OS desktop observation

The existing paired Aetherion gateway is the only browser endpoint.
GET /aetherion/v1/os/automation is disabled unless the device owner sets
AIFT_OS_DESKTOP_ORIGIN to one exact already-allowlisted origin. It accepts
only a valid origin-bound paired session (not the native owner token).
It does not acquire the inference runtime or admit tasks.

Set AIFT_OS_STATUS_PORT to the actual existing loopback aiftd listener port,
and AIFT_OS_STATUS_TOKEN_FILE to a regular owner-private file (0600) containing
the separately configured high-entropy AIFT_OS_STATUS_TOKEN (never AIFT_UXI_TOKEN). Never place this
credential in a public site, command URL, repository, logs or browser storage.
The adapter calls only GET /v1/automation/status on literal 127.0.0.1 with
that status-only credential. No redirects or raw response forwarding; only aggregate
states/counts are returned. A successful observation is not identity proof.
AIFT-OS #196 supplies the server contract; this PR does not change ports,
service settings, existing inference or production configuration.

Disable by unsetting AIFT_OS_DESKTOP_ORIGIN in the owner-supervised gateway
environment on an authorized maintenance restart. Do not change existing
services merely to enable the feature. Requires independent security review
and end-to-end acceptance with actual OS and worker before release.
