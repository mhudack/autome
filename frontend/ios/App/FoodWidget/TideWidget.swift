import WidgetKit
import SwiftUI

// Tide times on the home screen. Built on the same shape as RecoveryWidget:
// the bearer token and API origin come from the shared App Group container
// that the webview writes, and the widget makes its own authenticated call.
//
// Tide predictions are astronomy, so unlike the health widgets this one can
// hold its data for a long time — the refresh exists to roll over the day and
// to move the "next tide" along, not because the numbers might change.

struct TideItem: Identifiable, Codable {
    let id = UUID()
    let time: String      // "2026-08-17 16:21", station-local
    let type: String      // "high" | "low"
    let feet: Double

    enum CodingKeys: String, CodingKey { case time, type, feet }

    /// Station-local clock, printed as given. Parsing into a Date would
    /// reinterpret it in the phone's zone, which is exactly wrong for a tide:
    /// it is a fact about a shoreline, not about where the phone is.
    var clock: String {
        let hhmm = time.split(separator: " ").last.map(String.init) ?? time
        let parts = hhmm.split(separator: ":")
        guard parts.count >= 2, let h = Int(parts[0]), let m = Int(parts[1]) else { return hhmm }
        let suffix = h >= 12 ? "PM" : "AM"
        let hour = h % 12 == 0 ? 12 : h % 12
        return String(format: "%d:%02d %@", hour, m, suffix)
    }

    var minutesIntoDay: Int {
        let hhmm = time.split(separator: " ").last.map(String.init) ?? time
        let parts = hhmm.split(separator: ":")
        guard parts.count >= 2, let h = Int(parts[0]), let m = Int(parts[1]) else { return -1 }
        return h * 60 + m
    }
}

struct TidePoint: Codable {
    let time: String
    let feet: Double

    var minutesIntoDay: Int {
        let hhmm = time.split(separator: " ").last.map(String.init) ?? time
        let parts = hhmm.split(separator: ":")
        guard parts.count >= 2, let h = Int(parts[0]), let m = Int(parts[1]) else { return -1 }
        return h * 60 + m
    }
}

struct TideEntry: TimelineEntry {
    // Nested rather than shared, matching FoodEntry and RecoveryEntry in this
    // target — there is no common WidgetStatus to reuse.
    enum Status { case ok, loggedOut, error }

    let date: Date
    let status: Status
    let stationName: String?
    let tides: [TideItem]
    let curve: [TidePoint]

    static func placeholder(_ status: Status) -> TideEntry {
        TideEntry(date: Date(), status: status, stationName: nil, tides: [], curve: [])
    }

    /// The next tide after the phone's current local clock. Approximate by
    /// design: the station's zone and the phone's are usually the same, and
    /// when they aren't, "next" is still the right shape of answer.
    var next: TideItem? {
        let now = Calendar.current.component(.hour, from: Date()) * 60
            + Calendar.current.component(.minute, from: Date())
        return tides.first { $0.minutesIntoDay >= now } ?? tides.first
    }
}

enum TideWidgetAPI {
    private static let memo = WidgetMemo<TideEntry>(ttl: 300)

    /// Longer than the health widgets': tide predictions are astronomy, so
    /// five minutes of reuse cannot cost accuracy the way a stale calorie
    /// count could.
    static func load() async -> TideEntry { await memo.get { await fetch() } }

    private static func fetch() async -> TideEntry {
        let defaults = UserDefaults(suiteName: WidgetConstants.appGroup)
        guard let token = defaults?.string(forKey: WidgetConstants.tokenKey), !token.isEmpty else {
            return .placeholder(.loggedOut)
        }
        let origin = defaults?.string(forKey: WidgetConstants.originKey) ?? WidgetConstants.defaultOrigin
        guard let url = URL(string: "\(origin)/api/tides") else { return .placeholder(.error) }

        do {
            var req = URLRequest(url: url)
            req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
            req.timeoutInterval = 15
            let (data, resp) = try await URLSession.shared.data(for: req)
            guard let http = resp as? HTTPURLResponse, 200..<300 ~= http.statusCode else {
                return .placeholder(.error)
            }
            let dto = try JSONDecoder().decode(TideDTO.self, from: data)
            // Switched off, or no station chosen: an empty widget that says so
            // beats an error the user can't act on.
            guard dto.enabled, dto.station_id != nil else {
                return TideEntry(date: Date(), status: .ok, stationName: nil, tides: [], curve: [])
            }
            return TideEntry(date: Date(), status: .ok,
                             stationName: dto.station_name, tides: dto.tides,
                             curve: dto.curve ?? [])
        } catch {
            return .placeholder(.error)
        }
    }

    private struct TideDTO: Decodable {
        let enabled: Bool
        let station_id: String?
        let station_name: String?
        let tides: [TideItem]
        let curve: [TidePoint]?
    }
}

struct TideProvider: TimelineProvider {
    func placeholder(in context: Context) -> TideEntry { .placeholder(.ok) }

    func getSnapshot(in context: Context, completion: @escaping (TideEntry) -> Void) {
        Task { completion(await TideWidgetAPI.load()) }
    }

    func getTimeline(in context: Context, completion: @escaping (Timeline<TideEntry>) -> Void) {
        Task {
            let entry = await TideWidgetAPI.load()
            // Hourly: enough to move "next" along and to pick up tomorrow,
            // without spending refresh budget on numbers that never change.
            let next = Calendar.current.date(byAdding: .hour, value: 1, to: Date()) ?? Date().addingTimeInterval(3600)
            completion(Timeline(entries: [entry], policy: .after(next)))
        }
    }
}

/// The day's tide as a filled curve with a mark at now.
///
/// Drawn rather than listed because four times and heights don't say which
/// way the water is going, which is the thing you actually want to know when
/// you glance at a home screen.
struct TideCurveShape: Shape {
    let points: [TidePoint]
    let filled: Bool

    func path(in rect: CGRect) -> Path {
        var p = Path()
        guard points.count > 1 else { return p }
        let feet = points.map(\.feet)
        let lo = feet.min() ?? 0
        let hi = feet.max() ?? 1
        let span = max(hi - lo, 0.1)

        func x(_ i: Int) -> CGFloat {
            rect.minX + rect.width * CGFloat(i) / CGFloat(points.count - 1)
        }
        func y(_ f: Double) -> CGFloat {
            rect.maxY - CGFloat((f - lo) / span) * (rect.height - 4) - 2
        }

        p.move(to: CGPoint(x: x(0), y: y(points[0].feet)))
        for i in 1..<points.count {
            p.addLine(to: CGPoint(x: x(i), y: y(points[i].feet)))
        }
        if filled {
            p.addLine(to: CGPoint(x: rect.maxX, y: rect.maxY))
            p.addLine(to: CGPoint(x: rect.minX, y: rect.maxY))
            p.closeSubpath()
        }
        return p
    }
}

struct TideCurveView: View {
    let points: [TidePoint]

    /// PALETTE[0] from the web's panelKit — the same blue the web's tide chart
    /// uses. The one hue in the bundle, and it earns it: the curve is the only
    /// thing here that is a shape rather than a figure, and a grey line under a
    /// grey material disappears. Restated because a widget extension cannot
    /// import the web palette; if that hex changes, this is the other place it
    /// lives.
    private let tideBlue = Color(red: 0x7c / 255, green: 0x8c / 255, blue: 0xf8 / 255)

    private var nowFraction: CGFloat {
        let cal = Calendar.current
        let mins = cal.component(.hour, from: Date()) * 60 + cal.component(.minute, from: Date())
        return CGFloat(mins) / (24 * 60)
    }

    var body: some View {
        GeometryReader { geo in
            ZStack(alignment: .leading) {
                TideCurveShape(points: points, filled: true)
                    .fill(LinearGradient(
                        colors: [tideBlue.opacity(0.30), tideBlue.opacity(0.03)],
                        startPoint: .top, endPoint: .bottom))
                TideCurveShape(points: points, filled: false)
                    .stroke(tideBlue, lineWidth: 1.5)
                Rectangle()
                    .fill(Color.secondary.opacity(0.5))
                    .frame(width: 1)
                    .offset(x: geo.size.width * nowFraction)
            }
        }
    }
}

struct TideWidgetView: View {
    var entry: TideEntry
    @Environment(\.widgetFamily) var family

    var body: some View {
        // The container background has to be chosen here rather than in the
        // configuration closure, because that is where the family is readable
        // — and an accessory widget must declare a CLEAR container. Painting
        // the home screen's tertiary fill onto one puts an opaque panel on the
        // lock screen, over the wallpaper.
        if #available(iOS 16.0, *), family.isAccessory {
            TideAccessoryView(entry: entry).accessoryContainer()
        } else {
            homeScreen.tideBackground()
        }
    }

    private var homeScreen: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                MicroLabel(text: "Tides", size: 10)
                Spacer()
                if let name = entry.stationName {
                    Text(name)
                        .font(Theme.label(9))
                        .foregroundColor(Theme.ink2)
                        .lineLimit(1)
                }
            }

            if entry.status == .loggedOut {
                Text("Sign in").font(Theme.label(12)).foregroundColor(Theme.ink2)
            } else if entry.tides.isEmpty {
                Text("Set a station in Settings")
                    .font(Theme.label(11)).foregroundColor(Theme.ink2)
            } else if family == .systemSmall {
                if let n = entry.next {
                    MicroLabel(text: "Next \(n.type)", size: 9)
                    Text(n.clock)
                        .font(Theme.figure(20))
                        .foregroundColor(Theme.ink)
                        .minimumScaleFactor(0.6).lineLimit(1)
                }
                if entry.curve.count > 1 {
                    TideCurveView(points: entry.curve).frame(height: 28)
                }
            } else {
                if entry.curve.count > 1 {
                    TideCurveView(points: entry.curve).frame(height: 36)
                }
                HStack(spacing: 10) {
                    ForEach(entry.tides) { t in
                        VStack(alignment: .leading, spacing: 1) {
                            MicroLabel(text: t.type, size: 8)
                            Text(t.clock)
                                .font(Theme.figure(13))
                                .foregroundColor(Theme.ink)
                                .lineLimit(1).minimumScaleFactor(0.7)
                            Text(String(format: "%.1f ft", t.feet))
                                .font(Theme.label(9)).foregroundColor(Theme.ink2)
                        }
                        if t.id != entry.tides.last?.id { Spacer(minLength: 0) }
                    }
                }
            }
            Spacer(minLength: 0)
        }
        .padding(12)
    }
}

struct TideWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "TideWidget", provider: TideProvider()) { entry in
            TideWidgetView(entry: entry)
        }
        .configurationDisplayName("Tides")
        .description("High and low tides for your chosen station.")
        .supportedFamilies(supportedWidgetFamilies)
    }
}


private extension View {
    /// Deferring to the bundle's shared rule, so all three home-screen
    /// widgets sit on the wallpaper the same way. Tides already used the
    /// material; Food and Recovery were opaque, which is what made them look
    /// like a different app.
    @ViewBuilder func tideBackground() -> some View {
        self.widgetBackground()
    }
}
