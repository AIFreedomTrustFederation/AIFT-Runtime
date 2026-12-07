# Android release signing — design, key custody and acceptance

Status (2026-11-29): **policy approved; no production key exists.** CI
(`.github/workflows/aetherion-android-app.yml`, PR #25) builds an **unsigned** release APK (artifact
`aetherion-android-unsigned-apk`, the input of the signing workflow) and a **test-only** debug APK
(`org.aift.aetherion.test`, signed with the runner's throwaway debug key, checked with
`verify-apk.sh`). No key, keystore, secret, variable, environment or repository setting has been
created or changed. Everything below that touches a production key is done **by the owner**,
offline, after a separate approval.

## Approved policy (operator, 2026-11-29)

| Decision | Policy |
| --- | --- |
| Signing identity | Federation-owned Android production signing identity; self-managed (no mandatory Play App Signing). |
| Where | Offline signing initially (`sign-apk.sh` on the owner's machine). CI signing stays disabled. |
| Backup | §4 below. |
| Application ID | `org.aift.aetherion`, subject to the compatibility check in `runtime/android/aetherion-app/README.md`. Open: `aift.org` is not Federation-owned; `com.aifreedomtrust.aetherion` is the recommended alternative, awaiting the owner's explicit choice. Android developer verification binds the ID to the production key at first registration, so decide before the first production-signed build. |
| Distribution | GitHub (draft releases until a human publishes) first; optional F-Droid later; no mandatory Google Play dependency. |

Implementation in AIFT-Runtime PR #22:

| File | Purpose |
| --- | --- |
| `runtime/android/signing/verify-apk.sh` | `apksigner verify --print-certs` + compare the signer certificate SHA-256 with a pinned fingerprint. Works for debug and release builds. |
| `runtime/android/signing/sign-apk.sh` | zipalign check (16 KiB pages), `apksigner sign` (v2 + v3), then `verify-apk.sh`. Passwords come from environment variables, never arguments. |
| `runtime/android/signing/release-cert.sha256` | Placeholder for the public release-certificate fingerprint. Empty until the owner pins it. |
| `.github/workflows/aetherion-android-sign.yml` | Manual dispatch only, and the job runs only if the repository variable `AETHERION_ANDROID_SIGNING` is `enabled` (it is not set, so the job is skipped). Uploads the signed APK only as a 7-day workflow artifact. |

The signing scripts are exercised by CI only against the test-signed debug APK; they have not
signed a production APK.

## 1. Acceptance order

1. **Unsigned / debug acceptance first.** Build the APK as debug (Android's auto-generated debug
   key) or unsigned. Install with `adb install` on the owner's phone (SM-G781U1, Android 13) and
   record: APK SHA-256, `verify-apk.sh <apk> <debug-cert-sha256>` output, the bundled
   `llama-server` archive SHA-256 and attestation, `/aetherion/v1/status` reaching `ready`, a real
   generation, and that 8080/8794 stayed healthy. A debug-signed APK is never distributed.
2. **Release signing** only after debug acceptance passes and the owner approves enabling it.

## 2. Key model

* Recommended: **Play App Signing** if the APK will ever be on Google Play. Google holds the app
  signing key; the owner holds an **upload key**. A lost upload key can be reset through Play
  support; a lost app-signing key without Play cannot be recovered.
* Outside Play (GitHub/F-Droid-style sideload), the owner's key **is** the app identity. Users
  can only update an installed app with an APK signed by the same key (or a v3 rotation lineage).
* One key per app id (`org.aift.aetherion` or whatever mobox's integration chooses). Never reuse
  it for anything else.

## 3. Generating the key (owner, offline)

On a trusted, offline machine with a JDK (not in CI, not on the box, not on a shared computer):

```sh
keytool -genkeypair -v \
  -keystore aetherion-release.p12 -storetype PKCS12 \
  -alias aetherion-release -keyalg RSA -keysize 4096 -validity 10000 \
  -dname "CN=AIFT Federation, O=AI Freedom Trust Federation"
# keytool prompts for the store password (PKCS12 uses the same password for the key).

# Public fingerprint to pin (safe to publish):
keytool -list -v -keystore aetherion-release.p12 -alias aetherion-release | grep 'SHA256:'
```

Use a long random passphrase from a password manager. Write down the fingerprint; it goes into
`runtime/android/signing/release-cert.sha256` and the `AETHERION_ANDROID_CERT_SHA256` variable.

## 4. Custody and backup

* At least **two encrypted offline copies** of the keystore in different places (e.g. two
  encrypted USB drives, or one plus a password-manager file attachment), and the passphrase stored
  **separately** from the keystore.
* Record in a private note: alias, creation date, fingerprint, where the copies are. Never in the
  repo, issues, PRs, chats or CI logs.
* Check the backups yearly: `keytool -list -keystore <copy>` must succeed and show the same
  fingerprint.

## 5. CI wiring (disabled until the owner enables it)

Secret and variable names the workflow expects (none exist today):

| Kind | Name | Content |
| --- | --- | --- |
| secret | `AETHERION_ANDROID_KEYSTORE_B64` | `base64 -w0 aetherion-release.p12` |
| secret | `AETHERION_ANDROID_KEYSTORE_PASSWORD` | store password |
| secret | `AETHERION_ANDROID_KEY_ALIAS` | `aetherion-release` |
| secret | `AETHERION_ANDROID_KEY_PASSWORD` | key password (same as the store password for PKCS12) |
| variable | `AETHERION_ANDROID_CERT_SHA256` | public fingerprint, 64 hex characters |
| variable | `AETHERION_ANDROID_SIGNING` | `enabled` turns the gate on; anything else keeps it off |

Recommended before enabling: put the secrets in a GitHub **environment** with required reviewers
(the owner) and add `environment:` to the job, so every signing run needs a human approval. The
workflow does not reference an environment today, because referencing one would create it.

The job decodes the keystore into the runner temp directory with `umask 077`, signs, verifies
against the pinned fingerprint and shreds the file on exit. It never echoes secrets, never runs
for pull requests (dispatch only), and publishes nothing.

Alternative with less exposure: sign **offline** on the owner's machine with
`runtime/android/signing/sign-apk.sh` and never put the key in GitHub at all.

## 6. Rotation

* Planned rotation or suspected exposure: generate a new key (§3), then create a v3 rotation
  lineage so existing installs accept updates:
  `apksigner rotate --out lineage.bin --old-signer --ks old.p12 --new-signer --ks new.p12`,
  and sign with `--lineage lineage.bin` (Android 9+ honours v3 rotation; older devices see the old
  signer). With Play App Signing, request an upload-key reset instead.
* Update the pinned fingerprint and the CI secrets in one reviewed change. Revoke the old
  secrets.

## 7. Recovery

* Lost keystore or passphrase **with** Play App Signing: request an upload-key reset.
* Lost **without** Play: existing installs cannot be updated; publish under a new app id and
  tell users to reinstall. This is why §4 requires two copies.
* Exposed key: rotate (§6), announce the new fingerprint, and treat APKs signed after the exposure
  as untrusted until verified.

## 8. Decisions for the owner

1. ~~Play App Signing or self-managed key~~ — self-managed, approved.
2. ~~Sign in CI or offline~~ — offline initially, approved.
3. Final application id — open (see the policy table). The APK is built by this repository
   (`runtime/android/aetherion-app`), not by a mobox integration.
