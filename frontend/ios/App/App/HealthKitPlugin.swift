import Foundation
import Capacitor
import HealthKit

/// Custom Capacitor plugin bridging HealthKit. Phase 1: write manual
/// workouts to Apple Health (de-duped by the FullDNAWorkoutId metadata
/// key). Phase 2/3 will add State-of-Mind reads + nutrition writes.
@objc(HealthKitPlugin)
public class HealthKitPlugin: CAPPlugin, CAPBridgedPlugin {
    public let identifier = "HealthKitPlugin"
    public let jsName = "HealthKit"
    public let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "isAvailable", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "requestWorkoutAuthorization", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "syncWorkouts", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "queryWorkouts", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "queryHeartRateSeries", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "requestMoodAuthorization", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "queryStateOfMind", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "requestAssessmentAuthorization", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "saveAssessments", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "requestNutritionAuthorization", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "saveNutrition", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "deleteNutrition", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "nutritionAuthorization", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "requestNutritionReadAuthorization", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "queryNutrition", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "requestVitalsAuthorization", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "readVitals", returnType: CAPPluginReturnPromise)
    ]

    private let store = HKHealthStore()
    private let workoutIdKey = "FullDNAWorkoutId"

    /// HealthKit's own hard cap on a workout sample, in seconds (4 days).
    ///
    /// Exceeding it does not return an error — HKWorkout's initializer raises
    /// an ObjC NSException from -[HKObject _validateForCreation], and Swift
    /// cannot catch that, so the process aborts. The app died the instant
    /// Apple Health sync was switched on, with no crash handler ever running.
    ///
    /// The Strong CSV archive contained sessions of 24 DAYS (a bad duration
    /// field, with calories derived from it: 217,390 kcal). Those rows are
    /// cleaned up, but the guard belongs here: the data is an import away
    /// from being wrong again, and no server-side value should be able to
    /// terminate the app.
    private let healthKitMaxWorkoutDuration: TimeInterval = 345_600

    /// Longest session we'll treat as real. Well under HealthKit's cap, so a
    /// merely implausible workout is skipped rather than written.
    private let maxPlausibleWorkoutDuration: TimeInterval = 6 * 3600

    /// Run a HealthKit call that can raise an Objective-C exception.
    ///
    /// Swift cannot catch one, so it aborts the process — and the crash report
    /// keeps the stack while discarding the exception's `reason`, which is the
    /// one sentence naming what was wrong. HealthKit raises for an
    /// authorization request that mentions a type it will not share, and that
    /// killed this app repeatedly while I guessed at which type from a stack
    /// with the answer stripped out of it.
    ///
    /// Everything here is synchronous: HealthKit validates the request before
    /// it does anything asynchronous, so the raise happens inside the block.
    /// Returns HealthKit's own explanation, or nil when it completed.
    private func guarded(_ what: String, _ block: () -> Void) -> String? {
        do {
            try ObjCExceptionBarrier.perform(block)
            return nil
        } catch {
            let detail = error.localizedDescription
            NSLog("HealthKit: %@ raised: %@", what, detail)
            return detail
        }
    }

    @objc func isAvailable(_ call: CAPPluginCall) {
        call.resolve(["available": HKHealthStore.isHealthDataAvailable()])
    }

    @objc func requestWorkoutAuthorization(_ call: CAPPluginCall) {
        guard HKHealthStore.isHealthDataAvailable() else {
            call.resolve(["granted": false]); return
        }
        var share: Set<HKSampleType> = [HKObjectType.workoutType()]
        if let energy = HKObjectType.quantityType(forIdentifier: .activeEnergyBurned) {
            share.insert(energy)
        }
        // Read workouts too so the de-dupe query can see what we've written.
        // Heart rate joins the READ set. Until imports existed this only ever
        // needed to read workouts back for de-duping; a ride's HR is the half
        // of it worth having, and it lives in its own sample type.
        var read: Set<HKObjectType> = [HKObjectType.workoutType()]
        if let hr = HKObjectType.quantityType(forIdentifier: .heartRate) {
            read.insert(hr)
        }
        if let raised = guarded("workout authorization", {
            self.store.requestAuthorization(toShare: share, read: read) { success, error in
                if let error = error { call.reject(error.localizedDescription); return }
                call.resolve(["granted": success])
            }
        }) { call.reject(raised) }
    }

    /// One workout sync at a time.
    ///
    /// The de-dupe reads what Health already holds before deciding what to
    /// write. Two syncs running together both read the same "nothing here
    /// yet" and both write, so a launch sync overlapping a tap on Settings is
    /// two copies of every workout for one tap.
    private var syncingWorkouts = false
    private let syncFlag = NSLock()

    private func beginWorkoutSync() -> Bool {
        syncFlag.lock(); defer { syncFlag.unlock() }
        if syncingWorkouts { return false }
        syncingWorkouts = true
        return true
    }

    private func endWorkoutSync() {
        syncFlag.lock(); syncingWorkouts = false; syncFlag.unlock()
    }

    @objc func syncWorkouts(_ call: CAPPluginCall) {
        guard HKHealthStore.isHealthDataAvailable() else {
            call.resolve(["synced": 0, "skipped": 0]); return
        }
        guard beginWorkoutSync() else {
            call.resolve(["synced": 0, "skipped": 0, "busy": true]); return
        }
        let workouts = call.getArray("workouts", JSObject.self) ?? []
        guard !workouts.isEmpty else {
            endWorkoutSync()
            let authorized = store.authorizationStatus(for: .workoutType()) == .sharingAuthorized
            call.resolve([
                "synced": 0, "rewritten": 0, "duplicatesRemoved": 0,
                "skipped": 0, "total": 0, "authorized": authorized
            ])
            return
        }

        let batchIds = Array(Set(workouts.compactMap { $0["id"] as? String }))
        guard !batchIds.isEmpty else {
            endWorkoutSync()
            let authorized = store.authorizationStatus(for: .workoutType()) == .sharingAuthorized
            call.resolve([
                "synced": 0, "rewritten": 0, "duplicatesRemoved": 0,
                "skipped": workouts.count, "total": workouts.count, "authorized": authorized
            ])
            return
        }

        func bail(_ why: String) {
            endWorkoutSync()
            call.resolve(["synced": 0, "skipped": workouts.count,
                          "total": workouts.count, "error": why])
        }

        // Collect what we've already written for THIS batch's ids so re-syncs
        // don't duplicate without scanning the entire HealthKit workout history.
        // ANDed with HKSource.default() so we only match samples FullDNA wrote.
        let predicate = NSCompoundPredicate(andPredicateWithSubpredicates: [
            HKQuery.predicateForObjects(withMetadataKey: workoutIdKey, allowedValues: batchIds),
            HKQuery.predicateForObjects(from: HKSource.default())
        ])
        let q = HKSampleQuery(sampleType: HKObjectType.workoutType(), predicate: predicate,
                              limit: HKObjectQueryNoLimit, sortDescriptors: nil) { [weak self] _, samples, error in
            guard let self = self else { return }

            // Never write without having read. This error used to be
            // discarded, and a query that came back empty because it failed
            // is indistinguishable from one that came back empty because
            // Health is empty — so every failure wrote the entire history in
            // again, one whole extra copy per launch.
            if let error = error {
                bail("Could not read back what is already in Health, so nothing "
                     + "was written — retrying would have duplicated it. "
                     + error.localizedDescription)
                return
            }
            guard let found = samples as? [HKWorkout] else {
                bail("Health returned no readable workouts, so nothing was written.")
                return
            }

            var existing = [String: [HKWorkout]]()
            for s in found {
                if let id = s.metadata?[self.workoutIdKey] as? String {
                    existing[id, default: []].append(s)
                }
            }
            self.saveNew(workouts, existing: existing, call: call)
        }
        if let raised = guarded("reading workouts back", { self.store.execute(q) }) {
            bail(raised)
        }
    }

    // ─── Apple "State of Mind" (HKStateOfMind API is iOS 18+) ─────
    @objc func requestMoodAuthorization(_ call: CAPPluginCall) {
        guard HKHealthStore.isHealthDataAvailable() else {
            call.resolve(["available": false, "granted": false]); return
        }
        if #available(iOS 18.0, *) {
            let read: Set<HKObjectType> = [HKObjectType.stateOfMindType()]
            if let raised = guarded("mood authorization", {
                self.store.requestAuthorization(toShare: [], read: read) { success, error in
                    if let error = error { call.reject(error.localizedDescription); return }
                    call.resolve(["available": true, "granted": success])
                }
            }) { call.reject(raised) }
        } else {
            call.resolve(["available": false, "granted": false])
        }
    }

    @objc func queryStateOfMind(_ call: CAPPluginCall) {
        guard HKHealthStore.isHealthDataAvailable() else {
            call.resolve(["available": false, "samples": []]); return
        }
        guard #available(iOS 18.0, *) else {
            call.resolve(["available": false, "samples": []]); return
        }

        let since = parseDate(call.getString("since")) ?? Date.distantPast
        let datePredicate = HKQuery.predicateForSamples(withStart: since, end: nil, options: [])

        // State of Mind is an iOS 18 type read via HKSampleQueryDescriptor with
        // HKSamplePredicate.stateOfMind, yielding typed [HKStateOfMind].
        let predicate: HKSamplePredicate<HKStateOfMind> = .stateOfMind(datePredicate)
        let descriptor = HKSampleQueryDescriptor(
            predicates: [predicate],
            sortDescriptors: [SortDescriptor(\.startDate, order: .forward)]
        )

        Task {
            do {
                let results = try await descriptor.result(for: self.store)
                var out: [[String: Any]] = []
                for s in results {
                    let kind: String
                    switch s.kind {
                    case .momentaryEmotion: kind = "momentaryEmotion"
                    case .dailyMood: kind = "dailyMood"
                    @unknown default: kind = "unknown"
                    }
                    out.append([
                        "uuid": s.uuid.uuidString,
                        "recorded_at": HealthDateFormatters.formatISO(s.startDate),
                        "kind": kind,
                        "valence": s.valence,
                        "valence_classification": String(s.valenceClassification.rawValue),
                        "labels": s.labels.map { $0.rawValue },
                    ])
                }
                call.resolve(["available": true, "samples": out])
            } catch {
                call.reject(error.localizedDescription)
            }
        }
    }

    /// Capacitor delivers JSON numbers as NSNumber, which doesn't reliably
    /// bridge to Swift Double/Int — read via NSNumber to handle ints+floats.
    private func numberValue(_ value: Any?) -> Double? {
        if let n = value as? NSNumber { return n.doubleValue }
        if let d = value as? Double { return d }
        if let i = value as? Int { return Double(i) }
        return nil
    }

    private func parseDate(_ value: Any?) -> Date? {
        guard let s = value as? String, !s.isEmpty else { return nil }
        return HealthDateFormatters.parseDate(s)
    }

    private func saveNew(_ workouts: [JSObject], existing: [String: [HKWorkout]], call: CAPPluginCall) {
        let group = DispatchGroup()
        var saved = 0
        var rewritten = 0
        var duplicatesRemoved = 0
        var firstError: String? = nil
        let lock = NSLock()
        func note(_ msg: String) { lock.lock(); if firstError == nil { firstError = msg }; lock.unlock() }

        /// Remove these samples, then write the replacement if there is one.
        ///
        /// Deleting first is the whole point. The old order saved the new copy
        /// and then deleted the old one, so a delete that failed — and it is
        /// issued as one all-or-nothing batch, and its error never reached the
        /// screen — left both behind. That is how a workout ends up in Health
        /// twice, and then three times the next time its timestamps moved.
        func replace(_ obsolete: [HKWorkout], with replacement: HKWorkout?) {
            group.enter()
            let done = { group.leave() }

            func write() {
                guard let workout = replacement else { done(); return }
                // Guarded like the rest: HKWorkout carries an energy quantity
                // that came from the server, and a non-finite one raises
                // rather than returning an error. `done()` has to happen on
                // the raising path too, or the notify below never fires and
                // the call never resolves — a hang instead of a crash is not
                // an improvement.
                if let raised = self.guarded("saving a workout", {
                    self.store.save(workout) { ok, err in
                        if ok { lock.lock(); saved += 1; lock.unlock() }
                        else if let err = err { note(err.localizedDescription) }
                        done()
                    }
                }) {
                    note(raised)
                    done()
                }
            }

            guard !obsolete.isEmpty else { write(); return }
            if let raised = self.guarded("deleting stale workouts", {
                self.store.delete(obsolete) { ok, err in
                    if !ok {
                        // Do not write on top of a copy we could not remove.
                        // Leaving the workout at its old time is wrong in a
                        // way the next sync can fix; adding a second copy is
                        // wrong in a way it cannot.
                        note("Could not remove an older copy in Health, so it was "
                             + "left as it was rather than written twice. "
                             + (err?.localizedDescription ?? ""))
                        done()
                        return
                    }
                    write()
                }
            }) {
                note(raised)
                done()
            }
        }

        for w in workouts {
            guard let id = w["id"] as? String else { continue }
            guard let start = parseDate(w["start_time"]) else {
                note("Could not parse start_time: \(w["start_time"] ?? "nil")"); continue
            }

            var end = parseDate(w["end_time"])
            if end == nil, let dur = numberValue(w["duration_seconds"]), dur > 0 {
                end = start.addingTimeInterval(dur)
            }
            guard let endDate = end, endDate > start else {
                // Zero/unknown-duration workout — nothing meaningful to
                // write; skip it quietly rather than flag the whole sync.
                continue
            }

            // Never hand HealthKit a sample it will refuse by exception.
            // This is checked before anything else touches HKWorkout, because
            // the throw happens in the initializer itself.
            let span = endDate.timeIntervalSince(start)
            if span > maxPlausibleWorkoutDuration {
                note("Skipped \(id): \(Int(span / 3600))h is not a workout")
                continue
            }
            // A sample dated in the future is also rejected, and the archive
            // has produced those by adding a bad duration to a real start.
            if endDate > Date().addingTimeInterval(60) {
                note("Skipped \(id): ends in the future")
                continue
            }

            // What Health already holds under this id. More than one is a
            // duplicate by definition: this id names one session.
            let priors = existing[id] ?? []
            let correct = priors.first {
                abs($0.startDate.timeIntervalSince(start)) < 1
                    && abs($0.endDate.timeIntervalSince(endDate)) < 1
            }
            // Identity, not equality — two samples of the same workout at the
            // same times are equal in every field that matters and only the
            // object tells them apart.
            let obsolete = priors.filter { $0 !== correct }

            if correct != nil {
                // Already there at the right time. Nothing to write; remove
                // any extra copies, which is what collapses a workout that is
                // in Health three times back to being in it once.
                if obsolete.isEmpty { continue }
                lock.lock(); duplicatesRemoved += obsolete.count; lock.unlock()
                replace(obsolete, with: nil)
                continue
            }

            if !priors.isEmpty {
                // Every copy is at the wrong time — the timestamps moved.
                lock.lock()
                rewritten += 1
                duplicatesRemoved += max(0, priors.count - 1)
                lock.unlock()
            }

            var meta: [String: Any] = [workoutIdKey: id]
            if let name = w["name"] as? String { meta[HKMetadataKeyWorkoutBrandName] = name }
            // Health's own key for "where was this recorded" — lets the
            // sample render at the hour it was performed rather than the
            // hour it maps to wherever the phone happens to be now.
            if let tz = w["timezone"] as? String, !tz.isEmpty {
                meta[HKMetadataKeyTimeZone] = tz
            }
            if let vol = numberValue(w["total_volume"]), vol > 0 { meta["FullDNATotalVolumeKg"] = vol }
            if let sets = numberValue(w["set_count"]), sets > 0 { meta["FullDNASetCount"] = Int(sets) }

            // HKWorkout(...) is deprecated in iOS 17 in favour of
            // HKWorkoutBuilder, but it still works and keeps this simple and
            // reliable. Migrate to the builder later if needed.
            //
            // Built inside the barrier along with its energy: both raise on a
            // value HealthKit will not accept, and the values came off the
            // network.
            var built: HKWorkout? = nil
            if let raised = self.guarded("building a workout", {
                var energy: HKQuantity? = nil
                if let cals = self.numberValue(w["calories"]), cals > 0 {
                    energy = HKQuantity(unit: .kilocalorie(), doubleValue: cals)
                }
                built = HKWorkout(activityType: .traditionalStrengthTraining,
                                  start: start, end: endDate,
                                  duration: endDate.timeIntervalSince(start),
                                  totalEnergyBurned: energy, totalDistance: nil,
                                  metadata: meta)
            }) {
                note(raised)
                continue
            }

            replace(obsolete, with: built)
        }

        group.notify(queue: .main) {
            self.endWorkoutSync()
            // Share-authorization status is readable (unlike read status).
            let authorized = self.store.authorizationStatus(for: .workoutType()) == .sharingAuthorized
            var result: [String: Any] = [
                "synced": saved,
                "rewritten": rewritten,
                "duplicatesRemoved": duplicatesRemoved,
                "skipped": workouts.count - saved,
                "total": workouts.count,
                "authorized": authorized,
            ]
            if let e = firstError { result["error"] = e }
            call.resolve(result)
        }
    }

    // ─── Writing assessments OUT to Apple Health (iOS 18+) ─────────────
    //
    // The other half of a bidirectional sync. Apple added native scored
    // assessments in iOS 18, and its PHQ-9 and GAD-7 answers are the same
    // 0-3 scale FullDNA stores, so this transfers the questionnaire rather
    // than reinterpreting it. ASRM and SHAPS have no Apple type and are not
    // exported — a clinical score converted into a State of Mind valence
    // would be invented data.

    private let assessmentIdKey = "FullDNAAssessmentId"

    @objc func requestAssessmentAuthorization(_ call: CAPPluginCall) {
        guard HKHealthStore.isHealthDataAvailable() else {
            call.resolve(["available": false, "granted": false]); return
        }
        guard #available(iOS 18.0, *) else {
            call.resolve(["available": false, "granted": false,
                          "reason": "Scored assessments need iOS 18"]); return
        }
        let types: Set<HKSampleType> = [
            HKScoredAssessmentType(.PHQ9),
            HKScoredAssessmentType(.GAD7),
        ]
        if let raised = guarded("assessment authorization", {
            self.store.requestAuthorization(toShare: types, read: types) { granted, error in
                if let error = error { call.reject(error.localizedDescription); return }
                call.resolve(["available": true, "granted": granted])
            }
        }) { call.reject(raised) }
    }

    @objc func saveAssessments(_ call: CAPPluginCall) {
        guard HKHealthStore.isHealthDataAvailable() else {
            call.resolve(["available": false, "saved": 0, "skipped": 0]); return
        }
        guard #available(iOS 18.0, *) else {
            call.resolve(["available": false, "saved": 0, "skipped": 0,
                          "reason": "Scored assessments need iOS 18"]); return
        }

        let items = call.getArray("assessments", JSObject.self) ?? []
        guard !items.isEmpty else {
            call.resolve(["available": true, "saved": 0, "skipped": 0]); return
        }

        let batchIds = Array(Set(items.compactMap { $0["export_id"] as? String }))
        guard !batchIds.isEmpty else {
            call.resolve(["available": true, "saved": 0, "skipped": items.count]); return
        }

        // Read back only this batch's ids from our own source so a re-export is
        // bounded by batch size and never scans the full assessment history,
        // matching saveNutrition.
        let predicate = NSCompoundPredicate(andPredicateWithSubpredicates: [
            HKQuery.predicateForObjects(withMetadataKey: assessmentIdKey, allowedValues: batchIds),
            HKQuery.predicateForObjects(from: HKSource.default())
        ])
        var existing = Set<String>()
        var readError: String? = nil
        let group = DispatchGroup()
        // Two queries, two background queues, one Set — the same hazard
        // syncWorkouts already locks against. It went unnoticed while this
        // only ran on the Settings toggle; it now runs on every app open, so
        // the race had somewhere to happen.
        let lock = NSLock()
        for type in [HKScoredAssessmentType(.PHQ9), HKScoredAssessmentType(.GAD7)] {
            group.enter()
            let q = HKSampleQuery(sampleType: type, predicate: predicate,
                                  limit: HKObjectQueryNoLimit, sortDescriptors: nil) { [weak self] _, samples, error in
                guard let self = self else { group.leave(); return }
                if let error = error {
                    lock.lock()
                    if readError == nil { readError = error.localizedDescription }
                    lock.unlock()
                    group.leave()
                    return
                }
                var batch: [String] = []
                for s in samples ?? [] {
                    if let id = s.metadata?[self.assessmentIdKey] as? String { batch.append(id) }
                }
                lock.lock()
                existing.formUnion(batch)
                lock.unlock()
                group.leave()
            }
            if let raised = guarded("reading assessments back", { self.store.execute(q) }) {
                lock.lock()
                if readError == nil { readError = raised }
                lock.unlock()
                group.leave()
            }
        }

        group.notify(queue: .global()) { [weak self] in
            guard let self = self else { return }
            if let err = readError {
                call.resolve(["available": true, "saved": 0, "skipped": items.count, "error": err])
                return
            }
            var toSave: [HKSample] = []
            var skipped = 0
            var firstError: String? = nil

            for item in items {
                guard let id = item["export_id"] as? String,
                      let kind = item["kind"] as? String,
                      let dateStr = item["date"] as? String,
                      let answers = item["answers"] as? [Int] else { skipped += 1; continue }
                if existing.contains(id) { skipped += 1; continue }
                guard let date = self.parseDate(dateStr) else { skipped += 1; continue }
                let meta: [String: Any] = [self.assessmentIdKey: id]

                if kind == "phq9", answers.count == 9 {
                    let mapped = answers.compactMap { HKPHQ9Assessment.Answer(rawValue: $0) }
                    guard mapped.count == 9 else { skipped += 1; continue }
                    toSave.append(HKPHQ9Assessment(date: date, answers: mapped, metadata: meta))
                } else if kind == "gad7", answers.count == 7 {
                    let mapped = answers.compactMap { HKGAD7Assessment.Answer(rawValue: $0) }
                    guard mapped.count == 7 else { skipped += 1; continue }
                    toSave.append(HKGAD7Assessment(date: date, answers: mapped, metadata: meta))
                } else {
                    skipped += 1
                }
            }

            guard !toSave.isEmpty else {
                call.resolve(["available": true, "saved": 0, "skipped": skipped]); return
            }
            if let raised = self.guarded("saving assessments", {
                self.store.save(toSave) { ok, err in
                    if let err = err { firstError = err.localizedDescription }
                    var result: [String: Any] = [
                        "available": true,
                        "saved": ok ? toSave.count : 0,
                        "skipped": skipped,
                    ]
                    if let e = firstError { result["error"] = e }
                    call.resolve(result)
                }
            }) {
                call.resolve(["available": true, "saved": 0, "skipped": skipped, "error": raised])
            }
        }
    }

    // ─── Writing nutrition OUT to Apple Health ─────────────────────────
    //
    // A food-log entry becomes an HKCorrelation of type .food, which is
    // Apple's container for "one thing eaten" — the nutrients belong to the
    // meal rather than floating free on the timeline.
    //
    // Alcohol is deliberately NOT inside the correlation: .numberOfAlcoholic-
    // Beverages is not a dietary type and Health rejects it there, so it goes
    // alongside as its own sample carrying the same id.

    private let foodIdKey = "FullDNAFoodId"
    /// A content hash of the values written, supplied by the server. Lets a
    /// re-export tell "already written" from "already written, since edited".
    private let foodRevKey = "FullDNAFoodRev"

    private var nutritionTypes: [HKQuantityTypeIdentifier: HKUnit] {
        var t: [HKQuantityTypeIdentifier: HKUnit] = [
            .dietaryEnergyConsumed: .kilocalorie(),
            .dietaryProtein: .gram(),
            .dietaryCarbohydrates: .gram(),
            .dietaryFatTotal: .gram(),
            .dietaryFiber: .gram(),
            .dietarySugar: .gram(),
            .dietarySodium: .gramUnit(with: .milli),
            .dietaryCaffeine: .gramUnit(with: .milli),
        ]
        if #available(iOS 15.0, *) { t[.numberOfAlcoholicBeverages] = .count() }
        return t
    }

    @objc func requestNutritionAuthorization(_ call: CAPPluginCall) {
        guard HKHealthStore.isHealthDataAvailable() else {
            call.resolve(["available": false, "granted": false]); return
        }
        // The food correlation type appears in NEITHER set.
        //
        // HealthKit raises an ObjC exception for it —
        // `_throwIfAuthorizationDisallowedForSharing` — and an ObjC exception
        // cannot be caught from Swift, so the process aborts before any
        // completion handler runs. I first moved it out of `toShare` and left
        // it in `read`, on the assumption that only sharing was validated. The
        // frame above it is `_validateAuthorizationRequestWithShareTypes:
        // readTypes:`, which validates BOTH, so that fixed nothing and the
        // crash log came back identical on the next build.
        //
        // Nothing is lost by dropping it entirely. Saving an HKCorrelation
        // needs permission for the objects inside it, and reading one back
        // needs the same — which is exactly the nine quantity types below.
        var share = Set<HKSampleType>()
        for (id, _) in nutritionTypes {
            if let t = HKObjectType.quantityType(forIdentifier: id) { share.insert(t) }
        }

        // The one-attempt-per-build breadcrumb that used to sit here is gone.
        // It existed because a bad request was unsurvivable and all it could
        // do was decline to repeat itself. The barrier makes the request
        // survivable, so retrying is fine and the error now says which type
        // HealthKit objected to instead of leaving it to be guessed.
        if let raised = guarded("nutrition authorization", {
            self.store.requestAuthorization(toShare: share, read: share) { granted, error in
                if let error = error { call.reject(error.localizedDescription); return }
                call.resolve(["available": true, "granted": granted])
            }
        }) { call.reject(raised) }
    }

    /// Map an export payload key to the HealthKit type + unit it belongs in.
    private var nutrientFields: [(key: String, id: HKQuantityTypeIdentifier, unit: HKUnit)] {
        let f: [(String, HKQuantityTypeIdentifier, HKUnit)] = [
            ("calories", .dietaryEnergyConsumed, .kilocalorie()),
            ("protein_g", .dietaryProtein, .gram()),
            ("carbs_g", .dietaryCarbohydrates, .gram()),
            ("fat_g", .dietaryFatTotal, .gram()),
            ("fiber_g", .dietaryFiber, .gram()),
            ("sugar_g", .dietarySugar, .gram()),
            ("sodium_mg", .dietarySodium, .gramUnit(with: .milli)),
            ("caffeine_mg", .dietaryCaffeine, .gramUnit(with: .milli)),
        ]
        return f
    }

    @objc func saveNutrition(_ call: CAPPluginCall) {
        guard HKHealthStore.isHealthDataAvailable() else {
            call.resolve(["available": false, "saved": 0, "skipped": 0]); return
        }
        let items = call.getArray("entries", JSObject.self) ?? []
        guard !items.isEmpty else {
            call.resolve(["available": true, "saved": 0, "skipped": 0]); return
        }
        guard let foodType = HKObjectType.correlationType(forIdentifier: .food) else {
            call.reject("Food correlation type unavailable"); return
        }

        // What we've already written — and at which revision, so an entry
        // that was edited after it was first exported gets replaced rather
        // than skipped. Skipping it was the old behavior: the id is the row
        // id, so a corrected portion looked identical and Health kept showing
        // the first numbers ever typed.
        var writtenRevision: [String: String] = [:]
        var writtenSamples: [String: [HKSample]] = [:]
        let group = DispatchGroup()
        // HealthKit delivers each query's results on its own background queue,
        // and there are two queries below. Both callbacks write to the
        // dictionaries above, and a Swift Dictionary mutated from two threads
        // at once does not merely lose an entry — it corrupts and takes the
        // process with it. Each callback therefore builds its own results and
        // merges them under this lock.
        //
        // Reading them after `group.notify` needs no lock: the group
        // establishes the happens-before, and by then nothing is still
        // writing.
        let lock = NSLock()

        // Two queries, because alcohol lives outside the correlation (see
        // above) and would otherwise never be found, so a corrected drink
        // count would pile a second sample on top of the first.
        var sampleTypes: [HKSampleType] = [foodType]
        if #available(iOS 15.0, *),
           let alcohol = HKObjectType.quantityType(forIdentifier: .numberOfAlcoholicBeverages) {
            sampleTypes.append(alcohol)
        }

        // Only this batch's own entries can be skipped or replaced below, so
        // look up only those. Matching on the metadata key alone read back
        // every FullDNA food sample ever written, on every batch, which
        // grows without bound with the food log (HUD-406 M2). Same results,
        // bounded by the batch size.
        let batchIds = Array(Set(items.compactMap { $0["export_id"] as? String }))
        // ANDed with this app as the source, so the lookup can only ever
        // match samples FullDNA wrote, whatever metadata another app sets.
        let existingPredicate = NSCompoundPredicate(andPredicateWithSubpredicates: [
            HKQuery.predicateForObjects(withMetadataKey: foodIdKey, allowedValues: batchIds),
            HKQuery.predicateForObjects(from: HKSource.default())
        ])

        for sampleType in sampleTypes {
            group.enter()
            let q = HKSampleQuery(sampleType: sampleType,
                                  predicate: existingPredicate,
                                  limit: HKObjectQueryNoLimit, sortDescriptors: nil) { [weak self] _, samples, _ in
                guard let self = self else { group.leave(); return }
                var batchSamples: [String: [HKSample]] = [:]
                var batchRevision: [String: String] = [:]
                for s in samples ?? [] {
                    guard let id = s.metadata?[self.foodIdKey] as? String else { continue }
                    batchSamples[id, default: []].append(s)
                    // Anything written before revisions existed has no hash.
                    // Treat it as a revision that can never match, so the
                    // first sync after this ships refreshes it once and then
                    // settles down.
                    batchRevision[id] = s.metadata?[self.foodRevKey] as? String ?? ""
                }
                lock.lock()
                for (id, list) in batchSamples { writtenSamples[id, default: []] += list }
                for (id, rev) in batchRevision { writtenRevision[id] = rev }
                lock.unlock()
                group.leave()
            }
            store.execute(q)
        }

        group.notify(queue: .global()) { [weak self] in
            guard let self = self else { return }
            var toSave: [HKObject] = []
            var toDelete: [HKSample] = []
            var skipped = 0
            var replaced = 0

            // A save fails as a WHOLE if any sample in it belongs to a type
            // this app was never granted. Alcohol joined the list after the
            // first grant was given, so one drink in a batch failed calories,
            // protein and everything else alongside it — reported as
            // "Authorization is not determined", which named nothing.
            //
            // Drop what cannot be written and carry the rest. Reported back
            // as `unauthorized` so it is visible rather than merely survived.
            var unauthorized: [String] = []
            func canShare(_ type: HKObjectType) -> Bool {
                self.store.authorizationStatus(for: type) == .sharingAuthorized
            }
            // Not asked of the correlation type: sharing is not a thing a
            // correlation has, which is the whole cause of the crash above.
            // A correlation is writable exactly when its contents are, and
            // each nutrient below is checked individually.

            for item in items {
                guard let id = item["export_id"] as? String,
                      let eaten = item["eaten_at"] as? String,
                      let when = self.parseDate(eaten) else { skipped += 1; continue }

                let revision = item["revision"] as? String ?? ""
                if let already = writtenRevision[id] {
                    if !revision.isEmpty && already == revision { skipped += 1; continue }
                    // Written before, but the values have moved. Delete first,
                    // or Health ends up holding both readings for one meal and
                    // the day's totals double.
                    toDelete.append(contentsOf: writtenSamples[id] ?? [])
                    replaced += 1
                }

                var meta: [String: Any] = [self.foodIdKey: id]
                if !revision.isEmpty { meta[self.foodRevKey] = revision }
                if let name = item["name"] as? String { meta[HKMetadataKeyFoodType] = name }

                var nutrients = Set<HKSample>()
                for field in self.nutrientFields {
                    // `v.isFinite` is not paranoia: these numbers come off the
                    // network, Postgres REAL can hold NaN, and HKQuantity
                    // raises "value must be a finite number" — an ObjC
                    // exception, from a background queue, on data.
                    guard let v = item[field.key] as? Double, v > 0, v.isFinite,
                          let type = HKObjectType.quantityType(forIdentifier: field.id) else { continue }
                    guard canShare(type) else {
                        if !unauthorized.contains(field.id.rawValue) {
                            unauthorized.append(field.id.rawValue)
                        }
                        continue
                    }
                    nutrients.insert(HKQuantitySample(
                        type: type,
                        quantity: HKQuantity(unit: field.unit, doubleValue: v),
                        start: when, end: when, metadata: meta))
                }

                if !nutrients.isEmpty {
                    toSave.append(HKCorrelation(type: foodType, start: when, end: when,
                                                objects: nutrients, metadata: meta))
                } else {
                    skipped += 1
                }

                // Alcohol rides alongside rather than inside: it is not a
                // dietary type, and Health refuses it in a .food correlation.
                if #available(iOS 15.0, *),
                   let drinks = item["alcohol_drinks"] as? Double, drinks > 0, drinks.isFinite,
                   let type = HKObjectType.quantityType(forIdentifier: .numberOfAlcoholicBeverages),
                   canShare(type) || {
                       if !unauthorized.contains("numberOfAlcoholicBeverages") {
                           unauthorized.append("numberOfAlcoholicBeverages")
                       }
                       return false
                   }() {
                    toSave.append(HKQuantitySample(
                        type: type,
                        quantity: HKQuantity(unit: .count(), doubleValue: drinks),
                        start: when, end: when, metadata: meta))
                }
            }

            guard !toSave.isEmpty else {
                call.resolve(["available": true, "saved": 0, "skipped": skipped,
                              "replaced": 0, "unauthorized": unauthorized]); return
            }

            let write = {
                if let raised = self.guarded("saving nutrition", {
                    self.store.save(toSave) { ok, err in
                        var result: [String: Any] = [
                            "available": true,
                            "saved": ok ? toSave.count : 0,
                            "skipped": skipped,
                            "replaced": replaced,
                            "unauthorized": unauthorized,
                        ]
                        if let e = err { result["error"] = e.localizedDescription }
                        call.resolve(result)
                    }
                }) {
                    call.resolve(["available": true, "saved": 0, "skipped": skipped,
                                  "replaced": 0, "unauthorized": unauthorized,
                                  "error": raised])
                }
            }

            // Delete then write, never the reverse: a failure between the two
            // should leave the old reading in place rather than two of them.
            // HealthKit only permits deleting samples this app wrote, so the
            // blast radius is our own exports and nothing else in Health.
            if toDelete.isEmpty {
                write()
            } else if let raised = self.guarded("replacing edited entries", {
                self.store.delete(toDelete) { _, _ in write() }
            }) {
                call.resolve(["available": true, "saved": 0, "skipped": skipped,
                              "replaced": 0, "unauthorized": unauthorized,
                              "error": raised])
            }
        }
    }

    /// Remove entries from Apple Health.
    ///
    /// Two jobs, which is why `keep` and `remove` are separate arguments
    /// rather than one list:
    ///
    ///   remove   explicit tombstones — things deleted in FullDNA since the
    ///            last sync. Always acted on.
    ///   keep     the complete set of export ids that still exist, supplied
    ///            only when the server has said its payload is the WHOLE food
    ///            log. Anything held here and absent from that set is an
    ///            orphan: deleted back when nothing recorded deletions. This
    ///            is the only way to clear those, and it is why the caller
    ///            must prove completeness before passing it.
    ///
    /// HealthKit only permits deleting samples this app wrote, so the reach
    /// of either path is our own exports and nothing else in Health — not
    /// food logged in another app, not anything typed by hand.
    @objc func deleteNutrition(_ call: CAPPluginCall) {
        guard HKHealthStore.isHealthDataAvailable() else {
            call.resolve(["available": false, "deleted": 0]); return
        }
        guard let foodType = HKObjectType.correlationType(forIdentifier: .food) else {
            call.reject("Food correlation type unavailable"); return
        }

        let remove = Set(call.getArray("remove", String.self) ?? [])
        let keepArray = call.getArray("keep", String.self)
        let keep = keepArray.map(Set.init)
        guard !remove.isEmpty || keep != nil else {
            call.resolve(["available": true, "deleted": 0]); return
        }

        var doomed: [HKSample] = []
        let group = DispatchGroup()
        // Same reason as saveNutrition: two queries, two background queues,
        // one array. See the note there.
        let lock = NSLock()

        // Both the correlation and the alcohol sample alongside it, or a
        // deleted drink stays on the timeline after its meal has gone.
        var sampleTypes: [HKSampleType] = [foodType]
        if #available(iOS 15.0, *),
           let alcohol = HKObjectType.quantityType(forIdentifier: .numberOfAlcoholicBeverages) {
            sampleTypes.append(alcohol)
        }

        // With only `remove` ids, fetch exactly those (HUD-406 M2). `keep`
        // means "everything not in this list", which can only be answered by
        // reading every FullDNA sample, so it keeps the full scan.
        // ANDed with this app as the source: HealthKit already refuses to
        // delete another app's samples, but a foreign sample carrying our
        // metadata key would fail the whole delete batch rather than be
        // skipped. Matching only our own samples avoids both.
        let idPredicate: NSPredicate = keep == nil
            ? HKQuery.predicateForObjects(withMetadataKey: foodIdKey, allowedValues: Array(remove))
            : HKQuery.predicateForObjects(withMetadataKey: foodIdKey)
        let predicate = NSCompoundPredicate(andPredicateWithSubpredicates: [
            idPredicate,
            HKQuery.predicateForObjects(from: HKSource.default())
        ])

        for sampleType in sampleTypes {
            group.enter()
            let q = HKSampleQuery(sampleType: sampleType,
                                  predicate: predicate,
                                  limit: HKObjectQueryNoLimit, sortDescriptors: nil) { [weak self] _, samples, _ in
                guard let self = self else { group.leave(); return }
                var batch: [HKSample] = []
                for s in samples ?? [] {
                    guard let id = s.metadata?[self.foodIdKey] as? String else { continue }
                    if remove.contains(id) {
                        batch.append(s)
                    } else if let keep = keep, !keep.contains(id) {
                        batch.append(s)
                    }
                }
                lock.lock()
                doomed += batch
                lock.unlock()
                group.leave()
            }
            store.execute(q)
        }

        group.notify(queue: .global()) { [weak self] in
            guard let self = self else { return }
            guard !doomed.isEmpty else {
                call.resolve(["available": true, "deleted": 0]); return
            }
            if let raised = self.guarded("deleting nutrition", {
                self.store.delete(doomed) { ok, err in
                    var result: [String: Any] = ["available": true,
                                                 "deleted": ok ? doomed.count : 0]
                    if let e = err { result["error"] = e.localizedDescription }
                    call.resolve(result)
                }
            }) {
                call.resolve(["available": true, "deleted": 0, "error": raised])
            }
        }
    }


    /// Which nutrition types this app may actually write, by name.
    ///
    /// "Authorization is not determined" is a true statement about one type
    /// and says nothing about which — and a save fails as a whole if any
    /// single sample in it belongs to a type that was never granted. So one
    /// unasked-for type (alcohol was added to the list after the first grant)
    /// silently blocks calories, protein and everything else.
    ///
    /// Share status is readable; read status deliberately is not, and is not
    /// needed here — this is an export.
    @objc func nutritionAuthorization(_ call: CAPPluginCall) {
        guard HKHealthStore.isHealthDataAvailable() else {
            call.resolve(["available": false]); return
        }
        var authorized: [String] = []
        var denied: [String] = []
        var notDetermined: [String] = []

        func classify(_ type: HKObjectType, _ name: String) {
            switch store.authorizationStatus(for: type) {
            case .sharingAuthorized: authorized.append(name)
            case .sharingDenied:     denied.append(name)
            default:                 notDetermined.append(name)
            }
        }

        for (id, _) in nutritionTypes {
            if let t = HKObjectType.quantityType(forIdentifier: id) {
                classify(t, id.rawValue)
            }
        }
        // The food correlation is deliberately absent: it has no sharing
        // status to report, and asking is what crashed the app.

        call.resolve([
            "available": true,
            "authorized": authorized.sorted(),
            "denied": denied.sorted(),
            "notDetermined": notDetermined.sorted(),
        ])
    }


    // ─── Reading workouts back OUT of Apple Health ─────────────────────
    //
    // The direction that did not exist. syncWorkouts pushes FullDNA's own
    // sessions in and reads back only far enough to avoid writing one twice,
    // so a Peloton ride sat in Health with nothing here looking at it.
    //
    // Everything is handed over, including workouts written by Oura and by
    // this app. Deciding what to keep is the server's job — bundle ids change
    // and apps get renamed, and a filter compiled into a shipped binary needs
    // Apple's review to correct, while one on the server is a deploy.

    /// Apple's activity types, as words. Not exhaustive by design: the long
    /// tail lands on "Workout", which is honest, and the alternative is a
    /// hundred-line table that is still incomplete the next time iOS ships.
    private func activityName(_ type: HKWorkoutActivityType) -> String {
        switch type {
        case .cycling:                  return "Cycling"
        case .running:                  return "Running"
        case .walking:                  return "Walking"
        case .hiking:                   return "Hiking"
        case .swimming:                 return "Swimming"
        case .rowing:                   return "Rowing"
        case .elliptical:               return "Elliptical"
        case .stairClimbing:            return "Stair Climbing"
        case .traditionalStrengthTraining,
             .functionalStrengthTraining: return "Strength Training"
        case .highIntensityIntervalTraining: return "HIIT"
        case .yoga:                     return "Yoga"
        case .pilates:                  return "Pilates"
        case .coreTraining:             return "Core Training"
        case .flexibility, .preparationAndRecovery: return "Stretching"
        case .mixedCardio:              return "Cardio"
        case .tennis:                   return "Tennis"
        case .golf:                     return "Golf"
        case .soccer:                   return "Soccer"
        case .basketball:               return "Basketball"
        case .dance, .cardioDance:      return "Dance"
        case .boxing, .kickboxing:      return "Boxing"
        case .cooldown:                 return "Cooldown"
        default:                        return "Workout"
        }
    }

    @objc func queryWorkouts(_ call: CAPPluginCall) {
        guard HKHealthStore.isHealthDataAvailable() else {
            call.resolve(["available": false, "workouts": []]); return
        }

        // A rolling window rather than a bookmark. The server de-dupes on the
        // workout's UUID, so re-sending is free, and a window survives the app
        // being reinstalled — which a bookmark in local storage does not.
        let days = call.getInt("days") ?? 30
        let since = Calendar.current.date(byAdding: .day, value: -days, to: Date())
            ?? Date().addingTimeInterval(-30 * 86_400)
        let predicate = HKQuery.predicateForSamples(withStart: since, end: Date(),
                                                    options: .strictStartDate)
        let sort = NSSortDescriptor(key: HKSampleSortIdentifierStartDate, ascending: false)

        let query = HKSampleQuery(sampleType: HKObjectType.workoutType(),
                                  predicate: predicate, limit: 500,
                                  sortDescriptors: [sort]) { [weak self] _, samples, error in
            guard let self = self else { return }
            if let error = error {
                call.resolve(["available": true, "workouts": [],
                              "error": error.localizedDescription])
                return
            }

            // This app's own writes, by the same bundle-prefix rule the server
            // applies (healthkit_workouts.SKIP_BUNDLE_PREFIXES), dropped here so
            // the upload doesn't carry them. Counted, so a month of only our
            // own workouts doesn't read as "not allowed to read".
            let own = (Bundle.main.bundleIdentifier ?? "").lowercased()
            var ownSkipped = 0

            var out: [[String: Any]] = []
            for case let w as HKWorkout in samples ?? [] {
                if !own.isEmpty,
                   w.sourceRevision.source.bundleIdentifier.lowercased().hasPrefix(own) {
                    ownSkipped += 1
                    continue
                }
                var item: [String: Any] = [
                    "uid": w.uuid.uuidString,
                    "activity": self.activityName(w.workoutActivityType),
                    "start_time": HealthDateFormatters.formatISO(w.startDate),
                    "end_time": HealthDateFormatters.formatISO(w.endDate),
                    "duration_seconds": Int(w.duration),
                    // Whatever the phone's zone is now. HealthKit stores
                    // instants, not zones, so this is the best available
                    // answer and the timestamps above are absolute regardless.
                    "timezone": TimeZone.current.identifier,
                    "source_name": w.sourceRevision.source.name,
                    "source_bundle_id": w.sourceRevision.source.bundleIdentifier,
                ]
                if let kcal = self.workoutEnergy(w) { item["calories"] = Int(kcal) }
                if let hr = self.workoutHeartRate(w) {
                    // `average` is non-optional — the helper returns nil
                    // rather than a tuple when there is no heart rate at all.
                    item["average_heart_rate"] = hr.average
                    if let peak = hr.max { item["max_heart_rate"] = peak }
                }
                out.append(item)
            }
            call.resolve(["available": true, "workouts": out, "own_skipped": ownSkipped])
        }

        if let raised = guarded("querying workouts", { self.store.execute(query) }) {
            call.resolve(["available": true, "workouts": [], "error": raised])
        }
    }

    /// Energy burned, across the two APIs Apple has had for it.
    ///
    /// `totalEnergyBurned` is deprecated in iOS 18 in favour of per-type
    /// statistics, and returns nil on newer writes. Both are asked, because a
    /// history spans both eras and a ride with no calories is a ride the
    /// calorie page cannot use.
    private func workoutEnergy(_ w: HKWorkout) -> Double? {
        if #available(iOS 18.0, *),
           let stats = w.statistics(for: HKQuantityType(.activeEnergyBurned)),
           let sum = stats.sumQuantity() {
            return sum.doubleValue(for: .kilocalorie())
        }
        return w.totalEnergyBurned?.doubleValue(for: .kilocalorie())
    }


    /// Average and max heart rate for a workout, in bpm, from the statistics
    /// already on the object (samples whatever wrote it attached to it).
    ///
    /// Never a query of its own. This runs inside the sample query's results
    /// handler, and a nested query waited on there can't deliver its callback
    /// while the handler blocks: from Aug 25 to Oct 19 every workout without
    /// attached HR waited out a 5 s semaphore, a month of them took longer
    /// than iOS lets the app run, and the pull never finished (HUD-316).
    /// Heart rate recorded by another device during the workout (Peloton
    /// writes the ride, the Watch the HR) arrives instead as the per-sample
    /// series the server asks for in `need_heart_rate`, and the server fills
    /// the average and max from it.
    private func workoutHeartRate(_ w: HKWorkout) -> (average: Int, max: Int?)? {
        guard #available(iOS 16.0, *),
              let hrType = HKObjectType.quantityType(forIdentifier: .heartRate),
              let stats = w.statistics(for: hrType) else {
            return nil
        }
        let bpm = HKUnit.count().unitDivided(by: .minute())
        guard let avg = stats.averageQuantity()?.doubleValue(for: bpm) else { return nil }
        let max = stats.maximumQuantity()?.doubleValue(for: bpm)
        return (Int(avg.rounded()), max.map { Int($0.rounded()) })
    }


    /// Every heart-rate sample in a time range.
    ///
    /// Zone 2 needs the series, not the summary. It asks how long the heart
    /// rate sat inside a band, and an average of 111 bpm is equally consistent
    /// with a steady half hour in zone 2 and with intervals at 90 and 132
    /// containing none of it.
    ///
    /// Fetched per workout and only for workouts the server says it lacks, so
    /// a routine sync does not re-upload a month of samples every launch.
    @objc func queryHeartRateSeries(_ call: CAPPluginCall) {
        guard HKHealthStore.isHealthDataAvailable(),
              let hrType = HKObjectType.quantityType(forIdentifier: .heartRate) else {
            call.resolve(["available": false, "samples": []]); return
        }
        guard let startMs = call.getDouble("start"), let endMs = call.getDouble("end") else {
            call.reject("start and end are required (epoch milliseconds)")
            return
        }
        let start = Date(timeIntervalSince1970: startMs / 1000)
        let end = Date(timeIntervalSince1970: endMs / 1000)

        let predicate = HKQuery.predicateForSamples(withStart: start, end: end,
                                                    options: .strictStartDate)
        let sort = NSSortDescriptor(key: HKSampleSortIdentifierStartDate, ascending: true)
        // A cap, not a page. An hour of one-per-second is 3600; anything past
        // this is a malfunctioning sensor rather than a workout, and the
        // server rejects a longer series anyway.
        let query = HKSampleQuery(sampleType: hrType, predicate: predicate,
                                  limit: 20_000, sortDescriptors: [sort]) { _, samples, error in
            if let error = error {
                call.resolve(["available": true, "samples": [],
                              "error": error.localizedDescription])
                return
            }
            let bpm = HKUnit.count().unitDivided(by: .minute())
            var out: [[String: Any]] = []
            for case let s as HKQuantitySample in samples ?? [] {
                let value = s.quantity.doubleValue(for: bpm)
                guard value.isFinite, value >= 20, value <= 260 else { continue }
                out.append([
                    // Whole seconds. The instant is what matters and a series
                    // of ISO strings is mostly parsing cost.
                    "t": Int(s.startDate.timeIntervalSince1970),
                    "bpm": Int(value.rounded()),
                ])
            }
            call.resolve(["available": true, "samples": out])
        }

        if let raised = guarded("querying heart-rate series", { self.store.execute(query) }) {
            call.resolve(["available": true, "samples": [], "error": raised])
        }
    }

}

// ─── Vitals (HUD-25): steps, energy, heart rate, HRV, sleep, VO2 max, weight ──
//
// Read-only. The phone reads and aggregates; the web layer uploads and keeps
// the anchors (Capacitor Preferences, cleared on sign-out), advancing one only
// after the server has stored what it covered. The server rules on which
// source a summary shows (backend/services/apple_health.py): nothing here
// filters by app, except our own writes out of the energy total.
//
// Four shapes, by type:
//   samples       resting HR, HRV (SDNN), VO2 max, body mass — every sample,
//                 by UUID, paged, with deletions.
//   sleep         every stage segment, by UUID, paged, with deletions.
//   daily totals  steps, active energy — HealthKit's own per-day sum, the only
//                 place iPhone + Watch overlap is merged. The anchored query
//                 just says which days changed.
//   heart rate    hourly min/avg/max, from HealthKit's statistics, with the
//                 anchored query saying which days changed.

private struct HealthKitRaised: LocalizedError {
    let reason: String
    var errorDescription: String? { reason }
}

extension HealthKitPlugin {

    /// The page size for sample and sleep reads. Bounded so one bridge call
    /// is a few hundred kilobytes, not the whole of a quarter's history.
    private var vitalsPage: Int { 2000 }
    /// The change walk for aggregated types keeps only day keys, so its pages
    /// can be large.
    private var walkPage: Int { 10_000 }

    private func vitalsReadTypes() -> Set<HKObjectType> {
        var types = Set<HKObjectType>()
        let ids: [HKQuantityTypeIdentifier] = [
            .stepCount, .activeEnergyBurned, .restingHeartRate, .heartRate,
            .heartRateVariabilitySDNN, .vo2Max, .bodyMass,
        ]
        for id in ids {
            if let t = HKObjectType.quantityType(forIdentifier: id) { types.insert(t) }
        }
        if let sleep = HKObjectType.categoryType(forIdentifier: .sleepAnalysis) { types.insert(sleep) }
        return types
    }

    /// Asked at the moment the person connects Apple Health, for these eight
    /// read types and nothing to write. `granted` means the sheet completed;
    /// HealthKit never says whether a READ was allowed, by design.
    @objc func requestVitalsAuthorization(_ call: CAPPluginCall) {
        guard HKHealthStore.isHealthDataAvailable() else {
            call.resolve(["available": false, "granted": false]); return
        }
        let read = vitalsReadTypes()
        if let raised = guarded("vitals authorization", {
            self.store.requestAuthorization(toShare: [], read: read) { success, error in
                if let error = error { call.reject(error.localizedDescription); return }
                call.resolve(["available": true, "granted": success])
            }
        }) { call.reject(raised) }
    }

    /// Read one type's changes.
    ///
    /// Options: `type` (steps | active_energy | heart_rate | resting_heart_rate
    /// | hrv_sdnn | vo2_max | body_mass | sleep), `anchor` (base64, absent on
    /// first connect), `backfillDays` (default 90, up to 100 years), `trailingDays`
    /// (default 3), `chunkEndDaysAgo` (steps, active_energy, heart_rate only: read
    /// just the days from `backfillDays` ago up to that many days ago, ignoring
    /// the anchor and returning none, so a long history goes up in pieces),
    /// and `window: true` to re-read the trailing days of a sample type by
    /// date instead of by anchor — for samples written late or edited in a
    /// way the anchor has already passed.
    @objc func readVitals(_ call: CAPPluginCall) {
        guard HKHealthStore.isHealthDataAvailable() else {
            call.resolve(["available": false]); return
        }
        let type = call.getString("type") ?? ""
        let anchor = decodeAnchor(call.getString("anchor"))
        let backfillDays = max(1, min(call.getInt("backfillDays") ?? 90, 36500))
        let chunkEnd = call.getInt("chunkEndDaysAgo").map { max(0, $0) }
        let trailingDays = max(1, min(call.getInt("trailingDays") ?? 3, 30))
        let window = call.getBool("window") ?? false
        let zone = TimeZone.current.identifier

        let bpm = HKUnit.count().unitDivided(by: .minute())
        Task {
            do {
                var out: [String: Any]
                switch type {
                case "steps":
                    out = try await readDailyTotals(.stepCount, unit: .count(), anchor: anchor,
                                                    backfillDays: backfillDays, trailingDays: trailingDays,
                                                    chunkEnd: chunkEnd)
                case "active_energy":
                    out = try await readDailyTotals(.activeEnergyBurned, unit: .kilocalorie(), anchor: anchor,
                                                    backfillDays: backfillDays, trailingDays: trailingDays,
                                                    chunkEnd: chunkEnd)
                case "heart_rate":
                    out = try await readHourlyHeartRate(anchor: anchor, backfillDays: backfillDays,
                                                        trailingDays: trailingDays, chunkEnd: chunkEnd)
                case "resting_heart_rate":
                    out = try await readSamples(type, .restingHeartRate, unit: bpm, anchor: anchor,
                                                backfillDays: backfillDays, trailingDays: window ? trailingDays : nil)
                case "hrv_sdnn":
                    out = try await readSamples(type, .heartRateVariabilitySDNN, unit: .secondUnit(with: .milli),
                                                anchor: anchor, backfillDays: backfillDays,
                                                trailingDays: window ? trailingDays : nil)
                case "vo2_max":
                    out = try await readSamples(type, .vo2Max, unit: HKUnit(from: "ml/kg*min"), anchor: anchor,
                                                backfillDays: backfillDays, trailingDays: window ? trailingDays : nil)
                case "body_mass":
                    out = try await readSamples(type, .bodyMass, unit: .gramUnit(with: .kilo), anchor: anchor,
                                                backfillDays: backfillDays, trailingDays: window ? trailingDays : nil)
                case "sleep":
                    out = try await readSleep(anchor: anchor, backfillDays: backfillDays,
                                              trailingDays: window ? trailingDays : nil)
                default:
                    call.reject("unknown type \(type)"); return
                }
                out["available"] = true
                out["type"] = type
                out["timezone"] = zone
                call.resolve(out)
            } catch {
                call.resolve(["available": true, "type": type, "timezone": zone,
                              "error": error.localizedDescription])
            }
        }
    }

    // ── Anchors ───────────────────────────────────────────────────────

    private func encodeAnchor(_ anchor: HKQueryAnchor?) -> String? {
        guard let anchor = anchor,
              let data = try? NSKeyedArchiver.archivedData(withRootObject: anchor, requiringSecureCoding: true)
        else { return nil }
        return data.base64EncodedString()
    }

    private func decodeAnchor(_ value: String?) -> HKQueryAnchor? {
        guard let value = value, !value.isEmpty, let data = Data(base64Encoded: value) else { return nil }
        return try? NSKeyedUnarchiver.unarchivedObject(ofClass: HKQueryAnchor.self, from: data)
    }

    // ── Query wrappers ────────────────────────────────────────────────

    /// One page of changes since `anchor`. On first connect the predicate
    /// bounds the backfill; afterwards there is none, because a deletion has
    /// no date and a date predicate could hide it.
    private func anchoredPage(_ type: HKSampleType, predicate: NSPredicate?, anchor: HKQueryAnchor?,
                              limit: Int) async throws -> ([HKSample], [HKDeletedObject], HKQueryAnchor?) {
        try await withCheckedThrowingContinuation { cont in
            let q = HKAnchoredObjectQuery(type: type, predicate: predicate, anchor: anchor,
                                          limit: limit) { _, samples, deleted, next, error in
                if let error = error { cont.resume(throwing: error); return }
                cont.resume(returning: (samples ?? [], deleted ?? [], next))
            }
            if let raised = guarded("anchored query", { self.store.execute(q) }) {
                cont.resume(throwing: HealthKitRaised(reason: raised))
            }
        }
    }

    private func recentSamples(_ type: HKSampleType, since: Date, limit: Int) async throws -> [HKSample] {
        try await withCheckedThrowingContinuation { cont in
            let pred = HKQuery.predicateForSamples(withStart: since, end: nil, options: [])
            let sort = NSSortDescriptor(key: HKSampleSortIdentifierStartDate, ascending: false)
            let q = HKSampleQuery(sampleType: type, predicate: pred, limit: limit,
                                  sortDescriptors: [sort]) { _, samples, error in
                if let error = error { cont.resume(throwing: error); return }
                cont.resume(returning: samples ?? [])
            }
            if let raised = guarded("recent samples", { self.store.execute(q) }) {
                cont.resume(throwing: HealthKitRaised(reason: raised))
            }
        }
    }

    private func statistics(_ type: HKQuantityType, predicate: NSPredicate, options: HKStatisticsOptions,
                            anchorDate: Date, interval: DateComponents) async throws -> HKStatisticsCollection {
        try await withCheckedThrowingContinuation { cont in
            let q = HKStatisticsCollectionQuery(quantityType: type, quantitySamplePredicate: predicate,
                                                options: options, anchorDate: anchorDate,
                                                intervalComponents: interval)
            q.initialResultsHandler = { _, results, error in
                if let error = error { cont.resume(throwing: error); return }
                guard let results = results else {
                    cont.resume(throwing: HealthKitRaised(reason: "HealthKit returned no statistics"))
                    return
                }
                cont.resume(returning: results)
            }
            if let raised = guarded("statistics query", { self.store.execute(q) }) {
                cont.resume(throwing: HealthKitRaised(reason: raised))
            }
        }
    }

    // ── Shapes ────────────────────────────────────────────────────────

    private func dayKey(_ date: Date) -> String {
        HealthDateFormatters.dayKey(date)
    }

    private func clip(_ s: String?, _ n: Int = 200) -> String? {
        guard let s = s else { return nil }
        return s.count > n ? String(s.prefix(n)) : s
    }

    /// Which app wrote a sample and on what device. Attribution is the
    /// server's to use; it is never filtered here.
    private func attribution(_ s: HKSample) -> [String: Any] {
        var out: [String: Any] = [:]
        out["source_bundle_id"] = clip(s.sourceRevision.source.bundleIdentifier)
        out["source_name"] = clip(s.sourceRevision.source.name)
        if let device = s.device {
            if let name = clip(device.name) { out["device_name"] = name }
            if let model = clip(device.model) { out["device_model"] = model }
        }
        return out
    }

    private func sourceSummary(_ src: HKSource) -> [String: Any] {
        ["source_bundle_id": clip(src.bundleIdentifier) ?? "", "source_name": clip(src.name) ?? ""]
    }

    private func backfillStart(_ days: Int) -> Date {
        let cal = Calendar.current
        return cal.date(byAdding: .day, value: -(days - 1), to: cal.startOfDay(for: Date())) ?? Date()
    }

    // ── Samples and sleep ─────────────────────────────────────────────

    private func readSamples(_ metric: String, _ id: HKQuantityTypeIdentifier, unit: HKUnit,
                             anchor: HKQueryAnchor?, backfillDays: Int,
                             trailingDays: Int?) async throws -> [String: Any] {
        guard let type = HKObjectType.quantityType(forIdentifier: id) else {
            return ["samples": [], "deleted": [], "more": false]
        }
        func row(_ s: HKSample) -> [String: Any]? {
            guard let q = s as? HKQuantitySample else { return nil }
            let value = q.quantity.doubleValue(for: unit)
            guard value.isFinite else { return nil }
            var r = attribution(s)
            r["uuid"] = s.uuid.uuidString
            r["metric"] = metric
            r["start"] = s.startDate.timeIntervalSince1970
            r["end"] = s.endDate.timeIntervalSince1970
            r["value"] = value
            if metric == "vo2_max", let kind = vo2TestType(s) { r["vo2_test_type"] = kind }
            return r
        }
        if let trailing = trailingDays {
            let since = Date().addingTimeInterval(-Double(trailing) * 86_400)
            let samples = try await recentSamples(type, since: since, limit: vitalsPage)
            return ["samples": samples.compactMap(row), "deleted": [], "more": false]
        }
        let predicate = anchor == nil
            ? HKQuery.predicateForSamples(withStart: backfillStart(backfillDays), end: nil, options: []) : nil
        let (samples, deleted, next) = try await anchoredPage(type, predicate: predicate, anchor: anchor,
                                                              limit: vitalsPage)
        var out: [String: Any] = [
            "samples": samples.compactMap(row),
            "deleted": deleted.map { $0.uuid.uuidString },
            "more": samples.count + deleted.count >= vitalsPage,
        ]
        if let a = encodeAnchor(next) { out["anchor"] = a }
        return out
    }

    /// HKMetadataKeyVO2MaxTestType, by raw value (HKVO2MaxTestType: 1 maximal
    /// exercise test, 2 predicted from submaximal exercise, 3 predicted without
    /// exercise). An Apple Watch value is a prediction, and the server says so.
    private func vo2TestType(_ s: HKSample) -> String? {
        guard let n = s.metadata?[HKMetadataKeyVO2MaxTestType] as? NSNumber else { return nil }
        switch n.intValue {
        case 1: return "max_exercise"
        case 2: return "predicted_submax"
        case 3: return "predicted_non_exercise"
        default: return nil
        }
    }

    /// HKCategoryValueSleepAnalysis by raw value, so iOS 15 compiles the
    /// stage names that arrived in iOS 16. A value this build does not know
    /// is left out rather than guessed.
    private func sleepStage(_ raw: Int) -> String? {
        switch raw {
        case 0: return "in_bed"
        case 1: return "asleep_unspecified"
        case 2: return "awake"
        case 3: return "asleep_core"
        case 4: return "asleep_deep"
        case 5: return "asleep_rem"
        default: return nil
        }
    }

    private func readSleep(anchor: HKQueryAnchor?, backfillDays: Int,
                           trailingDays: Int?) async throws -> [String: Any] {
        guard let type = HKObjectType.categoryType(forIdentifier: .sleepAnalysis) else {
            return ["segments": [], "deleted": [], "more": false]
        }
        func row(_ s: HKSample) -> [String: Any]? {
            guard let c = s as? HKCategorySample, let stage = sleepStage(c.value) else { return nil }
            var r = attribution(s)
            r["uuid"] = s.uuid.uuidString
            r["stage"] = stage
            r["start"] = s.startDate.timeIntervalSince1970
            r["end"] = s.endDate.timeIntervalSince1970
            return r
        }
        if let trailing = trailingDays {
            let since = Date().addingTimeInterval(-Double(trailing) * 86_400)
            let samples = try await recentSamples(type, since: since, limit: vitalsPage)
            return ["segments": samples.compactMap(row), "deleted": [], "more": false]
        }
        let predicate = anchor == nil
            ? HKQuery.predicateForSamples(withStart: backfillStart(backfillDays), end: nil, options: []) : nil
        let (samples, deleted, next) = try await anchoredPage(type, predicate: predicate, anchor: anchor,
                                                              limit: vitalsPage)
        var out: [String: Any] = [
            "segments": samples.compactMap(row),
            "deleted": deleted.map { $0.uuid.uuidString },
            "more": samples.count + deleted.count >= vitalsPage,
        ]
        if let a = encodeAnchor(next) { out["anchor"] = a }
        return out
    }

    // ── Aggregated types ──────────────────────────────────────────────

    /// Walk every change since the anchor and return the earliest day it
    /// touched, the new anchor, and whether anything was deleted (a deletion
    /// carries no date, so it forces the whole window to be recomputed).
    private func changedSince(_ type: HKSampleType, anchor: HKQueryAnchor?,
                              floor: Date) async throws -> (Date?, HKQueryAnchor?, Bool) {
        let cal = Calendar.current
        let predicate = anchor == nil ? HKQuery.predicateForSamples(withStart: floor, end: nil, options: []) : nil
        var cursor = anchor
        var earliest: Date? = nil
        var deletedAny = false
        // Bounded: if a history is larger than this, the anchor is still
        // advanced as far as it got and the next sync carries on.
        for _ in 0..<200 {
            let (samples, deleted, next) = try await anchoredPage(type, predicate: predicate, anchor: cursor,
                                                                  limit: walkPage)
            if !deleted.isEmpty { deletedAny = true }
            for s in samples {
                let d = cal.startOfDay(for: s.startDate)
                if earliest == nil || d < earliest! { earliest = d }
            }
            cursor = next ?? cursor
            if samples.count + deleted.count < walkPage { break }
        }
        return (earliest, cursor, deletedAny)
    }

    /// The days to recompute: the trailing days always (late samples), back
    /// to the earliest change, or the whole window on first connect or after
    /// a deletion. Never before the window.
    private func recomputeFrom(anchor: HKQueryAnchor?, earliest: Date?, deleted: Bool,
                               backfillDays: Int, trailingDays: Int) -> Date {
        let floor = backfillStart(backfillDays)
        if anchor == nil || deleted { return floor }
        var from = backfillStart(trailingDays)
        if let e = earliest, e < from { from = e }
        return max(from, floor)
    }

    /// Our own writes are left out of the totals: the app writes workouts
    /// (with their active energy) into Health, and counting them back would
    /// double the calories of every logged session.
    private func notOurs(_ predicate: NSPredicate) -> NSPredicate {
        NSCompoundPredicate(andPredicateWithSubpredicates: [
            predicate,
            NSCompoundPredicate(notPredicateWithSubpredicate: HKQuery.predicateForObjects(from: HKSource.default())),
        ])
    }

    /// The span an aggregate read covers, and the anchor to hand back. A chunk
    /// (`chunkEnd`) is a fixed span of older days: no anchor walk, no anchor.
    private func aggregateRange(_ type: HKSampleType, anchor: HKQueryAnchor?, backfillDays: Int,
                                trailingDays: Int, chunkEnd: Int?) async throws -> (Date, Date, HKQueryAnchor?) {
        let cal = Calendar.current
        let today = cal.startOfDay(for: Date())
        if let chunkEnd = chunkEnd {
            // End-exclusive at the first day of the newer span (backfillStart
            // counts today as day 1), so chunks meet with no day between.
            let end = cal.date(byAdding: .day, value: -(chunkEnd - 1), to: today) ?? today
            return (backfillStart(backfillDays), end, nil)
        }
        let (earliest, next, deleted) = try await changedSince(type, anchor: anchor,
                                                               floor: backfillStart(backfillDays))
        let from = recomputeFrom(anchor: anchor, earliest: earliest, deleted: deleted,
                                 backfillDays: backfillDays, trailingDays: trailingDays)
        return (from, cal.date(byAdding: .day, value: 1, to: today) ?? Date(), next)
    }

    private func readDailyTotals(_ id: HKQuantityTypeIdentifier, unit: HKUnit, anchor: HKQueryAnchor?,
                                 backfillDays: Int, trailingDays: Int,
                                 chunkEnd: Int? = nil) async throws -> [String: Any] {
        guard let type = HKObjectType.quantityType(forIdentifier: id) else { return ["days": []] }
        let cal = Calendar.current
        let today = cal.startOfDay(for: Date())
        let (from, end, next) = try await aggregateRange(type, anchor: anchor, backfillDays: backfillDays,
                                                         trailingDays: trailingDays, chunkEnd: chunkEnd)
        let stats = try await statistics(
            type, predicate: notOurs(HKQuery.predicateForSamples(withStart: from, end: end, options: [])),
            options: [.cumulativeSum, .separateBySource], anchorDate: today,
            interval: DateComponents(day: 1))

        var days: [[String: Any]] = []
        stats.enumerateStatistics(from: from, to: end) { st, _ in
            guard let sum = st.sumQuantity()?.doubleValue(for: unit), sum.isFinite else { return }
            var sources: [[String: Any]] = []
            for src in (st.sources ?? []).prefix(50) {
                if let v = st.sumQuantity(for: src)?.doubleValue(for: unit), v.isFinite {
                    var s = self.sourceSummary(src)
                    s["value"] = v
                    sources.append(s)
                }
            }
            days.append(["day": self.dayKey(st.startDate), "value": sum, "sources": sources])
        }
        let lastDay = chunkEnd == nil ? today : (cal.date(byAdding: .day, value: -1, to: end) ?? end)
        var out: [String: Any] = ["from_day": dayKey(from), "to_day": dayKey(lastDay), "days": days]
        if let a = encodeAnchor(next) { out["anchor"] = a }
        return out
    }

    private func readHourlyHeartRate(anchor: HKQueryAnchor?, backfillDays: Int,
                                     trailingDays: Int, chunkEnd: Int? = nil) async throws -> [String: Any] {
        guard let type = HKObjectType.quantityType(forIdentifier: .heartRate) else { return ["hours": []] }
        let cal = Calendar.current
        let today = cal.startOfDay(for: Date())
        let (from, end, next) = try await aggregateRange(type, anchor: anchor, backfillDays: backfillDays,
                                                         trailingDays: trailingDays, chunkEnd: chunkEnd)
        let bpm = HKUnit.count().unitDivided(by: .minute())
        let stats = try await statistics(
            type, predicate: HKQuery.predicateForSamples(withStart: from, end: end, options: []),
            options: [.discreteMin, .discreteMax, .discreteAverage, .separateBySource],
            anchorDate: today, interval: DateComponents(hour: 1))

        var hours: [[String: Any]] = []
        stats.enumerateStatistics(from: from, to: end) { st, _ in
            guard let lo = st.minimumQuantity()?.doubleValue(for: bpm),
                  let avg = st.averageQuantity()?.doubleValue(for: bpm),
                  let hi = st.maximumQuantity()?.doubleValue(for: bpm),
                  lo.isFinite, avg.isFinite, hi.isFinite else { return }
            hours.append([
                "start": st.startDate.timeIntervalSince1970,
                "min": lo, "avg": avg, "max": hi,
                "sources": (st.sources ?? []).prefix(20).map { self.sourceSummary($0) },
            ])
        }
        var out: [String: Any] = [
            "from_ts": from.timeIntervalSince1970, "to_ts": end.timeIntervalSince1970, "hours": hours,
        ]
        if let a = encodeAnchor(next) { out["anchor"] = a }
        return out
    }
}

// ─── Reading nutrition OTHER apps wrote (HUD-26) ───────────────────────
//
// MyFitnessPal, Cronometer and the like write dietary samples to Health. This
// returns their day totals, one row per day and source app.
//
// What must never come back is what this app exported: saveNutrition writes
// the food log into Health, and reading it back would count every meal twice.
// Two independent guards, because either alone has a hole:
//
//   1. The statistics predicate excludes this app's HKSource.
//   2. Any other source that wrote a sample carrying FullDNAFoodId in the
//      window is dropped entirely. That covers a bundle id that is not ours
//      by identity but wrote on our behalf (an extension, a reinstall under
//      a different id).
//
// A nutrient the source never wrote is absent from its row, not 0: zero
// would claim "no caffeine" for an app that does not record caffeine.

private struct NutritionAcc { var name: String; var values: [String: Double] }
private struct NutritionDayPoint: Sendable {
    let day: String
    let bundle: String
    let sourceName: String
    let key: String
    let value: Double
}

/// Thread-safe cached formatters so high-frequency HealthKit sample parsing
/// and day bucketing never allocate `DateFormatter` / `ISO8601DateFormatter`
/// instances per sample.
private enum HealthDateFormatters {
    private static let lock = NSLock()

    private static let isoFractional: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()

    private static let isoBasic: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f
    }()

    private static let wallFormatters: [DateFormatter] = [
        "yyyy-MM-dd HH:mm:ss.SSSSSS", "yyyy-MM-dd HH:mm:ss.SSS", "yyyy-MM-dd HH:mm:ss",
        "yyyy-MM-dd'T'HH:mm:ss.SSSSSS", "yyyy-MM-dd'T'HH:mm:ss.SSS", "yyyy-MM-dd'T'HH:mm:ss",
    ].map { fmt in
        let df = DateFormatter()
        df.locale = Locale(identifier: "en_US_POSIX")
        df.timeZone = TimeZone.autoupdatingCurrent
        df.dateFormat = fmt
        return df
    }

    private static let wallFallback: DateFormatter = {
        let df = DateFormatter()
        df.locale = Locale(identifier: "en_US_POSIX")
        df.timeZone = TimeZone.autoupdatingCurrent
        df.dateFormat = "yyyy-MM-dd'T'HH:mm:ss"
        return df
    }()

    private static let dayFormatter: DateFormatter = {
        let df = DateFormatter()
        df.locale = Locale(identifier: "en_US_POSIX")
        df.timeZone = TimeZone.autoupdatingCurrent
        df.dateFormat = "yyyy-MM-dd"
        return df
    }()

    static func formatISO(_ date: Date) -> String {
        lock.lock()
        defer { lock.unlock() }
        return isoBasic.string(from: date)
    }

    static func dayKey(_ date: Date) -> String {
        lock.lock()
        defer { lock.unlock() }
        return dayFormatter.string(from: date)
    }

    static func parseDay(_ s: String) -> Date? {
        lock.lock()
        defer { lock.unlock() }
        return dayFormatter.date(from: s)
    }

    static func parseDate(_ s: String) -> Date? {
        lock.lock()
        defer { lock.unlock() }
        if let d = isoFractional.date(from: s) { return d }
        if let d = isoBasic.date(from: s) { return d }
        // Postgres `timestamp::text` looks like "2026-05-30 14:23:00.123456"
        // (space separator, optional microseconds, no timezone). Those columns
        // hold wall-clock time, so an offsetless string means local — reading
        // it as UTC put every workout an hour into the future while the UK was
        // on BST. The JS layer normalises to an absolute instant before it gets
        // here; this stays local as the matching fallback.
        for df in wallFormatters {
            if let d = df.date(from: s) { return d }
        }
        // Last resort: normalise the separator and take "YYYY-MM-DDTHH:MM:SS".
        let norm = s.replacingOccurrences(of: " ", with: "T")
        if norm.count >= 19 {
            if let d = wallFallback.date(from: String(norm.prefix(19))) { return d }
        }
        return nil
    }
}

extension HealthKitPlugin {

    /// Read-only permission for the nine nutrition types, asked at the moment
    /// the import switch is turned on. Nothing is requested for sharing.
    @objc func requestNutritionReadAuthorization(_ call: CAPPluginCall) {
        guard HKHealthStore.isHealthDataAvailable() else {
            call.resolve(["available": false, "granted": false]); return
        }
        var read = Set<HKObjectType>()
        for (_, id, _) in nutritionImportFields {
            if let t = HKObjectType.quantityType(forIdentifier: id) { read.insert(t) }
        }
        if let raised = guarded("nutrition read authorization", {
            self.store.requestAuthorization(toShare: [], read: read) { success, error in
                if let error = error { call.reject(error.localizedDescription); return }
                call.resolve(["available": true, "granted": success])
            }
        }) { call.reject(raised) }
    }

    /// Payload key, type and unit for each nutrient read. Alcohol needs iOS 15.
    private var nutritionImportFields: [(key: String, id: HKQuantityTypeIdentifier, unit: HKUnit)] {
        var f: [(String, HKQuantityTypeIdentifier, HKUnit)] = [
            ("calories", .dietaryEnergyConsumed, .kilocalorie()),
            ("protein_g", .dietaryProtein, .gram()),
            ("carbs_g", .dietaryCarbohydrates, .gram()),
            ("fat_g", .dietaryFatTotal, .gram()),
            ("fiber_g", .dietaryFiber, .gram()),
            ("sugar_g", .dietarySugar, .gram()),
            ("sodium_mg", .dietarySodium, .gramUnit(with: .milli)),
            ("caffeine_mg", .dietaryCaffeine, .gramUnit(with: .milli)),
        ]
        if #available(iOS 15.0, *) {
            f.append(("alcohol_drinks", .numberOfAlcoholicBeverages, .count()))
        }
        return f
    }

    /// Mirrors `isExcludedSource` in src/lib/nutritionImportPlan.ts, which has
    /// the behavioral test: this app's own bundle (and anything under it), or a
    /// source that wrote a sample carrying FullDNAFoodId.
    private func isExcludedNutritionSource(_ bundle: String, own: String, foodIdSources: Set<String>) -> Bool {
        if foodIdSources.contains(bundle) { return true }
        return !own.isEmpty && bundle.lowercased().hasPrefix(own)
    }

    /// Bundle ids of every source that wrote a sample carrying our food id in
    /// the window, other than this app's own source.
    ///
    /// Uses `HKSourceQuery` (returns deduplicated sources without loading every
    /// sample into memory) executed in parallel across sample types.
    private func sourcesCarryingFoodId(start: Date, end: Date) async throws -> Set<String> {
        var types: [HKSampleType] = []
        if let food = HKObjectType.correlationType(forIdentifier: .food) { types.append(food) }
        for (_, id, _) in nutritionImportFields {
            if let t = HKObjectType.quantityType(forIdentifier: id) { types.append(t) }
        }
        let predicate = NSCompoundPredicate(andPredicateWithSubpredicates: [
            HKQuery.predicateForSamples(withStart: start, end: end, options: []),
            HKQuery.predicateForObjects(withMetadataKey: foodIdKey),
        ])
        return try await withThrowingTaskGroup(of: Set<String>.self) { group in
            for type in types {
                group.addTask {
                    try await withCheckedThrowingContinuation { (cont: CheckedContinuation<Set<String>, Error>) in
                        let q = HKSourceQuery(sampleType: type, samplePredicate: predicate) { _, sources, error in
                            if let error = error { cont.resume(throwing: error); return }
                            cont.resume(returning: Set((sources ?? []).map { $0.bundleIdentifier }))
                        }
                        if let raised = self.guarded("food id sources", { self.store.execute(q) }) {
                            cont.resume(throwing: HealthKitRaised(reason: raised))
                        }
                    }
                }
            }
            var bundles = Set<String>()
            for try await found in group {
                bundles.formUnion(found)
            }
            return bundles
        }
    }

    /// Day totals per source app for `from`...`to` (inclusive, YYYY-MM-DD, the
    /// phone's calendar). Resolves `rows`: one entry per (day, source) with at
    /// least one nutrient.
    @objc func queryNutrition(_ call: CAPPluginCall) {
        guard HKHealthStore.isHealthDataAvailable() else {
            call.resolve(["available": false, "rows": []]); return
        }
        let cal = Calendar.current
        guard let fromStr = call.getString("from"), let toStr = call.getString("to"),
              let fromDay = HealthDateFormatters.parseDay(fromStr),
              let toDay = HealthDateFormatters.parseDay(toStr),
              let end = cal.date(byAdding: .day, value: 1, to: cal.startOfDay(for: toDay))
        else {
            call.resolve(["available": true, "rows": [], "error": "from and to must be YYYY-MM-DD"]); return
        }
        let start = cal.startOfDay(for: fromDay)
        guard start < end else {
            call.resolve(["available": true, "rows": [], "error": "to is before from"]); return
        }
        let own = (Bundle.main.bundleIdentifier ?? "").lowercased()
        let fields = nutritionImportFields
        let anchorDate = cal.startOfDay(for: Date())

        Task {
            do {
                let excluded = try await self.sourcesCarryingFoodId(start: start, end: end)
                let predicate = self.notOurs(HKQuery.predicateForSamples(withStart: start, end: end, options: []))

                var acc: [String: NutritionAcc] = [:]   // "day|bundle"
                try await withThrowingTaskGroup(of: [NutritionDayPoint].self) { group in
                    for (key, id, unit) in fields {
                        guard let type = HKObjectType.quantityType(forIdentifier: id) else { continue }
                        group.addTask {
                            let stats = try await self.statistics(
                                type, predicate: predicate,
                                options: [.cumulativeSum, .separateBySource],
                                anchorDate: anchorDate, interval: DateComponents(day: 1))
                            var points: [NutritionDayPoint] = []
                            stats.enumerateStatistics(from: start, to: end) { st, _ in
                                let day = self.dayKey(st.startDate)
                                for src in st.sources ?? [] {
                                    let bundle = src.bundleIdentifier
                                    if self.isExcludedNutritionSource(bundle, own: own, foodIdSources: excluded) { continue }
                                    guard let v = st.sumQuantity(for: src)?.doubleValue(for: unit),
                                          v.isFinite, v >= 0 else { continue }
                                    points.append(NutritionDayPoint(
                                        day: day,
                                        bundle: bundle,
                                        sourceName: self.clip(src.name) ?? bundle,
                                        key: key,
                                        value: v
                                    ))
                                }
                            }
                            return points
                        }
                    }
                    for try await points in group {
                        for p in points {
                            let k = "\(p.day)|\(p.bundle)"
                            var a = acc[k] ?? NutritionAcc(name: p.sourceName, values: [:])
                            a.values[p.key] = p.value
                            acc[k] = a
                        }
                    }
                }

                var rows: [[String: Any]] = []
                for (k, a) in acc where !a.values.isEmpty {
                    let parts = k.split(separator: "|", maxSplits: 1).map(String.init)
                    var row: [String: Any] = [
                        "date": parts[0],
                        "source_bundle": parts[1],
                        "source_name": a.name,
                    ]
                    for (key, _, _) in fields {
                        row[key] = a.values[key] ?? NSNull()
                    }
                    rows.append(row)
                }
                rows.sort { ($0["date"] as? String ?? "", $0["source_bundle"] as? String ?? "")
                            < ($1["date"] as? String ?? "", $1["source_bundle"] as? String ?? "") }
                call.resolve(["available": true, "rows": rows,
                              "excluded_sources": Array(excluded).sorted()])
            } catch {
                call.resolve(["available": true, "rows": [], "error": error.localizedDescription])
            }
        }
    }
}
