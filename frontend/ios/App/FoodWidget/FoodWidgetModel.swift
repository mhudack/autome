import Foundation
import CryptoKit
import WidgetKit

/// Shared constants for the food widget. The App Group + keys must match
/// WidgetBridgePlugin.swift in the main app, which writes the session here.
enum WidgetConstants {
    static let appGroup = "group.com.example.autome"
    static let tokenKey = "auth_token"
    static let originKey = "api_origin"
    static let cachedGoalsKey = "cached_food_goals_v1"
    static let defaultOrigin = (Bundle.main.object(forInfoDictionaryKey: "AutomeAPIOrigin") as? String) ?? "https://example.com"

    /// Tapping "+" deep-links into the app and opens the add-food modal.
    static let addURL = URL(string: "fulldna://food?add=1")!
    /// Tapping elsewhere just opens the food log.
    static let viewURL = URL(string: "fulldna://food")!
    /// The recovery widget opens the Oura dashboard.
    static let ouraURL = URL(string: "fulldna://oura")!

    /// How often WidgetKit is asked to refresh FoodWidget (it may throttle further).
    static let refreshMinutes = 30
    /// Oura sleep/readiness updates once overnight; 3h cadence preserves
    /// WidgetKit's shared daily refresh budget for FoodWidget.
    static let recoveryRefreshMinutes = 180
    /// Fallback cache TTL for `/api/food/goals` when talking to an older server
    /// that does not yet embed `goals` on `/api/food/summary`.
    static let goalsCacheTTL: TimeInterval = 24 * 60 * 60
}

// MARK: - API DTOs (subset of the fields the widget needs)

private struct FoodGoalsDTO: Codable {
    let calorie_goal: Double?
    let adjusted_calorie_goal: Double?
    let protein_goal: Double?
    let carbs_goal: Double?
    let fat_goal: Double?
    let fiber_goal: Double?
}

private struct FoodSummaryDTO: Decodable {
    let total_calories: Double?
    let total_protein: Double?
    let total_carbs: Double?
    let total_fat: Double?
    let total_fiber: Double?
    let calorie_goal: Double?
    let adjusted_calorie_goal: Double?
    /// Oura's total expenditure for the day. The web meter draws this as a
    /// second threshold — being over target and being over what the body
    /// actually spent are different days — and the widget now does too.
    let burned_calories: Double?
    /// Additive goals object from `/api/food/summary` (HUD-538). Strictly
    /// optional so the widget stays backward-compatible with older backends.
    let goals: FoodGoalsDTO?
}

// MARK: - Timeline entry

struct MacroProgress {
    let consumed: Double
    let goal: Double
    var fraction: Double { goal > 0 ? min(consumed / goal, 1) : 0 }
}

struct FoodEntry: TimelineEntry {
    enum Status { case ok, loggedOut, error }

    let date: Date
    let status: Status
    let caloriesConsumed: Double
    let calorieGoal: Double
    let protein: MacroProgress
    let carbs: MacroProgress
    let fat: MacroProgress
    let fiber: MacroProgress
    /// nil when Oura has nothing for the day, which is the same condition the
    /// web treats as "no burn line".
    let burn: Double?

    var calorieFraction: Double { calorieGoal > 0 ? min(caloriesConsumed / calorieGoal, 1) : 0 }
    var caloriesRemaining: Double { max(calorieGoal - caloriesConsumed, 0) }

    /// Placeholder / gallery preview content.
    static let sample = FoodEntry(
        date: Date(),
        status: .ok,
        caloriesConsumed: 1450,
        calorieGoal: 2200,
        protein: MacroProgress(consumed: 96, goal: 165),
        carbs: MacroProgress(consumed: 150, goal: 248),
        fat: MacroProgress(consumed: 48, goal: 73),
        fiber: MacroProgress(consumed: 18, goal: 30),
        burn: 2900
    )

    static func placeholder(_ status: Status) -> FoodEntry {
        FoodEntry(date: Date(), status: status, caloriesConsumed: 0, calorieGoal: 0,
                  protein: .init(consumed: 0, goal: 0),
                  carbs: .init(consumed: 0, goal: 0),
                  fat: .init(consumed: 0, goal: 0),
                  fiber: .init(consumed: 0, goal: 0),
                  burn: nil)
    }
}


// MARK: - One fetch per source per process

/// Collapse repeat loads of the same data inside one extension process.
///
/// Adding the accessory families means a single widget kind can now be
/// installed several times over — a circular one on the lock screen, a medium
/// one on the home screen — and WidgetKit asks each instance for its own
/// timeline. It commonly does so in one extension process, back to back, and
/// without this each instance repeats the same request. That matters because
/// the refresh budget (roughly 40–70 wakes a day, shared across all of them)
/// is spent per request, not per useful answer.
///
/// Deliberately in memory and deliberately short. A cache that outlived the
/// process would be the wrong trade entirely: it would show yesterday's
/// calories to someone who just logged lunch and opened their lock screen to
/// check. Two minutes is long enough to cover one refresh sweep and far
/// shorter than the 30-minute cadence the timelines ask for, so nothing that
/// reaches the screen is any staler than it already was.
actor WidgetMemo<Value: Sendable> {
    private var cached: (value: Value, at: Date)?
    private var inFlight: Task<Value, Never>?
    private let ttl: TimeInterval
    private let shouldCache: @Sendable (Value) -> Bool

    init(ttl: TimeInterval = 120, shouldCache: @escaping @Sendable (Value) -> Bool = { _ in true }) {
        self.ttl = ttl
        self.shouldCache = shouldCache
    }

    func get(_ fetch: @escaping @Sendable () async -> Value) async -> Value {
        if let c = cached, Date().timeIntervalSince(c.at) < ttl { return c.value }
        // Coalesce concurrent callers arriving while a fetch is suspended on
        // the actor (Swift actor reentrancy).
        if let task = inFlight { return await task.value }
        let task = Task { await fetch() }
        inFlight = task
        let fresh = await task.value
        inFlight = nil
        if shouldCache(fresh) {
            cached = (fresh, Date())
        }
        return fresh
    }
}

// MARK: - Networking

enum FoodWidgetAPI {
    /// Read the shared session and fetch today's goals + totals. Never
    /// throws — failures map to a `.loggedOut` / `.error` entry the view
    /// renders gracefully. Transient `.error` entries are never cached.
    private static let memo = WidgetMemo<FoodEntry>(shouldCache: { $0.status == .ok })

    private struct CachedGoals: Codable {
        let goals: FoodGoalsDTO
        let cachedAt: Date
        let origin: String
        let tokenHash: String
    }

    private static let dayLock = NSLock()
    private static let dayFormatter: DateFormatter = {
        let fmt = DateFormatter()
        fmt.locale = Locale(identifier: "en_US_POSIX")
        fmt.calendar = Calendar.current
        fmt.timeZone = TimeZone.autoupdatingCurrent
        fmt.dateFormat = "yyyy-MM-dd"
        return fmt
    }()

    static func load() async -> FoodEntry { await memo.get { await fetch() } }

    private static func fetch() async -> FoodEntry {
        let defaults = UserDefaults(suiteName: WidgetConstants.appGroup)
        guard let token = defaults?.string(forKey: WidgetConstants.tokenKey), !token.isEmpty else {
            defaults?.removeObject(forKey: WidgetConstants.cachedGoalsKey)
            return .placeholder(.loggedOut)
        }
        let origin = defaults?.string(forKey: WidgetConstants.originKey) ?? WidgetConstants.defaultOrigin

        guard
            let goalsURL = URL(string: "\(origin)/api/food/goals"),
            let summaryURL = URL(string: "\(origin)/api/food/summary?log_date=\(todayString())")
        else {
            return .placeholder(.error)
        }

        do {
            let s: FoodSummaryDTO = try await get(summaryURL, token: token)
            let g: FoodGoalsDTO
            if let embedded = s.goals {
                saveCachedGoals(embedded, defaults: defaults, origin: origin, token: token)
                g = embedded
            } else if let cached = loadCachedGoals(defaults: defaults, origin: origin, token: token) {
                g = cached
            } else {
                let fetched: FoodGoalsDTO = try await get(goalsURL, token: token)
                saveCachedGoals(fetched, defaults: defaults, origin: origin, token: token)
                g = fetched
            }

            let calGoal = g.adjusted_calorie_goal ?? s.adjusted_calorie_goal ?? g.calorie_goal ?? s.calorie_goal ?? 2000
            let burn = s.burned_calories.flatMap { $0 > 0 ? $0 : nil }
            return FoodEntry(
                date: Date(),
                status: .ok,
                caloriesConsumed: s.total_calories ?? 0,
                calorieGoal: calGoal,
                protein: MacroProgress(consumed: s.total_protein ?? 0, goal: g.protein_goal ?? 0),
                carbs: MacroProgress(consumed: s.total_carbs ?? 0, goal: g.carbs_goal ?? 0),
                fat: MacroProgress(consumed: s.total_fat ?? 0, goal: g.fat_goal ?? 0),
                fiber: MacroProgress(consumed: s.total_fiber ?? 0, goal: g.fiber_goal ?? 0),
                burn: burn
            )
        } catch {
            return .placeholder(.error)
        }
    }

    private static func tokenDigest(_ token: String) -> String {
        let digest = SHA256.hash(data: Data(token.utf8))
        return digest.map { String(format: "%02x", $0) }.joined()
    }

    private static func loadCachedGoals(defaults: UserDefaults?, origin: String, token: String) -> FoodGoalsDTO? {
        guard let data = defaults?.data(forKey: WidgetConstants.cachedGoalsKey),
              let entry = try? JSONDecoder().decode(CachedGoals.self, from: data) else {
            return nil
        }
        guard entry.origin == origin,
              entry.tokenHash == tokenDigest(token),
              Date().timeIntervalSince(entry.cachedAt) < WidgetConstants.goalsCacheTTL else {
            return nil
        }
        return entry.goals
    }

    private static func saveCachedGoals(_ goals: FoodGoalsDTO, defaults: UserDefaults?, origin: String, token: String) {
        let entry = CachedGoals(
            goals: goals,
            cachedAt: Date(),
            origin: origin,
            tokenHash: tokenDigest(token)
        )
        if let data = try? JSONEncoder().encode(entry) {
            defaults?.set(data, forKey: WidgetConstants.cachedGoalsKey)
        }
    }

    private static func get<T: Decodable>(_ url: URL, token: String) async throws -> T {
        var req = URLRequest(url: url)
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        req.timeoutInterval = 15
        let (data, resp) = try await URLSession.shared.data(for: req)
        guard let http = resp as? HTTPURLResponse, 200..<300 ~= http.statusCode else {
            throw URLError(.badServerResponse)
        }
        return try JSONDecoder().decode(T.self, from: data)
    }

    /// Device-local YYYY-MM-DD, matching how the app computes "today".
    private static func todayString() -> String {
        dayLock.lock()
        defer { dayLock.unlock() }
        return dayFormatter.string(from: Date())
    }
}

// =============================================================================
// MARK: - Recovery widget (Oura: sleep, readiness, RHR, HRV)
// =============================================================================

struct RecoveryEntry: TimelineEntry {
    enum Status { case ok, loggedOut, error }

    let date: Date
    let status: Status
    let day: String?
    let sleepScore: Int?       // 0–100
    let readinessScore: Int?   // 0–100
    let rhr: Int?              // resting heart rate, bpm
    let hrv: Int?             // average HRV, ms
    let prevRhr: Int?
    let prevHrv: Int?

    /// current − previous (nil unless both present)
    var rhrDelta: Int? { guard let r = rhr, let p = prevRhr else { return nil }; return r - p }
    var hrvDelta: Int? { guard let h = hrv, let p = prevHrv else { return nil }; return h - p }

    /// Placeholder / gallery preview content.
    static let sample = RecoveryEntry(
        date: Date(), status: .ok, day: nil,
        sleepScore: 84, readinessScore: 90, rhr: 48, hrv: 62,
        prevRhr: 50, prevHrv: 58
    )

    static func placeholder(_ status: Status) -> RecoveryEntry {
        RecoveryEntry(date: Date(), status: status, day: nil,
                      sleepScore: nil, readinessScore: nil, rhr: nil, hrv: nil,
                      prevRhr: nil, prevHrv: nil)
    }
}

enum RecoveryWidgetAPI {
    /// Read the shared session and fetch the latest recovery metrics. Never
    /// throws — failures map to a `.loggedOut` / `.error` entry.
    private static let memo = WidgetMemo<RecoveryEntry>(shouldCache: { $0.status == .ok })

    static func load() async -> RecoveryEntry { await memo.get { await fetch() } }

    private static func fetch() async -> RecoveryEntry {
        let defaults = UserDefaults(suiteName: WidgetConstants.appGroup)
        guard let token = defaults?.string(forKey: WidgetConstants.tokenKey), !token.isEmpty else {
            return .placeholder(.loggedOut)
        }
        let origin = defaults?.string(forKey: WidgetConstants.originKey) ?? WidgetConstants.defaultOrigin
        guard let url = URL(string: "\(origin)/api/oura/widget") else { return .placeholder(.error) }

        do {
            let dto: RecoveryDTO = try await get(url, token: token)
            return RecoveryEntry(
                date: Date(), status: .ok, day: dto.day,
                sleepScore: dto.sleep_score, readinessScore: dto.readiness_score,
                rhr: dto.resting_heart_rate, hrv: dto.hrv,
                prevRhr: dto.prev?.resting_heart_rate, prevHrv: dto.prev?.hrv
            )
        } catch {
            return .placeholder(.error)
        }
    }

    private struct RecoveryDTO: Decodable {
        let day: String?
        let sleep_score: Int?
        let readiness_score: Int?
        let resting_heart_rate: Int?
        let hrv: Int?
        let prev: Prev?
        struct Prev: Decodable {
            let resting_heart_rate: Int?
            let hrv: Int?
        }
    }

    private static func get<T: Decodable>(_ url: URL, token: String) async throws -> T {
        var req = URLRequest(url: url)
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        req.timeoutInterval = 15
        let (data, resp) = try await URLSession.shared.data(for: req)
        guard let http = resp as? HTTPURLResponse, 200..<300 ~= http.statusCode else {
            throw URLError(.badServerResponse)
        }
        return try JSONDecoder().decode(T.self, from: data)
    }
}
