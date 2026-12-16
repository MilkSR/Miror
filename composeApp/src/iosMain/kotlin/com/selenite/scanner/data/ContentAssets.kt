@file:OptIn(kotlinx.cinterop.ExperimentalForeignApi::class)

package com.selenite.scanner.data

import kotlinx.cinterop.addressOf
import kotlinx.cinterop.readBytes
import kotlinx.cinterop.usePinned
import platform.Foundation.NSApplicationSupportDirectory
import platform.Foundation.NSBundle
import platform.Foundation.NSFileManager
import platform.Foundation.NSFileSize
import platform.Foundation.NSFileType
import platform.Foundation.NSFileTypeRegular
import platform.Foundation.NSNumber
import platform.Foundation.NSSearchPathForDirectoriesInDomains
import platform.Foundation.NSURL
import platform.Foundation.NSURLIsExcludedFromBackupKey
import platform.Foundation.NSUserDomainMask
import platform.posix.fclose
import platform.posix.fflush
import platform.posix.fileno
import platform.posix.fopen
import platform.posix.fsync
import platform.posix.fwrite
import platform.posix.rename

internal val ContentAssets by lazy {
    val support = NSSearchPathForDirectoriesInDomains(
        NSApplicationSupportDirectory, NSUserDomainMask, true,
    ).first() as String
    IosContentStore(support) { name ->
        val bundle = NSBundle.mainBundle
        bundle.pathForResource(name, null)
            ?: bundle.pathForResource(name, null, "BundledAssets")
            ?: bundle.pathForResource(name, null, "compose-resources/files")
    }
}

/**
 * The update mutex serializes marker changes and pruning. Readers can pin a tag for a
 * related set of files, retrying the whole set from the bundle if that tag is reclaimed.
 * Only replaceable content and Link transfers live under these excluded directories.
 */
internal class IosContentStore(
    private val supportPath: String,
    private val bundlePath: (String) -> String?,
) {
    val CARDS_DB = "cards.db"
    val INDEX_BIN = "master_index_v3.bin"
    val INDEX_IDS = "master_index_v3_ids.txt"
    val REQUIRED_FILES = listOf(CARDS_DB, INDEX_BIN, INDEX_IDS)

    private val tagPattern = Regex("""content-v([1-9][0-9]*)""")
    private val files = NSFileManager.defaultManager
    private val content = "$supportPath/content"
    private val bundledVersion = DatabaseSyncManager.CURRENT_ASSET_VERSION
    private val current = "$content/current"
    private val pending = "$content/pending"

    private fun excludedDirectory(path: String): String {
        check(files.createDirectoryAtPath(path, true, null, null)) { "Cannot create content directory" }
        val url = NSURL.fileURLWithPath(path, isDirectory = true)
        check(url.setResourceValue(true, NSURLIsExcludedFromBackupKey, null)) {
            "Cannot exclude downloadable data from backup"
        }
        return path
    }

    fun root(): String = excludedDirectory(content)
    fun mirorLinkRoot(): String = excludedDirectory("$supportPath/miror_link")
    fun stagingDir(): String = "${root()}/.staging"
    fun clearStaging() { files.removeItemAtPath("$content/.staging", null) }

    fun tagDir(tag: String): String {
        require(parseVersion(tag) != null)
        return "$content/$tag"
    }

    fun parseVersion(tag: String): Int? =
        tagPattern.matchEntire(tag)?.groupValues?.get(1)?.toIntOrNull()

    fun bundledPath(name: String): String? = bundlePath(name)

    fun resolve(name: String): String? =
        installedTag()?.let { "${tagDir(it)}/$name" }?.takeIf { regularFileSize(it) > 0 }

    fun activePath(name: String): String? = resolve(name) ?: bundledPath(name)

    internal fun regularFileSize(path: String): Long = regularFileSizeOrNull(path) ?: 0L

    private fun regularFileSizeOrNull(path: String): Long? {
        val attributes = files.attributesOfItemAtPath(path, null) ?: return null
        if (attributes[NSFileType] != NSFileTypeRegular) return null
        return (attributes[NSFileSize] as? NSNumber)?.longLongValue
    }

    fun isComplete(dir: String): Boolean = REQUIRED_FILES.all { regularFileSize("$dir/$it") > 0 }

    fun installedTag(): String? {
        val tag = readMarker(current) ?: return null
        val version = parseVersion(tag) ?: return null
        return tag.takeIf { version > bundledVersion && isComplete(tagDir(it)) }
    }

    fun installedVersion(): Int? = installedTag()?.let(::parseVersion)

    fun pendingTag(): String? {
        val tag = readMarker(pending) ?: return null
        val version = parseVersion(tag)
        if (version == null || version <= bundledVersion || version < (installedVersion() ?: 0) ||
            !isComplete(tagDir(tag))
        ) {
            clearPending(tag)
            return null
        }
        return tag
    }

    /** Keep the receipt until the database commit, activation and reload are acknowledged. */
    fun markPending(tag: String): Boolean {
        val version = parseVersion(tag) ?: return false
        if (version <= (installedVersion() ?: bundledVersion) || !isComplete(tagDir(tag))) return false
        return writeMarker(pending, tag)
    }

    fun commit(tag: String): Boolean = pendingTag() == tag && writeMarker(current, tag)

    /** A failed re-verification must never invalidate a different, newer activation. */
    fun invalidateInstalled(expectedTag: String): Boolean = clearMarker(current, expectedTag)

    fun clearPending(expectedTag: String) {
        clearMarker(pending, expectedTag)
    }

    private fun clearMarker(path: String, expectedTag: String): Boolean {
        if (readMarker(path) != expectedTag || !files.removeItemAtPath(path, null)) return false
        files.removeItemAtPath("$path.tmp", null)
        return true
    }

    fun finishPending(expectedTag: String) {
        if (installedTag() != expectedTag) return
        clearPending(expectedTag)
        pruneOrphanedTags()
    }

    fun pruneSuperseded() {
        listOf(current, pending).forEach { marker ->
            val tag = readMarker(marker) ?: return@forEach
            if ((parseVersion(tag) ?: 0) <= bundledVersion || !isComplete(tagDir(tag))) {
                clearMarker(marker, tag)
            }
        }
        pruneTags { _, version -> version <= bundledVersion }
    }

    /** A stale marker must never activate a replacement directory before its Room commit. */
    fun prepareReplacement(tag: String): Boolean {
        require(parseVersion(tag) != null)
        for (marker in listOf(current, pending)) {
            if (!files.fileExistsAtPath(marker)) continue
            val stored = readMarker(marker) ?: return false
            if (stored == tag && (isComplete(tagDir(tag)) || !clearMarker(marker, tag))) return false
        }
        pruneOrphanedTags()
        return !files.fileExistsAtPath(tagDir(tag))
    }

    fun pruneOrphanedTags() {
        // An unreadable marker could still be a valid recovery point. Defer cleanup.
        val keep = mutableSetOf<String>()
        for (marker in listOf(current, pending)) {
            if (files.fileExistsAtPath(marker)) keep += readMarker(marker) ?: return
        }
        pruneTags { tag, _ -> tag !in keep }
    }

    private fun pruneTags(remove: (String, Int) -> Boolean) {
        val children = files.contentsOfDirectoryAtPath(content, null) ?: return
        for (tag in children.filterIsInstance<String>()) {
            val version = parseVersion(tag) ?: continue
            if (remove(tag, version)) files.removeItemAtPath(tagDir(tag), null)
        }
    }

    private fun readMarker(path: String): String? {
        // null defers cleanup on an I/O failure. A demonstrably invalid regular
        // file must instead be prunable or it will block all future installs.
        val size = regularFileSizeOrNull(path) ?: return null
        if (size !in 1L..64L) return ""
        val data = files.contentsAtPath(path) ?: return null
        if (data.length.toLong() != size) return null
        return data.bytes?.readBytes(size.toInt())?.decodeToString()?.trim()
    }

    private fun writeMarker(path: String, tag: String): Boolean {
        val tmp = "$path.tmp"
        return try {
            root()
            val bytes = tag.encodeToByteArray()
            val out = fopen(tmp, "wb") ?: return false
            try {
                bytes.usePinned {
                    check(fwrite(it.addressOf(0), 1uL, bytes.size.toULong(), out) == bytes.size.toULong())
                }
                check(fflush(out) == 0 && fsync(fileno(out)) == 0)
            } finally {
                check(fclose(out) == 0)
            }
            rename(tmp, path) == 0 && readMarker(path) == tag
        } catch (failure: Exception) {
            println("Content marker write failed: ${failure.message}")
            false
        } finally {
            files.removeItemAtPath(tmp, null)
        }
    }
}
