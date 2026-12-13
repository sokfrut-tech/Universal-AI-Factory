from pathlib import Path
import sys

root = Path(sys.argv[1])
target = root / "mobile/src/main/java/ru/ufb/mobile/MainActivity.kt"
source = target.read_text(encoding="utf-8")

replacements = (
    (
        "import java.util.concurrent.Executors\n",
        "import java.util.concurrent.CancellationException\n"
        "import java.util.concurrent.Executors\n"
        "import java.util.concurrent.atomic.AtomicBoolean\n",
    ),
    (
        "    private var freshResumeExpiresAtEpochSeconds: Long = 0L\n",
        "    private var freshResumeExpiresAtEpochSeconds: Long = 0L\n"
        "    private val sendCancellationRequested = AtomicBoolean(false)\n"
        "    private val sendInProgress = AtomicBoolean(false)\n"
        "    @Volatile private var activeSendSocket: SSLSocket? = null\n"
        "    private lateinit var pauseButton: Button\n",
    ),
    (
        "        val shareButton = Button(this).apply {\n",
        "        pauseButton = Button(this).apply {\n"
        "            text = \"Приостановить и сохранить очередь\"\n"
        "            isEnabled = false\n"
        "            setOnClickListener { pauseActiveTransfer() }\n"
        "        }\n"
        "        val shareButton = Button(this).apply {\n",
    ),
    (
        "        root.addView(sendButton)\n",
        "        root.addView(sendButton)\n"
        "        root.addView(pauseButton)\n",
    ),
    (
        "    private fun sendFilesToPeer(peer: UfbNsdDiscovery.Peer, uris: List<Uri>, persistQueue: Boolean = true) {\n",
        "    private fun pauseActiveTransfer() {\n"
        "        if (!sendInProgress.get() || !sendCancellationRequested.compareAndSet(false, true)) return\n"
        "        runCatching { activeSendSocket?.close() }\n"
        "        pauseButton.isEnabled = false\n"
        "        status.text = \"Останавливаю передачу. Очередь останется сохранённой на телефоне.\"\n"
        "    }\n"
        "\n"
        "    private fun sendFilesToPeer(peer: UfbNsdDiscovery.Peer, uris: List<Uri>, persistQueue: Boolean = true) {\n",
    ),
    (
        "        val deviceId = peer.deviceId ?: run {\n"
        "            status.text = \"Приёмник не передал идентификатор устройства.\"\n"
        "            return\n"
        "        }\n"
        "        val nowSeconds = System.currentTimeMillis() / 1000L\n",
        "        val deviceId = peer.deviceId ?: run {\n"
        "            status.text = \"Приёмник не передал идентификатор устройства.\"\n"
        "            return\n"
        "        "        }\n"
        "        if (sendInProgress.get()) {\n"
        "            status.text = \"Предыдущая передача ещё останавливается. Повторите после её завершения.\"\n"
        "            return\n"
        }\n"
        "        val nowSeconds = System.currentTimeMillis() / 1000L\n",
    ),
    (
        "        status.text = \"Подготавливаю ${uris.size} файл(ов) для защищённой передачи…\"\n",
        "        sendCancellationRequested.set(false)\n"
        "        sendInProgress.set(true)\n"
        "        pauseButton.isEnabled = true\n"
        "        status.text = \"Подготавливаю ${uris.size} файл(ов) для защищённой передачи…\"\n",
    ),
    (
        "                val paired = pairingVault.load(deviceId)\n",
        "                if (sendCancellationRequested.get()) throw CancellationException(\"Передача приостановлена пользователем\")\n"
        "                val paired = pairingVault.load(deviceId)\n",
    ),
    (
        "                    val (size, digest) = digestUri(uri)\n",
        "                    val (size, digest) = digestUri(uri) { sendCancellationRequested.get() }\n",
    ),
    (
        "                val streams = mutableListOf<java.io.InputStream>()\n",
        "                if (sendCancellationRequested.get()) throw CancellationException(\"Передача приостановлена пользователем\")\n"
        "                val streams = mutableListOf<java.io.InputStream>()\n",
    ),
    (
        "                    socket.use { client ->\n",
        "                    activeSendSocket = socket\n"
        "                    try {\n"
        "                        socket.use { client ->\n"
        "                            if (sendCancellationRequested.get()) throw CancellationException(\"Передача приостановлена пользователем\")\n",
    ),
    (
        "                    }\n"
        "                } finally {\n"
        "                    streams.forEach { runCatching { it.close() } }\n",
        "                        }\n"
        "                    } finally {\n"
        "                        activeSendSocket = null\n"
        "                    }\n"
        "                    sendInProgress.set(false)\n"
        "                    runOnUiThread { pauseButton.isEnabled = false }\n"
        "                } finally {\n"
        "                    activeSendSocket = null\n"
        "                    streams.forEach { runCatching { it.close() } }\n",
    ),
    (
        "            } catch (error: Exception) {\n"
        "                runOnUiThread { status.text = \"Передача не завершена: ${error.message ?: error.javaClass.simpleName}\" }\n"
        "            }\n",
        "            } catch (error: Exception) {\n"
        "                val wasPaused = sendCancellationRequested.get()\n"
        "                sendInProgress.set(false)\n"
        "                activeSendSocket = null\n"
        "                runOnUiThread {\n"
        "                    pauseButton.isEnabled = false\n"
        "                    renderSavedQueue()\n"
        "                    status.text = if (wasPaused) {\n"
        "                        \"Передача приостановлена. Очередь и подтверждённый прогресс сохранены. Отсканируйте новый QR телевизора и продолжите очередь.\"\n"
        "                    } else {\n"
        "                        \"Передача не завершена: ${error.message ?: error.javaClass.simpleName}\"\n"
        "                    }\n"
        "                }\n"
        "            }\n",
    ),
    (
        "    private fun digestUri(uri: Uri): Pair<Long, String> {\n",
        "    private fun digestUri(uri: Uri, shouldCancel: () -> Boolean = { false }): Pair<Long, String> {\n",
    ),
    (
        "            while (true) {\n"
        "                val count = stream.read(buffer)\n",
        "            while (true) {\n"
        "                if (shouldCancel()) throw CancellationException(\"Подготовка передачи приостановлена пользователем\")\n"
        "                val count = stream.read(buffer)\n",
    ),
)

for old, new in replacements:
    count = source.count(old)
    if count != 1:
        raise SystemExit(f"{target}: expected exactly one anchor, found {count}: {old[:140]!r}")
    source = source.replace(old, new, 1)

target.write_text(source, encoding="utf-8")
print("UFB pause control: active TLS is closed on request; queue and receiver checkpoint remain for QR-gated resume")
