from pathlib import Path
import sys

root = Path(sys.argv[1])
target = root / "mobile/src/main/java/ru/ufb/mobile/MainActivity.kt"
source = target.read_text(encoding="utf-8")


def replace_once(old: str, new: str, label: str) -> None:
    global source
    count = source.count(old)
    if count != 1:
        raise SystemExit(f"{target}: {label}: expected exactly one anchor, found {count}")
    source = source.replace(old, new, 1)


replace_once(
    "import java.util.concurrent.Executors\\n",
    "import java.util.concurrent.CancellationException\\n"
    "import java.util.concurrent.Executors\\n"
    "import java.util.concurrent.atomic.AtomicBoolean\\n",
    "concurrency imports",
)

replace_once(
    "    private var freshResumeExpiresAtEpochSeconds: Long = 0L\\n",
    "    private var freshResumeExpiresAtEpochSeconds: Long = 0L\\n"
    "    private val sendCancellationRequested = AtomicBoolean(false)\\n"
    "    private val sendInProgress = AtomicBoolean(false)\\n"
    "    @Volatile private var activeSendSocket: SSLSocket? = null\\n"
    "    private lateinit var pauseButton: Button\\n",
    "sender pause state",
)

replace_once(
    "        val shareButton = Button(this).apply {\\n",
    """        pauseButton = Button(this).apply {
            text = "Приостановить и сохранить очередь"
            isEnabled = false
            setOnClickListener { pauseActiveTransfer() }
        }
        val shareButton = Button(this).apply {
""",
    "pause button UI",
)

replace_once(
    "        root.addView(sendButton)\\n",
    "        root.addView(sendButton)\\n        root.addView(pauseButton)\\n",
    "pause button layout",
)

replace_once(
    "    private fun sendFilesToPeer(peer: UfbNsdDiscovery.Peer, uris: List<Uri>, persistQueue: Boolean = true) {\\n",
    """    private fun pauseActiveTransfer() {
        if (!sendInProgress.get() || !sendCancellationRequested.compareAndSet(false, true)) return
        runCatching { activeSendSocket?.close() }
        pauseButton.isEnabled = false
        status.text = "Останавливаю передачу. Очередь останется сохранённой на телефоне."
    }

    private fun sendFilesToPeer(peer: UfbNsdDiscovery.Peer, uris: List<Uri>, persistQueue: Boolean = true) {
""",
    "pause handler",
)

replace_once(
    """        val deviceId = peer.deviceId ?: run {
            status.text = "Приёмник не передал идентификатор устройства."
            return
        }
        val nowSeconds = System.currentTimeMillis() / 1000L
""",
    """        val deviceId = peer.deviceId ?: run {
            status.text = "Приёмник не передал идентификатор устройства."
            return
        }
        if (sendInProgress.get()) {
            status.text = "Предыдущая передача ещё останавливается. Повторите после её завершения."
            return
        }
        val nowSeconds = System.currentTimeMillis() / 1000L
""",
    "single active sender guard",
)

replace_once(
    """        freshResumeDeviceId = null
        freshResumeExpiresAtEpochSeconds = 0L
        status.text = "Подготавливаю ${uris.size} файл(ов) для защищённой передачи…"
""",
    """        freshResumeDeviceId = null
        freshResumeExpiresAtEpochSeconds = 0L
        sendCancellationRequested.set(false)
        sendInProgress.set(true)
        pauseButton.isEnabled = true
        status.text = "Подготавливаю ${uris.size} файл(ов) для защищённой передачи…"
""",
    "start sender state",
)

replace_once(
    "                val paired = pairingVault.load(deviceId)\\n",
    """                if (sendCancellationRequested.get()) throw CancellationException("Передача приостановлена пользователем")
                val paired = pairingVault.load(deviceId)
""",
    "cancel before loading credentials",
)

replace_once(
    "                    val (size, digest) = digestUri(uri)\\n",
    "                    val (size, digest) = digestUri(uri) { sendCancellationRequested.get() }\\n",
    "cancellable source hashing",
)

replace_once(
    "                val streams = mutableListOf<java.io.InputStream>()\\n",
    """                if (sendCancellationRequested.get()) throw CancellationException("Передача приостановлена пользователем")
                val streams = mutableListOf<java.io.InputStream>()
""",
    "cancel before opening source streams",
)

replace_once(
    "                    socket.use { client ->\\n",
    """                    activeSendSocket = socket
                    socket.use { client ->
                        if (sendCancellationRequested.get()) throw CancellationException("Передача приостановлена пользователем")
""",
    "active TLS socket tracking",
)

replace_once(
    """                } finally {
                    streams.forEach { runCatching { it.close() } }
                }
                val clearResult = runCatching { clearSendQueue() }
""",
    """                } finally {
                    activeSendSocket = null
                    streams.forEach { runCatching { it.close() } }
                }
                val clearResult = runCatching { clearSendQueue() }
                sendInProgress.set(false)
                runOnUiThread { pauseButton.isEnabled = false }
""",
    "socket cleanup and successful completion",
)

replace_once(
    """            } catch (error: Exception) {
                runOnUiThread { status.text = "Передача не завершена: ${error.message ?: error.javaClass.simpleName}" }
            }
""",
    """            } catch (error: Exception) {
                val wasPaused = sendCancellationRequested.get()
                activeSendSocket = null
                sendInProgress.set(false)
                runOnUiThread {
                    pauseButton.isEnabled = false
                    renderSavedQueue()
                    status.text = if (wasPaused) {
                        "Передача приостановлена. Очередь и подтверждённый прогресс сохранены. Отсканируйте новый QR телевизора и продолжите очередь."
                    } else {
                        "Передача не завершена: ${error.message ?: error.javaClass.simpleName}"
                    }
                }
            }
""",
    "pause/error completion handling",
)

replace_once(
    "    private fun digestUri(uri: Uri): Pair<Long, String> {\\n",
    "    private fun digestUri(uri: Uri, shouldCancel: () -> Boolean = { false }): Pair<Long, String> {\\n",
    "cancellable digest signature",
)

replace_once(
    """            while (true) {
                val count = stream.read(buffer)
""",
    """            while (true) {
                if (shouldCancel()) throw CancellationException("Подготовка передачи приостановлена пользователем")
                val count = stream.read(buffer)
""",
    "cancellable digest loop",
)

target.write_text(source, encoding="utf-8")
print("UFB pause control: active TLS is closed on request; sender queue and receiver checkpoint remain for QR-gated resume")
