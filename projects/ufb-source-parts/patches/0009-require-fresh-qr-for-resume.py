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
        '        val deviceId = peer.deviceId ?: run {\n'
        '            status.text = "Приёмник не передал идентификатор устройства."\n'
        '            return\n'
        '        }\n'
        '        if (persistQueue) {\n',
        '        val deviceId = peer.deviceId ?: run {\n'
        '            status.text = "Приёмник не передал идентификатор устройства."\n'
        '            return\n'
        '        }\n'
        '        val nowSeconds = System.currentTimeMillis() / 1000L\n'
        '        if (freshResumeDeviceId != deviceId || freshResumeExpiresAtEpochSeconds <= nowSeconds) {\n'
        '            freshResumeDeviceId = null\n'
        '            freshResumeExpiresAtEpochSeconds = 0L\n'
        '            status.text = "Перед отправкой отсканируйте действующий QR-код именно этого телевизора."\n'
        '            if (discovery == null) toggleDiscovery()\n'
        '            return\n'
        '        }\n'
        '        val freshOfferExpiry = freshResumeExpiresAtEpochSeconds\n'
        '        if (persistQueue) {\n',
    ),
    (
        '        if (persistQueue) {\n'
        '            try {\n'
        '                saveSendQueue(deviceId, uris)\n'
        '                renderSavedQueue()\n'
        '            } catch (error: Exception) {\n'
        '                status.text = "Не удалось сохранить очередь: ${error.message ?: error.javaClass.simpleName}"\n'
        '                return\n'
        '            }\n'
        '        }\n'
        '        status.text = "Подготавливаю ${uris.size} файл(ов) для защищённой передачи…"\n',
        '        if (persistQueue) {\n'
        '            try {\n'
        '                saveSendQueue(deviceId, uris)\n'
        '                renderSavedQueue()\n'
        '            } catch (error: Exception) {\n'
        '                status.text = "Не удалось сохранить очередь: ${error.message ?: error.javaClass.simpleName}"\n'
        '                return\n'
        '            }\n'
        '        }\n'
        '        freshResumeDeviceId = null\n'
        '        freshResumeExpiresAtEpochSeconds = 0L\n'
        '        status.text = "Подготавливаю ${uris.size} файл(ов) для защищённой передачи…"\n',
    ),
    (
        '                val streams = mutableListOf<java.io.InputStream>()\n',
        '                if (freshOfferExpiry <= System.currentTimeMillis() / 1000L) {\n'
        '                    throw IllegalStateException("QR-код телевизора истёк во время подготовки файлов. Запустите приём и отсканируйте новый QR-код.")\n'
        '                }\n'
        '                val streams = mutableListOf<java.io.InputStream>()\n',
    ),
    (
        '                    val socket = TlsContexts.pinnedClientContext(credentials.certificateSha256)\n',
        '                    if (freshOfferExpiry <= System.currentTimeMillis() / 1000L) {\n'
        '                        throw IllegalStateException("QR-код телевизора истёк перед подключением. Отсканируйте новый QR-код и продолжите очередь.")\n'
        '                    }\n'
        '                    val socket = TlsContexts.pinnedClientContext(credentials.certificateSha256)\n',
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
print("UFB fresh QR gate: queue-save failures preserve QR authorization; matching unexpired TV offer checked after preparation and immediately before TLS connection")
