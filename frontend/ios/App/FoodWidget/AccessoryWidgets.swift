import SwiftUI
import WidgetKit

// =============================================================================
// MARK: - Lock screen (accessory) families
// =============================================================================
//
// The same three widgets — Food Log, Recovery, Tides — rendered for the lock
// screen. Same providers, same data, same network call: an accessory family is
// another layout of a widget that already exists, not a new one.
//
// Three things make the lock screen its own idiom rather than a smaller home
// screen, which is why these views live in their own file instead of as more
// cases in the `switch family` next door:
//
//  1. It is MONOCHROME. iOS renders accessory widgets in a vibrant desaturated
//     mode, so `Theme.good` / `.ok` / `.bad` arrive as the same grey as
//     everything else. Nothing here may encode meaning in colour — a threshold
//     has to be carried by a gauge's fill or by a word. That agrees with
//     THEME.md rather than bending it: on this surface colour genuinely cannot
//     mean anything, so it should not be there.
//
//  2. It is TINY. Circular is about 72pt across and inline is a single line
//     shared with the clock. Every figure here is the one number worth waking
//     the phone for, and the label is dropped wherever the widget's own
//     identity already supplies it.
//
//  3. It is iOS 16+. The deployment target is 15.0, so the families and every
//     view below are behind `@available`. Guarding rather than bumping the
//     target keeps the entitlements untouched, which matters more than it
//     sounds: ios-release.sh signs against pre-generated distribution
//     profiles, and a capability change means regenerating them in the portal
//     before the headless build will work at all.

/// The families every widget in this bundle offers.
///
/// Written once because the answer is the same for all three, and because a
/// per-widget array is how one of them quietly ends up missing a family.
var supportedWidgetFamilies: [WidgetFamily] {
    var families: [WidgetFamily] = [.systemSmall, .systemMedium]
    if #available(iOS 16.0, *) {
        families += [.accessoryCircular, .accessoryRectangular, .accessoryInline]
    }
    return families
}

@available(iOS 16.0, *)
extension WidgetFamily {
    var isAccessory: Bool {
        switch self {
        case .accessoryCircular, .accessoryRectangular, .accessoryInline: return true
        default: return false
        }
    }
}

@available(iOS 16.0, *)
extension View {
    /// Accessory widgets must not paint a background of their own — the system
    /// composites them over the wallpaper. iOS 17 still wants the container
    /// declared, so declare it clear rather than skipping it, which is what
    /// produces the "widget has no container background" layout warning.
    @ViewBuilder func accessoryContainer() -> some View {
        if #available(iOS 17.0, *) {
            self.containerBackground(.clear, for: .widget)
        } else {
            self
        }
    }
}

/// Type at lock screen sizes. Monospaced to stay with the rest of the app;
/// no tracking, because at 8pt letter-spacing only costs legibility.
@available(iOS 16.0, *)
private enum Lock {
    static func figure(_ size: CGFloat) -> Font {
        .system(size: size, weight: .semibold, design: .monospaced)
    }
    static func caption(_ size: CGFloat) -> Font {
        .system(size: size, weight: .medium, design: .monospaced)
    }
}

/// A terse stand-in for the states the home screen spells out in a sentence.
/// There is no room to explain on a lock screen, and the fix is the same
/// either way: open the app.
@available(iOS 16.0, *)
private struct LockMessage: View {
    @Environment(\.widgetFamily) private var family
    let text: String

    var body: some View {
        switch family {
        case .accessoryInline:
            Text(text)
        case .accessoryCircular:
            ZStack {
                AccessoryWidgetBackground()
                AutomeMarkView(size: 20, lineWidth: 1.45)
            }
        default:
            HStack(spacing: 5) {
                AutomeMarkView(size: 13, lineWidth: 1.25)
                Text(text).font(Lock.caption(12))
            }
        }
    }
}

// =============================================================================
// MARK: - Food
// =============================================================================

@available(iOS 16.0, *)
struct FoodAccessoryView: View {
    @Environment(\.widgetFamily) private var family
    let entry: FoodEntry

    private var over: Bool { entry.calorieGoal > 0 && entry.caloriesConsumed > entry.calorieGoal }

    var body: some View {
        content.widgetURL(WidgetConstants.viewURL)
    }

    @ViewBuilder private var content: some View {
        switch entry.status {
        case .loggedOut: LockMessage(text: "Sign in")
        case .error:     LockMessage(text: "Food log")
        case .ok:
            switch family {
            case .accessoryCircular:    circular
            case .accessoryRectangular: rectangular
            case .accessoryInline:      inline
            default:                    EmptyView()
            }
        }
    }

    /// Ring = progress to the day's goal, centre = what is left of it. The
    /// same two facts the home screen ring carries, so a glance at either
    /// reads the same way. Over budget, the ring is full and the number
    /// becomes the excess — the word underneath is what says which, since
    /// red is not available here.
    private var circular: some View {
        Gauge(value: min(entry.calorieFraction, 1)) {
            Text("CAL")
        } currentValueLabel: {
            VStack(spacing: -2) {
                Text(intString(over ? entry.caloriesConsumed - entry.calorieGoal
                                    : entry.caloriesRemaining))
                    .font(Lock.figure(15))
                    .minimumScaleFactor(0.5)
                    .lineLimit(1)
                Text(over ? "OVER" : "LEFT")
                    .font(Lock.caption(7))
            }
        }
        .gaugeStyle(.accessoryCircularCapacity)
    }

    private var rectangular: some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 4) {
                Text("FOOD").font(Lock.caption(10))
                Spacer(minLength: 2)
                Text("\(intString(entry.caloriesConsumed)) / \(intString(entry.calorieGoal))")
                    .font(Lock.figure(12))
                    .lineLimit(1)
                    .minimumScaleFactor(0.7)
            }
            Gauge(value: min(entry.calorieFraction, 1)) { EmptyView() }
                .gaugeStyle(.accessoryLinearCapacity)
            // Protein first: it is the one with a floor to clear, and the
            // only macro whose number he acts on.
            Text("P \(intString(entry.protein.consumed))/\(intString(entry.protein.goal))"
                 + "  C \(intString(entry.carbs.consumed))"
                 + "  F \(intString(entry.fat.consumed))")
                .font(Lock.caption(10))
                .lineLimit(1)
                .minimumScaleFactor(0.7)
        }
    }

    private var inline: some View {
        Label {
            Text(over
                 ? "\(intString(entry.caloriesConsumed)) · \(intString(entry.caloriesConsumed - entry.calorieGoal)) over"
                 : "\(intString(entry.caloriesConsumed)) · \(intString(entry.caloriesRemaining)) left")
        } icon: {
            Image(systemName: "fork.knife")
        }
    }
}

// =============================================================================
// MARK: - Recovery
// =============================================================================

@available(iOS 16.0, *)
struct RecoveryAccessoryView: View {
    @Environment(\.widgetFamily) private var family
    let entry: RecoveryEntry

    var body: some View {
        content.widgetURL(WidgetConstants.ouraURL)
    }

    @ViewBuilder private var content: some View {
        switch entry.status {
        case .loggedOut: LockMessage(text: "Sign in")
        case .error:     LockMessage(text: "Recovery")
        case .ok:
            switch family {
            case .accessoryCircular:    circular
            case .accessoryRectangular: rectangular
            case .accessoryInline:      inline
            default:                    EmptyView()
            }
        }
    }

    /// Readiness, not sleep: it is the score that is about the day ahead, and
    /// the lock screen is where a day gets started. Sleep is one tap away on
    /// the rectangular family.
    private var circular: some View {
        Gauge(value: Double(entry.readinessScore ?? 0), in: 0...100) {
            Text("RDY")
        } currentValueLabel: {
            Text(entry.readinessScore.map(String.init) ?? "—")
                .font(Lock.figure(16))
                .minimumScaleFactor(0.6)
                .lineLimit(1)
        }
        .gaugeStyle(.accessoryCircularCapacity)
    }

    /// Four metrics, 2x2, nothing else.
    ///
    /// No heading. The widget is chosen by name from the gallery and sits
    /// under a lock screen the reader configured — a word saying which widget
    /// this is spends a quarter of the height telling them something they
    /// decided. Dropping it is what makes room for four metrics instead of
    /// two-and-a-cramped-line.
    ///
    /// Labels and values are set at the same size on purpose. At this scale a
    /// type hierarchy does not read as hierarchy, it reads as one row being
    /// more important than another; equal weight lets the grid itself do the
    /// organising.
    /// A real four-column grid: label, number, label, number.
    ///
    /// It was two stacks of "LABEL number" pairs, which is not a grid — each
    /// pair sized itself, so SLEEP and RHR pushed their numbers to different
    /// places and nothing lined up down the widget. `Grid` sizes each column
    /// to its widest cell and every row obeys it, so the two label columns and
    /// the two number columns each align, whatever the digits do.
    ///
    /// Deltas are dropped here. Their whole job on the home screen is to be
    /// green or red, and neither survives the lock screen's monochrome.
    private var rectangular: some View {
        Grid(alignment: .leading, horizontalSpacing: 5, verticalSpacing: 3) {
            GridRow {
                Text("SLEEP"); number(entry.sleepScore)
                Text("READY"); number(entry.readinessScore)
            }
            GridRow {
                Text("RHR");   number(entry.rhr)
                Text("HRV");   number(entry.hrv)
            }
        }
        .font(Lock.figure(12))
        .lineLimit(1)
        .minimumScaleFactor(0.7)
    }

    private func number(_ value: Int?) -> some View {
        Text(value.map(String.init) ?? "—")
            // Same width whether the reading is 48 or 106, so the second pair
            // does not shift left when a number loses a digit overnight.
            .monospacedDigit()
    }

    private var inline: some View {
        Label {
            Text("Ready \(entry.readinessScore.map(String.init) ?? "—")"
                 + " · HRV \(entry.hrv.map(String.init) ?? "—")")
        } icon: {
            Image(systemName: "heart")
        }
    }
}

// =============================================================================
// MARK: - Tides
// =============================================================================

private func minutesNow() -> Int {
    let cal = Calendar.current
    return cal.component(.hour, from: Date()) * 60 + cal.component(.minute, from: Date())
}

extension TideItem {
    /// "4:21". The meridiem is dropped for the circular family, where there is
    /// room for a time or for AM/PM but not both — and the next tide is
    /// always within about six hours, so which one it is was never in doubt.
    var shortClock: String {
        let hhmm = time.split(separator: " ").last.map(String.init) ?? time
        let parts = hhmm.split(separator: ":")
        guard parts.count >= 2, let h = Int(parts[0]), let m = Int(parts[1]) else { return hhmm }
        let hour = h % 12 == 0 ? 12 : h % 12
        return String(format: "%d:%02d", hour, m)
    }
}

extension TideEntry {
    /// The next two tides, so the rectangular family can show the turn after
    /// this one — which is the one that decides whether there is time to walk
    /// out and back.
    var upcoming: [TideItem] {
        let now = minutesNow()
        let ahead = tides.filter { $0.minutesIntoDay >= now }
        return ahead.isEmpty ? Array(tides.prefix(2)) : Array(ahead.prefix(2))
    }

    /// Where the water is now, 0 at the day's low and 1 at its high.
    ///
    /// This is what makes the circular family worth having: a time alone does
    /// not say whether the tide is coming in or going out, and a ring that is
    /// nearly full plainly does.
    var levelNow: Double? {
        guard curve.count > 1 else { return nil }
        let feet = curve.map(\.feet)
        guard let lo = feet.min(), let hi = feet.max(), hi - lo > 0.01 else { return nil }
        let now = minutesNow()
        guard let nearest = curve.min(by: {
            abs($0.minutesIntoDay - now) < abs($1.minutesIntoDay - now)
        }) else { return nil }
        return min(max((nearest.feet - lo) / (hi - lo), 0), 1)
    }
}

@available(iOS 16.0, *)
struct TideAccessoryView: View {
    @Environment(\.widgetFamily) private var family
    let entry: TideEntry

    var body: some View {
        content.widgetURL(WidgetConstants.viewURL)
    }

    @ViewBuilder private var content: some View {
        if entry.status == .loggedOut {
            LockMessage(text: "Sign in")
        } else if entry.tides.isEmpty {
            LockMessage(text: "No station")
        } else {
            switch family {
            case .accessoryCircular:    circular
            case .accessoryRectangular: rectangular
            case .accessoryInline:      inline
            default:                    EmptyView()
            }
        }
    }

    /// Ring = how high the water is now. Centre = when it next turns.
    private var circular: some View {
        Gauge(value: entry.levelNow ?? 0) {
            Text("TIDE")
        } currentValueLabel: {
            VStack(spacing: -2) {
                Text(entry.next.map { $0.type.prefix(1).uppercased() } ?? "—")
                    .font(Lock.caption(7))
                Text(entry.next?.shortClock ?? "—")
                    .font(Lock.figure(13))
                    .minimumScaleFactor(0.5)
                    .lineLimit(1)
            }
        }
        .gaugeStyle(.accessoryCircularCapacity)
    }

    private var rectangular: some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 4) {
                Text("TIDES").font(Lock.caption(10))
                if let name = entry.stationName {
                    Text(name)
                        .font(Lock.caption(10))
                        .lineLimit(1)
                        .truncationMode(.tail)
                }
            }
            ForEach(entry.upcoming) { t in
                HStack(spacing: 5) {
                    Text(t.type.uppercased()).font(Lock.caption(9))
                    Text(t.clock).font(Lock.figure(12))
                    Spacer(minLength: 2)
                    Text(String(format: "%.1f ft", t.feet)).font(Lock.caption(10))
                }
                .lineLimit(1)
                .minimumScaleFactor(0.7)
            }
        }
    }

    private var inline: some View {
        Label {
            Text(entry.next.map { "\($0.type.capitalized) \($0.clock)" } ?? "No tides")
        } icon: {
            Image(systemName: "water.waves")
        }
    }
}
