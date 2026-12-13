from pathlib import Path
import sys

root = Path(sys.argv[1])
target = root / "mobile/src/main/java/ru/ufb/mobile/MainActivity.kt"
source = target.read_text(encoding="utf-8")

replacements = (
    (
        '    private val pairingVault by lazy { AndroidPairingVault(this) }\n',
        '    private val pairingVault by lazy { AndroidPairingVault(this) }\n'
        '    /** Fresh one-time QR state is memory-only and bound to its receiver and expiry. */\n'
        '    private var freshResumeDeviceId: String? = null\n'
        '    private var freshResumeExpiresAtEpochSeconds: Long = 0L\n',
    ),
    (
        '        status.text = "Подготавливаю ${uris.size} файл(ов) для защищённой передачи…"\n',
        '        freshResumeDeviceId = null\n'
        '        freshResumeExpiresAtEpochSeconds = 0L\n'
        '        status.text = "Подготавливаю ${uris.size} файл(ов) для защищённой передачи…"\n',
    ),
    (
        '        val (deviceId, uris) = queue\n'
        '        val peer = discoveredPeers.values.firstOrNull { it.deviceId == deviceId }\n',
        '        val (deviceId, uris) = queue\n'
        '        val nowSeconds = System.currentTimeMillis() / 1000L\n'
        '        if (freshResumeDeviceId != deviceId || freshResumeExpiresAtEpochSeconds <= nowSeconds) {\n'
        '            freshResumeDeviceId = null\n'
        '            freshResumeExpiresAtEpochSeconds = 0L\n'
        '            status.text = "Перед продолжением очереди отсканируйте действующий QR-код именно этого телевизора. Предыдущий одноразовый код мог истечь или быть использован."\n'
        '            if (discovery == null) toggleDiscovery()\n'
        '            return\n'
        '        }\n'
        '        val peer = discoveredPeers.values.firstOrNull { it.deviceId == deviceId }\n',
    ),
    (
        '                pairingVault.save(offer.deviceId, offer.credentials())\n',
        '                pairingVault.save(offer.deviceId, offer.credentials())\n'
        '                freshResumeDeviceId = offer.deviceId\n'
        '                freshResumeExpiresAtEpochSeconds = offer.expiresAtEpochSeconds\n',
    ),
)

for old, new in replacements:
    count = source.count(old)
    if count != 1:
        raise SystemExit(f"{target}: expected exactly one anchor, found {count}: {old[:120]!r}")
    source = source.replace(old, new, 1)

target.write_text(source, encoding="utf-8")
print("UFB fresh QR resume gate: applied; device-bound and expiry-checked")
