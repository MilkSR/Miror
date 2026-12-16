import Foundation
import ComposeApp

#if canImport(NearbyConnections)
import NearbyConnections

/// Nearby delivers all delegates on the ConnectionManager's queue, including its
/// own bookkeeping for payload progress. Use that same queue for Kotlin calls
/// and marshal SDK completion blocks (which can arrive on other threads) onto it.
final class MirorLinkService: NSObject, MirorLinkNativeBridge {
    private let queue = DispatchQueue(label: "miror.link.nearby", qos: .userInitiated)
    private let queueKey = DispatchSpecificKey<Void>()

    private var listener: MirorLinkNativeListener?
    private var connectionManager: ConnectionManager?
    private var advertiser: Advertiser?
    private var discoverer: Discoverer?
    private var advertising = false
    private var discovering = false
    private var advertisingStart: MirorLinkRadioStart?
    private var discoveryStart: MirorLinkRadioStart?

    private var endpointInfo: [EndpointID: Data] = [:]
    private var incoming = Set<EndpointID>()
    // Each request may retire only its own attempt. Verification takes ownership
    // through the terminal callback, even after we answer the verification handler.
    private struct PendingConnection {
        var requests = Set<UUID>()
        var initiated = false
    }
    private var connecting: [EndpointID: PendingConnection] = [:]
    private var verificationHandlers: [EndpointID: (Bool) -> Void] = [:]
    private var connected: [EndpointID: Int64] = [:]
    private var nextConnectionID: Int64 = 0

    // Only outgoing transfers own a Kotlin permit. Nearby also delivers progress
    // for incoming payloads, so correlate by SDK payload id and endpoint.
    private struct Outgoing {
        let endpoint: EndpointID
        let token: Int64
    }
    private var outgoing: [PayloadID: Outgoing] = [:]

    private static let maxTrackedPeers = 32
    private static let maxEndpointInfoBytes = 96
    private static let maxFrameBytes = 24 * 1024
    // Keep discovery, advertising and bandwidth upgrades on the same local
    // transports. Nearby's separate AWDL medium hashes serviceID + "_AWDL",
    // which would require a second Bonjour declaration and is Apple-only.
    private static let localMediums: Set<NearbyConnections.Medium> = [.bluetooth, .ble, .wifiLAN]

    override init() {
        super.init()
        queue.setSpecific(key: queueKey, value: ())
    }

    private func serialized<T>(_ operation: () -> T) -> T {
        // Resuming Kotlin can itself synchronously call the bridge.
        if DispatchQueue.getSpecific(key: queueKey) != nil { return operation() }
        return queue.sync(execute: operation)
    }

    func isAvailable() -> Bool { true }

    func setListener(listener: MirorLinkNativeListener?) {
        serialized { self.listener = listener }
    }

    private func manager(serviceId: String) -> ConnectionManager {
        if let existing = connectionManager { return existing }
        let created = ConnectionManager(serviceID: serviceId, strategy: .pointToPoint, queue: queue)
        created.delegate = self
        connectionManager = created
        return created
    }

    func startAdvertising(endpointInfo: Data, serviceId: String, start: MirorLinkRadioStart) {
        serialized {
            guard !advertising else { return start.finish(succeeded: true) }
            let radio = advertiser ?? Advertiser(connectionManager: manager(serviceId: serviceId))
            advertiser = radio
            radio.delegate = self
            advertising = true
            advertisingStart = start
            radio.startAdvertising(using: endpointInfo, mediums: Self.localMediums) { [weak self] error in
                self?.queue.async { [weak self] in
                    guard let self, self.advertisingStart === start else { return }
                    self.advertisingStart = nil
                    self.advertising = error == nil
                    start.finish(succeeded: error == nil)
                }
            }
        }
    }

    func startDiscovery(serviceId: String, start: MirorLinkRadioStart) {
        serialized {
            guard !discovering else { return start.finish(succeeded: true) }
            let radio = discoverer ?? Discoverer(connectionManager: manager(serviceId: serviceId))
            discoverer = radio
            radio.delegate = self
            discovering = true
            discoveryStart = start
            radio.startDiscovery(mediums: Self.localMediums) { [weak self] error in
                self?.queue.async { [weak self] in
                    guard let self, self.discoveryStart === start else { return }
                    self.discoveryStart = nil
                    self.discovering = error == nil
                    start.finish(succeeded: error == nil)
                }
            }
        }
    }

    // Keep both SDK objects alive after stopping their radios. They own the
    // connection delegates, and selection stops discovery *before* requesting.
    func stopAdvertising() {
        serialized {
            advertising = false
            advertiser?.stopAdvertising()
            advertisingStart?.finish(succeeded: true)
            advertisingStart = nil
        }
    }

    func stopDiscovery() {
        serialized {
            discovering = false
            discoverer?.stopDiscovery()
            discoveryStart?.finish(succeeded: true)
            discoveryStart = nil
        }
    }

    func requestConnection(endpointId: String, endpointInfo: Data) {
        serialized {
            guard connected[endpointId] == nil else { return }
            guard let radio = discoverer,
                  connecting[endpointId] != nil || connecting.count < Self.maxTrackedPeers else {
                listener?.onConnectionFailed(endpointId: endpointId, reason: "discovery unavailable")
                return
            }
            let attempt = UUID()
            connecting[endpointId, default: PendingConnection()].requests.insert(attempt)
            radio.requestConnection(
                to: endpointId, using: endpointInfo, mediums: Self.localMediums
            ) { [weak self, weak radio] error in
                guard error != nil else { return }
                self?.queue.async { [weak self, weak radio] in
                    guard let self, let radio, self.discoverer === radio,
                          self.connecting[endpointId]?.requests.remove(attempt) != nil else { return }
                    // Nearby refuses a simultaneous or fallback request while the
                    // winner is still negotiating. Keep the winner eligible for
                    // .connected and let the coordinator apply its collision grace.
                    if let pending = self.connecting[endpointId],
                       pending.requests.isEmpty, !pending.initiated {
                        self.connecting.removeValue(forKey: endpointId)
                    }
                    guard self.verificationHandlers[endpointId] == nil else { return }
                    self.listener?.onConnectionFailed(endpointId: endpointId, reason: "request failed")
                }
            }
        }
    }

    private func resolveVerification(_ endpoint: EndpointID, accept: Bool) {
        guard let answer = verificationHandlers.removeValue(forKey: endpoint) else { return }
        if !accept { connecting.removeValue(forKey: endpoint) }
        answer(accept)
    }

    func acceptConnection(endpointId: String) {
        serialized { resolveVerification(endpointId, accept: true) }
    }

    func rejectConnection(endpointId: String) {
        serialized { resolveVerification(endpointId, accept: false) }
    }

    func send(endpointId: String, connectionId: Int64, token: Int64, frame: Data) -> Bool {
        serialized {
            guard let manager = connectionManager,
                  connected[endpointId] == connectionId, frame.count <= Self.maxFrameBytes else {
                return false
            }
            let id = PayloadID.unique()
            guard outgoing[id] == nil else { return false }
            outgoing[id] = Outgoing(endpoint: endpointId, token: token)
            _ = manager.send(frame, to: [endpointId], id: id) { [weak self, weak manager] error in
                // Submission success is not delivery. Wait for the terminal transfer
                // update, except when the SDK rejected the submission itself.
                guard error != nil else { return }
                self?.queue.async { [weak self, weak manager] in
                    guard let self, let manager, self.connectionManager === manager else { return }
                    self.finishPayload(id, from: endpointId)
                }
            }
            return true
        }
    }

    private func finishPayload(_ id: PayloadID, from endpoint: EndpointID) {
        guard outgoing[id]?.endpoint == endpoint,
              let sent = outgoing.removeValue(forKey: id) else { return }
        listener?.onPayloadFinished(endpointId: endpoint, token: sent.token)
    }

    private func retire(_ endpoint: EndpointID) {
        resolveVerification(endpoint, accept: false)
        connecting.removeValue(forKey: endpoint)
        connected.removeValue(forKey: endpoint)
        incoming.remove(endpoint)
        endpointInfo.removeValue(forKey: endpoint)
        outgoing = outgoing.filter { $0.value.endpoint != endpoint }
    }

    func disconnect(endpointId: String) {
        serialized {
            retire(endpointId)
            connectionManager?.disconnect(from: endpointId)
        }
    }

    func shutdown() {
        serialized {
            advertisingStart?.finish(succeeded: false)
            discoveryStart?.finish(succeeded: false)
            advertisingStart = nil
            discoveryStart = nil
            stopAdvertising()
            stopDiscovery()
            for endpoint in Set(connecting.keys).union(connected.keys).union(verificationHandlers.keys) {
                retire(endpoint)
                connectionManager?.disconnect(from: endpoint)
            }
            incoming.removeAll()
            endpointInfo.removeAll()
            outgoing.removeAll()
            advertiser = nil
            discoverer = nil
            connectionManager = nil
        }
    }

    private func remember(_ endpoint: EndpointID, _ context: Data) -> Bool {
        guard context.count <= Self.maxEndpointInfoBytes,
              endpointInfo[endpoint] != nil || endpointInfo.count < Self.maxTrackedPeers else {
            return false
        }
        endpointInfo[endpoint] = context
        return true
    }
}

extension MirorLinkService: DiscovererDelegate {
    func discoverer(_ discoverer: Discoverer, didFind endpointID: EndpointID, with context: Data) {
        guard self.discoverer === discoverer, discovering, remember(endpointID, context) else { return }
        listener?.onEndpointFound(endpointId: endpointID, endpointInfo: context)
    }

    func discoverer(_ discoverer: Discoverer, didLose endpointID: EndpointID) {
        guard self.discoverer === discoverer, discovering, connecting[endpointID] == nil else { return }
        endpointInfo.removeValue(forKey: endpointID)
        listener?.onEndpointLost(endpointId: endpointID)
    }
}

extension MirorLinkService: AdvertiserDelegate {
    func advertiser(
        _ advertiser: Advertiser, didReceiveConnectionRequestFrom endpointID: EndpointID,
        with context: Data, connectionRequestHandler: @escaping (Bool) -> Void
    ) {
        guard self.advertiser === advertiser, advertising,
              verificationHandlers[endpointID] == nil, connected[endpointID] == nil,
              remember(endpointID, context) else {
            connectionRequestHandler(false)
            return
        }
        // The SDK calls didReceive(verificationCode:) when we answer true. Emit
        // just one initiation, after its verification handler is actually owned.
        incoming.insert(endpointID)
        connectionRequestHandler(true)
    }
}

extension MirorLinkService: ConnectionManagerDelegate {
    func connectionManager(
        _ connectionManager: ConnectionManager, didReceive verificationCode: String,
        from endpointID: EndpointID, verificationHandler: @escaping (Bool) -> Void
    ) {
        let inbound = incoming.remove(endpointID) != nil
        guard self.connectionManager === connectionManager, let listener,
              inbound || connecting[endpointID] != nil,
              connected[endpointID] == nil,
              verificationHandlers[endpointID] == nil,
              verificationHandlers.count < Self.maxTrackedPeers,
              connecting[endpointID] != nil || connecting.count < Self.maxTrackedPeers else {
            verificationHandler(false)
            return
        }
        connecting[endpointID, default: PendingConnection()].initiated = true
        verificationHandlers[endpointID] = verificationHandler
        // Match Android v1. The coordinator answers only after peer/nonce selection.
        listener.onConnectionInitiated(
            endpointId: endpointID, endpointInfo: endpointInfo[endpointID], incoming: inbound
        )
    }

    func connectionManager(
        _ connectionManager: ConnectionManager, didReceive data: Data,
        withID payloadID: PayloadID, from endpointID: EndpointID
    ) {
        guard self.connectionManager === connectionManager, connected[endpointID] != nil,
              data.count <= Self.maxFrameBytes else { return }
        listener?.onFrameReceived(endpointId: endpointID, frame: data)
    }

    func connectionManager(
        _ connectionManager: ConnectionManager, didChangeTo state: ConnectionState,
        for endpointID: EndpointID
    ) {
        guard self.connectionManager === connectionManager else { return }
        switch state {
        case .connecting:
            break
        case .connected:
            guard connected[endpointID] == nil else { return }
            guard connecting.removeValue(forKey: endpointID) != nil, connected.count < Self.maxTrackedPeers else {
                connectionManager.disconnect(from: endpointID)
                return
            }
            nextConnectionID &+= 1
            connected[endpointID] = nextConnectionID
            listener?.onConnected(endpointId: endpointID, connectionId: nextConnectionID)
        case .disconnected:
            retire(endpointID)
            listener?.onDisconnected(endpointId: endpointID)
        case .rejected:
            guard connected[endpointID] == nil else { return }
            retire(endpointID)
            listener?.onConnectionFailed(endpointId: endpointID, reason: "rejected")
        }
    }

    func connectionManager(
        _ connectionManager: ConnectionManager, didReceive stream: InputStream,
        withID payloadID: PayloadID, from endpointID: EndpointID, cancellationToken token: CancellationToken
    ) {
        token.cancel()
    }

    func connectionManager(
        _ connectionManager: ConnectionManager, didStartReceivingResourceWithID payloadID: PayloadID,
        from endpointID: EndpointID, at localURL: URL, withName name: String,
        cancellationToken token: CancellationToken
    ) {
        token.cancel()
    }

    func connectionManager(
        _ connectionManager: ConnectionManager, didReceiveTransferUpdate update: TransferUpdate,
        from endpointID: EndpointID, forPayload payloadID: PayloadID
    ) {
        guard self.connectionManager === connectionManager else { return }
        switch update {
        case .progress: break
        case .success, .failure, .canceled: finishPayload(payloadID, from: endpointID)
        }
    }
}
#endif

@objc public final class MirorLinkBootstrap: NSObject {
    @objc public static func install() {
        #if canImport(NearbyConnections)
        MirorLinkBridgeRegistry.shared.bridge = MirorLinkService()
        #else
        #error("Miror Link requires the NearbyConnections Swift package")
        #endif
    }
}
