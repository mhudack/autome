import Foundation
import Capacitor
import CoreLocation
import UIKit

/// Passive location capture for the day-timezone rollups (backend:
/// services/location.py, POST /api/location/fixes).
///
/// Registered by hand in MainViewController — local plugins aren't
/// auto-discovered the way SPM ones are.
///
/// ## Why this uploads natively instead of handing fixes to the webview
///
/// The whole point of Significant Location Change monitoring is that iOS
/// relaunches the app for an event even after a force-quit or a reboot. That
/// relaunch is a *background* launch with a short wall-clock budget, and the
/// WKWebView is not guaranteed to have booted, restored Preferences, or
/// finished authenticating by the time the budget runs out. Routing the fix
/// through JS would mean the one wake we care about most is the one most
/// likely to drop it. So the plugin owns the queue and the upload, and the
/// webview's only job is to hand it a bearer token (the same pattern
/// WidgetBridgePlugin uses to give the widget extension credentials).
///
/// ## Acquisition layers (no timers, no continuous background location)
///
/// 1. `startMonitoringSignificantLocationChanges` — the always-on backbone.
///    Survives force-quit and reboot; fires roughly on cell-tower changes.
/// 2. `startMonitoringVisits` — CLVisit arrive/depart dwell events, which is
///    what actually pins down "he was at this place from X to Y".
/// 3. An opportunistic one-shot `requestLocation()` on any wake (plugin load,
///    an SLC or visit delivery, app foreground, or an explicit `syncNow`)
///    when the newest fix we hold is older than `oneShotStalenessSeconds`.
@objc(LocationPlugin)
public class LocationPlugin: CAPPlugin, CAPBridgedPlugin, CLLocationManagerDelegate {
    public let identifier = "LocationPlugin"
    public let jsName = "LocationCapture"
    public let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "isAvailable", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "getStatus", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "requestPermissions", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "start", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "stop", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "setSession", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "clearSession", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "syncNow", returnType: CAPPluginReturnPromise)
    ]

    // ─── Tuning ──────────────────────────────────────────────────────────

    /// A wake only takes a one-shot fix if what we hold is older than this.
    private let oneShotStalenessSeconds: TimeInterval = 15 * 60
    /// The server caps a batch at 1000 of each kind (MAX_BATCH in
    /// routers/location.py); stay well under it and let the flush loop
    /// iterate rather than risking a 413 on a long offline stretch.
    private let uploadBatchSize = 500
    /// Roughly a month of dense capture. Past this the oldest entries go —
    /// a queue that can grow without bound is a disk-space bug waiting on a
    /// long trip with no signal.
    private let maxQueuedFixes = 5000
    private let maxQueuedVisits = 2000

    // ─── Persisted state ─────────────────────────────────────────────────

    private static let enabledKey = "fulldna_loc_enabled"
    private static let tokenKey = "fulldna_loc_token"
    private static let originKey = "fulldna_loc_origin"
    private static let lastFixKey = "fulldna_loc_last_fix"

    // ─── Managers ────────────────────────────────────────────────────────

    /// SLC + visits live on this one. It is the only manager whose
    /// authorization callbacks we act on.
    private let slcManager = CLLocationManager()
    /// One-shot `requestLocation()` calls live on a *separate* manager purely
    /// so the delegate can tell the two apart: SLC deliveries and one-shot
    /// deliveries both arrive via didUpdateLocations, and labelling a fix
    /// 'slc' vs 'oneshot' by a pending-request flag mislabels whenever an SLC
    /// event lands while a one-shot is in flight. Manager identity can't lie.
    private let oneShotManager = CLLocationManager()

    // Not a bare Bool: if iOS suspends the app between requestLocation() and
    // its callback — the normal outcome of a background wake — neither
    // didUpdateLocations nor didFailWithError ever runs, and a plain latch
    // stays true for the life of the process, silently disabling every later
    // one-shot. A timestamp lets the request expire.
    private var oneShotStartedAt: Date?
    private let oneShotTimeout: TimeInterval = 60
    private var pendingAuthCall: CAPPluginCall?
    private var flushing = false

    /// Serializes every read/write of the on-disk queue. Delegate callbacks
    /// arrive on the main queue, uploads complete on a URLSession queue.
    private let queueIO = DispatchQueue(label: "com.example.autome.location.queue")

    // ─── Wire format ─────────────────────────────────────────────────────
    // These are the exact field names POST /api/location/fixes expects, so
    // the on-disk queue file *is* the request body. One format, not two.

    private struct QueuedFix: Codable, Equatable {
        let ts_utc: String
        let lat: Double
        let lon: Double
        let accuracy_m: Double?
        let source: String
        let battery_pct: Double?
    }

    private struct QueuedVisit: Codable, Equatable {
        let arrival_utc: String
        let departure_utc: String?
        let lat: Double
        let lon: Double
        let accuracy_m: Double?
    }

    private struct Batch: Codable {
        var fixes: [QueuedFix]
        var visits: [QueuedVisit]
    }

    // ─── Lifecycle ───────────────────────────────────────────────────────

    override public func load() {
        for m in [slcManager, oneShotManager] {
            m.delegate = self
            m.pausesLocationUpdatesAutomatically = true
            // Deliberately NOT setting allowsBackgroundLocationUpdates: it
            // requires the 'location' background mode, which this app does
            // not declare and does not need. See Info.plist.
        }
        // SLC and visits ignore desiredAccuracy; it is set for consistency.
        slcManager.desiredAccuracy = kCLLocationAccuracyHundredMeters
        // The one-shot only has to place him in a timezone and a rough area
        // (the day rollups), so a cell/Wi-Fi fix is enough. Kilometer
        // accuracy lets iOS answer without powering up GPS, which on a
        // background wake is the most expensive thing this plugin can do
        // (HUD-406 M1).
        oneShotManager.desiredAccuracy = kCLLocationAccuracyKilometer

        NotificationCenter.default.addObserver(
            self, selector: #selector(appDidBecomeActive),
            name: UIApplication.didBecomeActiveNotification, object: nil)

        // A background relaunch (SLC event after force-quit or reboot) runs
        // this and nothing else — the webview may never get far enough to
        // call start(). Resuming from the persisted flag here is what makes
        // capture survive termination.
        guard UserDefaults.standard.bool(forKey: LocationPlugin.enabledKey) else { return }
        setBatteryMonitoring(true)
        beginMonitoring()
        wake(reason: "launch")
    }

    /// Battery level rides along on each fix (`battery_pct`), and reading it
    /// needs monitoring on. Monitoring itself has a cost and nothing else in
    /// the app reads the level, so it is on only while capture is (HUD-406
    /// L3). UIDevice is main-thread only; every caller is on main.
    private func setBatteryMonitoring(_ on: Bool) {
        UIDevice.current.isBatteryMonitoringEnabled = on
    }

    @objc private func appDidBecomeActive() {
        guard UserDefaults.standard.bool(forKey: LocationPlugin.enabledKey) else { return }
        wake(reason: "foreground")
    }

    /// The opportunistic path: take a fix if what we hold is stale, and push
    /// whatever is queued. Safe to call from any wake source: plugin load
    /// (including an SLC or visit relaunch), an SLC or visit delivery, app
    /// foreground, authorization change, or JS.
    private func wake(reason: String) {
        if isStale(trustCachedLocation: reason == "launch") { requestOneShot() }
        flush(reason: reason, completion: nil)
    }

    /// `trustCachedLocation` is for the launch wake only. A relaunch caused
    /// by an SLC event runs load() → wake("launch") before the delegate has
    /// delivered that event, so lastFixKey still holds the previous fix and
    /// a one-shot would be taken for a location iOS is about to hand over.
    /// The manager's cached location is that event; if it is recent, it
    /// counts (HUD-406 M1). It is only a staleness signal: the fix is queued
    /// when didUpdateLocations delivers it.
    ///
    /// On every other wake nothing is about to be delivered, so a recent
    /// cached location would suppress the one-shot and queue nothing, and a
    /// stationary day would collect fewer fixes. Those wakes judge by
    /// lastFixKey alone. (A user's own cold launch also passes through here;
    /// its didBecomeActive wake follows at once and judges by lastFixKey.)
    private func isStale(trustCachedLocation: Bool) -> Bool {
        let now = Date().timeIntervalSince1970
        if trustCachedLocation,
           let cached = slcManager.location, cached.horizontalAccuracy >= 0,
           now - cached.timestamp.timeIntervalSince1970 <= oneShotStalenessSeconds {
            return false
        }
        let last = UserDefaults.standard.double(forKey: LocationPlugin.lastFixKey)
        if last <= 0 { return true }
        return now - last > oneShotStalenessSeconds
    }

    // ─── JS surface ──────────────────────────────────────────────────────

    @objc func isAvailable(_ call: CAPPluginCall) {
        // Deliberately not hopping to main: locationServicesEnabled() can
        // block, and Apple asks that it be called off the main thread —
        // which is where Capacitor already runs plugin methods.
        call.resolve([
            "available": CLLocationManager.locationServicesEnabled(),
            "significantChange": CLLocationManager.significantLocationChangeMonitoringAvailable(),
            // Apple documents no availability check for startMonitoringVisits();
            // isMonitoringAvailable(for:) takes a CLRegion subclass and CLVisit
            // is not one. Visit monitoring is available wherever location is.
            "visits": CLLocationManager.locationServicesEnabled()
        ])
    }

    @objc func getStatus(_ call: CAPPluginCall) {
        let counts = queuedCounts()
        let last = UserDefaults.standard.double(forKey: LocationPlugin.lastFixKey)
        onMain {
            call.resolve([
                "authorization": self.authorizationName,
                "enabled": UserDefaults.standard.bool(forKey: LocationPlugin.enabledKey),
                "hasSession": (UserDefaults.standard.string(forKey: LocationPlugin.tokenKey) ?? "").isEmpty == false,
                "queuedFixes": counts.fixes,
                "queuedVisits": counts.visits,
                "lastFixAt": last > 0 ? LocationPlugin.iso(Date(timeIntervalSince1970: last)) : NSNull()
            ])
        }
    }

    /// The provisional While-Using → Always upgrade. Ask for While-Using
    /// first; the moment that lands, ask for Always. On a first ask iOS grants
    /// "provisional Always" without a second prompt — the app gets background
    /// delivery straight away and the user is asked to confirm later, once
    /// there is real usage to show them. Asking for Always cold gets a much
    /// worse answer.
    // `override`, because CAPPlugin already declares requestPermissions: —
    // redeclaring it at internal access without override is a compile error,
    // and it's invisible to any type-check that stubs Capacitor out.
    @objc override public func requestPermissions(_ call: CAPPluginCall) {
        // Capacitor dispatches plugin methods off the main thread; every
        // CLLocationManager and UIApplication call below has to be back on it.
        onMain {
            switch self.slcManager.authorizationStatus {
            case .notDetermined:
                // Settle any in-flight request before replacing it, or its JS
                // promise never resolves in either direction.
                self.pendingAuthCall?.resolve(["superseded": true])
                self.pendingAuthCall = call
                self.slcManager.requestWhenInUseAuthorization()
                self.armAuthTimeout()
            case .authorizedWhenInUse:
                // Settle any in-flight request before replacing it, or its JS
                // promise never resolves in either direction.
                self.pendingAuthCall?.resolve(["superseded": true])
                self.pendingAuthCall = call
                self.slcManager.requestAlwaysAuthorization()
                self.armAuthTimeout()
            default:
                // Always, denied, or restricted — nothing left to ask for. A
                // denial has to be undone in Settings, not by re-prompting.
                call.resolve(["authorization": self.authorizationName])
            }
        }
    }

    /// If the user swipes the prompt away or backgrounds the app, the
    /// authorization callback may never come and the JS promise would hang
    /// forever. Resolve with whatever we've got.
    private func armAuthTimeout() {
        DispatchQueue.main.asyncAfter(deadline: .now() + 60) { [weak self] in
            guard let self = self, let call = self.pendingAuthCall else { return }
            self.pendingAuthCall = nil
            call.resolve(["authorization": self.authorizationName, "timedOut": true])
        }
    }

    @objc func start(_ call: CAPPluginCall) {
        UserDefaults.standard.set(true, forKey: LocationPlugin.enabledKey)
        onMain {
            self.setBatteryMonitoring(true)
            self.beginMonitoring()
            self.wake(reason: "start")
            call.resolve(["authorization": self.authorizationName, "monitoring": true])
        }
    }

    @objc func stop(_ call: CAPPluginCall) {
        UserDefaults.standard.set(false, forKey: LocationPlugin.enabledKey)
        onMain {
            self.slcManager.stopMonitoringSignificantLocationChanges()
            self.slcManager.stopMonitoringVisits()
            self.setBatteryMonitoring(false)
            call.resolve()
        }
    }

    /// The webview owns auth; it hands the token down so background wakes can
    /// upload without it. Same shape as WidgetBridgePlugin.setSession.
    @objc func setSession(_ call: CAPPluginCall) {
        guard let token = call.getString("token") else {
            call.reject("token is required"); return
        }
        let origin = call.getString("apiOrigin") ?? (Bundle.main.object(forInfoDictionaryKey: "AutomeAPIOrigin") as? String) ?? "https://example.com"
        // Match WidgetBridgePlugin.setSession: the webview calls this on boot
        // and token refresh; only rewrite and flush when credentials actually
        // changed (note that a 401 drops tokenKey, so re-seeding always changes).
        let changed = UserDefaults.standard.string(forKey: LocationPlugin.tokenKey) != token
            || UserDefaults.standard.string(forKey: LocationPlugin.originKey) != origin
        if changed {
            UserDefaults.standard.set(token, forKey: LocationPlugin.tokenKey)
            UserDefaults.standard.set(origin, forKey: LocationPlugin.originKey)
            // A fresh token is the usual cure for a queue stalled on 401.
            onMain { self.flush(reason: "session", completion: nil) }
        }
        call.resolve()
    }

    /// Logout. The webview flushes the queue first, under the account that
    /// recorded it; then capture stops and anything left is dropped. The
    /// queue carries no account, so keeping it meant the NEXT person to sign
    /// in on this phone uploaded the last one's whereabouts into their own
    /// account — and capture kept recording for nobody in between (tenancy
    /// audit, Oct 2026). Whoever signs in next turns capture on themselves.
    @objc func clearSession(_ call: CAPPluginCall) {
        UserDefaults.standard.removeObject(forKey: LocationPlugin.tokenKey)
        UserDefaults.standard.set(false, forKey: LocationPlugin.enabledKey)
        onMain {
            self.slcManager.stopMonitoringSignificantLocationChanges()
            self.slcManager.stopMonitoringVisits()
            self.setBatteryMonitoring(false)
            self.queueIO.sync { try? FileManager.default.removeItem(at: self.queueURL) }
            call.resolve()
        }
    }

    @objc func syncNow(_ call: CAPPluginCall) {
        let force = call.getBool("force") == true
        onMain {
            if force || self.isStale(trustCachedLocation: false) { self.requestOneShot() }
            self.flush(reason: "manual") { result in call.resolve(result) }
        }
    }

    // ─── CLLocationManagerDelegate ───────────────────────────────────────

    public func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        // Both managers report the same process-wide status; act once.
        guard manager === slcManager else { return }
        let status = manager.authorizationStatus

        if let call = pendingAuthCall {
            if status == .authorizedWhenInUse {
                // Step two of the upgrade. Keep the call pending — it
                // resolves on the next callback (or the timeout).
                manager.requestAlwaysAuthorization()
            } else if status != .notDetermined {
                pendingAuthCall = nil
                call.resolve(["authorization": authorizationName])
            }
        }

        if status == .authorizedAlways || status == .authorizedWhenInUse {
            if UserDefaults.standard.bool(forKey: LocationPlugin.enabledKey) {
                beginMonitoring()
                wake(reason: "authorized")
            }
        }
    }

    public func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        let source = manager === oneShotManager ? "oneshot" : "slc"
        if manager === oneShotManager { oneShotStartedAt = nil }

        let battery = LocationPlugin.batteryPercent()
        var fixes: [QueuedFix] = []
        var latestFixTime: Date?
        for loc in locations {
            // A negative horizontalAccuracy means the fix is invalid; the
            // coordinate is meaningless and would land as a real row.
            guard loc.horizontalAccuracy >= 0 else { continue }
            fixes.append(QueuedFix(
                ts_utc: LocationPlugin.iso(loc.timestamp),
                lat: loc.coordinate.latitude,
                lon: loc.coordinate.longitude,
                accuracy_m: loc.horizontalAccuracy,
                source: source,
                battery_pct: battery
            ))
            if latestFixTime == nil || loc.timestamp > latestFixTime! {
                latestFixTime = loc.timestamp
            }
        }
        if !fixes.isEmpty {
            appendBatch(fixes: fixes, visits: [], latestFixTime: latestFixTime)
        }
        flush(reason: source, completion: nil)
    }

    public func locationManager(_ manager: CLLocationManager, didVisit visit: CLVisit) {
        let arrival: String? = visit.arrivalDate == Date.distantPast
            ? nil : LocationPlugin.iso(visit.arrivalDate)
        // distantFuture means "still here" — the departure arrives in a
        // second callback later, and the server upserts it onto this row.
        let departure: String? = visit.departureDate == Date.distantFuture
            ? nil : LocationPlugin.iso(visit.departureDate)

        // Either timestamp is enough to place him somewhere at a moment, so
        // always record the fix. The visit row itself is keyed on arrival
        // server-side, so one with an unknown arrival can't be filed.
        var fixes: [QueuedFix] = []
        var latestFixTime: Date?
        let stamp = arrival ?? departure
        let stampDate = visit.arrivalDate != Date.distantPast ? visit.arrivalDate : visit.departureDate
        if let stamp = stamp, visit.horizontalAccuracy >= 0 {
            fixes.append(QueuedFix(
                ts_utc: stamp,
                lat: visit.coordinate.latitude,
                lon: visit.coordinate.longitude,
                accuracy_m: visit.horizontalAccuracy,
                source: "visit",
                battery_pct: LocationPlugin.batteryPercent()
            ))
            latestFixTime = stampDate
        }

        var visits: [QueuedVisit] = []
        if let arrival = arrival {
            visits.append(QueuedVisit(
                arrival_utc: arrival,
                departure_utc: departure,
                lat: visit.coordinate.latitude,
                lon: visit.coordinate.longitude,
                accuracy_m: visit.horizontalAccuracy >= 0 ? visit.horizontalAccuracy : nil
            ))
        }

        if !fixes.isEmpty || !visits.isEmpty {
            appendBatch(fixes: fixes, visits: visits, latestFixTime: latestFixTime)
        }

        wake(reason: "visit")
    }

    public func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {
        if manager === oneShotManager { oneShotStartedAt = nil }
        CAPLog.print("LocationPlugin: location error \(error.localizedDescription)")
    }

    // ─── Acquisition ─────────────────────────────────────────────────────

    private func beginMonitoring() {
        let status = slcManager.authorizationStatus
        guard status == .authorizedAlways || status == .authorizedWhenInUse else { return }

        if CLLocationManager.significantLocationChangeMonitoringAvailable() {
            slcManager.startMonitoringSignificantLocationChanges()
        }
        if CLLocationManager.locationServicesEnabled() {
            slcManager.startMonitoringVisits()
        }
    }

    private func requestOneShot() {
        let status = slcManager.authorizationStatus
        guard status == .authorizedAlways || status == .authorizedWhenInUse else { return }
        // requestLocation() cancels a pending request if called again, and
        // the cancelled one reports an error rather than a fix.
        if let started = oneShotStartedAt,
           Date().timeIntervalSince(started) < oneShotTimeout { return }
        oneShotStartedAt = Date()
        oneShotManager.requestLocation()
    }

    /// -1 means monitoring is off or the level is unknown (it always is in
    /// the simulator); send nothing rather than a fake reading.
    private static func batteryPercent() -> Double? {
        let level = UIDevice.current.batteryLevel
        return level < 0 ? nil : Double((level * 100).rounded())
    }

    private static let isoLock = NSLock()
    private static let isoFormatter: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        f.timeZone = TimeZone(identifier: "UTC")
        return f
    }()

    private static func iso(_ date: Date) -> String {
        isoLock.lock()
        defer { isoLock.unlock() }
        return isoFormatter.string(from: date)
    }

    // ─── Queue ───────────────────────────────────────────────────────────

    /// Cached queue file URL (Application Support, created once on first use).
    private static let cachedQueueURL: URL = {
        let fm = FileManager.default
        let dir = (try? fm.url(for: .applicationSupportDirectory, in: .userDomainMask,
                               appropriateFor: nil, create: true))
            ?? fm.urls(for: .documentDirectory, in: .userDomainMask)[0]
        // Application Support isn't created for you; Caches would be wrong
        // here because iOS may purge it and these fixes exist nowhere else.
        if !fm.fileExists(atPath: dir.path) {
            try? fm.createDirectory(at: dir, withIntermediateDirectories: true)
        }
        return dir.appendingPathComponent("fulldna-location-queue.json")
    }()

    private var queueURL: URL { LocationPlugin.cachedQueueURL }

    private func readQueue() -> Batch {
        guard let data = try? Data(contentsOf: queueURL),
              let batch = try? JSONDecoder().decode(Batch.self, from: data) else {
            return Batch(fixes: [], visits: [])
        }
        return batch
    }

    private func writeQueue(_ batch: Batch) {
        guard let data = try? JSONEncoder().encode(batch) else { return }
        try? data.write(to: queueURL, options: .atomic)
    }

    private func queuedCounts() -> (fixes: Int, visits: Int) {
        queueIO.sync {
            let b = readQueue()
            return (b.fixes.count, b.visits.count)
        }
    }

    /// Persist a callback's fixes and/or visits in a single read-modify-write
    /// on `queueIO` instead of per-item disk round-trips.
    private func appendBatch(fixes: [QueuedFix], visits: [QueuedVisit], latestFixTime: Date?) {
        queueIO.sync {
            var b = readQueue()
            var dirty = false

            for fix in fixes {
                // The server dedupes on (user, ts, lat, lon), so a repeat is
                // harmless there — but it would still sit in the queue taking up
                // a batch slot, and the layers overlap by design.
                if b.fixes.contains(where: { $0.ts_utc == fix.ts_utc && $0.lat == fix.lat && $0.lon == fix.lon }) {
                    continue
                }
                b.fixes.append(fix)
                dirty = true
            }
            if b.fixes.count > maxQueuedFixes {
                b.fixes.removeFirst(b.fixes.count - maxQueuedFixes)
                dirty = true
            }

            for visit in visits {
                // A departure callback repeats an arrival we already hold; keep
                // the newer one, which is the one carrying the departure.
                if let i = b.visits.firstIndex(where: {
                    $0.arrival_utc == visit.arrival_utc && $0.lat == visit.lat && $0.lon == visit.lon
                }) {
                    if b.visits[i] != visit {
                        b.visits[i] = visit
                        dirty = true
                    }
                } else {
                    b.visits.append(visit)
                    dirty = true
                }
            }
            if b.visits.count > maxQueuedVisits {
                b.visits.removeFirst(b.visits.count - maxQueuedVisits)
                dirty = true
            }

            if dirty {
                writeQueue(b)
            }
        }
        // The fix's own timestamp, not the wall clock at enqueue. A CLVisit
        // delivers a location that may be minutes old and appends it before
        // asking for an opportunistic one-shot; stamping "now" made the
        // staleness check pass instantly, so that one-shot never happened.
        if let fixTime = latestFixTime {
            UserDefaults.standard.set(max(
                UserDefaults.standard.double(forKey: LocationPlugin.lastFixKey),
                fixTime.timeIntervalSince1970
            ), forKey: LocationPlugin.lastFixKey)
        }
    }

    /// Drop the first `fixes`/`visits` entries. Correct because entries are
    /// only ever appended at the tail and uploaded from the head, so an item
    /// queued mid-flight can't be dropped by a flush that never saw it.
    private func dropHead(fixes: Int, visits: Int) {
        queueIO.sync {
            var b = readQueue()
            b.fixes.removeFirst(min(fixes, b.fixes.count))
            b.visits.removeFirst(min(visits, b.visits.count))
            writeQueue(b)
        }
    }

    // ─── Upload ──────────────────────────────────────────────────────────

    /// Push queued fixes to the backend, oldest first. The endpoint is
    /// idempotent on (user, ts, lat, lon), so anything we send twice because
    /// a response was lost is counted as a duplicate rather than stored
    /// twice — which is why entries are only dropped after a 2xx, never
    /// optimistically.
    private func flush(reason: String, completion: (([String: Any]) -> Void)?) {
        guard let token = UserDefaults.standard.string(forKey: LocationPlugin.tokenKey), !token.isEmpty else {
            completion?(["uploaded": 0, "queued": queuedCounts().fixes, "reason": "no session"])
            return
        }
        guard !flushing else {
            completion?(["uploaded": 0, "queued": queuedCounts().fixes, "reason": "busy"])
            return
        }

        let snapshot: Batch = queueIO.sync {
            let b = readQueue()
            return Batch(fixes: Array(b.fixes.prefix(uploadBatchSize)),
                         visits: Array(b.visits.prefix(uploadBatchSize)))
        }
        guard !snapshot.fixes.isEmpty || !snapshot.visits.isEmpty else {
            completion?(["uploaded": 0, "queued": 0, "reason": "empty"])
            return
        }

        let origin = UserDefaults.standard.string(forKey: LocationPlugin.originKey)
            ?? (Bundle.main.object(forInfoDictionaryKey: "AutomeAPIOrigin") as? String) ?? "https://example.com"
        guard let url = URL(string: origin + "/api/location/fixes"),
              let body = try? JSONEncoder().encode(snapshot) else {
            completion?(["uploaded": 0, "queued": queuedCounts().fixes, "reason": "bad request"])
            return
        }

        flushing = true

        // A background wake gives us seconds, not minutes. This buys enough
        // time for the POST to finish instead of being suspended mid-flight
        // and retried on the next wake. It needs no background mode.
        var bgTask: UIBackgroundTaskIdentifier = .invalid
        bgTask = UIApplication.shared.beginBackgroundTask(withName: "fulldna-location-upload") {
            UIApplication.shared.endBackgroundTask(bgTask)
            bgTask = .invalid
        }
        let endTask = {
            if bgTask != .invalid {
                UIApplication.shared.endBackgroundTask(bgTask)
                bgTask = .invalid
            }
        }

        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        req.httpBody = body
        req.timeoutInterval = 30

        URLSession.shared.dataTask(with: req) { [weak self] data, response, error in
            // Back to main: UIApplication (the background task) is
            // main-thread-only, and `flushing` plus the recursive re-entry
            // below are only safe if every flush runs on one thread.
            DispatchQueue.main.async {
            guard let self = self else { endTask(); return }
            self.flushing = false

            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            if error != nil || !(200...299).contains(code) {
                if code == 401 {
                    // Expired token. Drop it so the webview re-seeds one on
                    // next foreground; the queue waits, it isn't lost.
                    UserDefaults.standard.removeObject(forKey: LocationPlugin.tokenKey)
                }
                CAPLog.print("LocationPlugin: upload failed (\(reason)) status=\(code) \(error?.localizedDescription ?? "")")
                let counts = self.queuedCounts()
                endTask()
                completion?(["uploaded": 0, "queued": counts.fixes, "queuedVisits": counts.visits,
                             "status": code, "reason": "failed"])
                return
            }

            self.dropHead(fixes: snapshot.fixes.count, visits: snapshot.visits.count)

            var stored = 0
            var duplicates = 0
            if let data = data,
               let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                stored = ((json["stored"] as? [String: Any])?["fixes"] as? Int) ?? 0
                duplicates = ((json["duplicates"] as? [String: Any])?["fixes"] as? Int) ?? 0
            }

            let remaining = self.queuedCounts()
            endTask()

            if remaining.fixes > 0 || remaining.visits > 0 {
                // More than one batch was waiting (a long offline stretch).
                self.flush(reason: reason, completion: completion)
                return
            }
            completion?(["uploaded": snapshot.fixes.count, "stored": stored,
                         "duplicates": duplicates, "queued": 0, "queuedVisits": 0])
            }
        }.resume()
    }

    // ─── Misc ────────────────────────────────────────────────────────────

    /// Capacitor calls plugin methods on a background queue. CoreLocation and
    /// UIApplication both want the main thread, so everything touching them
    /// goes through here.
    private func onMain(_ block: @escaping () -> Void) {
        if Thread.isMainThread { block() } else { DispatchQueue.main.async(execute: block) }
    }

    private var authorizationName: String {
        switch slcManager.authorizationStatus {
        case .notDetermined: return "notDetermined"
        case .restricted: return "restricted"
        case .denied: return "denied"
        case .authorizedAlways: return "always"
        case .authorizedWhenInUse: return "whenInUse"
        @unknown default: return "unknown"
        }
    }
}
