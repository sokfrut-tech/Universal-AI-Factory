# Universal File Bridge source bundle

This directory contains the deterministic Base64 source archive for UFB v0.12.0-dev plus a versioned v0.12.1 overlay patch.

- Archive format: xz-compressed tar
- Archive SHA-256: `d0881b5857ee8419c79393097170ee175e8634b12bfe18259db22c7fdc32fb35`
- Parts: `part-000.b64` through `part-010.b64`
- Part size: 5,000 Base64 characters, except the final part
- Reconstruction is performed by `.github/workflows/ufb-android-build.yml`
- Overlay: `patches/0001-tv-nsd-attribute.patch`
- Overlay SHA-256: `71c5387b2df998d410c5b72e8dbb5f411a81948f3f355154cf2a815ef8b29696`

The parts are source payload, not executable scripts. The workflow concatenates them in lexical order, decodes the archive, verifies its xz integrity, extracts the source into a temporary project directory, and applies the reviewed v0.12.1 overlay. The overlay fixes the Android NSD TXT attribute call for SDK 35. A strict CI version step then increments both app version codes/names to 13 / 0.12.1-dev. The workflow then runs the portable core tests, builds both APKs, validates the result using the Factory Task Evidence v1 schema and semantic validator, and uploads installable debug APKs plus verification evidence as a 14-day artifact.

Do not edit individual Base64 parts. To update the UFB source, create a new versioned archive, split it again, and update the complete parts set in one reviewed pull request.
