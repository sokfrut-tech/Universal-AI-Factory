from pathlib import Path
import sys

root = Path(sys.argv[1])
target = root / "tv/src/main/java/ru/ufb/tv/network/LocalSendHttpsReceiver.kt"
activity = root / "tv/src/main/java/ru/ufb/tv/TvMainActivity.kt"
target.parent.mkdir(parents=True, exist_ok=True)

kotlin_source = r'''package ru.ufb.tv.network

import android.content.Context
import android.net.wifi.WifiManager
import android.os.Build
import android.os.SystemClock
import android.util.Log
import org.json.JSONObject
import ru.ufb.tv.security.AndroidTlsIdentity
import java.io.ByteArrayOutputStream
import java.io.Closeable
import java.io.File
import java.io.FileOutputStream
import java.io.InputStream
import java.net.BindException
import java.net.DatagramPacket
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.MulticastSocket
import java.net.Socket
import java.net.SocketTimeoutException
import java.net.URI
import java.net.URLDecoder
import java.nio.charset.StandardCharsets
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.ThreadPoolExecutor
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import javax.net.ssl.SSLServerSocket
import javax.net.ssl.SSLSocket

/**
 * Optional LocalSend v2 HTTPS upload receiver.
 *
 * The UFB pinned-TLS listener remains separate and unchanged. This compatibility listener never
 * opens plain HTTP, never exposes LocalSend's reverse/browser download API, and publishes only
 * files that have passed the declared size and optional SHA-256 checks.
 */
class LocalSendHttpsReceiver(
    context: Context,
    private val storageDirectory: File,
    private val onReady: (String, Int, String, String, Boolean) -> Unit,
    private val onState: (String) -> Unit,
    private val onFileComplete: (File) -> String,
) : Closeable {
    private val appContext = context.applicationContext
    private val stopping = AtomicBoolean(false)
    private val random = SecureRandom()
    private val executor = ThreadPoolExecutor(
        MAX_CONNECTIONS,
        MAX_CONNECTIONS,
        0L,
        TimeUnit.MILLISECONDS,
        ArrayBlockingQueue<Runnable>(MAX_QUEUED_CONNECTIONS),
    )
    private val activeSockets = ConcurrentHashMap.newKeySet<SSLSocket>()
    private val pinAttempts = ConcurrentHashMap<String, AtomicInteger>()
    private val sessionLock = Any()
    private val publishLock = Any()

    @Volatile private var listener: SSLServerSocket? = null
    @Volatile private var multicastSocket: MulticastSocket? = null
    @Volatile private var multicastLock: WifiManager.MulticastLock? = null
    @Volatile private var announcementThread: Thread? = null
    @Volatile private var activeSession: ReceiveSession? = null
    @Volatile private var activePin: String = ""
    @Volatile private var fingerprint: String = ""
    @Volatile private var listenPort: Int = 0
    @Volatile private var expiresAtElapsed: Long = 0L

    private data class HttpRequest(
        val method: String,
        val target: String,
        val headers: Map<String, String>,
        val contentLength: Long,
        val input: InputStream,
    )

    private data class UploadFile(
        val id: String,
        val fileName: String,
        val size: Long,
        val sha256: String?,
        val token: String,
        val started: AtomicBoolean = AtomicBoolean(false),
        val completed: AtomicBoolean = AtomicBoolean(false),
        @Volatile var temporaryFile: File? = null,
    )

    private data class ReceiveSession(
        val id: String,
        val remoteAddress: String,
        val directory: File,
        val files: Map<String, UploadFile>,
        val expiresAtElapsed: Long,
        val cancelled: AtomicBoolean = AtomicBoolean(false),
    )

    private class ProtocolFailure(val status: Int, message: String) : Exception(message)

    /**
     * Runs until Stop is pressed or the 15-minute receive window expires.
     * The LocalSend server is HTTPS-only and uses the same persisted Android TLS identity as UFB.
     */
    fun serve() {
        var listening: SSLServerSocket? = null
        try {
            val identity = AndroidTlsIdentity().loadOrCreate()
            if (stopping.get()) return
            fingerprint = identity.certificateSha256
            val created = identity.serverSslContext.serverSocketFactory.createServerSocket() as SSLServerSocket
            val enabledProtocols = listOf("TLSv1.3", "TLSv1.2").filter { it in created.supportedProtocols }
            if (enabledProtocols.isNotEmpty()) {
                created.enabledProtocols = enabledProtocols.toTypedArray()
            }
            created.reuseAddress = true
            try {
                created.bind(InetSocketAddress(DEFAULT_TCP_PORT), MAX_CONNECTIONS)
            } catch (_: BindException) {
                // LocalSend allows a configurable port. Announce the selected ephemeral port.
                created.bind(InetSocketAddress(0), MAX_CONNECTIONS)
            }
            created.soTimeout = ACCEPT_TIMEOUT_MS
            listening = created
            listener = created
            listenPort = created.localPort
            activePin = newPin()
            expiresAtElapsed = SystemClock.elapsedRealtime() + SERVER_WINDOW_MS
            storageDirectory.mkdirs()
            require(storageDirectory.isDirectory && storageDirectory.canWrite()) {
                "Каталог приёма LocalSend недоступен для записи"
            }
            cleanupStaleStaging()

            val discoveryReady = startMulticast(created.localPort)
            onReady(
                localIpv4Address(),
                created.localPort,
                activePin,
                identity.certificateSha256,
                discoveryReady,
            )
            onState(
                if (discoveryReady) {
                    "LocalSend: защищённый приёмник и обнаружение в локальной сети активны."
                } else {
                    "LocalSend: HTTPS приёмник активен; обнаружение UDP недоступно, проверьте Wi-Fi multicast."
                },
            )

            while (!stopping.get() && SystemClock.elapsedRealtime() < expiresAtElapsed) {
                val peer = try {
                    created.accept() as? SSLSocket ?: continue
                } catch (_: SocketTimeoutException) {
                    continue
                } catch (error: java.net.SocketException) {
                    if (stopping.get()) break else throw error
                }

                if (executor.activeCount >= MAX_CONNECTIONS &&
                    executor.queue.remainingCapacity() == 0
                ) {
                    runCatching { peer.close() }
                    continue
                }
                activeSockets.add(peer)
                try {
                    executor.execute {
                        try {
                            handleConnection(peer)
                        } finally {
                            activeSockets.remove(peer)
                            runCatching { peer.close() }
                        }
                    }
                } catch (_: java.util.concurrent.RejectedExecutionException) {
                    activeSockets.remove(peer)
                    runCatching { peer.close() }
                }
            }
            if (!stopping.get()) onState("LocalSend: время приёма истекло. Запустите режим заново.")
        } catch (error: Exception) {
            Log.w(
                "LocalSendHttpsReceiver",
                "Server failed: " + (error.message ?: error.javaClass.simpleName),
                error,
            )
            if (!stopping.get()) {
                onState("LocalSend: ошибка запуска или приёма: " +
                    (error.message ?: error.javaClass.simpleName))
            }
        } finally {
            runCatching { listening?.close() }
            listener = null
            closeDiscovery()
            activeSession?.let { cancelSession(it) }
            activeSession = null
            executor.shutdownNow()
        }
    }

    private fun handleConnection(peer: SSLSocket) {
        var handshakeComplete = false
        try {
            peer.soTimeout = SOCKET_TIMEOUT_MS
            peer.startHandshake()
            handshakeComplete = true
            val request = readRequest(peer)
            val uri = runCatching { URI(request.target) }
                .getOrElse { throw ProtocolFailure(400, "Invalid request target") }
            val path = uri.rawPath ?: "/"
            val query = parseQuery(uri.rawQuery.orEmpty())
            when (path) {
                "/api/localsend/v2/info" -> {
                    if (request.method != "GET") throw ProtocolFailure(405, "Method not allowed")
                    respond(peer, 200, localInfo().toString())
                }
                "/api/localsend/v2/register" -> {
                    if (request.method != "POST") throw ProtocolFailure(405, "Method not allowed")
                    readJsonBody(request, peer)
                    respond(peer, 200, localInfo().toString())
                }
                "/api/localsend/v2/prepare-upload" -> {
                    if (request.method != "POST") throw ProtocolFailure(405, "Method not allowed")
                    prepareUpload(request, peer, query)
                }
                "/api/localsend/v2/upload" -> {
                    if (request.method != "POST") throw ProtocolFailure(405, "Method not allowed")
                    uploadFile(request, peer, query)
                }
                "/api/localsend/v2/cancel" -> {
                    if (request.method != "POST") throw ProtocolFailure(405, "Method not allowed")
                    cancelUpload(peer, query)
                }
                else -> throw ProtocolFailure(404, "Not found")
            }
        } catch (failure: ProtocolFailure) {
            if (handshakeComplete) {
                runCatching { respond(peer, failure.status, "") }
            }
        } catch (error: Exception) {
            if (!stopping.get()) {
                Log.w(
                    "LocalSendHttpsReceiver",
                    "Request rejected: " + (error.message ?: error.javaClass.simpleName),
                    error,
                )
                onState("LocalSend: запрос отклонён: " +
                    (error.message ?: error.javaClass.simpleName))
            }
            if (handshakeComplete) {
                runCatching { respond(peer, 500, "") }
            }
        }
    }

    private fun readRequest(peer: SSLSocket): HttpRequest {
        val input = peer.inputStream
        val requestLine = readAsciiLine(input) ?: throw ProtocolFailure(400, "Missing request line")
        if (requestLine.length > MAX_REQUEST_LINE_BYTES) throw ProtocolFailure(400, "Request line too long")
        val parts = requestLine.split(' ', limit = 3)
        if (parts.size != 3 || !parts[2].startsWith("HTTP/1.")) {
            throw ProtocolFailure(400, "Malformed request line")
        }
        val headers = linkedMapOf<String, String>()
        var headerBytes = requestLine.length
        while (true) {
            val line = readAsciiLine(input) ?: throw ProtocolFailure(400, "Incomplete headers")
            headerBytes += line.length + 2
            if (headerBytes > MAX_HEADER_BYTES) throw ProtocolFailure(431, "Headers too large")
            if (line.isEmpty()) break
            val separator = line.indexOf(':')
            if (separator <= 0) throw ProtocolFailure(400, "Malformed header")
            val name = line.substring(0, separator).trim().lowercase()
            val value = line.substring(separator + 1).trim()
            if (name.isBlank()) {
                throw ProtocolFailure(400, "Duplicate or empty header")
            }
            val existing = headers[name]
            if (existing != null) {
                if (name == "content-length" || name == "transfer-encoding" || name == "host" || name == "expect") {
                    throw ProtocolFailure(400, "Duplicate or empty header")
                }
                headers[name] = "$existing, $value"
            } else {
                headers[name] = value
            }
        }
        if (headers.containsKey("transfer-encoding")) {
            throw ProtocolFailure(400, "Transfer-Encoding is not supported")
        }
        val contentLength = if (headers.containsKey("content-length")) {
            headers["content-length"]?.toLongOrNull()
                ?: throw ProtocolFailure(400, "Invalid Content-Length")
        } else 0L
        if (contentLength < 0L) throw ProtocolFailure(400, "Negative Content-Length")
        return HttpRequest(parts[0].uppercase(), parts[1], headers, contentLength, input)
    }

    private fun readAsciiLine(input: InputStream): String? {
        val bytes = ByteArrayOutputStream()
        while (true) {
            val value = input.read()
            if (value < 0) {
                if (bytes.size() == 0) return null
                throw ProtocolFailure(400, "Unexpected end of HTTP line")
            }
            if (value == 10) break
            if (bytes.size() >= MAX_HEADER_BYTES) throw ProtocolFailure(431, "HTTP line too long")
            if (value != 13) bytes.write(value)
        }
        return bytes.toString(StandardCharsets.US_ASCII.name())
    }

    private fun readJsonBody(request: HttpRequest, peer: SSLSocket): JSONObject {
        if (request.contentLength <= 0L) {
            throw ProtocolFailure(400, "Empty JSON body")
        }
        if (request.contentLength > MAX_JSON_BYTES.toLong()) {
            throw ProtocolFailure(413, "Invalid JSON body length")
        }
        if (request.headers["expect"]?.equals("100-continue", ignoreCase = true) == true) {
            peer.outputStream.write("HTTP/1.1 100 Continue\r\n\r\n".toByteArray(StandardCharsets.US_ASCII))
            peer.outputStream.flush()
        }
        val bytes = readExact(request.input, request.contentLength.toInt())
        return runCatching { JSONObject(String(bytes, StandardCharsets.UTF_8)) }
            .getOrElse { throw ProtocolFailure(400, "Invalid JSON body") }
    }

    private fun readExact(input: InputStream, expected: Int): ByteArray {
        val result = ByteArray(expected)
        var offset = 0
        while (offset < expected) {
            val count = input.read(result, offset, expected - offset)
            if (count < 0) throw ProtocolFailure(400, "Truncated request body")
            if (count == 0) continue
            offset += count
        }
        return result
    }

    private fun prepareUpload(
        request: HttpRequest,
        peer: SSLSocket,
        query: Map<String, String>,
    ) {
        val remote = addressKey(peer)
        val pin = query["pin"].orEmpty()
        val pinStatus = validatePin(remote, pin)
        if (pinStatus != 0) throw ProtocolFailure(pinStatus, "PIN required or invalid")

        val body = readJsonBody(request, peer)
        val info = body.optJSONObject("info") ?: throw ProtocolFailure(400, "Missing sender info")
        val senderVersion = info.optString("version", "")
        if (!senderVersion.startsWith("2.") || info.optString("protocol", "") != "https") {
            throw ProtocolFailure(400, "Only LocalSend v2 HTTPS senders are accepted")
        }
        val fileMap = body.optJSONObject("files") ?: throw ProtocolFailure(400, "Missing files")
        val keys = mutableListOf<String>()
        val iterator = fileMap.keys()
        while (iterator.hasNext()) keys += iterator.next()
        if (keys.isEmpty()) {
            respond(peer, 204, "")
            return
        }
        if (keys.size > MAX_FILES_PER_SESSION) {
            throw ProtocolFailure(400, "File count outside allowed range")
        }

        val fileRecords = linkedMapOf<String, UploadFile>()
        var totalBytes = 0L
        for (fileId in keys) {
            if (!FILE_ID_PATTERN.matches(fileId)) throw ProtocolFailure(400, "Invalid file ID")
            val item = fileMap.optJSONObject(fileId) ?: throw ProtocolFailure(400, "Invalid file metadata")
            if (item.optString("id", "") != fileId) throw ProtocolFailure(400, "File ID mismatch")
            val fileName = validateFileName(item.optString("fileName", ""))
            val size = try { item.getLong("size") } catch (_: Exception) {
                throw ProtocolFailure(400, "Invalid file size")
            }
            if (size < 0L || size > MAX_FILE_BYTES) throw ProtocolFailure(413, "File exceeds size limit")
            totalBytes = try { Math.addExact(totalBytes, size) } catch (_: ArithmeticException) {
                throw ProtocolFailure(413, "Batch size overflow")
            }
            if (totalBytes > MAX_BATCH_BYTES) throw ProtocolFailure(413, "Batch exceeds size limit")
            val suppliedHash = if (item.isNull("sha256")) "" else item.optString("sha256", "").trim()
            val hash = if (suppliedHash.isEmpty()) null else suppliedHash.lowercase()
            if (hash != null && !SHA256_PATTERN.matches(hash)) {
                throw ProtocolFailure(400, "Invalid SHA-256 field")
            }
            fileRecords[fileId] = UploadFile(
                id = fileId,
                fileName = fileName,
                size = size,
                sha256 = hash,
                token = randomHex(TOKEN_BYTES),
            )
        }

        val free = storageDirectory.usableSpace
        if (free > 0L && totalBytes > free - STORAGE_RESERVE_BYTES) {
            throw ProtocolFailure(413, "Insufficient receiver storage")
        }

        val sessionId = randomHex(SESSION_ID_BYTES)
        val directory = File(storageDirectory, "session-" + sessionId)
        if (!directory.mkdirs() && !directory.isDirectory) {
            throw ProtocolFailure(500, "Cannot create staging directory")
        }
        val created = ReceiveSession(
            id = sessionId,
            remoteAddress = remote,
            directory = directory,
            files = fileRecords,
            expiresAtElapsed = minOf(
                SystemClock.elapsedRealtime() + SESSION_WINDOW_MS,
                expiresAtElapsed,
            ),
        )
        synchronized(sessionLock) {
            val old = activeSession
            if (old != null && old.expiresAtElapsed > SystemClock.elapsedRealtime() &&
                !old.files.values.all { it.completed.get() }
            ) {
                directory.deleteRecursively()
                throw ProtocolFailure(409, "Another LocalSend session is active")
            }
            if (old != null) cancelSession(old)
            activeSession = created
        }

        val responseFiles = JSONObject()
        fileRecords.forEach { (id, file) -> responseFiles.put(id, file.token) }
        val response = JSONObject()
            .put("sessionId", sessionId)
            .put("files", responseFiles)
        respond(peer, 200, response.toString())
        onState("LocalSend: принята подготовка пакета из " + fileRecords.size + " файла(ов).")
    }

    private fun uploadFile(
        request: HttpRequest,
        peer: SSLSocket,
        query: Map<String, String>,
    ) {
        val sessionId = query["sessionId"].orEmpty()
        val fileId = query["fileId"].orEmpty()
        val token = query["token"].orEmpty()
        if (sessionId.isBlank() || fileId.isBlank() || token.isBlank()) {
            throw ProtocolFailure(400, "Missing upload parameters")
        }
        val current = activeSession ?: throw ProtocolFailure(409, "No active session")
        if (current.expiresAtElapsed <= SystemClock.elapsedRealtime() ||
            current.cancelled.get() || current.id != sessionId
        ) throw ProtocolFailure(409, "Session expired or cancelled")
        if (current.remoteAddress != addressKey(peer)) throw ProtocolFailure(403, "IP address mismatch")
        val file = current.files[fileId] ?: throw ProtocolFailure(403, "Unknown file token")
        if (!constantTimeEquals(file.token, token)) throw ProtocolFailure(403, "Invalid file token")
        if (file.completed.get() || !file.started.compareAndSet(false, true)) {
            throw ProtocolFailure(409, "File upload already started or completed")
        }
        if (request.contentLength != file.size || request.contentLength > MAX_FILE_BYTES) {
            file.started.set(false)
            throw ProtocolFailure(400, "Content-Length does not match the prepared file")
        }
        if (request.headers["expect"]?.equals("100-continue", ignoreCase = true) == true) {
            peer.outputStream.write("HTTP/1.1 100 Continue\r\n\r\n".toByteArray(StandardCharsets.US_ASCII))
            peer.outputStream.flush()
        }

        val temporary = File(current.directory, randomHex(TOKEN_BYTES) + ".part")
        file.temporaryFile = temporary
        try {
            val digest = MessageDigest.getInstance("SHA-256")
            FileOutputStream(temporary).use { output ->
                val buffer = ByteArray(TRANSFER_BUFFER_BYTES)
                var remaining = file.size
                while (remaining > 0L) {
                    if (current.cancelled.get() || stopping.get() ||
                        current.expiresAtElapsed <= SystemClock.elapsedRealtime()
                    ) {
                        throw ProtocolFailure(409, "Session cancelled or expired")
                    }
                    val wanted = minOf(buffer.size.toLong(), remaining).toInt()
                    val count = request.input.read(buffer, 0, wanted)
                    if (count < 0) throw ProtocolFailure(400, "Truncated file body")
                    if (count == 0) continue
                    digest.update(buffer, 0, count)
                    output.write(buffer, 0, count)
                    remaining -= count.toLong()
                }
                output.fd.sync()
            }

            val actualHash = toHex(digest.digest())
            if (file.sha256 != null && !constantTimeEquals(file.sha256, actualHash)) {
                temporary.delete()
                file.temporaryFile = null
                file.started.set(false)
                throw ProtocolFailure(422, "SHA-256 mismatch")
            }

            val result = synchronized(publishLock) {
                val finalFile = uniqueStagingFile(current.directory, file.fileName)
                if (!temporary.renameTo(finalFile)) {
                    throw ProtocolFailure(500, "Cannot finalize verified staging file")
                }
                file.temporaryFile = null
                val published = runCatching { onFileComplete(finalFile) }
                    .getOrElse { "Файл проверен, но не опубликован: " + finalFile.absolutePath }
                if (published.startsWith("Downloads/")) runCatching { finalFile.delete() }
                published
            }
            // Mark the file complete only after Downloads publication has returned. LocalSend
            // permits parallel uploads; otherwise another finishing thread could delete the
            // staging directory while this file is still being published.
            file.completed.set(true)
            onState("LocalSend: " + result)

            val finishedSession = synchronized(sessionLock) {
                if (activeSession === current && current.files.values.all { it.completed.get() }) {
                    activeSession = null
                    true
                } else {
                    false
                }
            }
            if (finishedSession) {
                runCatching { current.directory.delete() }
                onState("LocalSend: пакет полностью принят; SHA-256 проверен для файлов с контрольной суммой.")
            }
            respond(peer, 200, "")
        } catch (failure: ProtocolFailure) {
            runCatching { temporary.delete() }
            file.temporaryFile = null
            if (!file.completed.get()) file.started.set(false)
            throw failure
        } catch (error: Exception) {
            runCatching { temporary.delete() }
            file.temporaryFile = null
            if (!file.completed.get()) file.started.set(false)
            throw ProtocolFailure(500, error.message ?: "Upload failed")
        }
    }

    private fun cancelUpload(peer: SSLSocket, query: Map<String, String>) {
        val sessionId = query["sessionId"].orEmpty()
        if (sessionId.isBlank()) throw ProtocolFailure(400, "Missing session ID")
        val current = activeSession ?: throw ProtocolFailure(409, "No active session")
        if (current.id != sessionId) throw ProtocolFailure(403, "Unknown session")
        if (current.remoteAddress != addressKey(peer)) throw ProtocolFailure(403, "IP address mismatch")
        cancelSession(current)
        synchronized(sessionLock) {
            if (activeSession === current) activeSession = null
        }
        respond(peer, 200, "")
        onState("LocalSend: отправитель отменил незавершённый пакет.")
    }

    private fun cancelSession(session: ReceiveSession) {
        session.cancelled.set(true)
        session.files.values.forEach { record ->
            record.temporaryFile?.let { runCatching { it.delete() } }
        }
        // Keep already verified files if MediaStore publication failed; remove only partial chunks.
        session.directory.listFiles()?.filter { it.isFile && it.name.endsWith(".part") }
            ?.forEach { runCatching { it.delete() } }
        runCatching { session.directory.delete() }
    }

    private fun cleanupStaleStaging() {
        storageDirectory.listFiles()?.forEach { entry ->
            if (entry.isDirectory && entry.name.startsWith("session-")) {
                entry.listFiles()?.filter { it.isFile && it.name.endsWith(".part") }
                    ?.forEach { runCatching { it.delete() } }
                if (entry.listFiles()?.isEmpty() == true) {
                    runCatching { entry.delete() }
                }
            }
        }
    }

    private fun validatePin(remote: String, supplied: String): Int {
        if (!pinAttempts.containsKey(remote) && pinAttempts.size >= MAX_TRACKED_PIN_IPS) return 429
        val attempts = pinAttempts.computeIfAbsent(remote) { AtomicInteger(0) }
        if (attempts.get() >= MAX_PIN_ATTEMPTS) return 429
        if (SystemClock.elapsedRealtime() >= expiresAtElapsed ||
            !constantTimeEquals(activePin, supplied)
        ) {
            val updated = attempts.incrementAndGet()
            return if (updated >= MAX_PIN_ATTEMPTS) 429 else 401
        }
        pinAttempts.remove(remote)
        return 0
    }

    private fun validateFileName(value: String): String {
        if (value.isBlank() || value.length > MAX_FILE_NAME_CHARS ||
            value == "." || value == ".." ||
            value.contains('/') || value.contains('\\') || value.contains(':') ||
            value.any { Character.isISOControl(it) }
        ) throw ProtocolFailure(400, "Unsafe file name")
        return value
    }

    private fun uniqueStagingFile(directory: File, requested: String): File {
        var candidate = File(directory, requested)
        if (!candidate.exists()) return candidate
        val dot = requested.lastIndexOf('.')
        val base = if (dot > 0) requested.substring(0, dot) else requested
        val extension = if (dot > 0) requested.substring(dot) else ""
        var suffix = 1
        while (suffix < 10_000) {
            candidate = File(directory, base + " (" + suffix + ")" + extension)
            if (!candidate.exists()) return candidate
            suffix++
        }
        throw ProtocolFailure(500, "Unable to choose a unique staging name")
    }

    private fun localInfo(): JSONObject = JSONObject()
        .put("alias", DEVICE_ALIAS)
        .put("version", "2.2")
        .put("deviceModel", "Android TV " + Build.MODEL)
        .put("deviceType", "server")
        .put("fingerprint", fingerprint)
        .put("port", listenPort)
        .put("protocol", "https")
        .put("download", false)

    private fun startMulticast(port: Int): Boolean {
        return try {
            val wifi = appContext.getSystemService(WifiManager::class.java)
            val lock = checkNotNull(wifi).createMulticastLock("UFB-LocalSend-mDNS").apply {
                setReferenceCounted(false)
            }
            if (!lock.isHeld) lock.acquire()
            multicastLock = lock

            val socket = MulticastSocket(null)
            socket.reuseAddress = true
            try {
                socket.bind(InetSocketAddress(MULTICAST_PORT))
            } catch (_: BindException) {
                socket.bind(InetSocketAddress(0))
            }
            selectMulticastInterface()?.let { iface ->
                runCatching { socket.networkInterface = iface }
            }
            // LocalSend v2.2 uses UDP only for announcements. Peers answer with
            // POST /api/localsend/v2/register to this device over the advertised HTTPS port.
            socket.timeToLive = 1
            multicastSocket = socket

            val announcer = Thread({
                val firstDelays = longArrayOf(100L, 500L, 2_000L)
                for (delay in firstDelays) {
                    if (stopping.get()) return@Thread
                    try { Thread.sleep(delay) } catch (_: InterruptedException) { return@Thread }
                    sendAnnouncement(socket, port)
                }
                while (!stopping.get() && !socket.isClosed) {
                    try { Thread.sleep(ANNOUNCE_INTERVAL_MS) } catch (_: InterruptedException) { return@Thread }
                    sendAnnouncement(socket, port)
                }
            }, "ufb-localsend-announce").apply { isDaemon = true }
            announcementThread = announcer
            announcer.start()
            true
        } catch (error: Exception) {
            closeDiscovery()
            onState("LocalSend UDP discovery unavailable: " +
                (error.message ?: error.javaClass.simpleName) + ". HTTPS listener remains active.")
            false
        }
    }

    private fun sendAnnouncement(socket: MulticastSocket, port: Int) {
        if (socket.isClosed || stopping.get()) return
        val info = localInfo()
            .put("port", port)
            .put("protocol", "https")
            .put("announce", true)
        val bytes = info.toString().toByteArray(StandardCharsets.UTF_8)
        runCatching {
            socket.send(DatagramPacket(
                bytes,
                bytes.size,
                InetAddress.getByName(MULTICAST_GROUP),
                MULTICAST_PORT,
            ))
        }.onFailure {
            if (!stopping.get()) onState("LocalSend: не удалось отправить объявление в локальную сеть.")
        }
    }

    private fun closeDiscovery() {
        runCatching { multicastSocket?.close() }
        multicastSocket = null
        announcementThread?.interrupt()
        announcementThread = null
        val lock = multicastLock
        multicastLock = null
        if (lock?.isHeld == true) runCatching { lock.release() }
    }

    private fun selectMulticastInterface(): java.net.NetworkInterface? {
        return runCatching {
            val interfaces = java.net.NetworkInterface.getNetworkInterfaces() ?: return@runCatching null
            while (interfaces.hasMoreElements()) {
                val network = interfaces.nextElement()
                if (!network.isUp || network.isLoopback || network.isVirtual || !network.supportsMulticast()) continue
                val addresses = network.inetAddresses
                while (addresses.hasMoreElements()) {
                    val address = addresses.nextElement()
                    if (address is java.net.Inet4Address && address.isSiteLocalAddress) {
                        return@runCatching network
                    }
                }
            }
            null
        }.getOrNull()
    }

    private fun parseQuery(raw: String): Map<String, String> {
        if (raw.isBlank()) return emptyMap()
        val result = linkedMapOf<String, String>()
        raw.split('&').forEach { segment ->
            if (segment.isBlank()) return@forEach
            val separator = segment.indexOf('=')
            val rawKey = if (separator >= 0) segment.substring(0, separator) else segment
            val rawValue = if (separator >= 0) segment.substring(separator + 1) else ""
            val key = URLDecoder.decode(rawKey, StandardCharsets.UTF_8.name())
            val value = URLDecoder.decode(rawValue, StandardCharsets.UTF_8.name())
            if (result.containsKey(key)) throw ProtocolFailure(400, "Duplicate query parameter")
            result[key] = value
        }
        return result
    }

    private fun addressKey(socket: Socket): String =
        socket.inetAddress.hostAddress.orEmpty().substringBefore('%')

    private fun localIpv4Address(): String {
        return runCatching {
            val interfaces = java.net.NetworkInterface.getNetworkInterfaces()
            while (interfaces.hasMoreElements()) {
                val network = interfaces.nextElement()
                if (!network.isUp || network.isLoopback) continue
                val addresses = network.inetAddresses
                while (addresses.hasMoreElements()) {
                    val address = addresses.nextElement()
                    if (address is java.net.Inet4Address && address.isSiteLocalAddress) {
                        return@runCatching address.hostAddress ?: "локальная сеть"
                    }
                }
            }
            "локальная сеть"
        }.getOrDefault("локальная сеть")
    }

    private fun validateRequestContentLength(request: HttpRequest, expected: Long) {
        if (request.contentLength != expected) throw ProtocolFailure(400, "Content-Length mismatch")
    }

    private fun respond(peer: SSLSocket, status: Int, body: String) {
        val reason = when (status) {
            200 -> "OK"
            204 -> "No Content"
            400 -> "Bad Request"
            401 -> "Unauthorized"
            403 -> "Forbidden"
            404 -> "Not Found"
            405 -> "Method Not Allowed"
            409 -> "Conflict"
            413 -> "Payload Too Large"
            422 -> "Unprocessable Entity"
            429 -> "Too Many Requests"
            431 -> "Request Header Fields Too Large"
            else -> "Internal Server Error"
        }
        val bytes = body.toByteArray(StandardCharsets.UTF_8)
        val headers = buildString {
            append("HTTP/1.1 ").append(status).append(' ').append(reason).append("\r\n")
            append("Content-Type: application/json; charset=utf-8\r\n")
            if (status != 204) append("Content-Length: ").append(bytes.size).append("\r\n")
            append("Connection: close\r\n")
            append("Cache-Control: no-store\r\n\r\n")
        }
        peer.outputStream.write(headers.toByteArray(StandardCharsets.US_ASCII))
        if (status != 204 && bytes.isNotEmpty()) peer.outputStream.write(bytes)
        peer.outputStream.flush()
    }

    private fun newPin(): String = (100_000 + random.nextInt(900_000)).toString()

    private fun randomHex(byteCount: Int): String {
        val bytes = ByteArray(byteCount)
        random.nextBytes(bytes)
        return toHex(bytes)
    }

    private fun toHex(bytes: ByteArray): String {
        val alphabet = "0123456789abcdef"
        val output = StringBuilder(bytes.size * 2)
        bytes.forEach { value ->
            val number = value.toInt() and 0xff
            output.append(alphabet[number ushr 4])
            output.append(alphabet[number and 0x0f])
        }
        return output.toString()
    }

    private fun constantTimeEquals(expected: String, actual: String): Boolean =
        MessageDigest.isEqual(
            expected.toByteArray(StandardCharsets.UTF_8),
            actual.toByteArray(StandardCharsets.UTF_8),
        )

    override fun close() {
        if (!stopping.compareAndSet(false, true)) return
        runCatching { listener?.close() }
        activeSockets.forEach { runCatching { it.close() } }
        multicastSocket?.close()
        closeDiscovery()
        executor.shutdownNow()
        activeSession?.let { cancelSession(it) }
        activeSession = null
    }

    companion object {
        private const val DEVICE_ALIAS = "UFB Android TV"
        private const val DEFAULT_TCP_PORT = 53317
        private const val MULTICAST_GROUP = "224.0.0.167"
        private const val MULTICAST_PORT = 53317
        private const val MAX_CONNECTIONS = 3
        private const val MAX_QUEUED_CONNECTIONS = 6
        private const val ACCEPT_TIMEOUT_MS = 1_000
        private const val SOCKET_TIMEOUT_MS = 30_000
        private const val SERVER_WINDOW_MS = 15 * 60 * 1000L
        private const val SESSION_WINDOW_MS = 10 * 60 * 1000L
        private const val ANNOUNCE_INTERVAL_MS = 15_000L
        private const val MAX_HEADER_BYTES = 16_384
        private const val MAX_REQUEST_LINE_BYTES = 4_096
        private const val MAX_JSON_BYTES = 2 * 1024 * 1024
        private const val MAX_FILES_PER_SESSION = 16
        private const val MAX_FILE_BYTES = 2L * 1024L * 1024L * 1024L
        private const val MAX_BATCH_BYTES = 4L * 1024L * 1024L * 1024L
        private const val STORAGE_RESERVE_BYTES = 32L * 1024L * 1024L
        private const val TRANSFER_BUFFER_BYTES = 128 * 1024
        private const val MAX_PIN_ATTEMPTS = 5
        private const val MAX_TRACKED_PIN_IPS = 64
        private const val MAX_FILE_NAME_CHARS = 240
        private const val TOKEN_BYTES = 24
        private const val SESSION_ID_BYTES = 18
        private val FILE_ID_PATTERN = Regex("[A-Za-z0-9._-]{1,128}")
        private val SHA256_PATTERN = Regex("[a-fA-F0-9]{64}")
    }
}
'''

activity_source = activity.read_text(encoding="utf-8")
if target.exists():
    raise SystemExit(f"{target}: LocalSend receiver source already exists; refusing to overwrite")

def replace_once(source: str, old: str, new: str, label: str) -> str:
    count = source.count(old)
    if count != 1:
        raise SystemExit(f"{activity}: {label}: expected exactly one anchor, found {count}")
    return source.replace(old, new, 1)

activity_source = replace_once(
    activity_source,
    "import ru.ufb.tv.network.UfbNsdAdvertisement\n",
    "import ru.ufb.tv.network.UfbNsdAdvertisement\n"
    "import ru.ufb.tv.network.LocalSendHttpsReceiver\n",
    "LocalSend import",
)
activity_source = replace_once(
    activity_source,
    "    @Volatile private var advertisement: UfbNsdAdvertisement? = null\n",
    "    @Volatile private var advertisement: UfbNsdAdvertisement? = null\n"
    "    @Volatile private var localSendReceiver: LocalSendHttpsReceiver? = null\n",
    "LocalSend receiver lifecycle field",
)
activity_source = replace_once(
    activity_source,
    "    private lateinit var stopButton: Button\n",
    "    private lateinit var stopButton: Button\n"
    "    private lateinit var localSendButton: Button\n",
    "LocalSend button field",
)
activity_source = replace_once(
    activity_source,
    '''        stopButton = Button(this).apply {
            text = "Остановить приём"
            isEnabled = false
            setOnClickListener { stopReceiver("Приём остановлен пользователем.") }
        }
''',
    '''        localSendButton = Button(this).apply {
            text = "Запустить LocalSend HTTPS приём"
            setOnClickListener { startLocalSendReceiver() }
        }
        stopButton = Button(this).apply {
            text = "Остановить приём"
            isEnabled = false
            setOnClickListener { stopReceiver("Приём остановлен пользователем.") }
        }
''',
    "LocalSend button creation",
)
activity_source = replace_once(
    activity_source,
    '''        root.addView(qrImage, LinearLayout.LayoutParams(420, 420))
        root.addView(startButton)
        root.addView(stopButton)
''',
    '''        root.addView(qrImage, LinearLayout.LayoutParams(420, 420))
        root.addView(startButton)
        root.addView(localSendButton)
        root.addView(stopButton)
''',
    "LocalSend button layout",
)
activity_source = replace_once(
    activity_source,
    "        if (listenerSocket != null) return\n",
    "        if (listenerSocket != null || localSendReceiver != null) return\n",
    "prevent simultaneous receiver modes",
)
activity_source = replace_once(
    activity_source,
    "        startButton.isEnabled = false\n        stopButton.isEnabled = true\n",
    "        startButton.isEnabled = false\n        localSendButton.isEnabled = false\n        stopButton.isEnabled = true\n        stopButton.requestFocus()\n",
    "disable LocalSend button during UFB receive",
)
activity_source = replace_once(
    activity_source,
    "                startButton.isEnabled = true\n                stopButton.isEnabled = false\n",
    "                startButton.isEnabled = true\n                localSendButton.isEnabled = true\n                stopButton.isEnabled = false\n                startButton.requestFocus()\n",
    "restore receive mode choices after UFB server",
)

localsend_method = r'''    private fun startLocalSendReceiver() {
        if (listenerSocket != null || localSendReceiver != null) return
        stopping.set(false)
        startButton.isEnabled = false
        localSendButton.isEnabled = false
        stopButton.isEnabled = true
        stopButton.requestFocus()
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        qrImage.visibility = View.GONE
        status.text = "Запускаю совместимый LocalSend HTTPS приёмник…"

        val baseDirectory = getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS) ?: filesDir
        val receiver = LocalSendHttpsReceiver(
            context = this,
            storageDirectory = File(baseDirectory, "UFB-LocalSend-Staging"),
            onReady = { host, port, pin, certFingerprint, discoveryReady ->
                runOnUiThread {
                    status.text = "LocalSend HTTPS приёмник запущен. В LocalSend на телефоне выберите этот телевизор и введите PIN с экрана."
                    details.text = "Адрес: https://" + host + ":" + port +
                        "\nPIN: " + pin +
                        "\nTLS SHA-256: " + certFingerprint +
                        "\nОбнаружение в сети: " + (if (discoveryReady) "активно" else "недоступно; проверьте Wi-Fi") +
                        "\nОкно приёма: 15 минут; максимум 16 файлов."
                }
            },
            onState = { message ->
                runOnUiThread { status.text = message }
            },
            onFileComplete = { file ->
                val saved = runCatching { publishInDownloads(file) }
                    .getOrElse { file.name + ": не удалось перенести в Downloads; копия в " + file.absolutePath }
                if (saved.startsWith("Downloads/")) runCatching { file.delete() }
                saved
            },
        )
        localSendReceiver = receiver
        worker.execute {
            try {
                receiver.serve()
            } finally {
                if (localSendReceiver === receiver) localSendReceiver = null
                runOnUiThread {
                    window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
                    startButton.isEnabled = true
                    localSendButton.isEnabled = true
                    stopButton.isEnabled = false
                    localSendButton.requestFocus()
                }
            }
        }
    }

'''
activity_source = replace_once(
    activity_source,
    "    private fun stopReceiver(message: String) {\n",
    localsend_method + "    private fun stopReceiver(message: String) {\n",
    "LocalSend start method",
)
activity_source = replace_once(
    activity_source,
    "        runCatching { advertisement?.close() }\n",
    "        runCatching { advertisement?.close() }\n"
    "        runCatching { localSendReceiver?.close() }\n",
    "stop both receiver modes",
)


# Add a real Android instrumentation suite for the LocalSend listener. These tests run
# against the actual Activity, AndroidKeyStore certificate, SSLServerSocket and MediaStore.
activity_source = activity_source.replace(
    "                runOnUiThread { details.text = message }",
    "                runOnUiThread { status.text = message }",
)
if "runOnUiThread { status.text = message }" not in activity_source:
    raise SystemExit(f"{activity}: LocalSend status callback must not overwrite the PIN details")

gradle_file = root / "tv/build.gradle.kts"
gradle_source = gradle_file.read_text(encoding="utf-8")
runner_anchor = '        versionName = "0.12.0-dev"\n'
if gradle_source.count(runner_anchor) != 1:
    raise SystemExit(f"{gradle_file}: expected one base versionName to add instrumentation runner")
gradle_source = gradle_source.replace(
    runner_anchor,
    runner_anchor + '        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"\n',
    1,
)
dependency_anchor = '    implementation("com.google.zxing:core:3.5.3")\n'
if gradle_source.count(dependency_anchor) != 1:
    raise SystemExit(f"{gradle_file}: expected one ZXing dependency anchor")
gradle_source = gradle_source.replace(
    dependency_anchor,
    dependency_anchor
    + '\n    androidTestImplementation("androidx.test:core:1.6.1")\n'
    + '    androidTestImplementation("androidx.test:runner:1.6.2")\n'
    + '    androidTestImplementation("androidx.test:rules:1.6.1")\n'
    + '    androidTestImplementation("androidx.test.ext:junit:1.2.1")\n',
    1,
)
gradle_file.write_text(gradle_source, encoding="utf-8")

test_file = root / "tv/src/androidTest/java/ru/ufb/tv/LocalSendHttpsReceiverInstrumentedTest.kt"
test_file.parent.mkdir(parents=True, exist_ok=True)
TEST_SOURCE = r'''package ru.ufb.tv

import android.content.ContentResolver
import android.net.Uri
import android.os.Environment
import android.provider.BaseColumns
import android.provider.MediaStore
import android.view.View
import android.view.ViewGroup
import android.widget.Button
import android.widget.TextView
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.json.JSONObject
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.BufferedInputStream
import java.io.ByteArrayOutputStream
import java.net.InetAddress
import java.net.InetSocketAddress
import java.security.MessageDigest
import java.security.SecureRandom
import java.security.cert.X509Certificate
import java.util.Collections
import java.util.concurrent.CountDownLatch
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLSocket
import javax.net.ssl.TrustManager
import javax.net.ssl.X509TrustManager

@RunWith(AndroidJUnit4::class)
class LocalSendHttpsReceiverInstrumentedTest {
    private data class HttpResponse(val status: Int, val body: String, val hasContentLength: Boolean)
    private data class ConnectionConfig(val port: Int, val pin: String, val fingerprint: String)

    @Test
    fun localSendHttpsReceiver_enforcesPinTokenIpChecksumAndPublishesVerifiedFiles() {
        val scenario = ActivityScenario.launch(TvMainActivity::class.java)
        val validFileName = "localsend-integration-${System.currentTimeMillis()}.txt"
        val badHashFileName = "localsend-bad-hash-${System.currentTimeMillis()}.txt"
        val parallelFileOneName = "localsend-parallel-a-${System.currentTimeMillis()}.bin"
        val parallelFileTwoName = "localsend-parallel-b-${System.currentTimeMillis()}.bin"
        val nullHashFileName = "localsend-null-hash-${System.currentTimeMillis()}.txt"
        val duplicateBaseName = "localsend-same-name-${System.currentTimeMillis()}"
        val sameNamePrimary = "$duplicateBaseName.bin"
        val sameNameSecondary = "$duplicateBaseName (1).bin"
        val largeFileName = "localsend-large-${System.currentTimeMillis()}.bin"
        val senderOneFile = "localsend-sender-a-${System.currentTimeMillis()}.bin"
        val senderTwoFile = "localsend-sender-b-${System.currentTimeMillis()}.bin"
        try {
            scenario.onActivity { activity ->
                val button = findButton(activity.window.decorView, "Запустить LocalSend HTTPS приём")
                assertNotNull("LocalSend start button is missing", button)
                button!!.performClick()
                val stopBtn = findButton(activity.window.decorView, "Остановить приём")
                assertNotNull("Stop button is missing", stopBtn)
                assertTrue("Stop button must be enabled after starting receiver", stopBtn!!.isEnabled)
                assertFalse("LocalSend button must be disabled while active", button.isEnabled)
            }

            val config = awaitConnectionConfig(scenario)
            val client = testSslContext()
            val payload = "LocalSend v2.2 over pinned HTTPS".toByteArray(Charsets.UTF_8)
            val payloadHash = sha256(payload)
            val validBody = prepareBody("valid-file-01", validFileName, payload.size.toLong(), payloadHash)

            // Four wrong PINs must return 401; the fifth must be rate-limited with 429.
            repeat(4) {
                val response = request(
                    client, config.port, "127.0.0.3",
                    "/api/localsend/v2/prepare-upload?pin=000000",
                    validBody.toByteArray(Charsets.UTF_8),
                )
                assertEquals("Wrong PIN must be rejected", 401, response.status)
            }
            val blocked = request(
                client, config.port, "127.0.0.3",
                "/api/localsend/v2/prepare-upload?pin=000000",
                validBody.toByteArray(Charsets.UTF_8),
            )
            assertEquals("Excessive PIN attempts must be rate-limited", 429, blocked.status)

            val prepared = request(
                client,
                config.port,
                "127.0.0.1",
                "/api/localsend/v2/prepare-upload?pin=${config.pin}",
                validBody.toByteArray(Charsets.UTF_8),
                expectContinue = true,
                expectedFingerprint = config.fingerprint,
            )
            assertEquals("Valid PIN must create a session", 200, prepared.status)
            val preparation = JSONObject(prepared.body)
            val sessionId = preparation.getString("sessionId")
            val token = preparation.getJSONObject("files").getString("valid-file-01")

            val invalidToken = request(
                client, config.port, "127.0.0.1",
                uploadPath(sessionId, "valid-file-01", "not-the-token"),
                payload,
            )
            assertEquals("A forged file token must be rejected", 403, invalidToken.status)

            val otherIp = request(
                client, config.port, "127.0.0.2",
                uploadPath(sessionId, "valid-file-01", token),
                payload,
            )
            assertEquals("A session must be bound to the preparing sender IP", 403, otherIp.status)

            val wrongLength = request(
                client, config.port, "127.0.0.1",
                uploadPath(sessionId, "valid-file-01", token),
                payload,
                declaredLength = payload.size - 1,
                sendBody = false,
            )
            assertEquals("Upload Content-Length must match metadata", 400, wrongLength.status)

            val uploaded = request(
                client, config.port, "127.0.0.1",
                uploadPath(sessionId, "valid-file-01", token),
                payload,
                expectContinue = true,
                expectedFingerprint = config.fingerprint,
                contentType = "application/octet-stream",
            )
            assertEquals("A complete file with matching SHA-256 must be accepted", 200, uploaded.status)
            val stored = awaitPublishedFile(scenario, validFileName)
            assertArrayEquals("Published Downloads bytes must equal the sender bytes", payload, stored)

            // The protocol allows multiple file uploads in parallel within one prepared session.
            val parallelBytesA = ByteArray(128 * 1024) { (it * 17 % 251).toByte() }
            val parallelBytesB = ByteArray(96 * 1024) { (it * 29 % 251).toByte() }
            val parallelFiles = JSONObject()
                .put(
                    "parallel-a",
                    JSONObject()
                        .put("id", "parallel-a")
                        .put("fileName", parallelFileOneName)
                        .put("size", parallelBytesA.size)
                        .put("fileType", "application/octet-stream")
                        .put("sha256", sha256(parallelBytesA)),
                )
                .put(
                    "parallel-b",
                    JSONObject()
                        .put("id", "parallel-b")
                        .put("fileName", parallelFileTwoName)
                        .put("size", parallelBytesB.size)
                        .put("fileType", "application/octet-stream")
                        .put("sha256", sha256(parallelBytesB)),
                )
            val parallelPrepared = request(
                client, config.port, "127.0.0.1",
                "/api/localsend/v2/prepare-upload?pin=${config.pin}",
                JSONObject().put("info", senderInfo()).put("files", parallelFiles)
                    .toString().toByteArray(Charsets.UTF_8),
            )
            assertEquals(200, parallelPrepared.status)
            val parallelJson = JSONObject(parallelPrepared.body)
            val parallelSession = parallelJson.getString("sessionId")
            val parallelTokens = parallelJson.getJSONObject("files")
            val startTogether = CountDownLatch(1)
            val failures = Collections.synchronizedList(mutableListOf<Throwable>())
            val parallelStatuses = arrayOfNulls<Int>(2)
            val parallelThreads = listOf(
                Thread {
                    try {
                        startTogether.await()
                        parallelStatuses[0] = request(
                            client, config.port, "127.0.0.1",
                            uploadPath(parallelSession, "parallel-a", parallelTokens.getString("parallel-a")),
                            parallelBytesA,
                            contentType = "application/octet-stream",
                        ).status
                    } catch (failure: Throwable) {
                        failures += failure
                    }
                },
                Thread {
                    try {
                        startTogether.await()
                        parallelStatuses[1] = request(
                            client, config.port, "127.0.0.1",
                            uploadPath(parallelSession, "parallel-b", parallelTokens.getString("parallel-b")),
                            parallelBytesB,
                            contentType = "application/octet-stream",
                        ).status
                    } catch (failure: Throwable) {
                        failures += failure
                    }
                },
            )
            parallelThreads.forEach { it.start() }
            startTogether.countDown()
            parallelThreads.forEach { it.join(20_000) }
            assertTrue("Parallel upload workers must finish", parallelThreads.none { it.isAlive })
            assertTrue("Parallel upload errors: ${failures.joinToString()}", failures.isEmpty())
            assertEquals(200, parallelStatuses[0])
            assertEquals(200, parallelStatuses[1])
            assertArrayEquals(parallelBytesA, awaitPublishedFile(scenario, parallelFileOneName))
            assertArrayEquals(parallelBytesB, awaitPublishedFile(scenario, parallelFileTwoName))

            // A checksum mismatch must return 422 and must never create a Downloads item.
            val badHashBody = prepareBody(
                "bad-hash-file",
                badHashFileName,
                payload.size.toLong(),
                "0".repeat(64),
            )
            val badPrepared = request(
                client, config.port, "127.0.0.1",
                "/api/localsend/v2/prepare-upload?pin=${config.pin}",
                badHashBody.toByteArray(Charsets.UTF_8),
            )
            assertEquals(200, badPrepared.status)
            val badJson = JSONObject(badPrepared.body)
            val badSession = badJson.getString("sessionId")
            val badToken = badJson.getJSONObject("files").getString("bad-hash-file")
            val checksumRejected = request(
                client, config.port, "127.0.0.1",
                uploadPath(badSession, "bad-hash-file", badToken),
                payload,
                contentType = "application/octet-stream",
            )
            assertEquals("A mismatched SHA-256 must return 422", 422, checksumRejected.status)
            assertFalse("Checksum-rejected file must not be published", mediaStoreContains(scenario, badHashFileName))
            assertEquals(
                "The failed upload session should remain cancellable",
                200,
                request(
                    client, config.port, "127.0.0.1",
                    "/api/localsend/v2/cancel?sessionId=${badSession}",
                    ByteArray(0),
                ).status,
            )

            // Unsafe client filenames are rejected before a session is created.
            val unsafeBody = prepareBody("unsafe-file", "../escape.txt", 1L, null)
            val unsafe = request(
                client, config.port, "127.0.0.1",
                "/api/localsend/v2/prepare-upload?pin=${config.pin}",
                unsafeBody.toByteArray(Charsets.UTF_8),
            )
            assertEquals("Path-like names must be rejected", 400, unsafe.status)

            // Oversized files must be rejected before staging or allocating file buffers.
            val tooLargeBody = prepareBody(
                "oversized-file",
                "too-large.bin",
                2L * 1024L * 1024L * 1024L + 1L,
                null,
            )
            val tooLarge = request(
                client, config.port, "127.0.0.1",
                "/api/localsend/v2/prepare-upload?pin=${config.pin}",
                tooLargeBody.toByteArray(Charsets.UTF_8),
            )
            assertEquals("Files above the receiver limit must be rejected", 413, tooLarge.status)

            // LocalSend's v2 contract defines 204 when there is no file to transfer.
            val empty = JSONObject()
                .put("info", senderInfo())
                .put("files", JSONObject())
            val noFiles = request(
                client, config.port, "127.0.0.1",
                "/api/localsend/v2/prepare-upload?pin=${config.pin}",
                empty.toString().toByteArray(Charsets.UTF_8),
            )
            assertEquals("An empty file map must return 204", 204, noFiles.status)
            assertFalse("HTTP 204 must omit Content-Length", noFiles.hasContentLength)

            // Cancellation invalidates the session token before any upload is accepted.
            val cancelName = "localsend-cancel-${System.currentTimeMillis()}.txt"
            val cancelBody = prepareBody("cancel-file", cancelName, payload.size.toLong(), payloadHash)
            val cancelPrepared = request(
                client, config.port, "127.0.0.1",
                "/api/localsend/v2/prepare-upload?pin=${config.pin}",
                cancelBody.toByteArray(Charsets.UTF_8),
            )
            assertEquals(200, cancelPrepared.status)
            val cancelJson = JSONObject(cancelPrepared.body)
            val cancelSession = cancelJson.getString("sessionId")
            val cancelToken = cancelJson.getJSONObject("files").getString("cancel-file")
            assertEquals(
                200,
                request(
                    client, config.port, "127.0.0.1",
                    "/api/localsend/v2/cancel?sessionId=${cancelSession}",
                    ByteArray(0),
                ).status,
            )
            val cancelledUpload = request(
                client, config.port, "127.0.0.1",
                uploadPath(cancelSession, "cancel-file", cancelToken),
                payload,
            )
            assertEquals("Cancelled session tokens must not remain usable", 409, cancelledUpload.status)

            val info = request(
                client, config.port, "127.0.0.1",
                "/api/localsend/v2/info",
                ByteArray(0),
                method = "GET",
            )
            assertEquals(200, info.status)
            val infoJson = JSONObject(info.body)
            assertEquals("https", infoJson.getString("protocol"))
            assertEquals("LocalSend info must advertise protocol v2.2", "2.2", infoJson.getString("version"))
            assertEquals("server", infoJson.getString("deviceType"))
            assertEquals(config.fingerprint, infoJson.getString("fingerprint").lowercase().replace(":", ""))
            assertFalse(infoJson.getBoolean("download"))

            val registration = request(
                client, config.port, "127.0.0.1",
                "/api/localsend/v2/register",
                senderInfo().toString().toByteArray(Charsets.UTF_8),
            )
            assertEquals("Peer registration must return TV device information", 200, registration.status)
            val registrationJson = JSONObject(registration.body)
            assertEquals("UFB Android TV", registrationJson.getString("alias"))
            assertEquals("LocalSend register must advertise protocol v2.2", "2.2", registrationJson.getString("version"))
            assertEquals("server", registrationJson.getString("deviceType"))
            assertEquals(config.fingerprint, registrationJson.getString("fingerprint").lowercase().replace(":", ""))

            // Real LocalSend clients can send explicit JSON null for optional sha256.
            val nullHashBytes = "LocalSend null sha256 payload".toByteArray(Charsets.UTF_8)
            val nullHashMeta = JSONObject()
                .put("id", "null-hash-01")
                .put("fileName", nullHashFileName)
                .put("size", nullHashBytes.size.toLong())
                .put("fileType", "text/plain")
                .put("sha256", JSONObject.NULL)
            val nullHashPrepare = JSONObject()
                .put("info", senderInfo())
                .put("files", JSONObject().put("null-hash-01", nullHashMeta))
                .toString()
            val nullHashPrepared = request(
                client, config.port, "127.0.0.1",
                "/api/localsend/v2/prepare-upload?pin=${config.pin}",
                nullHashPrepare.toByteArray(Charsets.UTF_8),
            )
            assertEquals("Explicit JSON null sha256 must be accepted", 200, nullHashPrepared.status)
            val nullHashJson = JSONObject(nullHashPrepared.body)
            val nullHashSession = nullHashJson.getString("sessionId")
            val nullHashToken = nullHashJson.getJSONObject("files").getString("null-hash-01")
            val nullHashUploaded = request(
                client, config.port, "127.0.0.1",
                uploadPath(nullHashSession, "null-hash-01", nullHashToken),
                nullHashBytes,
                contentType = "application/octet-stream",
            )
            assertEquals("Upload without sha256 must succeed", 200, nullHashUploaded.status)
            assertArrayEquals(nullHashBytes, awaitPublishedFile(scenario, nullHashFileName))

            val emptyRegister = request(
                client, config.port, "127.0.0.1",
                "/api/localsend/v2/register",
                ByteArray(0),
            )
            assertEquals("Empty register JSON body must return 400", 400, emptyRegister.status)

            // Parallel uploads sharing the same client fileName must not race during staging or MediaStore publication.
            val dupBytesA = ByteArray(64 * 1024) { (it * 31 % 251).toByte() }
            val dupBytesB = ByteArray(48 * 1024) { (it * 37 % 251).toByte() }
            val dupFiles = JSONObject()
                .put(
                    "dup-a",
                    JSONObject()
                        .put("id", "dup-a")
                        .put("fileName", sameNamePrimary)
                        .put("size", dupBytesA.size)
                        .put("fileType", "application/octet-stream")
                        .put("sha256", sha256(dupBytesA)),
                )
                .put(
                    "dup-b",
                    JSONObject()
                        .put("id", "dup-b")
                        .put("fileName", sameNamePrimary)
                        .put("size", dupBytesB.size)
                        .put("fileType", "application/octet-stream")
                        .put("sha256", sha256(dupBytesB)),
                )
            val dupPrepared = request(
                client, config.port, "127.0.0.1",
                "/api/localsend/v2/prepare-upload?pin=${config.pin}",
                JSONObject().put("info", senderInfo()).put("files", dupFiles)
                    .toString().toByteArray(Charsets.UTF_8),
            )
            assertEquals(200, dupPrepared.status)
            val dupJson = JSONObject(dupPrepared.body)
            val dupSession = dupJson.getString("sessionId")
            val dupTokens = dupJson.getJSONObject("files")
            val dupStart = CountDownLatch(1)
            val dupFailures = Collections.synchronizedList(mutableListOf<Throwable>())
            val dupStatuses = arrayOfNulls<Int>(2)
            val dupThreads = listOf(
                Thread {
                    try {
                        dupStart.await()
                        dupStatuses[0] = request(
                            client, config.port, "127.0.0.1",
                            uploadPath(dupSession, "dup-a", dupTokens.getString("dup-a")),
                            dupBytesA,
                            contentType = "application/octet-stream",
                        ).status
                    } catch (failure: Throwable) {
                        dupFailures += failure
                    }
                },
                Thread {
                    try {
                        dupStart.await()
                        dupStatuses[1] = request(
                            client, config.port, "127.0.0.1",
                            uploadPath(dupSession, "dup-b", dupTokens.getString("dup-b")),
                            dupBytesB,
                            contentType = "application/octet-stream",
                        ).status
                    } catch (failure: Throwable) {
                        dupFailures += failure
                    }
                },
            )
            dupThreads.forEach { it.start() }
            dupStart.countDown()
            dupThreads.forEach { it.join(20_000) }
            assertTrue("Parallel duplicate-name workers must finish", dupThreads.none { it.isAlive })
            assertTrue("Parallel duplicate-name errors: ${dupFailures.joinToString()}", dupFailures.isEmpty())
            assertEquals(200, dupStatuses[0])
            assertEquals(200, dupStatuses[1])
            val publishedFirst = awaitPublishedFile(scenario, sameNamePrimary)
            val publishedSecond = awaitPublishedFile(scenario, sameNameSecondary)
            assertEquals(
                "Duplicate-name parallel uploads must preserve both distinct payloads",
                setOf(sha256(dupBytesA), sha256(dupBytesB)),
                setOf(sha256(publishedFirst), sha256(publishedSecond)),
            )

            // Large multi-megabyte HTTPS upload must stream, verify SHA-256, and publish identically.
            val largeBytes = ByteArray(8 * 1024 * 1024 + 4_099) { ((it * 41 + 7) % 251).toByte() }
            val largeHash = sha256(largeBytes)
            val largePrepare = prepareBody("large-file-01", largeFileName, largeBytes.size.toLong(), largeHash)
            val largePrepared = request(
                client, config.port, "127.0.0.1",
                "/api/localsend/v2/prepare-upload?pin=${config.pin}",
                largePrepare.toByteArray(Charsets.UTF_8),
                expectedFingerprint = config.fingerprint,
            )
            assertEquals("Large file prepare-upload must succeed", 200, largePrepared.status)
            val largeJson = JSONObject(largePrepared.body)
            val largeSession = largeJson.getString("sessionId")
            val largeToken = largeJson.getJSONObject("files").getString("large-file-01")
            val largeUploaded = request(
                client, config.port, "127.0.0.1",
                uploadPath(largeSession, "large-file-01", largeToken),
                largeBytes,
                contentType = "application/octet-stream",
            )
            assertEquals("Large 8 MiB file upload must succeed", 200, largeUploaded.status)
            val publishedLarge = awaitPublishedFile(scenario, largeFileName)
            assertEquals("Large published length must match source", largeBytes.size, publishedLarge.size)
            assertEquals("Large published SHA-256 must match source", largeHash, sha256(publishedLarge))

            // Concurrent senders race: only one peer owns the active session; the second gets 409/403 until finished.
            val senderBytesA = "Concurrent sender A payload".toByteArray(Charsets.UTF_8)
            val senderBytesB = "Concurrent sender B payload".toByteArray(Charsets.UTF_8)
            val raceStart = CountDownLatch(1)
            val raceFailures = Collections.synchronizedList(mutableListOf<Throwable>())
            val raceResponses = arrayOfNulls<HttpResponse>(2)
            val raceSpecs = listOf(
                Triple("127.0.0.1", "sender-a", senderOneFile to senderBytesA),
                Triple("127.0.0.2", "sender-b", senderTwoFile to senderBytesB),
            )
            val raceThreads = raceSpecs.mapIndexed { idx, (ip, fileId, pair) ->
                val (fileName, bytes) = pair
                Thread {
                    try {
                        val body = prepareBody(fileId, fileName, bytes.size.toLong(), sha256(bytes))
                        raceStart.await()
                        raceResponses[idx] = request(
                            client, config.port, ip,
                            "/api/localsend/v2/prepare-upload?pin=${config.pin}",
                            body.toByteArray(Charsets.UTF_8),
                        )
                    } catch (failure: Throwable) {
                        raceFailures += failure
                    }
                }
            }
            raceThreads.forEach { it.start() }
            raceStart.countDown()
            raceThreads.forEach { it.join(20_000) }
            assertTrue("Concurrent prepare-upload threads must finish", raceThreads.none { it.isAlive })
            assertTrue("Concurrent prepare-upload errors: ${raceFailures.joinToString()}", raceFailures.isEmpty())
            val r0 = raceResponses[0]!!
            val r1 = raceResponses[1]!!
            assertEquals(
                "Concurrent senders must produce one winner (200) and one conflict (409)",
                setOf(200, 409),
                setOf(r0.status, r1.status),
            )
            val winnerIdx = if (r0.status == 200) 0 else 1
            val loserIdx = 1 - winnerIdx
            val (winnerIp, winnerFileId, winnerPair) = raceSpecs[winnerIdx]
            val (winnerFileName, winnerBytes) = winnerPair
            val (loserIp, loserFileId, loserPair) = raceSpecs[loserIdx]
            val (loserFileName, loserBytes) = loserPair

            val winnerJson = JSONObject(raceResponses[winnerIdx]!!.body)
            val winnerSession = winnerJson.getString("sessionId")
            val winnerToken = winnerJson.getJSONObject("files").getString(winnerFileId)

            val hijackCancel = request(
                client, config.port, loserIp,
                "/api/localsend/v2/cancel?sessionId=$winnerSession",
                ByteArray(0),
            )
            assertEquals("Concurrent second IP must not cancel active session", 403, hijackCancel.status)

            val conflictPrepare = request(
                client, config.port, loserIp,
                "/api/localsend/v2/prepare-upload?pin=${config.pin}",
                prepareBody(loserFileId, loserFileName, loserBytes.size.toLong(), sha256(loserBytes)).toByteArray(Charsets.UTF_8),
            )
            assertEquals("Second sender must get 409 while winner session is active", 409, conflictPrepare.status)

            val winnerUploaded = request(
                client, config.port, winnerIp,
                uploadPath(winnerSession, winnerFileId, winnerToken),
                winnerBytes,
                contentType = "application/octet-stream",
            )
            assertEquals("Winner upload must complete normally", 200, winnerUploaded.status)
            assertEquals(sha256(winnerBytes), sha256(awaitPublishedFile(scenario, winnerFileName)))

            val loserPrepared = request(
                client, config.port, loserIp,
                "/api/localsend/v2/prepare-upload?pin=${config.pin}",
                prepareBody(loserFileId, loserFileName, loserBytes.size.toLong(), sha256(loserBytes)).toByteArray(Charsets.UTF_8),
            )
            assertEquals("Second sender must be accepted after winner finishes", 200, loserPrepared.status)
            val loserJson = JSONObject(loserPrepared.body)
            val loserSession = loserJson.getString("sessionId")
            val loserToken = loserJson.getJSONObject("files").getString(loserFileId)
            val loserUploaded = request(
                client, config.port, loserIp,
                uploadPath(loserSession, loserFileId, loserToken),
                loserBytes,
                contentType = "application/octet-stream",
            )
            assertEquals("Second sender upload must complete normally", 200, loserUploaded.status)
            assertEquals(sha256(loserBytes), sha256(awaitPublishedFile(scenario, loserFileName)))
        } finally {
            scenario.onActivity { activity ->
                cleanupDownload(activity.contentResolver, validFileName)
                cleanupDownload(activity.contentResolver, badHashFileName)
                cleanupDownload(activity.contentResolver, parallelFileOneName)
                cleanupDownload(activity.contentResolver, parallelFileTwoName)
                cleanupDownload(activity.contentResolver, nullHashFileName)
                cleanupDownload(activity.contentResolver, sameNamePrimary)
                cleanupDownload(activity.contentResolver, sameNameSecondary)
                cleanupDownload(activity.contentResolver, largeFileName)
                cleanupDownload(activity.contentResolver, senderOneFile)
                cleanupDownload(activity.contentResolver, senderTwoFile)
            }
            scenario.close()
        }
    }

    private fun senderInfo(): JSONObject = JSONObject()
        .put("alias", "UFB LocalSend Instrumented Test")
        .put("version", "2.2")
        .put("deviceModel", "Android TV Emulator")
        .put("deviceType", "mobile")
        .put("fingerprint", "ignored-in-https-mode")
        .put("port", 53317)
        .put("protocol", "https")
        .put("download", false)

    private fun prepareBody(fileId: String, fileName: String, size: Long, sha256: String?): String {
        val metadata = JSONObject()
            .put("id", fileId)
            .put("fileName", fileName)
            .put("size", size)
            .put("fileType", "text/plain")
        if (sha256 != null) metadata.put("sha256", sha256)
        return JSONObject()
            .put("info", senderInfo())
            .put("files", JSONObject().put(fileId, metadata))
            .toString()
    }

    private fun uploadPath(sessionId: String, fileId: String, token: String): String =
        "/api/localsend/v2/upload?sessionId=${sessionId}&fileId=${fileId}&token=${token}"

    private fun testSslContext(): SSLContext {
        val trustAll = object : X509TrustManager {
            override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) = Unit
            override fun checkServerTrusted(chain: Array<out X509Certificate>?, authType: String?) = Unit
            override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
        }
        return SSLContext.getInstance("TLS").apply {
            init(null, arrayOf<TrustManager>(trustAll), SecureRandom())
        }
    }

    private fun request(
        context: SSLContext,
        port: Int,
        sourceIp: String,
        path: String,
        body: ByteArray,
        method: String = "POST",
        expectContinue: Boolean = false,
        declaredLength: Int? = null,
        sendBody: Boolean = true,
        expectedFingerprint: String? = null,
        contentType: String = "application/json",
    ): HttpResponse {
        val socket = context.socketFactory.createSocket() as SSLSocket
        socket.bind(InetSocketAddress(InetAddress.getByName(sourceIp), 0))
        socket.connect(InetSocketAddress(InetAddress.getByName("127.0.0.1"), port), 10_000)
        socket.soTimeout = 30_000
        socket.use { tls ->
            tls.startHandshake()
            val peerCertificate = tls.session.peerCertificates.first() as X509Certificate
            if (expectedFingerprint != null) {
                assertEquals(
                    "The HTTPS certificate must match the fingerprint displayed by the TV",
                    expectedFingerprint.lowercase().replace(":", ""),
                    sha256(peerCertificate.encoded),
                )
            }
            val headers = buildString {
                append("$method $path HTTP/1.1\r\n")
                append("Host: 127.0.0.1:$port\r\n")
                append("Content-Type: ").append(contentType).append("\r\n")
                append("Content-Length: ").append(declaredLength ?: body.size).append("\r\n")
                if (expectContinue) append("Expect: 100-continue\r\n")
                append("Connection: close\r\n\r\n")
            }
            tls.outputStream.write(headers.toByteArray(Charsets.US_ASCII))
            tls.outputStream.flush()
            val input = BufferedInputStream(tls.inputStream)
            if (expectContinue) {
                val interim = readResponse(input)
                assertEquals("Server must acknowledge Expect: 100-continue", 100, interim.status)
            }
            if (sendBody && body.isNotEmpty()) {
                tls.outputStream.write(body)
                tls.outputStream.flush()
            }
            return readResponse(input)
        }
    }

    private fun readResponse(input: BufferedInputStream): HttpResponse {
        val statusLine = readLine(input) ?: error("Missing HTTP response status")
        val status = statusLine.split(' ').getOrNull(1)?.toIntOrNull()
            ?: error("Malformed HTTP status line: $statusLine")
        var contentLength = 0
        var hasContentLength = false
        while (true) {
            val line = readLine(input) ?: error("Incomplete HTTP response headers")
            if (line.isEmpty()) break
            if (line.startsWith("Content-Length:", ignoreCase = true)) {
                hasContentLength = true
                contentLength = line.substringAfter(':').trim().toInt()
            }
        }
        val bytes = ByteArray(contentLength)
        var offset = 0
        while (offset < bytes.size) {
            val count = input.read(bytes, offset, bytes.size - offset)
            if (count < 0) error("Truncated HTTP response body")
            offset += count
        }
        return HttpResponse(status, String(bytes, Charsets.UTF_8), hasContentLength)
    }

    private fun readLine(input: BufferedInputStream): String? {
        val bytes = ByteArrayOutputStream()
        while (true) {
            val next = input.read()
            if (next < 0) return if (bytes.size() == 0) null else String(bytes.toByteArray(), Charsets.US_ASCII)
            if (next == 10) break
            if (next != 13) bytes.write(next)
            if (bytes.size() > 16 * 1024) error("HTTP line exceeds test limit")
        }
        return String(bytes.toByteArray(), Charsets.US_ASCII)
    }

    private fun awaitConnectionConfig(scenario: ActivityScenario<TvMainActivity>): ConnectionConfig {
        val deadline = System.currentTimeMillis() + 30_000
        var latest = ""
        var latestStatus = ""
        while (System.currentTimeMillis() < deadline) {
            scenario.onActivity { activity ->
                latest = readDetails(activity)
                latestStatus = readStatus(activity)
            }
            val pin = Regex("PIN: (\\d{6})").find(latest)?.groupValues?.get(1)
            val port = Regex("https://[^\\r\\n]+:(\\d+)").find(latest)?.groupValues?.get(1)?.toIntOrNull()
            val fingerprint = Regex("TLS SHA-256: ([0-9a-fA-F:]{64,95})").find(latest)?.groupValues?.get(1)
            if (pin != null && port != null && fingerprint != null) {
                return ConnectionConfig(port, pin, fingerprint.lowercase().replace(":", ""))
            }
            if (latestStatus.contains("ошибка запуска", ignoreCase = true)) {
                error("LocalSend receiver failed to start. Status: $latestStatus | Details: $latest")
            }
            Thread.sleep(100)
        }
        error("LocalSend receiver did not expose its PIN/certificate details. Status: $latestStatus | Details: $latest")
    }

    private fun readDetails(activity: TvMainActivity): String {
        val field = TvMainActivity::class.java.getDeclaredField("details")
        field.isAccessible = true
        return (field.get(activity) as TextView).text.toString()
    }

    private fun readStatus(activity: TvMainActivity): String {
        val field = TvMainActivity::class.java.getDeclaredField("status")
        field.isAccessible = true
        return (field.get(activity) as TextView).text.toString()
    }

    private fun findButton(root: View, text: String): Button? {
        if (root is Button && root.text.toString() == text) return root
        if (root is ViewGroup) {
            for (index in 0 until root.childCount) {
                findButton(root.getChildAt(index), text)?.let { return it }
            }
        }
        return null
    }

    private fun awaitPublishedFile(
        scenario: ActivityScenario<TvMainActivity>,
        fileName: String,
    ): ByteArray {
        val deadline = System.currentTimeMillis() + 15_000
        while (System.currentTimeMillis() < deadline) {
            var bytes: ByteArray? = null
            scenario.onActivity { activity ->
                queryDownload(activity.contentResolver, fileName)?.let { uri ->
                    bytes = activity.contentResolver.openInputStream(uri)?.use { it.readBytes() }
                }
            }
            if (bytes != null) return bytes!!
            Thread.sleep(100)
        }
        error("Verified LocalSend file was not published to Downloads: $fileName")
    }

    private fun mediaStoreContains(
        scenario: ActivityScenario<TvMainActivity>,
        fileName: String,
    ): Boolean {
        var found = false
        scenario.onActivity { activity ->
            found = queryDownload(activity.contentResolver, fileName) != null
        }
        return found
    }

    private fun queryDownload(resolver: ContentResolver, fileName: String): Uri? {
        val relativePath = Environment.DIRECTORY_DOWNLOADS + "/Universal File Bridge/"
        val selection = MediaStore.MediaColumns.DISPLAY_NAME + "=? AND " +
            MediaStore.MediaColumns.RELATIVE_PATH + "=?"
        return resolver.query(
            MediaStore.Downloads.EXTERNAL_CONTENT_URI,
            arrayOf(BaseColumns._ID),
            selection,
            arrayOf(fileName, relativePath),
            null,
        )?.use { cursor ->
            if (!cursor.moveToFirst()) null
            else Uri.withAppendedPath(
                MediaStore.Downloads.EXTERNAL_CONTENT_URI,
                cursor.getLong(0).toString(),
            )
        }
    }

    private fun cleanupDownload(resolver: ContentResolver, fileName: String) {
        val relativePath = Environment.DIRECTORY_DOWNLOADS + "/Universal File Bridge/"
        val selection = MediaStore.MediaColumns.DISPLAY_NAME + "=? AND " +
            MediaStore.MediaColumns.RELATIVE_PATH + "=?"
        resolver.delete(
            MediaStore.Downloads.EXTERNAL_CONTENT_URI,
            selection,
            arrayOf(fileName, relativePath),
        )
    }

    private fun sha256(bytes: ByteArray): String =
        MessageDigest.getInstance("SHA-256")
            .digest(bytes)
            .joinToString("") { "%02x".format(it) }
}
'''

test_file.write_text(TEST_SOURCE, encoding="utf-8")

# Refuse to write an implementation missing any mandatory safety boundary.
required_tokens = (
    "startHandshake()",
    "DEFAULT_TCP_PORT = 53317",
    "MULTICAST_GROUP = \"224.0.0.167\"",
    "put(\"protocol\", \"https\")",
    "put(\"version\", \"2.2\")",
    "put(\"announce\", true)",
    "validatePin(",
    "MAX_PIN_ATTEMPTS = 5",
    "current.remoteAddress != addressKey(peer)",
    "constantTimeEquals(file.token, token)",
    "request.contentLength != file.size",
    "MessageDigest.getInstance(\"SHA-256\")",
    "ProtocolFailure(422, \"SHA-256 mismatch\")",
    "MAX_FILES_PER_SESSION = 16",
    "MAX_FILE_BYTES",
    "MAX_BATCH_BYTES",
    "current.expiresAtElapsed <= SystemClock.elapsedRealtime()",
    "MAX_JSON_BYTES = 2 * 1024 * 1024",
    'respond(peer, 204, "")',
    'request.headers["expect"]?.equals("100-continue", ignoreCase = true)',
    "Transfer-Encoding is not supported",
    "headers.containsKey(\"transfer-encoding\")",
    "validateFileName(",
    "temporary.renameTo(finalFile)",
    "onFileComplete(finalFile)",
    "activeSockets.forEach",
    "WifiManager.MulticastLock",
    "createMulticastLock(\"UFB-LocalSend-mDNS\")",
    'item.isNull("sha256")',
    "publishLock",
)
for token in required_tokens:
    if token not in kotlin_source:
        raise SystemExit("LocalSend implementation lacks required safety token: " + token)
if '.put("announce", false)' in kotlin_source:
    raise SystemExit("LocalSend v2.2 multicast is announce-only; registration replies must use HTTPS POST /register")
for forbidden in ("/api/localsend/v2/prepare-download", "http://"):
    if forbidden in kotlin_source:
        raise SystemExit("LocalSend compatibility listener must not expose unencrypted/reverse API: " + forbidden)

if "LocalSendHttpsReceiver" not in activity_source or "Запустить LocalSend HTTPS приём" not in activity_source:
    raise SystemExit("LocalSend receiver is not connected to the Android TV UI")

# Upgrade Android Keystore TLS identity generation in both tv and mobile so Android 10/11+
# Conscrypt TLS 1.3 (RSA-PSS + CryptoUpcalls DIGEST_NONE/ENCRYPTION_PADDING_NONE) succeeds.
for identity_rel in (
    "tv/src/main/java/ru/ufb/tv/security/AndroidTlsIdentity.kt",
    "mobile/src/main/java/ru/ufb/mobile/security/AndroidTlsIdentity.kt",
):
    identity_file = root / identity_rel
    identity_src = identity_file.read_text(encoding="utf-8")
    identity_src = replace_once(
        identity_src,
        "import android.security.keystore.KeyGenParameterSpec\nimport android.security.keystore.KeyProperties\nimport java.math.BigInteger\nimport java.security.KeyPairGenerator\n",
        "import android.security.keystore.KeyGenParameterSpec\nimport android.security.keystore.KeyInfo\nimport android.security.keystore.KeyProperties\nimport java.math.BigInteger\nimport java.security.KeyFactory\nimport java.security.KeyPairGenerator\nimport java.security.PrivateKey\n",
        f"{identity_rel} TLS imports",
    )
    identity_src = replace_once(
        identity_src,
        '''    @Synchronized
    fun loadOrCreate(): ReadyIdentity {
        val keyStore = loadKeyStore()
        if (!keyStore.containsAlias(alias)) generateIdentity()
        val refreshed = loadKeyStore()
        val certificate = refreshed.getCertificate(alias) as? X509Certificate
            ?: throw IllegalStateException("UFB TLS certificate is missing; reset the device identity and pair again")
        certificate.checkValidity()
        val privateKey = refreshed.getKey(alias, null)
            ?: throw IllegalStateException("UFB private key is missing; reset the device identity and pair again")
        require(privateKey.algorithm.equals("RSA", ignoreCase = true)) {
            "Unsupported UFB TLS key algorithm: ${privateKey.algorithm}"
        }''',
        '''    @Synchronized
    fun loadOrCreate(): ReadyIdentity {
        val keyStore = loadKeyStore()
        if (!keyStore.containsAlias(alias)) generateIdentity()
        var refreshed = loadKeyStore()
        var loadedKey = refreshed.getKey(alias, null)
        if (loadedKey !is PrivateKey || !hasRequiredTlsCapabilities(loadedKey)) {
            reset()
            generateIdentity()
            refreshed = loadKeyStore()
            loadedKey = refreshed.getKey(alias, null)
        }
        val certificate = refreshed.getCertificate(alias) as? X509Certificate
            ?: throw IllegalStateException("UFB TLS certificate is missing; reset the device identity and pair again")
        certificate.checkValidity()
        val privateKey = loadedKey
            ?: throw IllegalStateException("UFB private key is missing; reset the device identity and pair again")
        require(privateKey.algorithm.equals("RSA", ignoreCase = true)) {
            "Unsupported UFB TLS key algorithm: ${privateKey.algorithm}"
        }''',
        f"{identity_rel} loadOrCreate capability upgrade",
    )
    identity_src = replace_once(
        identity_src,
        '''        val spec = KeyGenParameterSpec.Builder(
            alias,
            KeyProperties.PURPOSE_SIGN or KeyProperties.PURPOSE_VERIFY,
        )
            .setKeySize(RSA_BITS)
            .setDigests(KeyProperties.DIGEST_SHA256, KeyProperties.DIGEST_SHA512)
            .setSignaturePaddings(KeyProperties.SIGNATURE_PADDING_RSA_PKCS1)''',
        '''        val spec = KeyGenParameterSpec.Builder(
            alias,
            KeyProperties.PURPOSE_SIGN or
                KeyProperties.PURPOSE_VERIFY or
                KeyProperties.PURPOSE_DECRYPT,
        )
            .setKeySize(RSA_BITS)
            .setDigests(
                KeyProperties.DIGEST_NONE,
                KeyProperties.DIGEST_SHA256,
                KeyProperties.DIGEST_SHA384,
                KeyProperties.DIGEST_SHA512,
            )
            .setSignaturePaddings(
                KeyProperties.SIGNATURE_PADDING_RSA_PKCS1,
                KeyProperties.SIGNATURE_PADDING_RSA_PSS,
            )
            .setEncryptionPaddings(
                KeyProperties.ENCRYPTION_PADDING_NONE,
                KeyProperties.ENCRYPTION_PADDING_RSA_PKCS1,
            )
            .setRandomizedEncryptionRequired(false)''',
        f"{identity_rel} TLS 1.3 KeyGenParameterSpec",
    )
    identity_src = replace_once(
        identity_src,
        "    private fun loadKeyStore(): KeyStore = KeyStore.getInstance(ANDROID_KEYSTORE).apply { load(null) }\n",
        '''    private fun hasRequiredTlsCapabilities(privateKey: PrivateKey): Boolean = runCatching {
        val info = KeyFactory.getInstance(privateKey.algorithm, ANDROID_KEYSTORE)
            .getKeySpec(privateKey, KeyInfo::class.java)
        val digests = info.digests.toSet()
        val sigPaddings = info.signaturePaddings.toSet()
        val encPaddings = info.encryptionPaddings.toSet()
        KeyProperties.DIGEST_NONE in digests &&
            KeyProperties.DIGEST_SHA256 in digests &&
            KeyProperties.SIGNATURE_PADDING_RSA_PSS in sigPaddings &&
            KeyProperties.SIGNATURE_PADDING_RSA_PKCS1 in sigPaddings &&
            KeyProperties.ENCRYPTION_PADDING_NONE in encPaddings
    }.getOrDefault(false)

    private fun loadKeyStore(): KeyStore = KeyStore.getInstance(ANDROID_KEYSTORE).apply { load(null) }
''',
        f"{identity_rel} capability check helper",
    )
    identity_file.write_text(identity_src, encoding="utf-8")

target.write_text(kotlin_source, encoding="utf-8")
activity.write_text(activity_source, encoding="utf-8")
print("UFB LocalSend v2 HTTPS receiver overlay installed: TLS-only listener, multicast discovery, TV PIN gate, IP-bound one-time tokens, bounded sessions/uploads, safe staging, size and SHA-256 verification, and verified Downloads publication.")
