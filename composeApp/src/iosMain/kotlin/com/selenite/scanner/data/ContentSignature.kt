@file:OptIn(kotlinx.cinterop.ExperimentalForeignApi::class, kotlin.io.encoding.ExperimentalEncodingApi::class)

package com.selenite.scanner.data

import kotlinx.cinterop.CPointer
import kotlinx.cinterop.MemScope
import kotlinx.cinterop.addressOf
import kotlinx.cinterop.alloc
import kotlinx.cinterop.memScoped
import kotlinx.cinterop.ptr
import kotlinx.cinterop.reinterpret
import kotlinx.cinterop.usePinned
import platform.CoreCrypto.CC_SHA256_CTX
import platform.CoreCrypto.CC_SHA256_Final
import platform.CoreCrypto.CC_SHA256_Init
import platform.CoreCrypto.CC_SHA256_Update
import platform.CoreFoundation.CFDataCreate
import platform.CoreFoundation.CFDataRef
import platform.CoreFoundation.CFDictionaryCreateMutable
import platform.CoreFoundation.CFDictionarySetValue
import platform.CoreFoundation.CFRelease
import platform.Security.SecKeyCreateWithData
import platform.Security.SecKeyVerifySignature
import platform.Security.kSecAttrKeyClass
import platform.Security.kSecAttrKeyClassPublic
import platform.Security.kSecAttrKeyType
import platform.Security.kSecAttrKeyTypeECSECPrimeRandom
import platform.Security.kSecKeyAlgorithmECDSASignatureMessageX962SHA256
import platform.posix.FILE
import platform.posix.SEEK_END
import platform.posix.SEEK_SET
import platform.posix.fclose
import platform.posix.feof
import platform.posix.ferror
import platform.posix.fopen
import platform.posix.fread
import platform.posix.fseeko
import platform.posix.ftello
import kotlin.io.encoding.Base64

/**
 * Verifies the release pipeline's single signature over the version and all three files.
 * Run before parsing downloaded or relayed bytes, including on recovery after a crash.
 */
internal object ContentSignature {
    private const val SIGNATURE_TAG = "#miror-sig-v1"
    private val marker = "#miror-sig-".encodeToByteArray()
    private val newline = '\n'.code.toByte()
    private val domain = "miror.content.v1\u0000".encodeToByteArray()
    private val acceptedKeys = mapOf(
        "0140a43a" to
            "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEOocivjh2kxNix2msUUa+WMy4jlK5" +
            "kh3h/hSF+pgTE6lWhfZ4ezHTta8Cb/c+6V4pG2ASXfC4B/83X+ZgE6dGUA==",
        "e37bb53f" to
            "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE+Sp6mqrcInb34ABINbMCwrVx+94w" +
            "nFZYWtUI6uijOjFKJbtzfLCHf+FGV0evv3maf3ETi/youJ45KkkNA2Mpxw==",
    )

    fun verify(dir: String, expectedVersion: Int): Boolean = verifyWithKeys(dir, expectedVersion, acceptedKeys)

    /** Separate key set for synthetic test packages. Production only uses [verify]. */
    internal fun verifyWithKeys(dir: String, expectedVersion: Int, keys: Map<String, String>): Boolean {
        return try {
            require(expectedVersion > 0 && ContentAssets.isComplete(dir))
            val ids = "$dir/${ContentAssets.INDEX_IDS}"
            val located = locateSignature(ids)
            val parts = located.line.split(Regex("\\s+"))
            require(parts.size == 3 && parts.first() == SIGNATURE_TAG)
            val key = Base64.decode(keys.getValue(parts[1]))
            val signature = Base64.decode(parts[2])
            require(signature.size in 8..72)
            val version = ByteArray(4) { (expectedVersion ushr (24 - 8 * it)).toByte() }
            val message = domain + version +
                digest("$dir/${ContentAssets.CARDS_DB}") +
                digest("$dir/${ContentAssets.INDEX_BIN}") +
                digest(ids, located.bodyLength)
            verifyP256(key, message, signature)
        } catch (_: Exception) {
            false
        }
    }

    internal class LocatedSignature(val bodyLength: Long, val line: String)

    /** Untrusted input may fill the entire transfer allowance. Only allocate a bounded tail. */
    internal fun locateSignature(path: String): LocatedSignature = readFile(path) { input ->
        check(fseeko(input, 0, SEEK_END) == 0)
        val length = ftello(input)
        require(length > 0)
        val tail = ByteArray(minOf(length, 4096L).toInt())
        check(fseeko(input, length - tail.size, SEEK_SET) == 0)
        tail.usePinned {
            check(fread(it.addressOf(0), 1uL, tail.size.toULong(), input) == tail.size.toULong())
        }
        require(tail.last() == newline)
        val separator = (tail.lastIndex - 1 downTo 0).firstOrNull { tail[it] == newline }
            ?: error("Signature is missing or exceeds the tail window")
        val start = separator + 1
        require(tail.lastIndex - start <= 512)
        val line = tail.decodeToString(start, tail.lastIndex, throwOnInvalidSequence = true).trim()
        require(line.startsWith(SIGNATURE_TAG))
        LocatedSignature(length - tail.size + start, line)
    }

    private inline fun <T> readFile(path: String, block: (CPointer<FILE>) -> T): T {
        val handle = checkNotNull(fopen(path, "rb"))
        return try {
            block(handle)
        } finally {
            fclose(handle)
        }
    }

    /** The signed IDs prefix must contain no second marker, even across buffer boundaries. */
    internal fun digest(path: String, idsBodyLength: Long? = null): ByteArray = memScoped {
        val context = alloc<CC_SHA256_CTX>()
        check(CC_SHA256_Init(context.ptr) == 1)
        val buffer = ByteArray(64 * 1024)
        var matched = 0
        readFile(path) { input ->
            var remaining = idsBodyLength ?: Long.MAX_VALUE
            buffer.usePinned { pinned ->
                while (remaining > 0) {
                    val wanted = minOf(remaining, buffer.size.toLong()).toULong()
                    val count = fread(pinned.addressOf(0), 1uL, wanted, input).toInt()
                    if (count == 0) {
                        check(idsBodyLength == null && feof(input) != 0 && ferror(input) == 0)
                        break
                    }
                    check(CC_SHA256_Update(context.ptr, pinned.addressOf(0), count.toUInt()) == 1)
                    if (idsBodyLength != null) {
                        for (i in 0 until count) {
                            val b = buffer[i]
                            when {
                                b == newline -> matched = 0
                                matched < 0 -> continue
                                matched == 0 && (b == 32.toByte() || b.toInt() in 9..13) -> continue
                                b != marker[matched] -> matched = -1
                                else -> check(++matched < marker.size) { "Duplicate signature marker" }
                            }
                        }
                    }
                    remaining -= count
                }
            }
        }
        ByteArray(32).also { output ->
            output.usePinned { check(CC_SHA256_Final(it.addressOf(0).reinterpret(), context.ptr) == 1) }
        }
    }

    private fun MemScope.data(bytes: ByteArray): CFDataRef {
        val ref = bytes.usePinned {
            checkNotNull(CFDataCreate(null, it.addressOf(0).reinterpret(), bytes.size.toLong()))
        }
        defer { CFRelease(ref) }
        return ref
    }

    private fun verifyP256(spki: ByteArray, message: ByteArray, signature: ByteArray): Boolean = memScoped {
        // Security expects the 65-byte X9.63 uncompressed point. Validate the DER
        // AlgorithmIdentifier (id-ecPublicKey, prime256v1) and BIT STRING first.
        val prefix = Base64.decode("MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgA=")
        require(spki.size == prefix.size + 65 && spki[prefix.size] == 4.toByte())
        require(spki.copyOfRange(0, prefix.size).contentEquals(prefix))
        val attributes = checkNotNull(CFDictionaryCreateMutable(null, 2, null, null))
        defer { CFRelease(attributes) }
        CFDictionarySetValue(attributes, kSecAttrKeyType, kSecAttrKeyTypeECSECPrimeRandom)
        CFDictionarySetValue(attributes, kSecAttrKeyClass, kSecAttrKeyClassPublic)
        val key = checkNotNull(SecKeyCreateWithData(data(spki.copyOfRange(prefix.size, spki.size)), attributes, null))
        defer { CFRelease(key) }
        SecKeyVerifySignature(key, kSecKeyAlgorithmECDSASignatureMessageX962SHA256, data(message), data(signature), null)
    }
}
