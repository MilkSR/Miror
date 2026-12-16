package com.selenite.scanner.data

/**
 * PrintLens indexes address rows by position. A release may only append rows,
 * and the two inherited gallery-only rows must stay in the original prefix.
 * Only the returned IDs need proving against the new cards.db.
 */
internal fun GalleryIds.validateAppend(active: List<String>, candidate: List<String>, byteCount: Long): Set<String> {
    require(active.isNotEmpty() && candidate.size >= active.size) { "Missing or shrinking gallery" }
    require(byteCount == candidate.size * 512L * 2L) { "Incorrect fp16 gallery length" }
    require(active.indices.all { active[it] == candidate[it] }) { "Existing gallery row changed" }
    require(candidate.toHashSet().size == candidate.size) { "Duplicate gallery ID" }
    val exactIds = candidate.map(::exactCardIdFromGalleryId)
    require(exactIds.toHashSet().size == exactIds.size) { "Duplicate exact card ID" }
    return exactIds.drop(active.size).toSet()
}

private fun exactCardIdFromGalleryId(galleryId: String): String {
    val normalized = galleryId.replace('\\', '/')
    val firstSlash = normalized.indexOf('/')
    if (firstSlash <= 0) error("Gallery ID has no set directory: $galleryId")
    val setId = normalized.substring(0, firstSlash).substringBefore('_')
    if (setId.isBlank()) error("Gallery ID has no set ID: $galleryId")
    val filename = normalized.substringAfterLast('/')
    val stem = filename.substringBeforeLast('.', missingDelimiterValue = "")
    val marker = "_$setId-"
    val markerIndex = stem.lowercase().lastIndexOf(marker.lowercase())
    if (markerIndex < 0) {
        error("Gallery filename has no canonical exact-ID suffix: $galleryId")
    }
    return stem.substring(markerIndex + 1).takeIf(String::isNotBlank)
        ?: error("Gallery filename has a blank exact-ID suffix: $galleryId")
}
