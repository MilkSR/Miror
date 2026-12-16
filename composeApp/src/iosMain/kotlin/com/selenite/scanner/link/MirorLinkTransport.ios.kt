@file:OptIn(kotlinx.cinterop.ExperimentalForeignApi::class)

package com.selenite.scanner.link

import kotlinx.cinterop.addressOf
import kotlinx.cinterop.usePinned
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.channels.BufferOverflow
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import platform.Foundation.NSData
import platform.Foundation.dataWithBytes
import platform.posix.memcpy

/** Swift owns Nearby. NSData bridges to Swift Data without a per-byte interop call. */
interface MirorLinkNativeBridge {
    fun isAvailable(): Boolean
    fun startAdvertising(endpointInfo: NSData, serviceId: String, start: MirorLinkRadioStart)
    fun startDiscovery(serviceId: String, start: MirorLinkRadioStart)
    fun stopAdvertising()
    fun stopDiscovery()
    fun requestConnection(endpointId: String, endpointInfo: NSData)
    fun acceptConnection(endpointId: String)
    fun rejectConnection(endpointId: String)
    fun send(endpointId: String, connectionId: Long, token: Long, frame: NSData): Boolean
    fun disconnect(endpointId: String)
    fun shutdown()
    fun setListener(listener: MirorLinkNativeListener?)
}

/** Keep the coordinator's startup timeout tied to Nearby's actual completion. */
class MirorLinkRadioStart internal constructor() {
    private val result = CompletableDeferred<Boolean>()
    fun finish(succeeded: Boolean) {
        result.complete(succeeded)
    }
    internal suspend fun await() {
        check(result.await()) { "Nearby startup failed" }
    }
}

interface MirorLinkNativeListener {
    fun onEndpointFound(endpointId: String, endpointInfo: NSData)
    fun onEndpointLost(endpointId: String)
    fun onConnectionInitiated(endpointId: String, endpointInfo: NSData?, incoming: Boolean)
    fun onConnected(endpointId: String, connectionId: Long)
    fun onConnectionFailed(endpointId: String, reason: String)
    fun onDisconnected(endpointId: String)
    fun onFrameReceived(endpointId: String, frame: NSData)
    fun onPayloadFinished(endpointId: String, token: Long)
    fun onFailure(reason: String, fatal: Boolean)
}

internal fun ByteArray.toLinkData(): NSData = usePinned { bytes ->
    NSData.dataWithBytes(if (isEmpty()) null else bytes.addressOf(0), size.toULong())
}

internal fun NSData.toLinkBytes(limit: Int): ByteArray? {
    if (length == 0uL || length > limit.toULong()) return null
    return ByteArray(length.toInt()).also { result ->
        result.usePinned { memcpy(it.addressOf(0), bytes, length) }
    }
}

/** Installed at app startup. Both the support probe and the coordinator need the same listener. */
object MirorLinkBridgeRegistry {
    var bridge: MirorLinkNativeBridge? = null
        set(value) {
            field = value
            transport = value?.let(::IosMirorLinkTransport)
        }
    internal var transport: MirorLinkTransport? = null
        private set
}

internal class IosMirorLinkTransport(
    private val bridge: MirorLinkNativeBridge,
) : MirorLinkTransport, MirorLinkNativeListener {
    private val _events = MutableSharedFlow<MirorLinkTransportEvent>(
        replay = 0,
        extraBufferCapacity = 512,
        onBufferOverflow = BufferOverflow.SUSPEND,
    )
    override val events: Flow<MirorLinkTransportEvent> = _events.asSharedFlow()

    private fun emit(event: MirorLinkTransportEvent) {
        if (!_events.tryEmit(event)) {
            mirorLinkLog("Dropped a Link transport event because the consumer is not keeping up")
        }
    }

    // The connection id changes even if Nearby reuses an endpoint id immediately.
    // A waiter from the old connection must never send into the replacement.
    private data class Outbound(
        val connections: Map<String, Long> = emptyMap(),
        val inFlight: Map<Long, String> = emptyMap(),
        val nextToken: Long = 1L,
    ) {
        fun without(endpointId: String) = copy(
            connections = connections - endpointId,
            inFlight = inFlight.filterValues { it != endpointId },
        )
    }
    private val outbound = MutableStateFlow(Outbound())

    init {
        bridge.setListener(this)
    }

    override suspend fun availability(): MirorLinkAvailability =
        if (bridge.isAvailable()) MirorLinkAvailability.Available
        else MirorLinkAvailability.PermissionsRequired

    override suspend fun startAdvertising(endpointInfo: ByteArray) {
        val start = MirorLinkRadioStart()
        bridge.startAdvertising(endpointInfo.toLinkData(), AndroidServiceIdParity.SERVICE_ID, start)
        start.await()
    }

    override suspend fun startDiscovery() {
        val start = MirorLinkRadioStart()
        bridge.startDiscovery(AndroidServiceIdParity.SERVICE_ID, start)
        start.await()
    }

    override suspend fun stopDiscovery() = bridge.stopDiscovery()

    override suspend fun stopAdvertising() = bridge.stopAdvertising()

    override suspend fun requestConnection(endpointId: String, endpointInfo: ByteArray) =
        bridge.requestConnection(endpointId, endpointInfo.toLinkData())

    override suspend fun acceptConnection(endpointId: String) = bridge.acceptConnection(endpointId)

    override suspend fun rejectConnection(endpointId: String) = bridge.rejectConnection(endpointId)

    override suspend fun send(endpointId: String, frame: ByteArray) {
        require(frame.size <= MirorLinkProtocol.MAX_FRAME_BYTES) {
            "Link frame exceeds the transport budget"
        }
        val connectionId = checkNotNull(outbound.value.connections[endpointId]) { "Link is closed" }
        while (true) {
            // first is cancellable. Every terminal callback or teardown wakes all
            // waiters. Only a successful CAS claims a slot, before entering Swift.
            val state = outbound.first {
                it.connections[endpointId] != connectionId || it.inFlight.size < MAX_IN_FLIGHT_PAYLOADS
            }
            check(state.connections[endpointId] == connectionId) { "Link was disconnected" }
            val token = state.nextToken
            val claimed = state.copy(
                inFlight = state.inFlight + (token to endpointId),
                nextToken = token + 1,
            )
            if (!outbound.compareAndSet(state, claimed)) continue
            try {
                currentCoroutineContext().ensureActive()
                check(bridge.send(endpointId, connectionId, token, frame.toLinkData())) {
                    "Nearby could not submit a Link frame"
                }
                return
            } catch (failure: Throwable) {
                onPayloadFinished(endpointId, token)
                throw failure
            }
        }
    }

    override fun onPayloadFinished(endpointId: String, token: Long) {
        outbound.update {
            if (it.inFlight[token] != endpointId) it else it.copy(inFlight = it.inFlight - token)
        }
    }

    override suspend fun disconnect(endpointId: String) {
        outbound.update { it.without(endpointId) }
        bridge.disconnect(endpointId)
    }

    override suspend fun shutdown() {
        outbound.update { Outbound(nextToken = it.nextToken) }
        bridge.shutdown()
    }

    // ------------------------------------------------------------- native callbacks

    private fun decode(info: NSData): MirorLinkEndpointInfo? = info
        .toLinkBytes(MirorLinkEndpointInfo.MAX_ENCODED_BYTES)
        ?.let { MirorLinkEndpointInfo.decode(it) }

    override fun onEndpointFound(endpointId: String, endpointInfo: NSData) {
        emit(MirorLinkTransportEvent.PeerFound(endpointId, decode(endpointInfo) ?: return))
    }

    override fun onEndpointLost(endpointId: String) {
        emit(MirorLinkTransportEvent.PeerLost(endpointId))
    }

    override fun onConnectionInitiated(endpointId: String, endpointInfo: NSData?, incoming: Boolean) {
        emit(MirorLinkTransportEvent.ConnectionInitiated(endpointId, endpointInfo?.let(::decode), incoming))
    }

    override fun onConnected(endpointId: String, connectionId: Long) {
        outbound.update {
            if (it.connections[endpointId] == connectionId) it
            else it.without(endpointId).copy(connections = it.connections + (endpointId to connectionId))
        }
        emit(MirorLinkTransportEvent.Connected(endpointId))
    }

    override fun onConnectionFailed(endpointId: String, reason: String) {
        // A simultaneous outbound request can lose after the inbound one connected.
        emit(MirorLinkTransportEvent.ConnectionFailed(endpointId, reason))
    }

    override fun onDisconnected(endpointId: String) {
        outbound.update { it.without(endpointId) }
        emit(MirorLinkTransportEvent.Disconnected(endpointId))
    }

    override fun onFrameReceived(endpointId: String, frame: NSData) {
        val bytes = frame.toLinkBytes(MirorLinkProtocol.MAX_FRAME_BYTES) ?: return
        emit(MirorLinkTransportEvent.FrameReceived(endpointId, bytes))
    }

    override fun onFailure(reason: String, fatal: Boolean) {
        emit(MirorLinkTransportEvent.TransportFailure(reason, fatal))
    }

    companion object {
        private const val MAX_IN_FLIGHT_PAYLOADS = 8
    }
}

/** Wire identity shared with Android, independent of the app's bundle identifier. */
internal object AndroidServiceIdParity {
    const val SERVICE_ID = "com.selenite.scanner.mirorlink"
}

/** Use the nickname chooser when multiple peers are present. */
internal actual fun createMirorLinkProximitySource(): MirorLinkProximitySource? = null
