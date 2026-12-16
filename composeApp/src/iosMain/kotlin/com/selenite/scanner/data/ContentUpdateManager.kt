@file:OptIn(kotlinx.cinterop.ExperimentalForeignApi::class)

package com.selenite.scanner.data

import com.selenite.scanner.link.MirorLinkContentInstallResult
import com.selenite.scanner.ml.IOSMLManager
import com.selenite.scanner.util.ioDispatcher
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import platform.Foundation.NSFileManager
import platform.Foundation.NSString
import platform.Foundation.NSUTF8StringEncoding
import platform.Foundation.stringWithContentsOfFile
import platform.posix.rename

/** Updated by NWPathMonitor. An absent/indeterminate initial path always requires consent. */
object ContentNetwork {
    private val allowed = MutableStateFlow(false)
    internal val unmetered: Boolean get() = allowed.value

    fun update(satisfied: Boolean, wifi: Boolean, expensive: Boolean, constrained: Boolean) {
        allowed.value = satisfied && wifi && !expensive && !constrained
    }
}

internal object ContentUpdateManager {
    const val MAX_PEER_VERSION_JUMP = 4
    private val updateInFlight = Mutex()
    private val appScope = CoroutineScope(SupervisorJob() + ioDispatcher)
    private val started = MutableStateFlow(false)

    fun activeVersion(): Int = ContentAssets.installedVersion() ?: DatabaseSyncManager.CURRENT_ASSET_VERSION

    private fun installer(sync: DatabaseSyncManager) = IosCatalogInstaller(
        ContentAssets, ContentSignature::verify, sync::syncFromFile, sync::recordAssetVersion,
        IOSMLManager::onContentUpdated,
    )

    fun launchStartupSync(syncManager: DatabaseSyncManager) {
        if (!started.compareAndSet(false, true)) return
        appScope.launch {
            try {
                updateInFlight.withLock {
                    installer(syncManager).verifyInstalled()
                    syncManager.performSafeSync()
                }
                checkForUpdate(syncManager, manual = false)
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (e: Exception) {
                // Network reachability is optional. Leave the signed catalog usable offline.
                println("Card data startup check unavailable: ${e.message}")
            }
        }
    }

    suspend fun forceCheck(syncManager: DatabaseSyncManager) {
        try {
            checkForUpdate(syncManager, manual = true)
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            ContentUpdatePrompt.reportCheckFailed()
        }
    }

    private suspend fun checkForUpdate(sync: DatabaseSyncManager, manual: Boolean) {
        val installer = installer(sync)
        updateInFlight.withLock {
            val recovered = installer.recoverPending()
            ContentAssets.pruneSuperseded()
            ContentAssets.pruneOrphanedTags()
            ContentAssets.clearStaging()
            if (recovered && !manual) return
            val remote = ContentReleaseClient.latest()
            // Preserve a durable receipt after an interrupted merge or failed marker write.
            // Only a newer signed package may supersede that recovery point.
            val pending = ContentAssets.pendingTag()?.let(ContentAssets::parseVersion)
            check(pending == null || pending < remote.version) { "Pending catalog activation failed" }
            if (remote.version <= activeVersion()) return
            if (!manual && ContentNetwork.unmetered) {
                check(downloadAndInstall(installer, remote, automatic = true))
                return
            }
            val size = ContentReleaseClient.totalSize(remote)
            ContentUpdatePrompt.offer(ContentUpdatePrompt.Pending(remote.tag, size)) {
                // This can run minutes after the offer. A peer install may have won the race.
                updateInFlight.withLock {
                    when {
                        remote.version <= activeVersion() -> true
                        ContentAssets.pendingTag() != null && installer.recoverPending() &&
                            remote.version <= activeVersion() -> true
                        else -> downloadAndInstall(installer, remote, automatic = false)
                    }
                }
            }
        }
    }

    private suspend fun downloadAndInstall(
        installer: IosCatalogInstaller,
        remote: ContentRelease,
        automatic: Boolean,
    ): Boolean {
        val pending = ContentAssets.pendingTag()?.let(ContentAssets::parseVersion)
        if (pending != null && pending >= remote.version) return false
        ContentAssets.clearStaging()
        val staging = "${ContentAssets.stagingDir()}/${remote.tag}"
        try {
            check(NSFileManager.defaultManager.createDirectoryAtPath(staging, true, null, null))
            ContentReleaseClient.download(remote, staging, automatic)
            return installer.install(staging, remote)
        } finally {
            ContentAssets.clearStaging()
        }
    }

    suspend fun installVerifiedPackage(
        syncManager: DatabaseSyncManager,
        dir: String,
        tag: String,
        version: Int,
    ): MirorLinkContentInstallResult = withContext(ioDispatcher) {
        if (ContentAssets.parseVersion(tag) != version || tag != "content-v$version") {
            return@withContext MirorLinkContentInstallResult.Rejected("Invalid card data version.")
        }
        if (!updateInFlight.tryLock()) return@withContext MirorLinkContentInstallResult.Busy
        try {
            val active = activeVersion()
            val pending = ContentAssets.pendingTag()?.let(ContentAssets::parseVersion)
            when {
                version <= active -> MirorLinkContentInstallResult.Superseded
                version - active > MAX_PEER_VERSION_JUMP ->
                    MirorLinkContentInstallResult.Rejected("This update is too far ahead of your card data.")
                pending != null && pending > version -> MirorLinkContentInstallResult.Superseded
                else -> {
                    val installer = installer(syncManager)
                    val recovered = pending == version && installer.recoverPending()
                    if (recovered || installer.install(dir, ContentRelease(version))) {
                        MirorLinkContentInstallResult.Applied
                    } else {
                        MirorLinkContentInstallResult.Rejected("Miror could not verify or install that card data.")
                    }
                }
            }
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            MirorLinkContentInstallResult.Rejected("The update could not be installed.")
        } finally {
            updateInFlight.unlock()
        }
    }
}

internal data class ContentRelease(val version: Int) {
    init { require(version > 0) }
    val tag = "content-v$version"
}

/** Only called with the updater mutex held. No untrusted database ever reaches SQLite. */
internal class IosCatalogInstaller(
    private val assets: IosContentStore,
    private val verify: (String, Int) -> Boolean,
    private val merge: suspend (String, Set<String>, Int) -> Boolean,
    private val acknowledge: (Int) -> Unit,
    private val reload: () -> Unit,
) {
    // A matching Room version says nothing about the integrity of the on-disk
    // gallery. Let a damaged activation be repaired by the same signed release.
    fun verifyInstalled() {
        val tag = assets.installedTag() ?: return
        val version = assets.parseVersion(tag) ?: return
        if (verify(assets.tagDir(tag), version)) return
        if (assets.invalidateInstalled(tag)) {
            assets.clearPending(tag)
            reload()
        }
    }

    suspend fun install(staging: String, release: ContentRelease): Boolean {
        val tag = release.tag
        val version = release.version
        if (version <= (assets.installedVersion() ?: DatabaseSyncManager.CURRENT_ASSET_VERSION) ||
            version <= (assets.pendingTag()?.let(assets::parseVersion) ?: 0) ||
            !assets.isComplete(staging) || !verify(staging, version)
        ) return false
        val newIds = validatePendingGallery(staging) ?: return false
        assets.root()
        val target = assets.tagDir(tag)
        // Only an orphan may occupy this slot. Never remove active or pending content.
        if (!assets.prepareReplacement(tag)) return false
        if (rename(staging, target) != 0 || !assets.markPending(tag)) return false
        return activate(tag, version, newIds)
    }

    suspend fun recoverPending(): Boolean {
        val tag = assets.pendingTag() ?: return false
        val version = assets.parseVersion(tag) ?: return false
        val dir = assets.tagDir(tag)
        if (!verify(dir, version)) {
            // No retry can repair corrupt bytes. Permit a fresh, signed download.
            val invalidated = assets.invalidateInstalled(tag)
            assets.clearPending(tag)
            if (invalidated) reload()
            return false
        }
        if (assets.installedTag() == tag) {
            finish(tag, version)
            return true
        }
        val ids = validatePendingGallery(dir) ?: return false
        return activate(tag, version, ids)
    }

    private suspend fun activate(tag: String, version: Int, newIds: Set<String>): Boolean {
        // Once pending is durable, radio/session cancellation must not split the DB
        // commit from activation. A process kill at either boundary replays the receipt.
        return withContext(NonCancellable) {
            if (!merge("${assets.tagDir(tag)}/${assets.CARDS_DB}", newIds, version) ||
                !assets.commit(tag)
            ) return@withContext false
            finish(tag, version)
            true
        }
    }

    private fun finish(tag: String, version: Int) {
        acknowledge(version)
        reload()
        assets.finishPending(tag)
    }

    private fun validatePendingGallery(dir: String): Set<String>? = runCatching {
        fun ids(path: String): List<String> {
            val text = checkNotNull(NSString.stringWithContentsOfFile(path, NSUTF8StringEncoding, null))
            return GalleryIds.parse(text.lineSequence())
        }
        GalleryIds.validateAppend(
            ids(checkNotNull(assets.activePath(assets.INDEX_IDS))),
            ids("$dir/${assets.INDEX_IDS}"),
            assets.regularFileSize("$dir/${assets.INDEX_BIN}"),
        )
    }.getOrNull()
}
