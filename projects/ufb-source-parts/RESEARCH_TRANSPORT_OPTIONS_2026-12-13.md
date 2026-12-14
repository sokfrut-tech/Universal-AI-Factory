# UFB transport research — 2026-12-13

## Decision summary

Keep UFB's existing LAN + pinned-TLS transport as the primary path. **LocalSend's official Android app includes Android TV launcher support**, and its v1.19.1 changelog includes TV focus/navigation fixes. The UFB branch now contains a separate LocalSend v2.2 HTTPS upload receiver alongside—not instead of—the UFB TLS listener. Android TV 11 emulator endpoint tests passed in CI #156 and #157; real OPPO↔KIVI discovery and official-client transfers remain untested. Google Nearby Connections remains a later direct P2P mode for operation without a shared Wi-Fi access point; it needs separate runtime Play Services and permission checks.

Do not attempt to implement the proprietary OPPO Share protocol. OPPO's own support page describes OPPO Share as a feature for OPPO smartphones, with only limited cross-brand phone support; it does not document an Android TV receiver interface or public app SDK.

## Options investigated

### 1. Google Nearby Connections — recommended optional P2P transport

Official documentation describes a fully offline, encrypted peer-to-peer connection layer using Bluetooth/BLE and Wi-Fi, with discovery, connection acceptance, authentication tokens, and BYTES/FILE/STREAM payloads. Google lists `com.google.android.gms:play-services-nearby:19.5.1` for Phone, Tablet and Android TV, supported from Android 5.0/API 21. The Android TV 11 API level is therefore within the documented OS range.

For this one-phone/one-TV workload, use `Strategy.P2P_POINT_TO_POINT`: Google's reference describes it as one-to-one and the highest-throughput strategy. Require an authenticated connection: show/compare the Nearby authentication token or bind the connection to a fresh UFB QR; never auto-accept unknown endpoints silently.

Useful transfer API details:
- BYTES payloads are suitable for small manifests/control messages (maximum 32 KiB).
- FILE and STREAM payloads support large data.
- `Payload.setOffset(long)` is documented for resuming FILE/STREAM transfer.
- FILE payloads arrive through an app-accessible content URI on modern Android; the app must use ContentResolver under scoped storage.
- The API reports payload completion/error and progress callbacks.

Implementation constraints and safeguards:
- Check Google Play services on each device before showing the direct-mode control. Google documents `isGooglePlayServicesAvailable()`; devices without Play Store/Play services do not have these APIs.
- Add the version-specific Bluetooth/location/nearby permissions and runtime handling. Android TV 11 (API 30) uses the legacy Bluetooth and location permission family; the OPPO Android 16 build requires the modern nearby-device permission family.
- Do not silently downgrade to unencrypted transfers. If Nearby cannot start, explain the reason and return to existing pinned-TLS LAN mode.
- For resume, the sender must use the persisted receiver-confirmed offset, the receiver must preserve a durable partial file/checkpoint, and completion must still require the UFB SHA-256 check. The API documents offset support, but persistence across a new Nearby connection must be proven in an Android integration test before the feature is called production-ready.
- Test on the actual KIVI firmware: Google lists Android TV as a supported device category, but this does not prove that this particular TV image contains compatible Google Play services or that its radio/permission implementation works.

Google references:
- https://developers.google.com/nearby/connections/overview
- https://developers.google.com/nearby/connections/android/get-started
- https://developers.google.com/nearby/connections/android/manage-connections
- https://developers.google.com/nearby/connections/android/exchange-data
- https://developers.google.com/android/reference/com/google/android/gms/nearby/connection/Payload
- https://developers.google.com/android/reference/com/google/android/gms/nearby/connection/Strategy
- https://developers.google.com/android/guides/setup
- https://developers.google.com/android/guides/releases

### 2. OPPO Share — not a suitable receiver protocol

OPPO's support documentation says OPPO Share is intended for OPPO smartphones; ColorOS versions with cross-brand support mention selected Vivo/Xiaomi phones. No public receiver API or Android TV support was found. UFB may continue to use Android's generic Sharesheet, but should not attempt to impersonate or reverse-engineer OPPO Share.

Reference: https://support.oppo.com/au/answer/?aid=neu10948

### 3. Quick Share — not a dependable KIVI receiver dependency

Google's current end-user documentation lists Android devices (Android 6+), Chromebooks and selected Windows PCs; it does not document generic Android TV 11 receiver support. Samsung separately documents Quick Share for only specified 2025/2026 Samsung TV models and firmware. That is not evidence that KIVI supports it. Keep Quick Share as a possible system Sharesheet destination on the phone, not as UFB's required transport.

References:
- https://support.google.com/android/answer/9286773
- https://support.google.com/pixelphone/answer/9286773
- https://www.samsung.com/us/support/answer/ANS10013550/

### 4. LocalSend — ready-made Android TV app and best open LAN integration candidate

LocalSend publishes an open REST protocol that does not require external servers. It supports a receiver-hosted HTTP(S) upload API, per-file tokens, optional SHA-256 verification, TLS certificate fingerprints, multicast discovery, and an HTTP discovery fallback when multicast is unavailable. The documented default multicast endpoint is UDP 224.0.0.167:53317 and the HTTP port is 53317.

An important discovery is that UFB does not need to develop the TV-side UX merely to try LocalSend: the official Android manifest includes the Leanback launcher category and marks the TV feature as optional; the v1.19.1 changelog includes a TV focus ring and Android TV navigation fixes. The current LocalSend Android app can therefore be tested as a separate application on KIVI, provided it appears in that exact model's Play Store. This does not prove installation availability on the exact KIVI firmware.

For UFB integration, a LocalSend v2.2 HTTPS upload endpoint on the TV would let existing LocalSend clients on Android/desktop send into UFB's Downloads folder. It would be an optional compatibility listener alongside UFB's TLS listener. Important difference: LocalSend's one-request-per-file upload has no UFB-style receiver checkpoint/resume; retain the custom UFB TLS path for durable resume. The protocol's browser reverse/download path is explicitly unencrypted, so do not implement it.

References:
- https://github.com/localsend/protocol
- https://github.com/localsend/protocol/blob/main/README.md

### 5. Browser-first TV transfer apps

Current Play listings show several Android TV transfer utilities using a TV-hosted browser/QR portal. Some advertise local HTTP transfers with no encryption; others advertise encrypted local transfer. These listings demonstrate user demand for a no-companion-app path, but do not establish reliability on the KIVI model. UFB already has authenticated QR pairing, so a browser mode is lower priority than a genuinely offline P2P path.

Examples inspected:
- https://play.google.com/store/apps/details?id=com.pigeoncast.transfer.androidtv
- https://play.google.com/store/apps/details?id=com.askt.sharefiles
- https://play.google.com/store/apps/details?id=com.sendtotv.app
- https://play.google.com/store/apps/details?id=com.lanfiles.tv

## Recommended integration sequence

1. Keep current pinned-TLS LAN transfer unchanged and default.
2. First, when KIVI is available, check whether LocalSend is offered in its Play Store. If so, install the same current official LocalSend release on OPPO and KIVI, put both on the same Wi-Fi, and smoke-test a small file, a large file, Unicode names, duplicate names and checksum handling. This is a ready-made utility, not yet part of UFB.
3. If native integration is still needed, add a separate TV-side **LocalSend v2.2 HTTPS upload receiver** with PIN, certificate fingerprint, per-file tokens, origin-IP binding, size/count/concurrency limits, private staging, and SHA-256 verification. Reuse UFB's safe completed-file publication path. Never expose the protocol's unencrypted HTTP browser mode.
4. Keep UFB TLS for resumable transfers: LocalSend compatibility should not downgrade or replace its persistent queue and durable checkpoint mechanism.
5. After LocalSend LAN compatibility, consider a capability-gated **Direct Nearby** mode for transfers that do not rely on the same Wi-Fi access point. Require Google Play services, Android-version-specific permissions, human-verifiable endpoint authentication, receiver-confirmed durable offsets and final SHA-256.
6. Test the final modes on OPPO Find X6 Pro and KIVI 55U79OLW (Android TV 11, build RT08.260427.001). Do not mark the KIVI path accepted until tested on the actual TV.

## Current evidence

The existing LAN transport retains 39 passing portable JVM self-tests, including a real loopback TLS disconnect after a receiver ACK, reopening the durable receiver store, a second TLS connection resuming from the confirmed offset, and final byte/SHA-256 verification. CI #156 and #157 also build both APKs and run the UFB LocalSend HTTPS endpoint test on an Android TV 11 API 30 emulator. The instrumentation suite uses a purpose-built TLS request fixture: it validates the certificate fingerprint displayed by the receiver and checks PIN/rate-limit, IP/token binding, Content-Length, `Expect: 100-continue`, concurrent uploads, SHA-256 rejection, `sha256: null`, path/size limits, cancellation, `info`/`register`, and MediaStore publication. CI #157 additionally asserts that the empty-transfer `204 No Content` response omits `Content-Length`.

These runs do **not** prove that the official LocalSend Android app has sent a file to UFB, that multicast discovery works across a real Wi-Fi access point, or that KIVI firmware accepts the APK. Physical acceptance on OPPO Find X6 Pro + KIVI 55U79OLW remains pending. CI #157: https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/49300007648


## Current LocalSend client security position — checked 2026-12-13

The official LocalSend changelog currently lists **v1.19.1, released 2026-12-11**. Its security entries include verification of saved fingerprints when sending to favourite devices, limiting simultaneous incoming connections, and preventing senders without a client certificate from impersonating favourite devices during “Share via Link”. The F-Droid page still surfaced v1.19.0 (added 2026-12-02), so distribution channels may not update at exactly the same time.

Older advisories are relevant to implementation discipline:
- CVE-2025-54792 / GHSA-424h-5f6m-x63f describes unauthenticated UDP discovery spoofing in LocalSend versions up to 1.17.0.
- GHSA-f7jp-p6j4-3522 describes path traversal in upload handling in versions up to 1.16.1; the advisory lists 1.17.0 as patched.

UFB must not reproduce these historical weaknesses. A LocalSend-compatibility receiver should:
- announce the SHA-256 fingerprint of the exact HTTPS certificate used by the receiver and use that same certificate during the HTTP/TLS handshake;
- never trust a UDP-discovered IP or alias as authentication by itself;
- require a short-lived TV-displayed PIN for `prepare-upload`, generate unpredictable per-file upload tokens, bind the session to the initiating peer IP, expire sessions, and cap simultaneous requests;
- sanitize file names to a single leaf name and generate internal staging names independently of user-supplied names (no client path is ever used as a path);
- enforce file-count and size limits, read exactly the declared content length, compute the received SHA-256 and reject mismatches before publishing;
- use HTTPS only. Do not implement LocalSend's browser reverse-download fallback, because the protocol explicitly documents that route as unencrypted HTTP to work around browser rejection of self-signed certificates;
- implement only the v2.2 REST upload endpoints required for inbound transfer. Do not claim compatibility with other or future API versions without separate tests.

### Updated implementation priority

For the currently requested one-Wi-Fi-network use case, the lowest-risk open interoperability enhancement is a TV-side **LocalSend v2.2 HTTPS upload receiver** running alongside UFB's existing pinned-TLS listener. It can accept files from current LocalSend Android/desktop clients without replacing UFB's own sender/receiver protocol. A UFB mobile-side LocalSend sender could follow later.

Google Nearby Connections remains the more ambitious optional P2P enhancement for direct device-to-device operation without relying on the local router. It should follow the LocalSend LAN interoperability phase, after runtime Play Services and permission detection is implemented and the exact KIVI image has been checked.


## Official LocalSend Android TV support verified from upstream source

The official Android manifest at `localsend/localsend/app/android/app/src/main/AndroidManifest.xml` includes:
- `android.software.leanback` as an optional feature;
- `android.hardware.touchscreen` as optional;
- a `LEANBACK_LAUNCHER` category on the main activity;
- the standard `SEND` and `SEND_MULTIPLE` share intents.

The official changelog lists LocalSend **v1.19.1 on 2026-12-11**, with an Android TV focus ring and Android TV navigation fixes. This means upstream explicitly maintains TV navigation rather than merely permitting installation. It still cannot guarantee that the exact KIVI firmware lists the app in its Play Store; confirm on the physical TV.

Sources:
- https://github.com/localsend/localsend/blob/main/app/android/app/src/main/AndroidManifest.xml
- https://localsend.org/changelog
- https://github.com/localsend/protocol/blob/main/README.md


## Practical Android TV availability check

The Google Play listing for the official package `org.localsend.localsend_app` is:
https://play.google.com/store/apps/details?id=org.localsend.localsend_app

The Play listing says “Android TV fixes”. It includes a user review describing installation on an Android TV and successful phone-to-TV file transfer; the developer replied that the TV control-navigation issue was fixed in v1.19.1. Treat this as corroborating user evidence, not a guarantee for every firmware.

Official GitHub release v1.19.1 was published 2026-12-11. Its assets include:
- Android ARM32 APK SHA-256: `a58b36731b6a93b33c25519dfc3843b30a6c84ea49c0867f4fbfde759e122354`
- Android ARM64 APK SHA-256: `9e392521bab55d38a893b506da66700a5712b874fea63182932ed0b8aa8ccf2d`
- Android Google Play APK SHA-256: `3ea72a4b691bd0feb576d010541b82300547673e0ac854e6f5d20a906e123060`

Official release page:
https://github.com/localsend/localsend/releases/tag/v1.19.1

Prefer installing from Google Play on both OPPO and KIVI because it chooses the correct package variant and maintains updates. Only sideload an official APK when Play Store is not available, and choose the correct CPU ABI after checking it on the TV. The UFB project has not yet measured KIVI's ABI.

Official manifest, changelog, release and Play listing reviewed:
- https://github.com/localsend/localsend/blob/main/app/android/app/src/main/AndroidManifest.xml
- https://localsend.org/changelog
- https://play.google.com/store/apps/details?id=org.localsend.localsend_app


## Lowest-risk integration already available in UFB: Android Sharesheet → LocalSend

The current UFB phone source already implements a generic system-share action:
- It creates `Intent.ACTION_SEND` for one URI and `Intent.ACTION_SEND_MULTIPLE` for a batch.
- It adds `EXTRA_STREAM`, a `ClipData`, and `FLAG_GRANT_READ_URI_PERMISSION`.
- It launches the Android chooser with `Intent.createChooser(...)`.

The official LocalSend Android manifest registers both `android.intent.action.SEND` and `android.intent.action.SEND_MULTIPLE` for `*/*`. Therefore, once the official LocalSend app is installed on OPPO, the existing UFB button **«Открыть системное меню обмена (OPPO Share и другие)»** can hand selected files to LocalSend through Android's standard contract. LocalSend then handles peer discovery, receiver acceptance and transfer to the LocalSend app on KIVI.

This is the first route to test because it requires **no new UFB transport implementation or dependency**. It is an OS-level app handoff, not the UFB TLS transfer engine. It still needs a physical test to confirm that ColorOS displays LocalSend in the chooser for both one-file and multi-file sends and that KIVI accepts the transfer.

If users require a single UFB-branded receive UI without a separate LocalSend application on KIVI, the second-stage integration is a dedicated LocalSend v2.2 HTTPS upload listener inside UFB TV. Keep it optional and separate from the existing resumable TLS endpoint.

## Implementation update — UFB LocalSend v2 HTTPS receiver

The research recommendation has now been implemented as a separate optional Android TV receive mode in the UFB source overlay `0012-localsend-https-receiver.py`. This is a new inbound transport, not a replacement for the existing UFB pinned-TLS protocol.

The TV mode:
- creates a TLS-only HTTPS listener using the persisted UFB Android certificate identity and advertises its SHA-256 fingerprint;
- announces the TV over UDP multicast `224.0.0.167:53317`, listens for peer announcements, and responds with its HTTPS LocalSend device metadata;
- binds TCP to LocalSend's default `53317` when available and announces an ephemeral port if that TCP port is occupied;
- displays a fresh six-digit PIN on the TV for the 15-minute listener window and rate-limits invalid PIN attempts;
- implements the v2 `/register`, `/info`, `/prepare-upload`, `/upload`, and `/cancel` routes;
- permits one active sender session, binds that session to the originating IP, and issues a cryptographically random token per file;
- limits a batch to 16 files, 2 GiB per file, 4 GiB total, three active connections and a bounded request queue; validates file IDs, file names, Content-Length and optional SHA-256;
- writes to random app-private staging files and publishes only fully received, size-checked and (when declared) SHA-256-verified files through UFB's existing Downloads publisher.

The listener deliberately does **not** implement LocalSend's reverse/browser download API or plain HTTP. It has no durable chunk-resume capability; use UFB's original pinned-TLS receiver when interruption recovery is needed. The TV can run only one receive mode at a time; each mode has its own explicit start/stop control.

The source overlay adds deterministic workflow checks for the TLS, PIN, token/IP, size, staging, checksum, discovery and UI entry points. A successful Gradle build will prove source compilation, not network interoperability. The physical OPPO Find X6 Pro → KIVI 55U79OLW transfer, PIN prompt behaviour in the current LocalSend sender app, multicast discovery, and all negative cases remain unverified until the device checklist is executed.

