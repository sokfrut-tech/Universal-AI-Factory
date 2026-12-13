# Universal File Bridge source bundle

This directory contains a deterministic, versioned Base64 split of the UFB v0.12.0-dev source archive.

- Archive format: xz-compressed tar
- Archive SHA-256: `d0881b5857ee8419c79393097170ee175e8634b12bfe18259db22c7fdc32fb35`
- Parts: `part-000.b64` through `part-010.b64`
- Part size: 5,000 Base64 characters, except the final part
- Reconstruction is performed by `.github/workflows/ufb-android-build.yml`

The parts are source payload, not executable scripts. The workflow concatenates them in lexical order, decodes the archive, verifies its xz integrity, extracts the source into a temporary project directory, runs the portable core tests, builds the phone and Android TV debug APKs, and validates the results using the Factory Task Evidence v1 schema and semantic validator.

Do not edit individual Base64 parts. To update the UFB source, create a new versioned archive, split it again, and update the complete parts set in one reviewed pull request.
