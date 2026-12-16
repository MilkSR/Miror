@file:OptIn(kotlinx.cinterop.ExperimentalForeignApi::class)

package com.selenite.scanner.link

import com.selenite.scanner.util.ImageStorageManager
import com.selenite.scanner.util.ioDispatcher
import kotlinx.cinterop.CPointed
import kotlinx.cinterop.CPointer
import kotlinx.cinterop.IntVar
import kotlinx.cinterop.alloc
import kotlinx.cinterop.autoreleasepool
import kotlinx.cinterop.cValuesOf
import kotlinx.cinterop.memScoped
import kotlinx.cinterop.ptr
import kotlinx.cinterop.reinterpret
import kotlinx.cinterop.value
import kotlinx.coroutines.withContext
import platform.CoreFoundation.CFDictionaryCreateMutable
import platform.CoreFoundation.CFDictionaryGetValue
import platform.CoreFoundation.CFDictionarySetValue
import platform.CoreFoundation.CFGetTypeID
import platform.CoreFoundation.CFNumberCreate
import platform.CoreFoundation.CFNumberGetTypeID
import platform.CoreFoundation.CFNumberGetValue
import platform.CoreFoundation.CFRelease
import platform.CoreFoundation.CFStringRef
import platform.CoreFoundation.kCFBooleanTrue
import platform.CoreFoundation.kCFNumberIntType
import platform.Foundation.CFBridgingRetain
import platform.Foundation.NSCachesDirectory
import platform.Foundation.NSData
import platform.Foundation.NSFileManager
import platform.Foundation.NSSearchPathForDirectoriesInDomains
import platform.Foundation.NSURL
import platform.Foundation.NSUUID
import platform.Foundation.NSUserDomainMask
import platform.Foundation.writeToFile
import platform.ImageIO.CGImageSourceCopyPropertiesAtIndex
import platform.ImageIO.CGImageSourceCreateThumbnailAtIndex
import platform.ImageIO.CGImageSourceCreateWithData
import platform.ImageIO.CGImageSourceCreateWithURL
import platform.ImageIO.kCGImagePropertyPixelHeight
import platform.ImageIO.kCGImagePropertyPixelWidth
import platform.ImageIO.kCGImageSourceCreateThumbnailFromImageAlways
import platform.ImageIO.kCGImageSourceCreateThumbnailWithTransform
import platform.ImageIO.kCGImageSourceThumbnailMaxPixelSize
import platform.UIKit.UIImage
import platform.UIKit.UIImageJPEGRepresentation

/** Scope the +1 references returned by CF Create, Copy and bridging retain. */
private inline fun <T : CPointed, R> CPointer<T>.useCF(block: (CPointer<T>) -> R): R =
    try { block(this) } finally { CFRelease(this) }

internal class IosMirorLinkPhotoCodec : MirorLinkPhotoCodec {
    private val cacheDir: String?
        get() = (NSSearchPathForDirectoriesInDomains(
            NSCachesDirectory, NSUserDomainMask, true,
        ).firstOrNull() as? String)?.let { "$it/miror_link_photos" }

    @OptIn(kotlinx.cinterop.BetaInteropApi::class)
    override suspend fun readDownscaled(path: String, maxBytes: Int): ByteArray? =
        withContext(ioDispatcher) {
            val local = ImageStorageManager.resolveImagePath(path) ?: return@withContext null
            if (maxBytes <= 0 || !local.startsWith('/')) return@withContext null
            autoreleasepool {
                thumbnail(NSURL.fileURLWithPath(local), minOf(maxBytes, MirorLinkProtocol.MAX_PHOTO_BYTES))
            }
        }

    // ImageIO decodes a bounded, orientation-correct thumbnail directly. Re-encode
    // only the pixels, so album metadata and the original file never leave this phone.
    private fun thumbnail(url: NSURL, limit: Int): ByteArray? {
        val source = CFBridgingRetain(url)?.useCF {
            CGImageSourceCreateWithURL(it.reinterpret(), null)
        } ?: return null
        val thumb = source.useCF {
            val edge = CFNumberCreate(null, kCFNumberIntType, cValuesOf(900)) ?: return null
            edge.useCF {
                val options = CFDictionaryCreateMutable(null, 3, null, null) ?: return null
                options.useCF {
                    CFDictionarySetValue(options, kCGImageSourceCreateThumbnailFromImageAlways, kCFBooleanTrue)
                    CFDictionarySetValue(options, kCGImageSourceCreateThumbnailWithTransform, kCFBooleanTrue)
                    CFDictionarySetValue(options, kCGImageSourceThumbnailMaxPixelSize, edge)
                    CGImageSourceCreateThumbnailAtIndex(source, 0uL, options)
                }
            }
        } ?: return null
        val image = thumb.useCF { UIImage.imageWithCGImage(it) }
        for (quality in 85 downTo 35 step 10) {
            val jpeg = UIImageJPEGRepresentation(image, quality / 100.0) ?: return null
            jpeg.toLinkBytes(limit)?.let { return it }
        }
        return null
    }

    private fun plausibleDimensions(data: NSData): Boolean {
        val source = CFBridgingRetain(data)?.useCF {
            CGImageSourceCreateWithData(it.reinterpret(), null)
        } ?: return false
        // Metadata only. Do not rasterize peer-supplied pixels before the bounds check.
        val metadata = source.useCF { CGImageSourceCopyPropertiesAtIndex(it, 0uL, null) } ?: return false
        return metadata.useCF {
            fun dimension(key: CFStringRef?): Int {
                val number = CFDictionaryGetValue(metadata, key) ?: return 0
                if (CFGetTypeID(number) != CFNumberGetTypeID()) return 0
                return memScoped {
                    val value = alloc<IntVar>()
                    if (CFNumberGetValue(number.reinterpret(), kCFNumberIntType, value.ptr)) value.value else 0
                }
            }
            MirorLinkImageGate.hasPlausibleDimensions(
                dimension(kCGImagePropertyPixelWidth), dimension(kCGImagePropertyPixelHeight),
            )
        }
    }

    override suspend fun writeSessionPhoto(cardId: String, bytes: ByteArray): String? =
        withContext(ioDispatcher) {
            if (bytes.size > MirorLinkProtocol.MAX_PHOTO_BYTES || !MirorLinkImageGate.looksLikeJpeg(bytes)) {
                return@withContext null
            }
            val data = bytes.toLinkData()
            if (!plausibleDimensions(data)) return@withContext null
            val directory = cacheDir ?: return@withContext null
            val files = NSFileManager.defaultManager
            if (!files.createDirectoryAtPath(directory, true, null, null)) return@withContext null
            // A fresh local name keeps peer text out of the path and prevents
            // Coil reusing another session's cached image of the same card.
            val name = NSUUID().UUIDString
            val target = "$directory/$name.jpg"
            target.takeIf { data.writeToFile(it, atomically = true) }
        }

    override fun clearSessionPhotos() {
        val directory = cacheDir ?: return
        val files = NSFileManager.defaultManager
        if (files.fileExistsAtPath(directory) && !files.removeItemAtPath(directory, null)) {
            mirorLinkLog("Could not clear the Link photo cache")
        }
    }
}
