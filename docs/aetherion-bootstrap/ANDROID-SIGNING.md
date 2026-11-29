# Aetherion Android signing and distribution policy

**Approved by the operator on 2026-11-29**, with production key generation and public release
still separately gated.

| Decision | Policy |
|---|---|
| Signing identity | Federation-owned Android production signing identity. |
| Where it is used | Offline production signing initially. The key never enters CI unless the owner later opts in through `.github/workflows/aetherion-android-sign.yml` (disabled by default: it needs the repository variable `AETHERION_ANDROID_SIGNING=enabled` and owner-created secrets). |
| Backup | The owner keeps an encrypted backup of the keystore and passwords in at least two separate places, and records the certificate SHA-256 fingerprint in `runtime/android/signing/release-cert.sha256` (public). Loss of the key means existing installs can never be updated. |
| Application ID | `org.aift.aetherion`, subject to the compatibility check in `runtime/android/aetherion-app/README.md` (open item: the `aift.org` domain is not Federation-owned). |
| Distribution | GitHub releases first (draft until a human publishes); optional F-Droid later; no mandatory Google Play dependency. Android developer verification registration, if pursued, uses the same production key. |

## What exists today

* CI builds an **unsigned** release APK and a **test-only** debug APK signed with the runner's
  throwaway debug key (`.github/workflows/aetherion-android-app.yml`). The debug app ID is
  `org.aift.aetherion.test`.
* `runtime/android/signing/sign-apk.sh` and `verify-apk.sh` sign an unsigned APK with an owner key
  and verify it against a pinned certificate fingerprint. Both work with test keys.
* **No production key has been generated, and none may be generated, configured or pinned
  without the owner's explicit authorization.** `release-cert.sha256` is empty until then.

## Producing a production-signed APK (owner, offline)

1. Generate the key offline (owner only): `keytool -genkeypair -v -keystore aetherion-release.jks
   -alias aetherion -keyalg RSA -keysize 4096 -validity 10000`. Back it up as above.
2. Download the `aetherion-android-unsigned-apk` artifact of the exact commit to release and check
   its attestation: `gh attestation verify aetherion-android-release-unsigned.apk --repo
   AIFreedomTrustFederation/AIFT-Runtime`.
3. `KEYSTORE_FILE=… KEYSTORE_PASSWORD=… KEY_ALIAS=aetherion KEY_PASSWORD=… EXPECTED_CERT_SHA256=<fingerprint>
   runtime/android/signing/sign-apk.sh aetherion-android-release-unsigned.apk aetherion-release.apk`.
4. Run the device acceptance procedure on a physical device before any public release.
