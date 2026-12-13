# Universal File Bridge source bundle

This directory contains the deterministic Base64 source archive for UFB v0.12.0-dev and the ordered overlays used to build UFB v0.12.10-dev.

- Archive format: xz-compressed tar
- Transport research (2026-12-13): `RESEARCH_TRANSPORT_OPTIONS_2026-12-13.md` — Google Nearby Connections P2P, OPPO Share, Quick Share, LocalSend compatibility, and recommended fallback architecture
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
  - `patches/0007-android-tv11-multicast-lock.patch` — holds the Android TV Wi-Fi multicast lock while DNS-SD advertisement is active and releases it on failure/stop
  - `patches/0008-resume-fresh-tv-qr-guidance.patch` — explains that a fresh TV QR may need to be scanned before resuming a saved queue
  - `patches/0009-require-fresh-qr-for-resume.py` — requires a freshly scanned, unexpired QR for the exact saved receiver before queue resume, even when the TV is already discovered
  - `patches/0010-pause-and-resume-ux.py` — adds a user pause control that closes the active TLS session while retaining the saved sender queue and receiver checkpoint; resuming requires a new TV QR
  - `patches/0011-tls-active-interruption-resume.py` — adds a production-core loopback regression test that disconnects a real TLS transfer after a receiver ACK, reopens the durable checkpoint store, reconnects, resumes, and verifies bytes plus SHA-256

The parts are source payload, not executable scripts. The workflow concatenates them in lexical order, decodes the archive, verifies its xz integrity, extracts the source into a temporary project directory, and applies the eight reviewed Git patches and the three deterministic source overlays, including a real TLS interruption/recovery regression test. CI verifies the scanner, receiver-confirmed progress, persistent queue and Android persisted-URI permission state, checks the Android TV 11 multicast permission and balanced MulticastLock acquire/release paths, runs the portable core tests, builds both APKs as version code 22 / `0.12.10-dev`, validates Factory Task Evidence v1, and publishes installable debug APKs plus evidence as an unpublished private draft GitHub Release.

The sender queue stores references to selected SAF documents, not copies of file contents. When resuming after a receiver restart or interrupted authenticated session, the TV may have consumed or expired its previous one-time QR offer; the app now instructs the user to start the receiver, scan its current QR, wait for the same UFB device to appear, and then continue the saved queue. A queue can be resumed after an app-process restart only when each source document remains available and Android has retained the required read permission. The app warns when a content URI lacks a persisted read grant. Corrupt queue metadata is shown as an error instead of being silently represented as an empty queue. Queue deletion is checked and failures are surfaced to the user. A new send is rejected while a previous saved queue exists, preventing an active or interrupted batch from being overwritten; the user must resume or explicitly clear it. Pairing secrets remain in Android Keystore and are not written into the queue.

Actions artifact upload is intentionally omitted because this repository has reached its Actions artifact storage quota.

Do not edit individual Base64 parts. To replace the underlying UFB source, create a new versioned archive, split it again, and update the complete parts set in one reviewed pull request.

Android TV 11 acceptance additionally checks the TV receiver's mDNS multicast behavior. Android 12 and lower require an explicitly held `WifiManager.MulticastLock` for Wi‑Fi mDNS reception. The TV NSD advertiser now acquires it before registering the service, uses a non-reference-counted lock, and releases it when registration fails, the service is unregistered, or the advertiser closes. The lock is therefore not held while the receiver is idle. CI verifies the manifest permission and all acquire/release paths; the real KIVI test remains authoritative.


The v0.12.8-dev recovery gate binds the fresh pairing offer to the saved queue's receiver ID and its expiration timestamp. Every transfer attempt clears the in-memory recovery authorization; a new valid QR scan authorizes resuming only for that same receiver and only before the offer expires. The state is memory-only, so process restart conservatively requires another QR scan. CI applies the deterministic overlay script and checks the receiver-ID and expiry guards.


The v0.12.9 pause control closes the active sender TLS socket and cancels file hashing at read boundaries. It does not delete the local queue; the TV retains its last committed chunk offset. To resume, restart/keep the TV receiver active, scan its current QR on OPPO, wait for the same device ID to be discovered, and continue the saved queue. Receiver checkpoints and final SHA-256 verification remain the authority for resumed data; verify the interruption/restart flow on the physical KIVI before production use.


The v0.12.10 QR gate preserves a freshly scanned offer when a new queue cannot be persisted (for example, because an older unfinished queue already exists). After a queue is successfully saved, the current one-time offer is consumed for that attempt. Expiry is checked after file hashing/preparation and again immediately before creating the TLS socket, so a QR that expires while files are being opened cannot start a stale session. CI enforces both expiry checks and the ordering of queue persistence before authorization reset.
