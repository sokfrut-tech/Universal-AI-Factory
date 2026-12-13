# Universal File Bridge source bundle

This directory contains the deterministic Base64 source archive for UFB v0.12.0-dev and the ordered overlays used to build UFB v0.12.5-dev.

- Archive format: xz-compressed tar
- Archive SHA-256: `d0881b5857ee8419c79393097170ee175e8634b12bfe18259db22c7fdc32fb35`
- Parts: `part-000.b64` through `part-010.b64`
- Part size: 5,000 Base64 characters, except the final part
- Reconstruction is performed by `.github/workflows/ufb-android-build.yml`
- Overlays, applied in order:
  - `patches/0001-v0.12.1-overlay.patch` — Android TV NSD compatibility
  - `patches/0002-v0.12.2-qr-scanner.patch` — on-device QR scanner
  - `patches/0003-live-transfer-progress.patch` — receiver-confirmed progress
  - `patches/0004-persistent-send-queue.patch` — persistent sender queue
  - `patches/0005-persistent-queue-permission-ux.patch` — persisted SAF permission visibility, corrupt-queue reporting, and checked queue cleanup
  - `patches/0006-prevent-send-queue-overwrite.patch` — prevents a second send from overwriting an unfinished saved queue

The parts are source payload, not executable scripts. The workflow concatenates them in lexical order, decodes the archive, verifies its xz integrity, extracts the source into a temporary project directory, and applies all six reviewed overlays. CI verifies the scanner, receiver-confirmed progress, persistent queue and Android persisted-URI permission state, runs the portable core tests, builds both APKs as version code 17 / `0.12.5-dev`, validates Factory Task Evidence v1, and publishes installable debug APKs plus evidence as an unpublished private draft GitHub Release.

The sender queue stores references to selected SAF documents, not copies of file contents. A queue can be resumed after an app-process restart only when each source document remains available and Android has retained the required read permission. The app warns when a content URI lacks a persisted read grant. Corrupt queue metadata is shown as an error instead of being silently represented as an empty queue. Queue deletion is checked and failures are surfaced to the user. A new send is rejected while a previous saved queue exists, preventing an active or interrupted batch from being overwritten; the user must resume or explicitly clear it. Pairing secrets remain in Android Keystore and are not written into the queue.

Actions artifact upload is intentionally omitted because this repository has reached its Actions artifact storage quota.

Do not edit individual Base64 parts. To replace the underlying UFB source, create a new versioned archive, split it again, and update the complete parts set in one reviewed pull request.

Android TV 11 acceptance additionally checks the TV receiver's mDNS multicast behavior. Android 12 and lower require an explicitly held `WifiManager.MulticastLock` for Wi‑Fi mDNS reception; acquire it only while discovery/advertising is active and release it on stop/destroy to avoid unnecessary battery use. The CI audit reports the TV manifest multicast permission and any lock references in the TV module; the real KIVI test remains authoritative.
