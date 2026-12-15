from pathlib import Path
import sys

root = Path(sys.argv[1])
target = root / "core/src/test/kotlin/ru/ufb/core/network/TlsTransferIntegrationSelfTest.kt"
source = target.read_text(encoding="utf-8")


def replace_once(old: str, new: str, label: str) -> None:
    global source
    count = source.count(old)
    if count != 1:
        raise SystemExit(f"{target}: {label}: expected exactly one anchor, found {count}")
    source = source.replace(old, new, 1)


replace_once(
    "import java.io.FileInputStream\n",
    "import java.io.FileInputStream\n"
    "import java.io.IOException\n"
    "import java.io.InputStream\n",
    "interruption test imports",
)

replace_once(
    '    test("one authenticated TLS session transfers a batch and consumes one offer") {\n',
    r'''    test("TLS disconnect after receiver ACK resumes from durable checkpoint and verifies final SHA-256") {
        val root = Files.createTempDirectory("ufb-tls-interruption-resume-").toFile()
        try {
            val chunkSize = TransferProtocol.MIN_CHUNK_SIZE
            val bytes = ByteArray(chunkSize * 2 + 777) { (it * 43 % 251).toByte() }
            val manifest = TransferManifest(
                transferId = "tls_cut_resume_123",
                fileName = "interrupted-transfer.bin",
                fileSize = bytes.size.toLong(),
                chunkSize = chunkSize,
                sha256 = TransferProtocol.sha256Hex(bytes),
            )
            val secret = ByteArray(PairingCredentials.SECRET_BYTES) { (it * 17 + 11).toByte() }
            val credentials = PairingCredentials(secret, fingerprint)
            val firstStore = IncomingTransferStore(root)
            val firstListener = serverContext.serverSocketFactory.createServerSocket(0) as SSLServerSocket
            firstListener.soTimeout = 10_000
            val firstServerFailure = AtomicReference<Throwable?>(null)
            val firstServerThread = Thread {
                try {
                    (firstListener.accept() as SSLSocket).use { accepted ->
                        accepted.soTimeout = 15_000
                        val result = runCatching {
                            TlsTransferReceiver.serveOne(accepted, firstStore, credentials)
                        }
                        firstServerFailure.set(
                            result.exceptionOrNull()
                                ?: IllegalStateException("First TLS session unexpectedly completed"),
                        )
                    }
                } catch (failure: Throwable) {
                    firstServerFailure.set(failure)
                } finally {
                    runCatching { firstListener.close() }
                }
            }
            firstServerThread.start()

            // The sender reads the next chunk only after it has received the ACK for this one.
            // Throwing on the second read therefore cuts the real TLS session after a committed chunk.
            val interruptedSource = object : InputStream() {
                private var position = 0

                private fun failAfterCommittedChunk() {
                    if (position >= chunkSize) {
                        throw IOException("Injected sender interruption after receiver ACK")
                    }
                }

                override fun read(): Int {
                    failAfterCommittedChunk()
                    return bytes[position++].toInt() and 0xff
                }

                override fun read(buffer: ByteArray, offset: Int, length: Int): Int {
                    if (length == 0) return 0
                    failAfterCommittedChunk()
                    val count = minOf(length, chunkSize - position)
                    bytes.copyInto(buffer, offset, position, position + count)
                    position += count
                    return count
                }
            }

            val firstSend = runCatching {
                (TlsContexts.pinnedClientContext(fingerprint).socketFactory
                    .createSocket("127.0.0.1", firstListener.localPort) as SSLSocket).use { client ->
                    client.soTimeout = 15_000
                    TlsTransferSender.send(client, credentials, manifest, interruptedSource)
                }
            }
            check(firstSend.isFailure) { "Injected interruption did not terminate the first TLS session" }
            firstServerThread.join(20_000)
            check(!firstServerThread.isAlive) { "First receiver session did not stop after disconnect" }
            check(firstServerFailure.get() != null) { "Receiver did not observe the interrupted TLS session" }

            val committed = firstStore.progress(manifest.transferId).committedOffset
            check(committed == chunkSize.toLong()) {
                "Receiver checkpoint must equal the first acknowledged chunk, got $committed"
            }

            // Reopen the production store to model a TV process restart before the retry.
            val restartedStore = IncomingTransferStore(root)
            check(restartedStore.progress(manifest.transferId).committedOffset == chunkSize.toLong()) {
                "Committed receiver checkpoint did not survive store restart"
            }

            val secondListener = serverContext.serverSocketFactory.createServerSocket(0) as SSLServerSocket
            secondListener.soTimeout = 10_000
            val secondServerFailure = AtomicReference<Throwable?>(null)
            val received = AtomicReference<java.io.File?>(null)
            val secondServerThread = Thread {
                try {
                    (secondListener.accept() as SSLSocket).use { accepted ->
                        accepted.soTimeout = 15_000
                        received.set(TlsTransferReceiver.serveOne(accepted, restartedStore, credentials))
                    }
                } catch (failure: Throwable) {
                    secondServerFailure.set(failure)
                } finally {
                    runCatching { secondListener.close() }
                }
            }
            secondServerThread.start()

            val finalName = (TlsContexts.pinnedClientContext(fingerprint).socketFactory
                .createSocket("127.0.0.1", secondListener.localPort) as SSLSocket).use { client ->
                client.soTimeout = 15_000
                TlsTransferSender.send(client, credentials, manifest, ByteArrayInputStream(bytes))
            }
            secondServerThread.join(20_000)
            check(!secondServerThread.isAlive) { "Resumed receiver session did not finish" }
            secondServerFailure.get()?.let { throw AssertionError("Resumed receiver failed", it) }
            val finalFile = received.get() ?: error("Resumed receiver returned no completed file")
            check(finalName == manifest.fileName)
            check(finalFile.isFile && finalFile.readBytes().contentEquals(bytes)) {
                "Resumed file bytes differ from the original source"
            }
            check(TransferProtocol.sha256Hex(finalFile.readBytes()) == manifest.sha256) {
                "Resumed file SHA-256 differs from the manifest"
            }
        } finally {
            root.deleteRecursively()
        }
    }

    test("one authenticated TLS session transfers a batch and consumes one offer") {
''',
    "insert active TLS interruption/resume test",
)

target.write_text(source, encoding="utf-8")
print("UFB active TLS interruption/resume regression test installed: real loopback TLS disconnect after receiver ACK, durable checkpoint reopen, second TLS resume, byte-for-byte and SHA-256 verification")
