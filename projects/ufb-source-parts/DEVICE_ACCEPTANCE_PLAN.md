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

CI currently covers portable protocol self-tests, both Android Gradle APK builds, APK package identifiers, the QR scanner manifest entry, and Factory Task Evidence v1. Physical acceptance remains pending until this checklist is run on the actual OPPO and KIVI devices. Record device firmware, TV ABI, installation path, results, and any logs before calling the TV compatibility verified.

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


## CI coverage audit — v0.12.10-dev, workflow run #109

The run log records 38 passing portable JVM self-tests. The coverage is more substantial than static protocol checks alone:

- Receiver and storage: durable checkpoint survives store restart; data beyond the last durable checkpoint is truncated; out-of-order or incorrectly sized chunks are rejected; completion requires the expected whole-file SHA-256; incomplete data is retained after a wrong final digest.
- Pairing QR: valid round-trip; secret redaction; expired or future/overlong offers and malformed, duplicate, unknown, oversized, or invalid URI fields are rejected.
- TLS/authentication: only the paired leaf certificate passes pinning; a mismatched pin is rejected before pairing; a wrong pairing secret is rejected before accepting a manifest.
- Transfer sessions: an authenticated TLS session transfers a batch and consumes one offer; a TLS transfer resumes from a durable receiver offset and verifies the final file.

The same workflow also builds both Android APKs and applies static source gates for the mobile pause control, active-socket closure, cancellation checks, persistent sender queue, and fresh-QR receiver/expiry validation.

### Remaining evidence gaps

The JVM TLS cases do not, by themselves, verify Android framework behaviour or the complete UI-driven recovery path. The current run does not provide instrumented Android evidence for: pressing Pause during an active app transfer; observing the resulting socket teardown and receiver checkpoint; process restart and SAF persisted-URI grants; scanning a fresh TV QR in the app; and completing the resumed transfer through the Android UI. Android TV 11 mDNS discovery and multicast-lock behaviour also remain device-acceptance items.

Accordingly, do not add a second generic TLS batch/resume test that duplicates the existing core tests. The next worthwhile automated test is a focused interruption test that exercises the existing transfer implementation: interrupt an active authenticated session after a committed chunk, reconnect with a fresh offer, verify the receiver-confirmed offset, and compare the final SHA-256. It must use the production core transfer path rather than a mock protocol. Android UI/lifecycle acceptance remains separate and must still be run on OPPO and KIVI.
