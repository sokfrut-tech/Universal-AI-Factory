# Universal File Bridge source bundle

This directory contains the deterministic Base64 source archive for UFB v0.12.0-dev plus versioned v0.12.1/v0.12.2 overlays a v0.12.2 live-progress refinement, and a persistent send-queue refinement.

- Archive format: xz-compressed tar
- Archive SHA-256: `d0881b5857ee8419c79393097170ee175e8634b12bfe18259db22c7fdc32fb35`
- Parts: `part-000.b64` through `part-010.b64`
- Part size: 5,000 Base64 characters, except the final part
- Reconstruction is performed by `.github/workflows/ufb-android-build.yml`
- Overlays: `patches/0001-v0.12.1-overlay.patch`, `patches/0002-v0.12.2-qr-scanner.patch`, and `patches/0003-live-transfer-progress.patch`, and `patches/0004-persistent-send-queue.patch`
- Overlay SHA-256: `71c5387b2df998d410c5b72e8dbb5f411a81948f3f355154cf2a815ef8b29696`

The parts are source payload, not executable scripts. The workflow concatenates them in lexical order, decodes the archive, verifies its xz integrity, extracts the source into a temporary project directory, and applies the reviewed v0.12.1 overlay. The overlays fix the Android NSD TXT attribute call and add an in-app offline QR scanner using ZXing Android Embedded 4.3.0. CI validates the scanner integration, increments both app version codes/names to 14 / 0.12.2-dev, checks live-progress and persistent-queue integration, runs the portable core tests, builds both APKs, validates Factory Task Evidence v1, and publishes installable debug APKs plus evidence as a private draft GitHub Release. Actions artifact upload is intentionally omitted because this repository has reached its Actions artifact storage quota.

Do not edit individual Base64 parts. To update the UFB source, create a new versioned archive, split it again, and update the complete parts set in one reviewed pull request.
