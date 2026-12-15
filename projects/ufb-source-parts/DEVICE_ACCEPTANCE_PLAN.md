# Universal File Bridge — device acceptance plan

Scope: validate the first usable transfer direction, OPPO Android phone → KIVI Android TV, on one local Wi‑Fi network. This checklist is intentionally separate from CI: a green hosted build does not prove compatibility with the physical TV.

## Hardware profile to verify

- Sender: OPPO Find X6 Pro, Android / ColorOS as installed on the device.
- Receiver: KIVI 55U79OLW, Android TV 11, kernel 4.9.243+, build RT08.260427.001.
- Network: both clients on the same Wi‑Fi LAN; client/AP isolation must be disabled.
- The TV CPU ABI, available RAM, and vendor-specific package installer behaviour are not assumed. Record them during the first TV-side check.

## Install

1. Download `mobile-debug.apk` and `tv-debug.apk` from the same CI draft release. Do not mix APKs from different builds.
2. Install `tv-debug.apk` on KIVI using its file manager and a USB drive, or by ADB after enabling the TV's developer/network debugging options. Android 11 wireless ADB pairing uses the address and pairing port displayed by the TV; do not assume port 5555.
3. Install `mobile-debug.apk` on OPPO. Allow the camera permission when scanning the TV pairing QR.
4. These are debug-signed builds, intended for controlled acceptance testing, not a Play Store or production-signed release.

## Android TV 11 multicast / mDNS check

The TV NSD advertiser now holds a non-reference-counted `WifiManager.MulticastLock` before service registration and releases it on registration failure, unregistration, or close. CI verifies the code paths and the `android.permission.CHANGE_WIFI_MULTICAST_STATE` manifest permission. On KIVI, verify that the receiver is discoverable while active, becomes idle after stop, and still discovers correctly after leaving and re-entering the receiver screen; no multicast lock should remain while UFB is idle.

## Basic transfer

1. Connect the phone and TV to the same Wi‑Fi network.
2. Open UFB TV, start the receiver, and keep its pairing QR visible. The offer lasts 120 seconds and is intended for one authenticated batch of at most 16 files.
3. Open UFB Mobile on OPPO, scan the TV QR, and select files in the system document picker. The OPPO Share sheet is an alternative for one-off sends.
4. Confirm the sender reports receiver-acknowledged bytes, not merely bytes read locally.
5. On KIVI, verify the completed files in `Downloads/Universal File Bridge`. Compare at least one source/received SHA-256 digest.
6. Repeat with a zero-byte file, a file larger than one transfer chunk, Unicode names, and a duplicate destination filename.

## Queue and recovery

1. Select files using the system document picker and confirm the app reports a saved queue.
2. Verify whether Android retained read grants for every selected content URI. The app warns when one or more grants are absent.
3. Start a transfer, interrupt the app or Wi‑Fi during a file, then reopen UFB Mobile.
4. Start the TV receiver again. Because a QR offer is one-time and expires, scan the current TV QR on OPPO to refresh the pairing credentials. The app binds this fresh offer to the saved queue's TV device ID and expiry; pressing “Продолжить сохранённую очередь” is blocked until a valid current QR for that exact TV has been scanned, even when the TV is already visible in discovery. The saved file list remains on the phone.
5. Confirm the receiver resumes from its durable checkpoint and validates each chunk and the final file SHA-256.
6. Confirm the queue is cleared only after all files are confirmed. If cleanup fails, the app must report that the queue remains.
7. Clear a test queue manually and verify that this removes queue metadata only; it must not delete partial receiver data.

Important: the persistent queue stores SAF URI references, not copies of source file contents. Resume after process restart depends on the source document still existing and Android retaining the corresponding permission. For a provider that does not grant persistable access, use the app's document picker again before relying on restart recovery.

## Negative and network tests

- Expired QR offer is rejected.
- Wrong pairing secret and mismatched certificate pin are rejected before accepting a manifest.
- A device on a different Wi‑Fi/LAN cannot be discovered as a local peer.
- A batch above 16 files is rejected before transfer.
- Corrupt chunk checksum and incorrect whole-file digest do not produce a completed destination file.
- A disconnected transfer retains receiver checkpoint data for a later retry.

## Release gate

CI currently covers 42 portable protocol self-tests (including multi-cut 16 MiB crash-tail truncation recovery, abrupt mid-chunk TLS reset, and concurrent unauthorized sender isolation), mobile SAF queue codec and error-classification JVM unit tests, Android Gradle debug and R8-shrunk release builds (`targetSdk = 35` on both `:mobile` and `:tv`), fail-closed production signing verification with an ephemeral test keystore (`apksigner`), dual Android TV 11 `targetSdk = 35` emulator instrumentation suites (`LocalSendHttpsReceiverInstrumentedTest` incl. 8 MiB upload + concurrent sender race, and `UfbTvReceiverInstrumentedTest` testing primary UFB QR decoding + unauthorized isolation + 4 MiB crash-tail truncation & rotated-QR resume), and 7-check Factory Task Evidence v1. Draft Releases attach debug-signed APKs only; production signing requires private keystore credentials documented in `RELEASE_SIGNING.md`. Physical acceptance remains pending until this checklist is run on the actual OPPO and KIVI devices. Record device firmware, TV ABI, installation path, results, and any logs before calling the TV compatibility verified.

## Current product boundary

The current release is one-way (OPPO → Android TV). Folder recursion, TV → phone sending, background service transfer, and Windows/Linux clients are not yet part of the v0.12.x acceptance scope.

## v0.12.8-dev software recovery gate

- Once a send attempt is actually accepted and its queue is safely persisted, the phone clears its in-memory authorization to resume the saved queue.
- A valid QR scan re-authorizes resume only for the scanned TV's device ID and only until that offer's expiration time.
- App process restart deliberately loses this authorization and requires scanning the current TV QR again.
- CI verifies the deterministic source overlay is applied and that both receiver-ID and expiry checks are present. Device acceptance must still verify the complete interrupted-transfer flow on OPPO and KIVI.


## v0.12.10 pause / resume and fresh-QR acceptance

1. On OPPO, select a multi-gigabyte file and start sending it to the KIVI receiver.
2. During transfer, confirm that the button **«Приостановить и сохранить очередь»** is enabled. Press it while progress is changing.
3. Confirm that OPPO reports the transfer paused and retains the saved queue. The TV may report that its one-time QR session has been consumed; already committed chunks must remain in its private UFB receiver store.
4. Start a fresh receiver session on the KIVI, scan the new QR on OPPO, wait for the same TV device ID to appear, and choose **«Продолжить сохранённую очередь»**.
5. Confirm that the receiver starts from its committed offset rather than requiring already accepted chunks again. At completion, compare SHA-256 of the delivered file with the source file.
6. Repeat pausing during file hashing / preparation and immediately after pressing Send. No second parallel transfer may start; the saved queue must remain available until a complete receiver acknowledgement.
7. Negative case: allow the QR to expire after scanning but before file preparation finishes. The phone must stop before connecting, preserve the queue, and require a fresh QR.

This pause UI is software-verified through CI only; its timing and real checkpoint durability must be accepted on the physical KIVI/OPPO pair before describing it as hardware-validated.

## v0.12.10 QR / queue ordering acceptance

1. Create an unfinished saved queue. Scan a fresh TV QR, then deliberately attempt to start a second new batch.
2. Confirm that the app rejects the second batch because the old queue exists, does not overwrite the queue, and does not lose the scanned QR authorization needed to resume the original queue.
3. Press “Продолжить сохранённую очередь” for the original queue and verify that it starts normally with the same unexpired QR.
4. Scan a TV QR, wait until just before expiry, and start preparation of a large file set. The phone must check expiry after preparation and again immediately before creating the TLS socket.
5. Let the QR expire after preparation has completed but before the connection attempt. The phone must not create/connect the TLS socket, must retain the saved queue, and must request a new QR.

These are software/CI checks plus explicit hardware acceptance cases. A green build does not replace observing the behaviour on the physical KIVI/OPPO pair.


## CI coverage audit — v0.12.10-dev, workflow run #115

The run records **39 passing portable JVM self-tests**, successful phone and Android TV APK builds, and Factory Task Evidence v1 validation.

- Receiver and storage: durable checkpoints survive store restart; uncommitted tail data is truncated; out-of-order or incorrectly sized chunks are rejected; completion requires the manifest's whole-file SHA-256; incomplete data is retained after a wrong final digest.
- Pairing QR: valid round-trip and secret redaction; expired, future/overlong, malformed, duplicate, unknown, oversized, and invalid URI fields are rejected.
- TLS/authentication: certificate pinning accepts only the paired leaf certificate; mismatched pins and wrong pairing secrets are rejected before transfer data is accepted.
- Batch transfer: one authenticated TLS session transfers a batch and consumes one offer.
- Resume from checkpoint: the existing single-session resume case verifies continuation from a durable receiver offset.
- **Active interruption/recovery regression:** the test uses real loopback `SSLServerSocket`/`SSLSocket` and the production `TlsTransferSender`/`TlsTransferReceiver`. The sender's test stream supplies one full chunk then throws only when the sender requests the next chunk; because the sender requests it after reading the receiver ACK, the first chunk is already committed. The test verifies the exact committed offset, reopens `IncomingTransferStore` to model receiver process restart, establishes a second TLS connection, resumes from the receiver-returned offset, and checks byte-for-byte equality plus final SHA-256.

The same workflow builds both Android APKs and applies static source gates for the mobile pause control, active-socket closure, cancellation checks, persistent sender queue, and fresh-QR receiver/expiry validation.

### Remaining evidence gaps

The JVM regression proves the portable core's interruption/checkpoint/reconnect behaviour. It does **not** prove the complete Android UI-driven flow, and its second TLS session does not exercise QR scanning or the mobile in-memory recovery authorization. Instrumented Android evidence is still needed for pressing Pause during an active app transfer, observing socket teardown, process restart and SAF persisted-URI grants, scanning a fresh TV QR for the same receiver, and completing the saved queue through the Android UI. Android TV 11 mDNS discovery and multicast-lock behaviour also remain device-acceptance items.

Physical acceptance is still pending on the actual OPPO Find X6 Pro and KIVI 55U79OLW. Do not mark the app production-accepted until this checklist is run on both devices and records the TV ABI/firmware, discovery and pairing results, a successful transfer, a mid-transfer pause/disconnect, and a resumed transfer with matching SHA-256.


## Transport research — 2026-12-13

See `RESEARCH_TRANSPORT_OPTIONS_2026-12-13.md` for the source review. The highest-value optional extension is Google Nearby Connections direct P2P, using `Strategy.P2P_POINT_TO_POINT` for one OPPO-to-TV connection. Google lists `play-services-nearby:19.5.1` for Android TV and documents offline encrypted communication, FILE/STREAM payloads, and resumable payload offsets.

This is **not yet implemented or KIVI-verified**. The first implementation gate is runtime detection on both devices:
- Google Play services/API availability;
- required Android 11 TV and Android 16 phone permissions;
- successful Nearby advertising/discovery and authenticated connection acceptance.

If the service or permissions are missing, the UI must retain the existing LAN + pinned-TLS path and report why Direct Nearby is unavailable. The receiver must keep its own durable offset and final SHA-256 verification; sender-side payload progress alone is not treated as a durable receiver acknowledgement.

OPPO Share is not a documented Android TV protocol. Quick Share is not documented as a generic Android TV 11 receiver. The optional LocalSend v2.2 HTTPS receive mode is now implemented in the TV source overlay and has passed Android TV 11 emulator endpoint tests; physical OPPO↔KIVI discovery and transfer acceptance remain pending. It does not replace UFB's pinned-TLS path or its resumable-transfer semantics.


## LocalSend v2.2 HTTPS receive mode (Android TV 11 emulator CI passed; physical acceptance pending)

The current single-Wi-Fi implementation adds a separate TV-side HTTPS-compatible LocalSend v2.2 receive endpoint. UFB's original pinned-TLS receiver remains separate and is the only mode with durable chunk-resume support. The implementation and acceptance gates are:

1. Current LocalSend client discovers the TV by UDP multicast on 224.0.0.167:53317 and verifies the advertised HTTPS certificate fingerprint; manual-IP registration remains a fallback.
2. Missing/incorrect PIN is rejected; a valid short-lived TV PIN is required at prepare-upload.
3. Every file gets an independent unpredictable token; the upload is bound to the sessionId, file ID, token, and originating IP.
4. Requests above the file-count/size limits, missing/incorrect content length, path-like file names, repeated tokens, expired sessions, and excess concurrent connections are rejected.
5. The receiver writes only to an internal randomly-named staging file, computes SHA-256, rejects a mismatch, and only then publishes through the same TV Downloads publication routine. Client-supplied paths are never used as filesystem paths.
6. HTTPS is mandatory. Do not expose LocalSend browser reverse-download/HTTP mode.
7. Test with current LocalSend 1.19.1 or later on OPPO and with a desktop client, in addition to the existing custom UFB TLS transfer regression suite.

The source bundle includes `patches/0012-localsend-https-receiver.py`. The TV advertises itself with an outgoing LocalSend v2.2 UDP announcement; peers are expected to answer by POSTing `/api/localsend/v2/register` to the advertised HTTPS port. The TV does not send UDP response packets. `info` and `register` identify the receiver as protocol `2.2`, device type `server`, and publish the SHA-256 fingerprint of the same certificate used by the HTTPS listener.

CI run #156 passed the initial Android TV 11 HTTPS endpoint test. Run #157 then passed the 204 response-framing regression: an empty `prepare-upload` returns `204 No Content` without a `Content-Length` header, as required by HTTP semantics. The run also passed 39 portable core tests, both APK builds, Factory Task Evidence v1, and uploaded a Draft Release. These are **emulator/request-fixture and CI results**, not proof that the official LocalSend app has completed a real transfer with UFB. No OPPO-to-KIVI LocalSend network transfer or physical KIVI test has yet been performed.

### UFB LocalSend receiver acceptance

1. Install the same current LocalSend release (1.19.1 or later) on OPPO. The KIVI does **not** need the separate LocalSend app when using UFB's native compatibility receiver.
2. Open UFB on KIVI and select **«Запустить LocalSend HTTPS приём»**. Keep the screen awake and record the displayed HTTPS address, certificate SHA-256, and 6-digit PIN. The receive window is 15 minutes.
3. On OPPO, open LocalSend and refresh discovery. Select the UFB Android TV device, provide the PIN when prompted, and send one small file.
4. Repeat with multiple files, a zero-byte file, a large file, Unicode names, and duplicate names. Confirm all received files appear under `Downloads/Universal File Bridge` and compare source/received SHA-256.
5. Enter an incorrect PIN repeatedly and verify the listener rejects it and rate-limits the source. Confirm that a prepared upload from a different source IP is rejected; file tokens must not be reusable.
6. Confirm a path-like filename, incorrect declared size, and a checksum mismatch cannot be published as a completed file.
7. Stop LocalSend mode and verify the multicast lock is released. Restart UFB's ordinary receiver and re-run one QR/pinned-TLS transfer to prove the two modes remain independent.
8. Repeat using a desktop LocalSend client if available. Record exact client version, KIVI firmware, address/port, discovery result, PIN flow, and file hashes.

The TV's PIN is the explicit receive authorization. The native receiver uses HTTPS only, random per-file tokens, origin-IP binding, bounded file count/size/concurrency, private staging and final SHA-256 verification. LocalSend reverse/browser download and unencrypted HTTP are intentionally absent. LocalSend protocol v2 does not provide UFB's durable chunk-resume semantics; keep the existing UFB TLS path for resumable transfers.


## Ready-made LocalSend Android TV smoke test (not a UFB feature)

When KIVI 55U79OLW is physically available, first check whether the official LocalSend app is offered in that TV's Google Play Store. Upstream's official Android manifest includes LEANBACK_LAUNCHER and optional touchscreen support; LocalSend v1.19.1 (2026-12-11) includes TV focus/navigation fixes. This confirms Android TV is an upstream target, but does not guarantee Play Store availability on the exact KIVI firmware.

1. Install the same current official LocalSend version on OPPO and KIVI from Google Play (avoid an old APK from an unrelated mirror).
2. Connect both devices to the same Wi-Fi and open LocalSend on each.
3. From OPPO, send a small file and accept it on KIVI.
4. Repeat with a large file, Unicode filename and duplicate filename; compare the original and received SHA-256 where available.
5. Note whether the TV remains discoverable after leaving/reopening LocalSend and whether D-pad focus works on all accept/decline controls.
6. Record exact LocalSend version, KIVI firmware, install source and results. This proves LocalSend standalone compatibility only; it does not prove UFB compatibility.

## LocalSend v2.2 protocol boundary and remaining acceptance

The TV-side HTTPS upload listener is implemented in the source overlay. It sends outgoing multicast announcements only; the official protocol's response path is HTTPS `POST /api/localsend/v2/register`, not a UDP `announce:false` datagram. The listener remains TLS-only, uses the TV certificate fingerprint, requires the TV-displayed PIN during `prepare-upload`, creates random file tokens bound to the session and sender IP, limits batch/file sizes and concurrency, stages files privately, and publishes only after declared-size and optional SHA-256 validation. The empty-transfer response is `204` with no `Content-Length` header. The reverse/browser download API and cleartext HTTP mode remain absent.

The emulator test exercises the receiver's HTTP(S) endpoints and response fields using a purpose-built test client. It is **not the official LocalSend Android app** and does not prove multicast packet exchange or genuine client-side fingerprint/PIN UX. Remaining acceptance is on the physical OPPO Find X6 Pro + KIVI 55U79OLW pair, with the current official LocalSend Android client on OPPO; verify discovery, certificate verification, PIN prompt, small/large/zero-byte/Unicode/duplicate files, hashes, stop/restart, and the separate resumable UFB QR/TLS path.


## UFB → LocalSend Sharesheet interop smoke test

This is the lowest-risk interoperability check and requires no new UFB transport code. The current OPPO app already sends one or multiple SAF URIs through Android ACTION_SEND / ACTION_SEND_MULTIPLE with read permission and ClipData. The official LocalSend Android app declares both share intents in its manifest.

1. Install the official LocalSend app on OPPO from [Google Play](https://play.google.com/store/apps/details?id=org.localsend.localsend_app).
2. Install the same current official release on KIVI from Google Play (when the TV is available). Verify the app appears in the TV launcher and that D-pad focus works.
3. Put both devices on the same Wi-Fi and open LocalSend on the TV.
4. In UFB Mobile, press **«Открыть системное меню обмена (OPPO Share и другие)»** and select LocalSend in the Android chooser.
5. Send one file, then a multiple-file batch. Confirm KIVI appears and accepts them; verify file contents, names, duplicates and received SHA-256 where available.
6. If LocalSend does not appear in the OPPO chooser for multiple files, record ColorOS version, LocalSend version and the chooser result; do not assume the system will expose the target merely because its manifest declares the intent.

This validates the Android Sharesheet handoff path only. It does not change or validate UFB's own pinned-TLS listener and durable resume protocol.
