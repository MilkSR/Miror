@file:OptIn(kotlinx.cinterop.ExperimentalForeignApi::class)

package com.selenite.scanner.link

import com.selenite.scanner.data.ContentAssets
import com.selenite.scanner.data.ContentUpdateManager
import com.selenite.scanner.data.DatabaseSyncManager
import com.selenite.scanner.data.IosContentStore
import com.selenite.scanner.util.ioDispatcher
import kotlin.concurrent.Volatile
import kotlinx.cinterop.CPointer
import kotlinx.cinterop.addressOf
import kotlinx.cinterop.usePinned
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import platform.Foundation.NSFileManager
import platform.Foundation.NSLock
import platform.Foundation.NSUUID
import platform.posix.FILE
import platform.posix.SEEK_SET
import platform.posix.fclose
import platform.posix.feof
import platform.posix.ferror
import platform.posix.fflush
import platform.posix.fileno
import platform.posix.fopen
import platform.posix.fread
import platform.posix.fseeko
import platform.posix.fsync
import platform.posix.fwrite
import platform.posix.rename

internal object MirorLinkContentInstaller {
    @Volatile
    private var installer: (suspend (String, String, Int) -> MirorLinkContentInstallResult)? = null

    fun register(block: suspend (String, String, Int) -> MirorLinkContentInstallResult) {
        installer = block
    }

    suspend fun install(dir: String, tag: String, version: Int): MirorLinkContentInstallResult =
        installer?.invoke(dir, tag, version)
            ?: MirorLinkContentInstallResult.Rejected("Card data updates are unavailable.")
}

private fun removeLinkFiles(path: String) {
    val files = NSFileManager.defaultManager
    if (files.fileExistsAtPath(path) && !files.removeItemAtPath(path, null)) {
        mirorLinkLog("Could not remove Link session files")
    }
}

private fun cleanLinkRoot(store: IosContentStore, coldStart: Boolean) {
    runCatching {
        val root = store.mirorLinkRoot()
        val children = NSFileManager.defaultManager.contentsOfDirectoryAtPath(root, null) ?: return
        for (entry in children.filterIsInstance<String>()) {
            // An install can outlive its radio session. Only process death can
            // leave an installing directory with no updater still using it.
            if (coldStart || entry.startsWith("outgoing-") || entry.startsWith("staging-")) {
                removeLinkFiles("$root/$entry")
            }
        }
    }.onFailure { mirorLinkLog("Could not reclaim Link staging") }
}

internal object MirorLinkStagingJanitor {
    private val once by lazy {
        cleanLinkRoot(ContentAssets, coldStart = true)
        IosMirorLinkPhotoCodec().clearSessionPhotos()
    }

    fun reclaim() = once
}

internal class IosMirorLinkContentGateway(
    private val store: IosContentStore = ContentAssets,
    private val activeVersion: () -> Int = { ContentUpdateManager.activeVersion() },
    private val installer: suspend (String, String, Int) -> MirorLinkContentInstallResult =
        MirorLinkContentInstaller::install,
) : MirorLinkContentGateway {

    override fun capability() = MirorLinkContentCapability(true, true, activeVersion())

    // Pin one source directory before reading any of the three files. If it is
    // pruned before we finish, fail the offer instead of mixing it with the bundle.
    private fun describe(): Pair<ContentOfferMessage, List<String>> {
        val installed = store.installedTag()
        val version = installed?.let(store::parseVersion) ?: DatabaseSyncManager.CURRENT_ASSET_VERSION
        val tag = installed ?: MirorLinkProtocol.canonicalContentTag(version)
        val paths = store.REQUIRED_FILES.map { name ->
            if (installed == null) checkNotNull(store.bundledPath(name)) else "${store.tagDir(installed)}/$name"
        }
        val files = store.REQUIRED_FILES.mapIndexed { index, name ->
            val length = store.regularFileSize(paths[index])
            check(length in 1L..MirorLinkProtocol.MAX_CONTENT_FILE_BYTES)
            MirorLinkContentFile(name, length)
        }
        val total = files.sumOf { checkNotNull(it.sizeBytes) }
        check(total <= MirorLinkProtocol.MAX_CONTENT_PACKAGE_BYTES)
        return ContentOfferMessage(tag, version, files, total) to paths
    }

    override suspend fun describeActive(): ContentOfferMessage? = withContext(ioDispatcher) {
        runCatching { describe().first }.getOrNull()
    }

    override suspend fun openOutgoing(): MirorLinkOutgoingContent? {
        var allocated: String? = null
        try {
            val snapshot = withContext(ioDispatcher) {
                val (offer, sources) = describe()
                val dir = "${store.mirorLinkRoot()}/outgoing-${NSUUID().UUIDString}"
                check(NSFileManager.defaultManager.createDirectoryAtPath(dir, false, null, null))
                allocated = dir
                val scratch = ByteArray(64 * 1024)
                val digests = offer.files.mapIndexed { index, file ->
                    copyAndHash(sources[index], "$dir/${file.name}", checkNotNull(file.sizeBytes), scratch)
                }
                IosOutgoingContent(dir, offer, digests)
            }
            allocated = null // ownership passes to the streaming coroutine
            return snapshot
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            mirorLinkLog("Could not snapshot the active content for Link")
            return null
        } finally {
            // Includes cancellation while withContext dispatches back to its caller.
            allocated?.let(::removeLinkFiles)
        }
    }

    private suspend fun copyAndHash(source: String, destination: String, size: Long, buffer: ByteArray): ByteArray {
        val context = currentCoroutineContext()
        val digest = MirorSha256()
        val input = checkNotNull(fopen(source, "rb"))
        try {
            val output = checkNotNull(fopen(destination, "wb"))
            try {
                var copied = 0L
                buffer.usePinned {
                    while (true) {
                        context.ensureActive()
                        val count = fread(it.addressOf(0), 1uL, buffer.size.toULong(), input)
                        if (count == 0uL) break
                        copied += count.toLong()
                        check(copied <= size)
                        check(fwrite(it.addressOf(0), 1uL, count, output) == count)
                        digest.update(buffer, 0, count.toInt())
                    }
                }
                check(copied == size && feof(input) != 0 && ferror(input) == 0)
            } finally {
                check(fclose(output) == 0)
            }
        } finally {
            fclose(input)
        }
        return digest.digest()
    }

    override fun beginStaging(sessionKey: String): MirorLinkContentStaging = IosLinkStaging(store)

    override suspend fun installVerified(
        staging: MirorLinkContentStaging,
        tag: String,
        version: Int,
    ): MirorLinkContentInstallResult {
        val incoming = staging as? IosLinkStaging
            ?: return MirorLinkContentInstallResult.Rejected("The update could not be read.")
        if (!MirorLinkProtocol.isCanonicalContentTag(tag, version)) {
            incoming.abandon()
            return MirorLinkContentInstallResult.Rejected("The update version was invalid.")
        }
        val dir = incoming.claimVerified()
            ?: return MirorLinkContentInstallResult.Rejected("The update was incomplete.")
        return try {
            // Transport hashes are integrity checks only. The updater owns the
            // signature, version and gallery checks before any database access.
            installer(dir, tag, version)
        } finally {
            removeLinkFiles(dir)
        }
    }

    override fun cleanupAbandonedStaging() = cleanLinkRoot(store, coldStart = false)
}

private class IosOutgoingContent(
    private val dir: String,
    offer: ContentOfferMessage,
    private val hashes: List<ByteArray>,
) : MirorLinkOutgoingContent {
    override val tag = offer.tag
    override val version = offer.version
    override val files = offer.files

    override fun digest(fileIndex: Int): ByteArray = hashes[fileIndex].copyOf()

    override fun read(fileIndex: Int, offset: Long, maxBytes: Int): ByteArray {
        val file = files.getOrNull(fileIndex) ?: return ByteArray(0)
        val length = checkNotNull(file.sizeBytes)
        if (offset !in 0 until length || maxBytes <= 0) return ByteArray(0)
        val size = minOf(maxBytes, MirorLinkProtocol.MAX_CONTENT_CHUNK_BYTES, (length - offset).toInt())
        // Never share a FILE pointer with close(). Teardown can unlink the snapshot
        // during a read without invalidating this call's open file descriptor.
        val input = checkNotNull(fopen("$dir/${file.name}", "rb"))
        return try {
            check(fseeko(input, offset, SEEK_SET) == 0)
            ByteArray(size).also { bytes ->
                bytes.usePinned { check(fread(it.addressOf(0), 1uL, size.toULong(), input) == size.toULong()) }
            }
        } finally {
            fclose(input)
        }
    }

    override fun close() = removeLinkFiles(dir)
}

private class IosLinkStaging(private val store: IosContentStore) : MirorLinkContentStaging {
    private val root = store.mirorLinkRoot()
    private val id = NSUUID().UUIDString
    private val dir = "$root/staging-$id"
    private val ownership = NSLock()
    private val entries = mutableMapOf<Int, Entry>()

    private class Entry(val declared: Long, var stream: CPointer<FILE>?) {
        val hash = MirorSha256()
        var written = 0L
        var verified = false
    }

    init {
        check(NSFileManager.defaultManager.createDirectoryAtPath(dir, false, null, null))
    }

    override fun beginFile(index: Int, name: String, sizeBytes: Long) {
        require(store.REQUIRED_FILES.getOrNull(index) == name && index !in entries)
        require(sizeBytes in 1L..MirorLinkProtocol.MAX_CONTENT_FILE_BYTES)
        require(entries.values.sumOf { it.declared } + sizeBytes <= MirorLinkProtocol.MAX_CONTENT_PACKAGE_BYTES)
        entries[index] = Entry(sizeBytes, checkNotNull(fopen("$dir/$name", "wb")))
    }

    override fun write(index: Int, bytes: ByteArray) {
        val entry = entries.getValue(index)
        val output = checkNotNull(entry.stream)
        require(bytes.size in 1..MirorLinkProtocol.MAX_CONTENT_CHUNK_BYTES)
        require(entry.written + bytes.size <= entry.declared)
        bytes.usePinned {
            check(fwrite(it.addressOf(0), 1uL, bytes.size.toULong(), output) == bytes.size.toULong())
        }
        entry.hash.update(bytes)
        entry.written += bytes.size
    }

    override fun finishFile(index: Int, expectedBytes: Long, expectedSha256: ByteArray): Boolean {
        val entry = entries[index] ?: return false
        val output = entry.stream ?: return false
        entry.stream = null
        val flushed = fflush(output) == 0 && fsync(fileno(output)) == 0
        val closed = fclose(output) == 0
        entry.verified = flushed && closed && entry.written == entry.declared && expectedBytes == entry.declared &&
            store.regularFileSize("$dir/${store.REQUIRED_FILES[index]}") == entry.declared &&
            entry.hash.digest().contentEquals(expectedSha256)
        return entry.verified
    }

    // Coordinator framing is serialized. Once the last file is complete, installer
    // and teardown can race. Move the directory exactly once under this lock.
    fun claimVerified(): String? {
        ownership.lock()
        try {
            val target = "$root/installing-$id"
            if (entries.size != store.REQUIRED_FILES.size || !entries.values.all { it.verified } ||
                !store.isComplete(dir) || rename(dir, target) != 0
            ) {
                discard()
                return null
            }
            entries.clear()
            return target
        } finally {
            ownership.unlock()
        }
    }

    override fun abandon() {
        ownership.lock()
        try { discard() } finally { ownership.unlock() }
    }

    private fun discard() {
        entries.values.forEach { it.stream?.let { output -> fclose(output) } }
        entries.clear()
        removeLinkFiles(dir)
    }
}
