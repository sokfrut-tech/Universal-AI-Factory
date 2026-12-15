# Universal File Bridge — Release Build & Production Signing

Release APK builds for `:mobile` and `:tv` use R8 code shrinking (`isMinifyEnabled = true`), resource shrinking (`isShrinkResources = true`), `isDebuggable = false`, `targetSdk = 35`, and **fail-closed** production signing configuration.

No keystore files, aliases, or passwords are committed to this repository.

## Required Signing Parameters

Production signing reads either environment variables or Gradle properties:

| Environment variable | Gradle property | Purpose |
| --- | --- | --- |
| `UFB_RELEASE_STORE_FILE` | `ufbReleaseStoreFile` | Path to the PKCS12/JKS release keystore |
| `UFB_RELEASE_STORE_PASSWORD` | `ufbReleaseStorePassword` | Keystore password |
| `UFB_RELEASE_KEY_ALIAS` | `ufbReleaseKeyAlias` | Signing key alias |
| `UFB_RELEASE_KEY_PASSWORD` | `ufbReleaseKeyPassword` | Key password |

### Fail-closed behaviour

- **All four unset:** Gradle produces unsigned release APKs (`mobile-release-unsigned.apk`, `tv-release-unsigned.apk`) so CI can still verify R8 shrinking and manifest hygiene. Gradle **never** falls back to the debug keystore for `release`.
- **Partially set or missing keystore file:** Gradle aborts immediately with `GradleException` before assembling `release`.

## Creating a Local Production Keystore

Keep the generated `.p12` keystore outside the repository (for example, in an encrypted backup or password manager), never inside the Git working tree:

```bash
keytool -genkeypair -v \
  -storetype PKCS12 \
  -keystore ~/ufb-release.p12 \
  -alias ufb-release \
  -keyalg RSA -keysize 3072 -validity 9125 \
  -dname "CN=Universal File Bridge Release"
```

Note: both `mobile` and `tv` APKs can share the same release key or use separate aliases if needed; in all cases keep the certificate consistent across upgrades so Android allows in-place updates on OPPO and KIVI without uninstalling.

## Building & Verifying Signed APKs Locally

```bash
export UFB_RELEASE_STORE_FILE="$HOME/ufb-release.p12"
export UFB_RELEASE_STORE_PASSWORD="<store-password>"
export UFB_RELEASE_KEY_ALIAS="ufb-release"
export UFB_RELEASE_KEY_PASSWORD="<key-password>"

gradle --no-daemon :mobile:assembleRelease :tv:assembleRelease

apksigner verify --verbose --print-certs \
  mobile/build/outputs/apk/release/mobile-release.apk
apksigner verify --verbose --print-certs \
  tv/build/outputs/apk/release/tv-release.apk
```

Confirm that `aapt dump badging mobile-release.apk` and `aapt dump badging tv-release.apk` do **not** report `application-debuggable`.

## GitHub Actions Usage

If you later configure automated signed releases on a protected branch/environment:
1. Store the base64-encoded keystore and the passwords in GitHub Environment Secrets (`UFB_RELEASE_STORE_B64`, `UFB_RELEASE_STORE_PASSWORD`, `UFB_RELEASE_KEY_ALIAS`, `UFB_RELEASE_KEY_PASSWORD`) with manual approval.
2. Decode the keystore only into `$RUNNER_TEMP` inside a `trap`-cleaned shell step.
3. Never write signing secrets to logs, `$GITHUB_STEP_SUMMARY`, or Draft Release assets.
