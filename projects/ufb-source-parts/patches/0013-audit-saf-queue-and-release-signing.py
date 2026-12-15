from pathlib import Path
import sys

root = Path(sys.argv[1])


def replace_once(path: Path, source: str, old: str, new: str, label: str) -> str:
    count = source.count(old)
    if count != 1:
        raise SystemExit(f"{path}: {label}: expected exactly one anchor, found {count}")
    return source.replace(old, new, 1)


# 1. Pure JVM-testable SAF queue codec & error classifier for :mobile.
codec_file = root / "mobile/src/main/java/ru/ufb/mobile/queue/SendQueueCodec.kt"
codec_file.parent.mkdir(parents=True, exist_ok=True)
codec_file.write_text(
    r'''package ru.ufb.mobile.queue

import org.json.JSONArray
import org.json.JSONObject
import java.io.FileNotFoundException

/** Pure Kotlin/JDK queue codec and SAF error classifier, unit-tested on JVM without Android stubs. */
object SendQueueCodec {
    data class DecodedQueue(val deviceId: String, val uris: List<String>)

    enum class AccessErrorKind {
        PERMISSION_REVOKED,
        FILE_MISSING,
        IO_OR_PROVIDER_ERROR,
    }

    fun validateContentUri(raw: String): String {
        val trimmed = raw.trim()
        require(trimmed.startsWith("content://")) {
            "Разрешены только SAF content:// URI документов"
        }
        val afterScheme = trimmed.removePrefix("content://")
        require(afterScheme.isNotBlank() && !afterScheme.startsWith("/")) {
            "Некорректный SAF content:// URI: отсутствует authority"
        }
        require(trimmed.none { it == '\u0000' || it == '\r' || it == '\n' || Character.isISOControl(it) }) {
            "URI очереди содержит недопустимые управляющие символы"
        }
        return trimmed
    }

    fun encode(deviceId: String, uriStrings: List<String>, maxFiles: Int): String {
        require(deviceId.isNotBlank()) { "Не указан идентификатор приёмника для очереди" }
        require(uriStrings.isNotEmpty() && uriStrings.size <= maxFiles) { "Недопустимый размер очереди" }
        val encodedUris = JSONArray().apply {
            uriStrings.forEach { put(validateContentUri(it)) }
        }
        return JSONObject()
            .put("version", 1)
            .put("deviceId", deviceId)
            .put("uris", encodedUris)
            .toString()
    }

    fun decode(raw: String, maxFiles: Int): DecodedQueue {
        val record = JSONObject(raw)
        require(record.optInt("version") == 1) { "Неизвестная версия сохранённой очереди" }
        val deviceId = record.optString("deviceId", "").trim()
        require(deviceId.isNotEmpty()) { "Повреждённая очередь: пустой идентификатор приёмника" }
        val encoded = record.getJSONArray("uris")
        require(encoded.length() in 1..maxFiles) { "Повреждённая очередь: неверное число файлов" }
        val uris = (0 until encoded.length()).map { index ->
            val value = encoded.opt(index)
            require(value is String) { "Повреждённая очередь: некорректный элемент URI" }
            validateContentUri(value)
        }
        return DecodedQueue(deviceId, uris)
    }

    fun countMissingPersistedReadGrants(queueUris: List<String>, persistedReadUris: Set<String>): Int =
        queueUris.count { it.startsWith("content://") && it !in persistedReadUris }

    fun selectPersistedGrantsToRelease(queueUris: List<String>, persistedReadUris: Set<String>): List<String> =
        queueUris.distinct().filter { it.startsWith("content://") && it in persistedReadUris }

    fun classifyAccessError(error: Throwable): AccessErrorKind {
        var current: Throwable? = error
        while (current != null) {
            when (current) {
                is SecurityException -> return AccessErrorKind.PERMISSION_REVOKED
                is FileNotFoundException -> return AccessErrorKind.FILE_MISSING
            }
            current = current.cause
        }
        return AccessErrorKind.IO_OR_PROVIDER_ERROR
    }

    fun describeAccessError(error: Throwable): String = when (classifyAccessError(error)) {
        AccessErrorKind.PERMISSION_REVOKED ->
            "Android отозвал постоянное разрешение на один из исходных файлов. Очередь сохранена; очистите её и выберите файлы заново."
        AccessErrorKind.FILE_MISSING ->
            "Один из исходных файлов был удалён или перемещён. Очередь сохранена; очистите её и выберите актуальные файлы."
        AccessErrorKind.IO_OR_PROVIDER_ERROR ->
            "Провайдер документов временно не открывает файл (${error.message ?: error.javaClass.simpleName}). Очередь сохранена."
    }
}
''',
    encoding="utf-8",
)


# 2. JVM unit tests covering queue serialization, validation, SAF URI grants, and error classification.
test_file = root / "mobile/src/test/java/ru/ufb/mobile/queue/SendQueueCodecTest.kt"
test_file.parent.mkdir(parents=True, exist_ok=True)
test_file.write_text(
    r'''package ru.ufb.mobile.queue

import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test
import java.io.FileNotFoundException

class SendQueueCodecTest {
    @Test
    fun encodeAndDecode_roundTripsValidContentUris() {
        val uris = (1..16).map { "content://com.android.externalstorage.documents/document/primary%3Af$it.bin" }
        val raw = SendQueueCodec.encode("tv-device-1", uris, maxFiles = 16)
        val decoded = SendQueueCodec.decode(raw, maxFiles = 16)
        assertEquals("tv-device-1", decoded.deviceId)
        assertEquals(uris, decoded.uris)
    }

    @Test
    fun decode_rejectsCorruptJsonVersionBlankDeviceIdAndInvalidCount() {
        assertThrows(Exception::class.java) {
            SendQueueCodec.decode("{not-json", maxFiles = 16)
        }
        assertThrows(IllegalArgumentException::class.java) {
            SendQueueCodec.decode(
                """{"version":2,"deviceId":"tv-1","uris":["content://provider/doc/1"]}""",
                maxFiles = 16,
            )
        }
        assertThrows(IllegalArgumentException::class.java) {
            SendQueueCodec.decode(
                """{"version":1,"deviceId":"   ","uris":["content://provider/doc/1"]}""",
                maxFiles = 16,
            )
        }
        assertThrows(IllegalArgumentException::class.java) {
            SendQueueCodec.decode(
                """{"version":1,"deviceId":"tv-1","uris":[]}""",
                maxFiles = 16,
            )
        }
        val seventeen = (1..17).joinToString(",") { "\"content://provider/doc/$it\"" }
        assertThrows(IllegalArgumentException::class.java) {
            SendQueueCodec.decode(
                """{"version":1,"deviceId":"tv-1","uris":[$seventeen]}""",
                maxFiles = 16,
            )
        }
    }

    @Test
    fun decode_rejectsNonContentAndUnsafeUriSchemes() {
        val badUris = listOf(
            "http://example.com/file.bin",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "content:///missing-authority",
            "",
            "content://provider/doc/1\nbad",
        )
        for (bad in badUris) {
            assertThrows(IllegalArgumentException::class.java) {
                SendQueueCodec.decode(
                    """{"version":1,"deviceId":"tv-1","uris":[${org.json.JSONObject.quote(bad)}]}""",
                    maxFiles = 16,
                )
            }
        }
    }

    @Test
    fun persistedGrantHelpers_countMissingAndSelectOnlyHeldToRelease() {
        val queue = listOf(
            "content://provider/a",
            "content://provider/b",
            "content://provider/a",
            "file:///ignored-scheme",
        )
        val persisted = setOf("content://provider/a", "content://other/unrelated")
        assertEquals(2, SendQueueCodec.countMissingPersistedReadGrants(queue, persisted))
        assertEquals(
            listOf("content://provider/a"),
            SendQueueCodec.selectPersistedGrantsToRelease(queue, persisted),
        )
    }

    @Test
    fun classifyAccessError_distinguishesSecurityMissingAndIo() {
        assertEquals(
            SendQueueCodec.AccessErrorKind.PERMISSION_REVOKED,
            SendQueueCodec.classifyAccessError(SecurityException("revoked")),
        )
        assertEquals(
            SendQueueCodec.AccessErrorKind.FILE_MISSING,
            SendQueueCodec.classifyAccessError(RuntimeException(FileNotFoundException("gone"))),
        )
        assertEquals(
            SendQueueCodec.AccessErrorKind.IO_OR_PROVIDER_ERROR,
            SendQueueCodec.classifyAccessError(IllegalStateException("binder failure")),
        )
    }
}
''',
    encoding="utf-8",
)


# 3. Harden MainActivity.kt SAF queue lifecycle, grant cleanup, active-transfer guards, and Intent launch error handling.
main_activity = root / "mobile/src/main/java/ru/ufb/mobile/MainActivity.kt"
src = main_activity.read_text(encoding="utf-8")

src = replace_once(
    main_activity,
    src,
    "import ru.ufb.mobile.network.UfbNsdDiscovery\n",
    "import ru.ufb.mobile.network.UfbNsdDiscovery\nimport ru.ufb.mobile.queue.SendQueueCodec\n",
    "SendQueueCodec import",
)

src = replace_once(
    main_activity,
    src,
    '''    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handleIncomingIntent(intent)
    }
''',
    '''    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handleIncomingIntent(intent)
    }

    override fun onResume() {
        super.onResume()
        renderSavedQueue()
    }
''',
    "onResume queue refresh",
)

src = replace_once(
    main_activity,
    src,
    '''        startActivityForResult(pick, pickFilesForUfbRequest)
    }

    private fun chooseFilesForSystemShare() {
        val pick = Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = "*/*"
            putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        startActivityForResult(pick, pickFilesForShareRequest)
    }''',
    '''        try {
            startActivityForResult(pick, pickFilesForUfbRequest)
        } catch (error: Exception) {
            status.text = "Не удалось открыть выбор документов: ${error.message ?: error.javaClass.simpleName}"
        }
    }

    private fun chooseFilesForSystemShare() {
        val pick = Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = "*/*"
            putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        try {
            startActivityForResult(pick, pickFilesForShareRequest)
        } catch (error: Exception) {
            status.text = "Не удалось открыть выбор документов: ${error.message ?: error.javaClass.simpleName}"
        }
    }''',
    "safe startActivityForResult in document pickers",
)

src = replace_once(
    main_activity,
    src,
    '''            pickFilesForUfbRequest -> {
                distinct.forEach { uri ->
                    runCatching { contentResolver.takePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION) }
                }
                if (distinct.size > MAX_SESSION_FILES) {
                    status.text = "За одну сессию можно отправить не более $MAX_SESSION_FILES файлов. Выберите меньше файлов."
                    return
                }
                choosePairedPeer(distinct)
            }''',
    '''            pickFilesForUfbRequest -> {
                if (distinct.size > MAX_SESSION_FILES) {
                    status.text = "За одну сессию можно отправить не более $MAX_SESSION_FILES файлов. Выберите меньше файлов."
                    return
                }
                val canPersistReadGrant = (data.flags and Intent.FLAG_GRANT_READ_URI_PERMISSION) != 0
                val hasSavedQueue = getSharedPreferences(SEND_QUEUE_PREFS, MODE_PRIVATE).contains(SEND_QUEUE_KEY)
                if (canPersistReadGrant && !hasSavedQueue) {
                    distinct.forEach { uri ->
                        runCatching { contentResolver.takePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION) }
                    }
                }
                choosePairedPeer(distinct)
            }''',
    "bounded SAF persisted grant acquisition",
)

src = replace_once(
    main_activity,
    src,
    '''    private fun saveSendQueue(deviceId: String, uris: List<Uri>) {
        require(uris.isNotEmpty() && uris.size <= MAX_SESSION_FILES) { "Недопустимый размер очереди" }
        val encodedUris = JSONArray().apply { uris.forEach { put(it.toString()) } }
        val record = JSONObject().put("version", 1).put("deviceId", deviceId).put("uris", encodedUris)
        val preferences = getSharedPreferences(SEND_QUEUE_PREFS, MODE_PRIVATE)
        check(!preferences.contains(SEND_QUEUE_KEY)) {
            "Уже есть сохранённая очередь. Сначала продолжите её или очистите вручную."
        }
        preferences.edit()
            .putString(SEND_QUEUE_KEY, record.toString()).commit()
            .also { if (!it) throw IllegalStateException("Не удалось записать очередь в память телефона") }
    }

    private fun readSendQueue(): Pair<String, List<Uri>>? {
        val raw = getSharedPreferences(SEND_QUEUE_PREFS, MODE_PRIVATE).getString(SEND_QUEUE_KEY, null)
            ?: return null
        val record = JSONObject(raw)
        require(record.optInt("version") == 1) { "Неизвестная версия сохранённой очереди" }
        val deviceId = record.getString("deviceId")
        val encoded = record.getJSONArray("uris")
        require(encoded.length() in 1..MAX_SESSION_FILES) { "Повреждённая очередь: неверное число файлов" }
        val uris = (0 until encoded.length()).map { Uri.parse(encoded.getString(it)) }
        return deviceId to uris
    }

    private fun clearSendQueue() {
        val cleared = getSharedPreferences(SEND_QUEUE_PREFS, MODE_PRIVATE)
            .edit().remove(SEND_QUEUE_KEY).commit()
        check(cleared) { "Не удалось удалить сохранённую очередь из памяти телефона" }
    }''',
    '''    private fun saveSendQueue(deviceId: String, uris: List<Uri>) {
        require(uris.isNotEmpty() && uris.size <= MAX_SESSION_FILES) { "Недопустимый размер очереди" }
        val preferences = getSharedPreferences(SEND_QUEUE_PREFS, MODE_PRIVATE)
        check(!preferences.contains(SEND_QUEUE_KEY)) {
            "Уже есть сохранённая очередь. Сначала продолжите её или очистите вручную."
        }
        val serialized = SendQueueCodec.encode(deviceId, uris.map(Uri::toString), MAX_SESSION_FILES)
        preferences.edit()
            .putString(SEND_QUEUE_KEY, serialized).commit()
            .also { if (!it) throw IllegalStateException("Не удалось записать очередь в память телефона") }
    }

    private fun readSendQueue(): Pair<String, List<Uri>>? {
        val raw = getSharedPreferences(SEND_QUEUE_PREFS, MODE_PRIVATE).getString(SEND_QUEUE_KEY, null)
            ?: return null
        val decoded = SendQueueCodec.decode(raw, MAX_SESSION_FILES)
        return decoded.deviceId to decoded.uris.map(Uri::parse)
    }

    private fun clearSendQueue() {
        val urisToRelease = runCatching { readSendQueue()?.second.orEmpty() }.getOrDefault(emptyList())
        val cleared = getSharedPreferences(SEND_QUEUE_PREFS, MODE_PRIVATE)
            .edit().remove(SEND_QUEUE_KEY).commit()
        check(cleared) { "Не удалось удалить сохранённую очередь из памяти телефона" }
        releasePersistedReadGrants(urisToRelease)
    }

    private fun releasePersistedReadGrants(uris: List<Uri>) {
        if (uris.isEmpty()) return
        val persistedReadUris = runCatching {
            contentResolver.persistedUriPermissions
                .asSequence()
                .filter { it.isReadPermission }
                .map { it.uri.toString() }
                .toSet()
        }.getOrDefault(emptySet())
        SendQueueCodec.selectPersistedGrantsToRelease(uris.map(Uri::toString), persistedReadUris)
            .forEach { raw ->
                runCatching {
                    contentResolver.releasePersistableUriPermission(
                        Uri.parse(raw),
                        Intent.FLAG_GRANT_READ_URI_PERMISSION,
                    )
                }
            }
    }''',
    "SendQueueCodec integration in queue persistence",
)

src = replace_once(
    main_activity,
    src,
    '''    private fun countUrisWithoutPersistedReadGrant(uris: List<Uri>): Int {
        val persistedReadUris = contentResolver.persistedUriPermissions
            .asSequence()
            .filter { it.isReadPermission }
            .map { it.uri }
            .toSet()
        return uris.count { it.scheme == "content" && it !in persistedReadUris }
    }

    private fun resumeSavedQueue() {
        val queue = try { readSendQueue() } catch (error: Exception) {''',
    '''    private fun countUrisWithoutPersistedReadGrant(uris: List<Uri>): Int {
        val persistedReadUris = contentResolver.persistedUriPermissions
            .asSequence()
            .filter { it.isReadPermission }
            .map { it.uri.toString() }
            .toSet()
        return SendQueueCodec.countMissingPersistedReadGrants(uris.map(Uri::toString), persistedReadUris)
    }

    private fun resumeSavedQueue() {
        if (sendInProgress.get()) {
            status.text = "Передача уже выполняется."
            return
        }
        val queue = try { readSendQueue() } catch (error: Exception) {''',
    "SAF persisted grant counting and active-send guard",
)

src = replace_once(
    main_activity,
    src,
    '''        try {
            uris.forEach { uri ->
                contentResolver.openFileDescriptor(uri, "r")?.close()
                    ?: throw IllegalStateException("Нет доступа к одному из исходных файлов: $uri")
            }
        } catch (error: Exception) {
            status.text = "Нет доступа к исходным файлам. Очередь сохранена; выберите файлы заново после очистки очереди."
            return
        }
        sendFilesToPeer(peer, uris, persistQueue = false)
    }

    private fun confirmClearSavedQueue() {
        AlertDialog.Builder(this)
            .setTitle("Очистить очередь?")
            .setMessage("Список файлов будет удалён с телефона. Уже принятые телевизором части файлов не удаляются.")
            .setPositiveButton("Очистить") { _, _ ->
                val clearResult = runCatching { clearSendQueue() }''',
    '''        try {
            uris.forEach { uri ->
                contentResolver.openInputStream(uri)?.use { }
                    ?: throw java.io.FileNotFoundException("Нет доступа к одному из исходных файлов: $uri")
            }
        } catch (error: Exception) {
            status.text = SendQueueCodec.describeAccessError(error)
            return
        }
        sendFilesToPeer(peer, uris, persistQueue = false)
    }

    private fun confirmClearSavedQueue() {
        if (sendInProgress.get()) {
            status.text = "Сначала приостановите активную передачу, затем очистите очередь."
            return
        }
        AlertDialog.Builder(this)
            .setTitle("Очистить очередь?")
            .setMessage("Список файлов будет удалён с телефона. Уже принятые телевизором части файлов не удаляются.")
            .setPositiveButton("Очистить") { _, _ ->
                if (sendInProgress.get()) {
                    status.text = "Сначала приостановите активную передачу, затем очистите очередь."
                    return@setPositiveButton
                }
                val clearResult = runCatching { clearSendQueue() }''',
    "SAF input stream accessibility check and clear guard",
)

src = replace_once(
    main_activity,
    src,
    '''        }.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        startActivity(Intent.createChooser(intent, "Передать файлы"))
    }''',
    '''        }.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        try {
            startActivity(Intent.createChooser(intent, "Передать файлы"))
        } catch (error: Exception) {
            status.text = "Не удалось открыть системное меню обмена: ${error.message ?: error.javaClass.simpleName}"
        }
    }''',
    "safe chooser startActivity",
)

src = replace_once(
    main_activity,
    src,
    '''    private fun queryDisplayName(uri: Uri): String? {
        contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { cursor ->
            if (cursor.moveToFirst()) {
                val index = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                if (index >= 0) return cursor.getString(index)
            }
        }
        return uri.lastPathSegment?.substringAfterLast('/')
    }''',
    '''    private fun queryDisplayName(uri: Uri): String? {
        runCatching {
            contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { cursor ->
                if (cursor.moveToFirst()) {
                    val index = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                    if (index >= 0) return cursor.getString(index)
                }
            }
        }
        return uri.lastPathSegment?.substringAfterLast('/')
    }''',
    "safe ContentResolver queryDisplayName",
)

src = replace_once(
    main_activity,
    src,
    '''    override fun onDestroy() {
        discovery?.close()
        discovery = null
        worker.shutdown()
        super.onDestroy()
    }''',
    '''    override fun onDestroy() {
        sendCancellationRequested.set(true)
        runCatching { activeSendSocket?.close() }
        discovery?.close()
        discovery = null
        worker.shutdownNow()
        super.onDestroy()
    }''',
    "onDestroy active transfer teardown",
)

main_activity.write_text(src, encoding="utf-8")


# 4. Fix MulticastLock leak on onStartDiscoveryFailed in UfbNsdDiscovery.kt.
nsd_discovery = root / "mobile/src/main/java/ru/ufb/mobile/network/UfbNsdDiscovery.kt"
nsd_src = nsd_discovery.read_text(encoding="utf-8")
nsd_src = replace_once(
    nsd_discovery,
    nsd_src,
    '''            override fun onStartDiscoveryFailed(serviceType: String, errorCode: Int) {
                synchronized(this@UfbNsdDiscovery) { discovery = null }
                runCatching { manager.stopServiceDiscovery(this) }
                listener.onState("Не удалось начать поиск UFB (код $errorCode).")
            }''',
    '''            override fun onStartDiscoveryFailed(serviceType: String, errorCode: Int) {
                synchronized(this@UfbNsdDiscovery) { discovery = null }
                runCatching { manager.stopServiceDiscovery(this) }
                releaseMulticastLock()
                listener.onState("Не удалось начать поиск UFB (код $errorCode).")
            }''',
    "release MulticastLock on start discovery failure",
)
nsd_discovery.write_text(nsd_src, encoding="utf-8")


# 5. Prevent startup/stop race in TvMainActivity.kt.
tv_activity = root / "tv/src/main/java/ru/ufb/tv/TvMainActivity.kt"
tv_src = tv_activity.read_text(encoding="utf-8")
tv_src = replace_once(
    tv_activity,
    tv_src,
    '''        try {
            val identity = AndroidTlsIdentity().loadOrCreate()
            val listening = identity.serverSslContext.serverSocketFactory.createServerSocket(0) as SSLServerSocket
            listening.soTimeout = 1000
            listening.reuseAddress = false
            server = listening
            listenerSocket = listening''',
    '''        try {
            val identity = AndroidTlsIdentity().loadOrCreate()
            if (stopping.get()) return
            val listening = identity.serverSslContext.serverSocketFactory.createServerSocket(0) as SSLServerSocket
            server = listening
            if (stopping.get()) return
            listening.soTimeout = 1000
            listening.reuseAddress = false
            listenerSocket = listening''',
    "TvMainActivity stop race guard",
)
tv_activity.write_text(tv_src, encoding="utf-8")


# 6. Configure R8 release build, targetSdk=35 on TV, fail-closed signing (no secrets in git), and unit test deps.
RELEASE_SIGNING_BLOCK = r'''
val releaseSigningProps = listOf(
    "UFB_RELEASE_STORE_FILE" to "ufbReleaseStoreFile",
    "UFB_RELEASE_STORE_PASSWORD" to "ufbReleaseStorePassword",
    "UFB_RELEASE_KEY_ALIAS" to "ufbReleaseKeyAlias",
    "UFB_RELEASE_KEY_PASSWORD" to "ufbReleaseKeyPassword",
).map { (envName, propName) ->
    val raw = System.getenv(envName)?.trim().takeUnless { it.isNullOrEmpty() }
        ?: (findProperty(propName) as? String)?.trim().takeUnless { it.isNullOrEmpty() }
    envName to raw
}
val anyReleaseSigningSet = releaseSigningProps.any { it.second != null }
if (anyReleaseSigningSet) {
    val missing = releaseSigningProps.filter { it.second == null }.map { it.first }
    if (missing.isNotEmpty()) {
        throw org.gradle.api.GradleException(
            "Incomplete UFB release signing configuration; missing: ${missing.joinToString()}",
        )
    }
    val storePath = releaseSigningProps[0].second!!
    if (!file(storePath).isFile) {
        throw org.gradle.api.GradleException("Missing UFB release keystore file: $storePath")
    }
}
'''

RELEASE_BUILD_TYPES = r'''    if (anyReleaseSigningSet) {
        signingConfigs {
            create("release") {
                storeFile = file(releaseSigningProps[0].second!!)
                storePassword = releaseSigningProps[1].second!!
                keyAlias = releaseSigningProps[2].second!!
                keyPassword = releaseSigningProps[3].second!!
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            isDebuggable = false
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro",
            )
            if (anyReleaseSigningSet) {
                signingConfig = signingConfigs.getByName("release")
            }
        }
    }'''

mobile_gradle = root / "mobile/build.gradle.kts"
mobile_g = mobile_gradle.read_text(encoding="utf-8")
mobile_g = replace_once(
    mobile_gradle,
    mobile_g,
    '''plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}
''',
    '''plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}
''' + RELEASE_SIGNING_BLOCK,
    "mobile release signing config",
)
mobile_g = replace_once(
    mobile_gradle,
    mobile_g,
    '''    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
}''',
    RELEASE_BUILD_TYPES + '''

    testOptions {
        unitTests.isReturnDefaultValues = false
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
}''',
    "mobile release buildType and unit test options",
)
mobile_g = replace_once(
    mobile_gradle,
    mobile_g,
    '    implementation("com.journeyapps:zxing-android-embedded:4.3.0")\n}',
    '    implementation("com.journeyapps:zxing-android-embedded:4.3.0")\n'
    '    testImplementation("junit:junit:4.13.2")\n'
    '    testImplementation("org.json:json:20240303")\n}',
    "mobile unit test dependencies",
)
mobile_gradle.write_text(mobile_g, encoding="utf-8")

tv_gradle = root / "tv/build.gradle.kts"
tv_g = tv_gradle.read_text(encoding="utf-8")
tv_g = replace_once(
    tv_gradle,
    tv_g,
    '''plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}
''',
    '''plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}
''' + RELEASE_SIGNING_BLOCK,
    "tv release signing config",
)
tv_g = replace_once(
    tv_gradle,
    tv_g,
    "        targetSdk = 28\n",
    "        targetSdk = 35\n",
    "tv targetSdk bump to 35",
)
tv_g = replace_once(
    tv_gradle,
    tv_g,
    '''    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
}''',
    RELEASE_BUILD_TYPES + '''

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
}''',
    "tv release buildType",
)
tv_gradle.write_text(tv_g, encoding="utf-8")

(root / "mobile/proguard-rules.pro").write_text(
    '''-keep class ru.ufb.mobile.MainActivity { *; }
-keep class com.journeyapps.barcodescanner.** { *; }
-keep class com.google.zxing.** { *; }
-dontwarn com.google.zxing.**
-keepattributes SourceFile,LineNumberTable
''',
    encoding="utf-8",
)
(root / "tv/proguard-rules.pro").write_text(
    '''-keep class ru.ufb.tv.TvMainActivity { *; }
-keep class com.google.zxing.** { *; }
-dontwarn com.google.zxing.**
-keepattributes SourceFile,LineNumberTable
''',
    encoding="utf-8",
)

print("UFB SAF queue hardening, JVM unit tests, and fail-closed release signing overlay applied: PASS")
