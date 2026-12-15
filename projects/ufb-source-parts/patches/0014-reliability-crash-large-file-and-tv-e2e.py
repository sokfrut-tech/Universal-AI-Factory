from pathlib import Path
import sys

root = Path(sys.argv[1])


def replace_once(path: Path, source: str, old: str, new: str, label: str) -> str:
    count = source.count(old)
    if count != 1:
        raise SystemExit(f"{path}: {label}: expected exactly one anchor, found {count}")
    return source.replace(old, new, 1)


# 1. Clean orphaned atomic-checkpoint temp files when IncomingTransferStore finalizes a transfer.
store_file = root / "core/src/main/kotlin/ru/ufb/core/IncomingTransferStore.kt"
store_src = store_file.read_text(encoding="utf-8")
store_src = replace_once(
    store_file,
    store_src,
    '''        val destination = moveToUniqueDestination(partFile, safeFileName(manifest.fileName))
        stateFile.delete()
        return destination''',
    '''        val destination = moveToUniqueDestination(partFile, safeFileName(manifest.fileName))
        stateFile.delete()
        File(root, "${manifest.transferId}.meta.tmp").delete()
        return destination''',
    "clean orphaned .meta.tmp on completion",
)
store_file.write_text(store_src, encoding="utf-8")


# 2. Add 3 P0 reliability self-tests to core/src/test/kotlin/ru/ufb/core/network/TlsTransferIntegrationSelfTest.kt.
# Note: preserve 0011-tls-active-interruption-resume.py anchors
# ("import java.io.FileInputStream\n" and '    test("one authenticated TLS session transfers a batch and consumes one offer") {\n').
core_tls_test = root / "core/src/test/kotlin/ru/ufb/core/network/TlsTransferIntegrationSelfTest.kt"
core_tls_src = core_tls_test.read_text(encoding="utf-8")
core_tls_src = replace_once(
    core_tls_test,
    core_tls_src,
    "import java.nio.file.Files\n",
    "import java.io.FilterInputStream\n"
    "import java.io.RandomAccessFile\n"
    "import java.nio.file.Files\n"
    "import java.security.MessageDigest\n"
    "import java.util.concurrent.CountDownLatch\n"
    "import java.util.concurrent.atomic.AtomicInteger\n",
    "reliability self-test imports",
)

NEW_CORE_TESTS = r'''
    test("large 16 MiB file survives crash tail bytes and multi-cut TLS resume with exact SHA-256") {
        val root = Files.createTempDirectory("ufb-tls-large-crash-").toFile()
        val sourceFile = Files.createTempFile("ufb-large-source-", ".bin").toFile()
        try {
            val chunkSize = TransferProtocol.DEFAULT_CHUNK_SIZE
            val totalSize = 16L * 1024L * 1024L + 13_337L
            val sourceDigest = MessageDigest.getInstance("SHA-256")
            java.io.FileOutputStream(sourceFile).use { out ->
                val block = ByteArray(256 * 1024)
                var written = 0L
                var seq = 1
                while (written < totalSize) {
                    val toWrite = minOf(block.size.toLong(), totalSize - written).toInt()
                    for (i in 0 until toWrite) {
                        block[i] = (((seq * 37) + (i * 13)) % 251).toByte()
                    }
                    out.write(block, 0, toWrite)
                    sourceDigest.update(block, 0, toWrite)
                    written += toWrite
                    seq++
                }
            }
            val expectedSha256 = sourceDigest.digest().joinToString("") { "%02x".format(it) }
            val transferId = "large_crash_resume_16m"
            val manifest = TransferManifest(
                transferId = transferId,
                fileName = "large-16mib-transfer.bin",
                fileSize = totalSize,
                chunkSize = chunkSize,
                sha256 = expectedSha256,
            )

            fun limitedSource(failAfterReadBytes: Long): InputStream {
                val base = FileInputStream(sourceFile)
                return object : FilterInputStream(base) {
                    private var readSoFar = 0L
                    override fun skip(n: Long): Long {
                        if (n <= 0L) return 0L
                        if (readSoFar >= failAfterReadBytes) throw IOException("Simulated cut at $readSoFar")
                        val allowed = minOf(n, failAfterReadBytes - readSoFar)
                        val skipped = super.skip(allowed)
                        if (skipped > 0L) readSoFar += skipped
                        return skipped
                    }
                    override fun read(): Int {
                        if (readSoFar >= failAfterReadBytes) throw IOException("Simulated cut at $readSoFar")
                        val v = super.read()
                        if (v >= 0) readSoFar++
                        return v
                    }
                    override fun read(b: ByteArray, off: Int, len: Int): Int {
                        if (len == 0) return 0
                        if (readSoFar >= failAfterReadBytes) throw IOException("Simulated cut at $readSoFar")
                        val allowed = minOf(len.toLong(), failAfterReadBytes - readSoFar).toInt()
                        val n = super.read(b, off, allowed)
                        if (n > 0) readSoFar += n
                        return n
                    }
                }
            }

            // Session 1: transfer 10 chunks then simulate disconnect + receiver crash tail + orphaned .meta.tmp.
            val store1 = IncomingTransferStore(root)
            val cred1 = PairingCredentials(ByteArray(PairingCredentials.SECRET_BYTES) { 0x11 }, fingerprint)
            val l1 = (serverContext.serverSocketFactory.createServerSocket(0) as SSLServerSocket).apply { soTimeout = 20_000 }
            val srvErr1 = AtomicReference<Throwable?>(null)
            val t1 = Thread {
                try {
                    (l1.accept() as SSLSocket).use { it.soTimeout = 20_000; TlsTransferReceiver.serveSession(it, store1, cred1) }
                } catch (t: Throwable) {
                    srvErr1.set(t)
                } finally {
                    runCatching { l1.close() }
                }
            }.also { it.start() }
            val cut1 = runCatching {
                (TlsContexts.pinnedClientContext(fingerprint).socketFactory
                    .createSocket("127.0.0.1", l1.localPort) as SSLSocket).use { client ->
                    client.soTimeout = 20_000
                    limitedSource(10L * chunkSize).use { stream ->
                        TlsTransferSender.sendSession(client, cred1, listOf(OutgoingTransfer(manifest, stream)))
                    }
                }
            }
            t1.join(25_000)
            check(cut1.isFailure && !t1.isAlive) { "Session 1 should fail after cut" }

            val partFile = File(root, "$transferId.part")
            check(partFile.length() == 10L * chunkSize) { "Expected 10 committed chunks, got ${partFile.length()}" }
            RandomAccessFile(partFile, "rw").use { raf ->
                raf.seek(raf.length())
                raf.write(ByteArray(4096) { 0x7E })
                raf.fd.sync()
            }
            File(root, "$transferId.meta.tmp").writeBytes(byteArrayOf(1, 2, 3, 4))

            // Session 2: reopen store (must truncate crash tail back to 10 chunks), advance to 35 chunks, cut again.
            val store2 = IncomingTransferStore(root)
            check(store2.progress(transferId).committedOffset == 10L * chunkSize) { "Crash tail must truncate to checkpoint" }
            val cred2 = PairingCredentials(ByteArray(PairingCredentials.SECRET_BYTES) { 0x22 }, fingerprint)
            val l2 = (serverContext.serverSocketFactory.createServerSocket(0) as SSLServerSocket).apply { soTimeout = 20_000 }
            val t2 = Thread {
                try {
                    (l2.accept() as SSLSocket).use { it.soTimeout = 20_000; TlsTransferReceiver.serveSession(it, store2, cred2) }
                } catch (_: Throwable) {
                } finally {
                    runCatching { l2.close() }
                }
            }.also { it.start() }
            val cut2 = runCatching {
                (TlsContexts.pinnedClientContext(fingerprint).socketFactory
                    .createSocket("127.0.0.1", l2.localPort) as SSLSocket).use { client ->
                    client.soTimeout = 20_000
                    limitedSource(35L * chunkSize).use { stream ->
                        TlsTransferSender.sendSession(client, cred2, listOf(OutgoingTransfer(manifest, stream)))
                    }
                }
            }
            t2.join(25_000)
            check(cut2.isFailure && !t2.isAlive) { "Session 2 should fail at 35 chunks" }

            // Session 3: reopen fresh store, verify resume starts at 35 chunks, complete 16 MiB file.
            val store3 = IncomingTransferStore(root)
            check(store3.progress(transferId).committedOffset == 35L * chunkSize) {
                "Expected 35 chunks committed, got ${store3.progress(transferId).committedOffset}"
            }
            val cred3 = PairingCredentials(ByteArray(PairingCredentials.SECRET_BYTES) { 0x33 }, fingerprint)
            val l3 = (serverContext.serverSocketFactory.createServerSocket(0) as SSLServerSocket).apply { soTimeout = 30_000 }
            val completedFiles = AtomicReference<List<File>?>(null)
            val srvErr3 = AtomicReference<Throwable?>(null)
            val t3 = Thread {
                try {
                    (l3.accept() as SSLSocket).use { peer ->
                        peer.soTimeout = 30_000
                        completedFiles.set(TlsTransferReceiver.serveSession(peer, store3, cred3))
                    }
                } catch (t: Throwable) {
                    srvErr3.set(t)
                } finally {
                    runCatching { l3.close() }
                }
            }.also { it.start() }

            var firstResumeOffset = -1L
            (TlsContexts.pinnedClientContext(fingerprint).socketFactory
                .createSocket("127.0.0.1", l3.localPort) as SSLSocket).use { client ->
                client.soTimeout = 30_000
                FileInputStream(sourceFile).use { stream ->
                    TlsTransferSender.sendSession(client, cred3, listOf(OutgoingTransfer(manifest, stream))) { _, progress ->
                        if (firstResumeOffset < 0L) firstResumeOffset = progress.confirmedBytes
                    }
                }
            }
            t3.join(35_000)
            srvErr3.get()?.let { throw AssertionError("Session 3 failed", it) }
            check(!t3.isAlive)
            check(firstResumeOffset == 35L * chunkSize) { "Expected resume at chunk 35, got $firstResumeOffset" }
            val finalFiles = completedFiles.get() ?: error("No completed files returned")
            check(finalFiles.size == 1 && finalFiles[0].length() == totalSize)
            val destDigest = MessageDigest.getInstance("SHA-256")
            FileInputStream(finalFiles[0]).use { inp ->
                val buf = ByteArray(128 * 1024)
                while (true) {
                    val c = inp.read(buf)
                    if (c < 0) break
                    if (c > 0) destDigest.update(buf, 0, c)
                }
            }
            val actualSha256 = destDigest.digest().joinToString("") { "%02x".format(it) }
            check(actualSha256 == expectedSha256) { "16 MiB SHA-256 mismatch: $actualSha256 != $expectedSha256" }
            check(!File(root, "$transferId.part").exists())
            check(!File(root, "$transferId.meta").exists())
            check(!File(root, "$transferId.meta.tmp").exists())
        } finally {
            sourceFile.delete()
            root.deleteRecursively()
        }
    }

    test("abrupt mid-chunk TLS socket reset preserves last durable checkpoint and resumes") {
        val root = Files.createTempDirectory("ufb-tls-midchunk-").toFile()
        try {
            val chunkSize = TransferProtocol.MIN_CHUNK_SIZE
            val bytes = ByteArray(chunkSize * 3 + 511) { ((it * 19 + 3) % 251).toByte() }
            val transferId = "mid_chunk_reset_01"
            val manifest = TransferManifest(
                transferId = transferId,
                fileName = "mid-chunk-reset.bin",
                fileSize = bytes.size.toLong(),
                chunkSize = chunkSize,
                sha256 = TransferProtocol.sha256Hex(bytes),
            )
            val cred1 = PairingCredentials(ByteArray(PairingCredentials.SECRET_BYTES) { 0x44 }, fingerprint)
            val store1 = IncomingTransferStore(root)
            val l1 = (serverContext.serverSocketFactory.createServerSocket(0) as SSLServerSocket).apply { soTimeout = 15_000 }
            val t1 = Thread {
                try {
                    (l1.accept() as SSLSocket).use { it.soTimeout = 15_000; TlsTransferReceiver.serveSession(it, store1, cred1) }
                } catch (_: Throwable) {
                } finally {
                    runCatching { l1.close() }
                }
            }.also { it.start() }

            val cutResult = runCatching {
                val client = TlsContexts.pinnedClientContext(fingerprint).socketFactory
                    .createSocket("127.0.0.1", l1.localPort) as SSLSocket
                client.soTimeout = 15_000
                val midChunkTrigger = chunkSize + (chunkSize / 2)
                val abruptStream = object : InputStream() {
                    private var pos = 0
                    override fun read(): Int {
                        if (pos >= midChunkTrigger) {
                            runCatching { client.close() }
                            throw IOException("Simulated abrupt mid-chunk socket reset")
                        }
                        return if (pos < bytes.size) bytes[pos++].toInt() and 0xff else -1
                    }
                    override fun read(b: ByteArray, off: Int, len: Int): Int {
                        if (len == 0) return 0
                        if (pos >= midChunkTrigger) {
                            runCatching { client.close() }
                            throw IOException("Simulated abrupt mid-chunk socket reset")
                        }
                        val chunk = minOf(len, midChunkTrigger - pos)
                        System.arraycopy(bytes, pos, b, off, chunk)
                        pos += chunk
                        return chunk
                    }
                }
                client.use { TlsTransferSender.sendSession(it, cred1, listOf(OutgoingTransfer(manifest, abruptStream))) }
            }
            t1.join(20_000)
            check(cutResult.isFailure && !t1.isAlive)

            val store2 = IncomingTransferStore(root)
            check(store2.progress(transferId).committedOffset == chunkSize.toLong()) {
                "Checkpoint must remain at chunk 1 boundary after mid-chunk abort"
            }
            val cred2 = PairingCredentials(ByteArray(PairingCredentials.SECRET_BYTES) { 0x45 }, fingerprint)
            val l2 = (serverContext.serverSocketFactory.createServerSocket(0) as SSLServerSocket).apply { soTimeout = 15_000 }
            val completed = AtomicReference<List<File>?>(null)
            val srvErr = AtomicReference<Throwable?>(null)
            val t2 = Thread {
                try {
                    (l2.accept() as SSLSocket).use { peer ->
                        peer.soTimeout = 15_000
                        completed.set(TlsTransferReceiver.serveSession(peer, store2, cred2))
                    }
                } catch (t: Throwable) {
                    srvErr.set(t)
                } finally {
                    runCatching { l2.close() }
                }
            }.also { it.start() }

            var resumeAt = -1L
            (TlsContexts.pinnedClientContext(fingerprint).socketFactory
                .createSocket("127.0.0.1", l2.localPort) as SSLSocket).use { client ->
                client.soTimeout = 15_000
                TlsTransferSender.sendSession(client, cred2, listOf(OutgoingTransfer(manifest, ByteArrayInputStream(bytes)))) { _, p ->
                    if (resumeAt < 0L) resumeAt = p.confirmedBytes
                }
            }
            t2.join(20_000)
            srvErr.get()?.let { throw AssertionError("Resume after mid-chunk reset failed", it) }
            check(resumeAt == chunkSize.toLong())
            val outFiles = completed.get() ?: error("No completed files")
            check(outFiles.size == 1 && outFiles[0].readBytes().contentEquals(bytes))
        } finally {
            root.deleteRecursively()
        }
    }

    test("concurrent unauthorized sender cannot corrupt or hijack active UFB TLS session") {
        val root = Files.createTempDirectory("ufb-tls-concurrent-").toFile()
        try {
            val bytes = ByteArray(TransferProtocol.MIN_CHUNK_SIZE * 2 + 123) { ((it * 29) % 251).toByte() }
            val manifest = TransferManifest(
                transferId = "concurrent_auth_01",
                fileName = "concurrent-verified.bin",
                fileSize = bytes.size.toLong(),
                chunkSize = TransferProtocol.MIN_CHUNK_SIZE,
                sha256 = TransferProtocol.sha256Hex(bytes),
            )
            val validCreds = PairingCredentials(ByteArray(PairingCredentials.SECRET_BYTES) { 0x61 }, fingerprint)
            val rogueCreds = PairingCredentials(ByteArray(PairingCredentials.SECRET_BYTES) { 0x72 }, fingerprint)
            val store = IncomingTransferStore(root)
            val listener = (serverContext.serverSocketFactory.createServerSocket(0) as SSLServerSocket).apply {
                soTimeout = 15_000
            }
            val authSuccess = AtomicInteger(0)
            val completed = AtomicReference<List<File>?>(null)
            val serverThread = Thread {
                try {
                    var failedAttempts = 0
                    while (authSuccess.get() == 0 && failedAttempts < 5) {
                        val peer = listener.accept() as SSLSocket
                        peer.soTimeout = 15_000
                        var authenticated = false
                        peer.use { socket ->
                            try {
                                val files = TlsTransferReceiver.serveSession(
                                    socket,
                                    store,
                                    validCreds,
                                    onAuthenticated = { authenticated = true },
                                )
                                if (authenticated) {
                                    authSuccess.incrementAndGet()
                                    completed.set(files)
                                }
                            } catch (_: Throwable) {
                                if (!authenticated) failedAttempts++
                            }
                        }
                        if (authenticated) break
                    }
                } finally {
                    runCatching { listener.close() }
                }
            }.also { it.start() }

            val gate = CountDownLatch(1)
            val authOutcome = AtomicReference<Result<List<String>>?>(null)
            val rogueOutcome = AtomicReference<Result<List<String>>?>(null)
            val rogueThread = Thread {
                gate.await()
                rogueOutcome.set(runCatching {
                    val rogueManifest = manifest.copy(transferId = "rogue_hijack_01", fileName = "rogue.bin")
                    (TlsContexts.pinnedClientContext(fingerprint).socketFactory
                        .createSocket("127.0.0.1", listener.localPort) as SSLSocket).use { client ->
                        client.soTimeout = 15_000
                        TlsTransferSender.sendSession(client, rogueCreds, listOf(OutgoingTransfer(rogueManifest, ByteArrayInputStream(bytes))))
                    }
                })
            }.also { it.start() }

            val authThread = Thread {
                gate.await()
                authOutcome.set(runCatching {
                    (TlsContexts.pinnedClientContext(fingerprint).socketFactory
                        .createSocket("127.0.0.1", listener.localPort) as SSLSocket).use { client ->
                        client.soTimeout = 15_000
                        TlsTransferSender.sendSession(client, validCreds, listOf(OutgoingTransfer(manifest, ByteArrayInputStream(bytes))))
                    }
                })
            }.also { it.start() }

            gate.countDown()
            rogueThread.join(20_000)
            authThread.join(20_000)
            serverThread.join(20_000)
            check(!rogueThread.isAlive && !authThread.isAlive && !serverThread.isAlive)
            check(rogueOutcome.get()?.isFailure == true) { "Unauthorized sender must be rejected" }
            check(authOutcome.get()?.isSuccess == true) { "Authorized sender must succeed: ${authOutcome.get()?.exceptionOrNull()}" }
            check(authSuccess.get() == 1)
            val outFiles = completed.get() ?: error("No completed files")
            check(outFiles.size == 1 && outFiles[0].name == "concurrent-verified.bin")
            check(outFiles[0].readBytes().contentEquals(bytes))

            val postClose = runCatching {
                (TlsContexts.pinnedClientContext(fingerprint).socketFactory
                    .createSocket("127.0.0.1", listener.localPort) as SSLSocket).use { client ->
                    client.soTimeout = 5_000
                    TlsTransferSender.sendSession(client, validCreds, listOf(OutgoingTransfer(manifest, ByteArrayInputStream(bytes))))
                }
            }
            check(postClose.isFailure) { "Listener must reject new connections after completing one session" }
        } finally {
            root.deleteRecursively()
        }
    }

    return passed
}
'''

core_tls_src = replace_once(
    core_tls_test,
    core_tls_src,
    "    return passed\n}\n",
    NEW_CORE_TESTS,
    "add 3 P0 reliability tests to core TLS suite",
)
core_tls_test.write_text(core_tls_src, encoding="utf-8")


# 3. Create end-to-end Android TV 11 instrumented test for the primary UFB QR/TLS mode.
tv_qr_test = root / "tv/src/androidTest/java/ru/ufb/tv/UfbTvReceiverInstrumentedTest.kt"
tv_qr_test.parent.mkdir(parents=True, exist_ok=True)
tv_qr_test.write_text(
    r'''package ru.ufb.tv

import android.content.ContentResolver
import android.graphics.Bitmap
import android.graphics.drawable.BitmapDrawable
import android.net.Uri
import android.os.Environment
import android.provider.BaseColumns
import android.provider.MediaStore
import android.view.View
import android.view.ViewGroup
import android.widget.Button
import android.widget.ImageView
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.google.zxing.BinaryBitmap
import com.google.zxing.RGBLuminanceSource
import com.google.zxing.common.HybridBinarizer
import com.google.zxing.qrcode.QRCodeReader
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import ru.ufb.core.TransferManifest
import ru.ufb.core.TransferProtocol
import ru.ufb.core.network.OutgoingTransfer
import ru.ufb.core.network.PairingCredentials
import ru.ufb.core.network.PairingQrOffer
import ru.ufb.core.network.TlsContexts
import ru.ufb.core.network.TlsTransferSender
import java.io.ByteArrayInputStream
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.io.FilterInputStream
import java.io.IOException
import java.security.MessageDigest
import javax.net.ssl.SSLSocket

@RunWith(AndroidJUnit4::class)
class UfbTvReceiverInstrumentedTest {
    @Test
    fun ufbQrReceiver_largeFileCrashResumeAndConcurrentSenderIsolation() {
        val scenario = ActivityScenario.launch(TvMainActivity::class.java)
        val targetFileName = "ufb-qr-crash-resume-${System.currentTimeMillis()}.bin"
        val transferId = "ufb_tv_qr_e2e_${System.currentTimeMillis()}"
        var sourceTempFile: File? = null
        var receivedDir: File? = null
        try {
            lateinit var startButtonText: String
            scenario.onActivity { activity ->
                val storage = activity.getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS) ?: activity.filesDir
                receivedDir = File(storage, "UFB-Received")
                val btn = findButton(activity.window.decorView, "Запустить приём на 2 минуты")
                assertNotNull("Primary UFB start button missing", btn)
                startButtonText = btn!!.text.toString()
                btn.performClick()
            }
            assertEquals("Запустить приём на 2 минуты", startButtonText)

            val (qrUri1, offer1) = awaitDecodedQrOffer(scenario, previousUri = null)

            // Build a 4 MiB + 7 777 B deterministic file (~17 chunks at DEFAULT_CHUNK_SIZE).
            val chunkSize = TransferProtocol.DEFAULT_CHUNK_SIZE
            val totalSize = 4L * 1024L * 1024L + 7_777L
            val tempFile = File.createTempFile("ufb-tv-e2e-", ".bin")
            sourceTempFile = tempFile
            val srcDigest = MessageDigest.getInstance("SHA-256")
            FileOutputStream(tempFile).use { out ->
                val buf = ByteArray(256 * 1024)
                var written = 0L
                var seq = 1
                while (written < totalSize) {
                    val toWrite = minOf(buf.size.toLong(), totalSize - written).toInt()
                    for (i in 0 until toWrite) {
                        buf[i] = (((seq * 53) + (i * 11)) % 251).toByte()
                    }
                    out.write(buf, 0, toWrite)
                    srcDigest.update(buf, 0, toWrite)
                    written += toWrite
                    seq++
                }
            }
            val expectedSha256 = srcDigest.digest().joinToString("") { "%02x".format(it) }
            val manifest = TransferManifest(
                transferId = transferId,
                fileName = targetFileName,
                fileSize = totalSize,
                chunkSize = chunkSize,
                sha256 = expectedSha256,
            )

            // 1. Unauthorized peer must be rejected without interrupting the active offer.
            val rogueCredentials = PairingCredentials(ByteArray(PairingCredentials.SECRET_BYTES) { 0x5A }, offer1.certificateSha256)
            val rogueBytes = "rogue-attempt".toByteArray(Charsets.UTF_8)
            val rogueManifest = TransferManifest(
                transferId = "rogue_e2e_${System.currentTimeMillis()}",
                fileName = "rogue-should-not-exist.txt",
                fileSize = rogueBytes.size.toLong(),
                chunkSize = TransferProtocol.MIN_CHUNK_SIZE,
                sha256 = TransferProtocol.sha256Hex(rogueBytes),
            )
            val rogueAttempt = runCatching {
                (TlsContexts.pinnedClientContext(offer1.certificateSha256).socketFactory
                    .createSocket("127.0.0.1", offer1.port) as SSLSocket).use { client ->
                    client.soTimeout = 15_000
                    TlsTransferSender.sendSession(
                        client,
                        rogueCredentials,
                        listOf(OutgoingTransfer(rogueManifest, ByteArrayInputStream(rogueBytes))),
                    )
                }
            }
            assertTrue("Unauthorized UFB client must fail pairing auth", rogueAttempt.isFailure)

            // 2. Authorized sender starts 4 MiB upload and disconnects after chunk 6 ACK.
            val cutAfterBytes = 6L * chunkSize
            val cutAttempt = runCatching {
                (TlsContexts.pinnedClientContext(offer1.certificateSha256).socketFactory
                    .createSocket("127.0.0.1", offer1.port) as SSLSocket).use { client ->
                    client.soTimeout = 20_000
                    val cutStream = object : FilterInputStream(FileInputStream(tempFile)) {
                        private var readSoFar = 0L
                        override fun skip(n: Long): Long {
                            if (n <= 0L) return 0L
                            if (readSoFar >= cutAfterBytes) throw IOException("Simulated cut at chunk 6")
                            val allowed = minOf(n, cutAfterBytes - readSoFar)
                            val skipped = super.skip(allowed)
                            if (skipped > 0L) readSoFar += skipped
                            return skipped
                        }
                        override fun read(): Int {
                            if (readSoFar >= cutAfterBytes) throw IOException("Simulated cut at chunk 6")
                            val v = super.read()
                            if (v >= 0) readSoFar++
                            return v
                        }
                        override fun read(b: ByteArray, off: Int, len: Int): Int {
                            if (len == 0) return 0
                            if (readSoFar >= cutAfterBytes) throw IOException("Simulated cut at chunk 6")
                            val allowed = minOf(len.toLong(), cutAfterBytes - readSoFar).toInt()
                            val n = super.read(b, off, allowed)
                            if (n > 0) readSoFar += n
                            return n
                        }
                    }
                    cutStream.use { stream ->
                        TlsTransferSender.sendSession(
                            client,
                            offer1.credentials(),
                            listOf(OutgoingTransfer(manifest, stream)),
                        )
                    }
                }
            }
            assertTrue("Interrupted session must throw cleanly on sender", cutAttempt.isFailure)

            // Wait for TvMainActivity receiver loop to reset after consuming the interrupted session.
            awaitStartButtonEnabled(scenario)
            assertFalse("Partial interrupted file must not be in Downloads", mediaStoreContains(scenario, targetFileName))

            // 3. Simulate receiver crash between fd.sync() tail write and atomic checkpoint update.
            val stageDir = receivedDir ?: error("UFB-Received directory unresolved")
            val partFile = File(stageDir, "$transferId.part")
            val metaFile = File(stageDir, "$transferId.meta")
            assertTrue("Partial file must exist after interrupt", partFile.isFile)
            assertTrue("Metadata checkpoint must exist after interrupt", metaFile.isFile)
            assertEquals("Expected exact 6 chunks persisted on TV", cutAfterBytes, partFile.length())
            FileOutputStream(partFile, true).use { extra ->
                extra.write(ByteArray(2048) { 0x3C })
                extra.fd.sync()
            }
            File(stageDir, "$transferId.meta.tmp").writeBytes(byteArrayOf(7, 8, 9))

            // 4. Restart TV QR receiver, scan fresh offer2, verify resume starts at chunk 6, and complete.
            scenario.onActivity { activity ->
                val btn = findButton(activity.window.decorView, "Запустить приём на 2 минуты")!!
                assertTrue(btn.isEnabled)
                btn.performClick()
            }
            val (qrUri2, offer2) = awaitDecodedQrOffer(scenario, previousUri = qrUri1)
            assertNotEquals("Each receiver start must rotate its one-time QR offer", qrUri1, qrUri2)

            var firstConfirmedOffset = -1L
            (TlsContexts.pinnedClientContext(offer2.certificateSha256).socketFactory
                .createSocket("127.0.0.1", offer2.port) as SSLSocket).use { client ->
                client.soTimeout = 30_000
                FileInputStream(tempFile).use { stream ->
                    val completedNames = TlsTransferSender.sendSession(
                        client,
                        offer2.credentials(),
                        listOf(OutgoingTransfer(manifest, stream)),
                    ) { _, progress ->
                        if (firstConfirmedOffset < 0L) firstConfirmedOffset = progress.confirmedBytes
                    }
                    assertEquals(listOf(targetFileName), completedNames)
                }
            }
            assertEquals("TV must resume exactly from chunk 6 after crash tail truncation", cutAfterBytes, firstConfirmedOffset)

            // 5. Verify final file size & SHA-256 in MediaStore.Downloads and zero leftover staging files.
            val published = awaitPublishedFile(scenario, targetFileName)
            assertEquals(totalSize.toInt(), published.size)
            assertEquals(expectedSha256, sha256(published))
            awaitStartButtonEnabled(scenario)
            assertFalse("Temporary .part must be cleaned after completion", partFile.exists())
            assertFalse("Checkpoint .meta must be cleaned after completion", metaFile.exists())
            assertFalse("Orphaned .meta.tmp must be cleaned after completion", File(stageDir, "$transferId.meta.tmp").exists())
        } finally {
            sourceTempFile?.delete()
            receivedDir?.let { dir ->
                File(dir, "$transferId.part").delete()
                File(dir, "$transferId.meta").delete()
                File(dir, "$transferId.meta.tmp").delete()
            }
            scenario.onActivity { activity ->
                cleanupDownload(activity.contentResolver, targetFileName)
            }
            scenario.close()
        }
    }

    private fun awaitDecodedQrOffer(
        scenario: ActivityScenario<TvMainActivity>,
        previousUri: String?,
    ): Pair<String, PairingQrOffer> {
        val deadline = System.currentTimeMillis() + 30_000
        while (System.currentTimeMillis() < deadline) {
            var snapshot: Bitmap? = null
            scenario.onActivity { activity ->
                val img = readQrImage(activity)
                if (img.visibility == View.VISIBLE) {
                    val bmp = (img.drawable as? BitmapDrawable)?.bitmap
                    if (bmp != null && !bmp.isRecycled) {
                        snapshot = bmp.copy(Bitmap.Config.ARGB_8888, false)
                    }
                }
            }
            val bmp = snapshot
            if (bmp != null) {
                val decoded = try {
                    decodeQrBitmap(bmp)
                } catch (_: Exception) {
                    null
                } finally {
                    bmp.recycle()
                }
                if (decoded != null && decoded.startsWith("ufb://pair?") && decoded != previousUri) {
                    return decoded to PairingQrOffer.parse(decoded, System.currentTimeMillis() / 1000L)
                }
            }
            Thread.sleep(150)
        }
        error("TV receiver did not display a fresh decodable UFB QR offer within 30s")
    }

    private fun decodeQrBitmap(bitmap: Bitmap): String {
        val width = bitmap.width
        val height = bitmap.height
        val pixels = IntArray(width * height)
        bitmap.getPixels(pixels, 0, width, 0, 0, width, height)
        val source = RGBLuminanceSource(width, height, pixels)
        val binary = BinaryBitmap(HybridBinarizer(source))
        return QRCodeReader().decode(binary).text
    }

    private fun awaitStartButtonEnabled(scenario: ActivityScenario<TvMainActivity>) {
        val deadline = System.currentTimeMillis() + 20_000
        while (System.currentTimeMillis() < deadline) {
            var enabled = false
            scenario.onActivity { activity ->
                val btn = findButton(activity.window.decorView, "Запустить приём на 2 минуты")
                enabled = btn?.isEnabled == true
            }
            if (enabled) return
            Thread.sleep(100)
        }
        error("TV startButton did not become re-enabled within 20s")
    }

    private fun readQrImage(activity: TvMainActivity): ImageView {
        val field = TvMainActivity::class.java.getDeclaredField("qrImage")
        field.isAccessible = true
        return field.get(activity) as ImageView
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
        val deadline = System.currentTimeMillis() + 25_000
        while (System.currentTimeMillis() < deadline) {
            var bytes: ByteArray? = null
            scenario.onActivity { activity ->
                queryDownload(activity.contentResolver, fileName)?.let { uri ->
                    bytes = activity.contentResolver.openInputStream(uri)?.use { it.readBytes() }
                }
            }
            if (bytes != null) return bytes!!
            Thread.sleep(150)
        }
        error("Verified UFB QR file was not published to Downloads: $fileName")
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
''',
    encoding="utf-8",
)

print("UFB CI #164 reliability hardening (crash tail/16 MiB core tests, concurrent isolation, .meta.tmp cleanup, and TV QR E2E instrumentation) applied: PASS")
