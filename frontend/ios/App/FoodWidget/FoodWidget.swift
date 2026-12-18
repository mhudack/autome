import SwiftUI
import WidgetKit

// MARK: - Timeline provider

struct FoodProvider: TimelineProvider {
    func placeholder(in context: Context) -> FoodEntry { .sample }

    func getSnapshot(in context: Context, completion: @escaping (FoodEntry) -> Void) {
        if context.isPreview {
            completion(.sample)
            return
        }
        Task { completion(await FoodWidgetAPI.load()) }
    }

    func getTimeline(in context: Context, completion: @escaping (Timeline<FoodEntry>) -> Void) {
        Task {
            let entry = await FoodWidgetAPI.load()
            let next = Calendar.current.date(
                byAdding: .minute, value: WidgetConstants.refreshMinutes, to: Date()
            ) ?? Date().addingTimeInterval(1800)
            completion(Timeline(entries: [entry], policy: .after(next)))
        }
    }
}

// MARK: - Theme
//
// The web app's contract is THEME.md: monospace, monochrome, flat, and
// "chrome is monochrome — colour means something or it isn't there". These
// widgets follow it, which is why the ring, the macro fills and the "+" are
// ink rather than the blue/orange/violet they used to be. What keeps colour:
// calories over budget, protein against its floor, the Oura score bands, and
// the direction of an overnight change.
//
// The face is SF Mono, not Geist Mono. @fontsource ships woff2 only and UIFont
// won't load it, so bundling the real face into the extension would mean
// converting and adding it to the target — SF Mono is the system's monospace
// and lands in the same place for a handful of figures.

enum Theme {
    /// Ink and its muted step. `Color.primary` already inverts with the system
    /// appearance, so this needs no light/dark branching.
    static let ink = Color.primary
    static let ink2 = Color.secondary
    /// The faint track behind a fill, so an empty ring reads as an empty slot
    /// rather than as nothing there.
    static let track = Color.primary.opacity(0.12)

    // panelKit's GOOD / OK / BAD, kept numerically identical so a threshold
    // reads as the same colour on the phone and on the web.
    static let good = Color(red: 0x3A / 255.0, green: 0x91 / 255.0, blue: 0x6E / 255.0)  // #3A916E
    static let ok = Color(red: 0xC8 / 255.0, green: 0x8A / 255.0, blue: 0x2E / 255.0)    // #C88A2E
    static let bad = Color(red: 0xCC / 255.0, green: 0x52 / 255.0, blue: 0x43 / 255.0)   // #CC5243

    /// Oura's own score bands, coloured by what Oura calls them: Optimal,
    /// Good, Pay attention.
    ///
    /// The middle band is GOOD — the ordinary state of a healthy week — and
    /// amber made a 79 read as a warning the data never gave. It carries no
    /// colour now, which is the theme's rule applied rather than bent: green
    /// when a score is genuinely optimal, red when it genuinely wants
    /// attention, ink for the ordinary case in between.
    static func band(_ score: Int?) -> Color {
        guard let score = score else { return ink2 }
        if score >= 85 { return good }
        if score >= 70 { return ink }
        return bad
    }

    static func label(_ size: CGFloat = 9) -> Font {
        .system(size: size, weight: .semibold, design: .monospaced)
    }

    static func figure(_ size: CGFloat) -> Font {
        .system(size: size, weight: .bold, design: .monospaced)
    }
}

/// The uppercase, wide-tracked micro-label that sits above every figure in the
/// app. 1.2pt at 9pt is the `tracking-[0.14em]` the web uses.
struct MicroLabel: View {
    let text: String
    var size: CGFloat = 9

    var body: some View {
        Text(text.uppercased())
            .font(Theme.label(size))
            .tracking(1.2)
            .foregroundColor(Theme.ink2)
            .lineLimit(1)
            .minimumScaleFactor(0.7)
    }
}

// MARK: - Pieces

/// The web's calorie meter, drawn the same way here.
///
/// It was a ring. The ring said one number — what was left — and had nowhere
/// to put the burn, so the widget and the app disagreed about what the day
/// looked like. This is the same three-band track the dashboard and the food
/// log draw, on the same scale, so a glance at the home screen and a glance
/// at the app agree.
///
///     0 ─────────── goal ─────────── burn ───────────>
///         under         over goal        over burn
private struct CalorieMeter: View {
    let entry: FoodEntry
    var height: CGFloat = 10

    private var ceiling: Double {
        max(entry.calorieGoal, entry.burn ?? 0, entry.caloriesConsumed, 1)
    }
    private func at(_ n: Double) -> Double { min(max(n / ceiling, 0), 1) }

    /// Normally the goal is the lower line — it is the burn minus a deficit —
    /// but a fixed goal on a quiet day lands above the burn, and assuming
    /// otherwise made the bands overlap and count the same calories twice.
    private var lo: Double { entry.burn.map { min(entry.calorieGoal, $0) } ?? entry.calorieGoal }
    private var hi: Double { entry.burn.map { max(entry.calorieGoal, $0) } ?? entry.calorieGoal }

    var body: some View {
        GeometryReader { geo in
            let w = geo.size.width
            let first = min(entry.caloriesConsumed, lo)
            let middle = max(min(entry.caloriesConsumed, hi) - lo, 0)
            let last = max(entry.caloriesConsumed - hi, 0)

            ZStack(alignment: .leading) {
                Capsule().fill(Theme.track)
                HStack(spacing: 0) {
                    Rectangle().fill(Theme.good).frame(width: at(first) * w)
                    Rectangle().fill(Theme.ok).frame(width: at(middle) * w)
                    Rectangle().fill(Theme.bad).frame(width: at(last) * w)
                    Spacer(minLength: 0)
                }
                .clipShape(Capsule())

                // The burn, only when it falls INSIDE the track. Burn is
                // usually the largest of the three, so it is usually the
                // ceiling — and a mark at the ceiling draws a border rather
                // than a threshold.
                if let burn = entry.burn, at(burn) < 0.995 {
                    Rectangle()
                        .fill(Theme.ink2.opacity(0.6))
                        .frame(width: 1, height: height)
                        .offset(x: at(burn) * w)
                }

                // The goal: standing proud of the track and solid, so it reads
                // as a line rather than a seam even on the green band. The one
                // coloured mark, which is what identifies it without a label.
                Capsule()
                    .fill(Theme.good)
                    .frame(width: 3, height: height + 6)
                    .offset(x: at(entry.calorieGoal) * w - 1.5)
            }
        }
        .frame(height: height)
    }
}

/// "2,569 / 2,418 (3,118)" and the remainder — the app's header, verbatim.
///
/// Two type treatments and no more: the figure that moves during the day, and
/// the frame it is read against.
private struct CalorieHeader: View {
    let entry: FoodEntry
    var figure: CGFloat = 20
    var frameSize: CGFloat = 11
    /// The remainder is dropped on the small family, where the line has to
    /// carry three figures across 130pt and something has to give.
    var showStanding: Bool = true

    private var standing: String {
        if let burn = entry.burn, entry.caloriesConsumed > burn {
            return "\(intString(entry.caloriesConsumed - burn)) over burn"
        }
        if entry.caloriesConsumed > entry.calorieGoal {
            return "\(intString(entry.caloriesConsumed - entry.calorieGoal)) over goal"
        }
        return "\(intString(entry.calorieGoal - entry.caloriesConsumed)) to goal"
    }

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: 0) {
                Text(intString(entry.caloriesConsumed))
                    .font(Theme.figure(figure))
                    .foregroundColor(Theme.ink)
                Text(" / \(intString(entry.calorieGoal))"
                     + (entry.burn.map { " (\(intString($0)))" } ?? ""))
                    .font(Theme.label(frameSize))
                    .foregroundColor(Theme.ink2)
            }
            .lineLimit(1)
            .minimumScaleFactor(0.6)

            if showStanding {
                Spacer(minLength: 4)
                Text(standing)
                    .font(Theme.label(frameSize))
                    .foregroundColor(Theme.ink2)
                    .lineLimit(1)
                    .minimumScaleFactor(0.7)
            }
        }
    }
}

/// Protein, carbs, fat and fiber, matching MacroBars.tsx.
///
/// Each bar is its own series, so they separate by SHADE rather than hue —
/// THEME.md: colour means something or it isn't there, and "which macro" is
/// what the label is for. Protein used to be green above its floor and red
/// under it here; the app stopped doing that and this now agrees.
private struct MacroCell: View {
    let label: String
    let macro: MacroProgress
    let fill: Color

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 3) {
                Text(label)
                    .font(Theme.label(10))
                    .foregroundColor(Theme.ink2)
                Spacer(minLength: 2)
                Text(macro.goal > 0
                     ? "\(intString(macro.consumed))/\(intString(macro.goal))g"
                     : "\(intString(macro.consumed))g")
                    .font(Theme.label(10))
                    .foregroundColor(Theme.ink)
            }
            .lineLimit(1)
            .minimumScaleFactor(0.7)
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(Theme.track)
                    Capsule().fill(fill)
                        .frame(width: max(2, geo.size.width * macro.fraction))
                }
            }
            .frame(height: 5)
        }
    }
}

private struct MacroGrid: View {
    let entry: FoodEntry
    /// Four across on the medium family, two-by-two on the small one — the
    /// same break the web makes at `sm`, for the same reason: "202 / 275g" is
    /// about 55pt of column and four of them do not fit a phone's width.
    var columns: Int = 4

    private var cells: [(String, MacroProgress, Color)] {
        [("Protein", entry.protein, Theme.ink),
         ("Carbs",   entry.carbs,   Theme.ink.opacity(0.6)),
         ("Fat",     entry.fat,     Theme.ink.opacity(0.3)),
         ("Fiber",   entry.fiber,   Theme.ink.opacity(0.45))]
    }

    var body: some View {
        let rows = cells.chunked(into: columns)
        VStack(spacing: 0) {
            ForEach(Array(rows.enumerated()), id: \.offset) { i, row in
                if i > 0 { Spacer(minLength: 7) }
                HStack(spacing: 10) {
                    ForEach(Array(row.enumerated()), id: \.offset) { _, cell in
                        MacroCell(label: cell.0, macro: cell.1, fill: cell.2)
                            .frame(maxWidth: .infinity)
                    }
                }
            }
        }
    }
}

private extension Array {
    func chunked(into size: Int) -> [[Element]] {
        guard size > 0 else { return [self] }
        return stride(from: 0, to: count, by: size).map {
            Array(self[$0..<Swift.min($0 + size, count)])
        }
    }
}

/// Primary action: the ink pill inversion the web uses for every primary
/// control — ink fill, background-coloured glyph.
private struct AddButton: View {
    var body: some View {
        Image(systemName: "plus")
            .font(.system(size: 13, weight: .bold))
            .foregroundColor(Color(.systemBackground))
            .frame(width: 26, height: 26)
            .background(Circle().fill(Theme.ink))
    }
}

// MARK: - Family layouts

// Both families put their slack BETWEEN the rows, not after them.
//
// They each ended with `Spacer(minLength: 0)`, which is greedy: it took every
// spare point for itself and pinned the content to the top, so the widget
// used about half its height and looked cramped in the half it did use. The
// spacers now sit between the sections, which is where the room was wanted.

private struct SmallView: View {
    let entry: FoodEntry
    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .top) {
                CalorieHeader(entry: entry, figure: 22, frameSize: 11,
                              showStanding: false)
                Spacer(minLength: 4)
                AddButton().scaleEffect(0.8)
            }
            Spacer(minLength: 8)
            CalorieMeter(entry: entry, height: 12)
            Spacer(minLength: 8)
            MacroGrid(entry: entry, columns: 2)
        }
        // Whole small widget taps through to the add-food modal.
        .widgetURL(WidgetConstants.addURL)
    }
}

private struct MediumView: View {
    let entry: FoodEntry
    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .firstTextBaseline) {
                CalorieHeader(entry: entry, figure: 26, frameSize: 12)
                // Distinct "+" tap target → add-food modal.
                Link(destination: WidgetConstants.addURL) { AddButton() }
                    .padding(.leading, 2)
            }
            Spacer(minLength: 10)
            CalorieMeter(entry: entry, height: 14)
            Spacer(minLength: 10)
            // Two across, not four. Four columns of "111/275g" is about 75pt
            // each on a medium widget and the carbs cell truncated to
            // "111/27…" on the actual phone. It is also what the web does at
            // this width — `grid-cols-2 sm:grid-cols-4` — so the two agree.
            MacroGrid(entry: entry, columns: 2)
        }
        // Tapping the body (not the +) opens the food log.
        .widgetURL(WidgetConstants.viewURL)
    }
}

/// Direction 4A Biometric Contour mark, drawn on the canonical 24×24 viewBox
/// with pure cubic Bézier curves so it renders identically to AutomeMark.tsx.
struct AutomeMarkShape: Shape {
    func path(in rect: CGRect) -> Path {
        let s = min(rect.width, rect.height) / 24.0
        let ox = rect.midX - 12.0 * s
        let oy = rect.midY - 12.0 * s
        func pt(_ x: CGFloat, _ y: CGFloat) -> CGPoint {
            CGPoint(x: ox + x * s, y: oy + y * s)
        }

        var p = Path()
        // Outer contour: M 2.8 12.2 A 9.2 9.2 0 1 1 13.1 21.14
        p.move(to: pt(2.80, 12.20))
        p.addCurve(to: pt(11.50, 2.81), control1: pt(2.69, 7.24), control2: pt(6.54, 3.08))
        p.addCurve(to: pt(21.17, 11.20), control1: pt(16.46, 2.54), control2: pt(20.73, 6.25))
        p.addCurve(to: pt(13.10, 21.14), control1: pt(21.60, 16.14), control2: pt(18.03, 20.54))

        // Middle contour
        p.move(to: pt(4.10, 16.70))
        p.addCurve(to: pt(5.40, 12.00), control1: pt(5.30, 15.30), control2: pt(5.40, 13.60))
        p.addCurve(to: pt(10.29, 5.62), control1: pt(5.40, 9.01), control2: pt(7.41, 6.40))
        p.addCurve(to: pt(17.72, 8.70), control1: pt(13.18, 4.85), control2: pt(16.22, 6.11))
        p.addCurve(to: pt(16.66, 16.66), control1: pt(19.21, 11.29), control2: pt(18.78, 14.55))
        p.addCurve(to: pt(10.50, 21.04), control1: pt(15.20, 18.12), control2: pt(12.30, 18.30))

        // Inner contour
        p.move(to: pt(6.10, 19.04))
        p.addCurve(to: pt(8.10, 12.00), control1: pt(7.70, 17.20), control2: pt(8.10, 15.00))
        p.addCurve(to: pt(10.99, 8.23), control1: pt(8.10, 10.23), control2: pt(9.29, 8.69))
        p.addCurve(to: pt(15.38, 10.05), control1: pt(12.70, 7.78), control2: pt(14.49, 8.52))
        p.addCurve(to: pt(14.76, 14.76), control1: pt(16.26, 11.58), control2: pt(16.01, 13.51))
        p.addCurve(to: pt(8.10, 20.30), control1: pt(13.30, 16.22), control2: pt(9.90, 16.50))
        return p
    }
}

struct AutomeMarkView: View {
    var size: CGFloat = 22
    var lineWidth: CGFloat = 1.65

    var body: some View {
        AutomeMarkShape()
            .stroke(style: StrokeStyle(lineWidth: lineWidth, lineCap: .round, lineJoin: .round))
            .frame(width: size, height: size)
    }
}

/// Empty and error states. The mark stands in for the pictogram the theme
/// would otherwise have removed — it's Autome's Direction 4A contour, in ink.
private struct MessageView: View {
    let title: String
    let subtitle: String
    var body: some View {
        VStack(spacing: 7) {
            AutomeMarkView(size: 22, lineWidth: 1.5)
                .foregroundColor(Theme.ink)
            MicroLabel(text: title, size: 10)
            Text(subtitle)
                .font(Theme.label(10))
                .foregroundColor(Theme.ink2)
                .multilineTextAlignment(.center)
        }
        .padding(.horizontal, 8)
        .widgetURL(WidgetConstants.viewURL)
    }
}

// MARK: - Root view

struct FoodWidgetView: View {
    @Environment(\.widgetFamily) private var family
    let entry: FoodEntry

    var body: some View {
        // The lock screen is its own idiom, not a smaller home screen — see
        // AccessoryWidgets.swift.
        if #available(iOS 16.0, *), family.isAccessory {
            FoodAccessoryView(entry: entry).accessoryContainer()
        } else {
            content.widgetBackground()
        }
    }

    @ViewBuilder private var content: some View {
        switch entry.status {
        case .loggedOut:
            MessageView(title: "Autome", subtitle: "Open the app to sign in")
        case .error:
            MessageView(title: "Food Log", subtitle: "Tap to open")
        case .ok:
            switch family {
            case .systemSmall: SmallView(entry: entry)
            default: MediumView(entry: entry)
            }
        }
    }
}

// MARK: - Widget definition

struct FoodWidget: Widget {
    let kind = "FoodWidget"
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: kind, provider: FoodProvider()) { entry in
            FoodWidgetView(entry: entry)
        }
        .configurationDisplayName("Food Log")
        .description("Calories and macros to goal, with a quick add button.")
        .supportedFamilies(supportedWidgetFamilies)
    }
}

@main
struct FoodWidgetBundle: WidgetBundle {
    var body: some Widget {
        FoodWidget()
        RecoveryWidget()
        // Tides: off for everyone (Oct 2026). The widget still builds — the
        // web keeps tides for the operator only — but it's no longer offered
        // in the widget gallery. Put it back here to bring it back.
        // TideWidget()
    }
}

// MARK: - Helpers

func intString(_ value: Double) -> String {
    let n = NSNumber(value: Int(value.rounded()))
    let f = NumberFormatter()
    f.numberStyle = .decimal
    f.maximumFractionDigits = 0
    return f.string(from: n) ?? "\(Int(value.rounded()))"
}

extension View {
    /// The home-screen background, for every widget in this bundle.
    ///
    /// A material, not an opaque `systemBackground`. Opaque was the visible
    /// mistake: on a black wallpaper in light mode the Food widget was a stark
    /// white slab shouting next to Weather and Tides, which both sit in the
    /// wallpaper rather than on top of it. `.fill.tertiary` picks up whatever
    /// is behind it, which is what makes a widget look like it belongs to the
    /// home screen instead of to the app.
    ///
    /// iOS 17 requires `containerBackground`; earlier versions paint their
    /// own. Deployment target is 15.
    @ViewBuilder func widgetBackground() -> some View {
        if #available(iOS 17.0, *) {
            self.containerBackground(.fill.tertiary, for: .widget)
        } else {
            self.padding(12).background(Color(.systemBackground))
        }
    }
}

// =============================================================================
// MARK: - Recovery widget (Oura: sleep, readiness, RHR, HRV)
// =============================================================================

/// A labelled 0–100 score ring (sleep / readiness), coloured by Oura's bands.
private struct ScoreRing: View {
    let label: String
    let score: Int?
    var lineWidth: CGFloat = 8

    var body: some View {
        let color = Theme.band(score)
        ZStack {
            Circle().stroke(Theme.track, lineWidth: lineWidth)
            Circle()
                .trim(from: 0, to: CGFloat(score ?? 0) / 100)
                .stroke(color, style: StrokeStyle(lineWidth: lineWidth, lineCap: .round))
                .rotationEffect(.degrees(-90))
                .animation(.easeOut, value: score)
            VStack(spacing: 1) {
                Text(score.map(String.init) ?? "—")
                    .font(Theme.figure(19))
                    .foregroundColor(Theme.ink)
                    .minimumScaleFactor(0.6)
                    .lineLimit(1)
                MicroLabel(text: label, size: 8)
            }
            .padding(.horizontal, lineWidth)
        }
    }
}

/// A stat tile (RHR / HRV): micro label, big ink figure, and the overnight
/// change signed in text. The unit is dropped — the label implies it — and the
/// symbol is gone, since a label says what a pictogram gestures at.
private struct StatTile: View {
    let label: String
    let value: Int?
    let delta: Int?
    let lowerIsBetter: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            MicroLabel(text: label)
            HStack(alignment: .firstTextBaseline, spacing: 5) {
                Text(value.map(String.init) ?? "—")
                    .font(Theme.figure(22))
                    .foregroundColor(Theme.ink)
                if let d = delta, d != 0, value != nil {
                    // Direction is the meaning, so it keeps its colour: a lower
                    // resting heart rate is good, a higher HRV is good.
                    let isGood = lowerIsBetter ? d < 0 : d > 0
                    Text("\(d > 0 ? "+" : "−")\(abs(d))")
                        .font(Theme.label(11))
                        .foregroundColor(isGood ? Theme.good : Theme.bad)
                }
            }
        }
    }
}

private struct RecoveryMessageView: View {
    let title: String
    let subtitle: String
    var body: some View {
        VStack(spacing: 7) {
            AutomeMarkView(size: 22, lineWidth: 1.5)
                .foregroundColor(Theme.ink)
            MicroLabel(text: title, size: 10)
            Text(subtitle)
                .font(Theme.label(10))
                .foregroundColor(Theme.ink2)
                .multilineTextAlignment(.center)
        }
        .padding(.horizontal, 8)
    }
}

private struct RecoverySmallView: View {
    let entry: RecoveryEntry
    var body: some View {
        VStack(spacing: 9) {
            HStack(spacing: 10) {
                ScoreRing(label: "Sleep", score: entry.sleepScore).frame(maxWidth: .infinity)
                ScoreRing(label: "Ready", score: entry.readinessScore).frame(maxWidth: .infinity)
            }
            HStack(alignment: .top) {
                miniStat(label: "RHR", value: entry.rhr)
                Spacer(minLength: 6)
                miniStat(label: "HRV", value: entry.hrv)
            }
        }
    }

    private func miniStat(label: String, value: Int?) -> some View {
        VStack(alignment: .leading, spacing: 1) {
            MicroLabel(text: label, size: 8)
            Text(value.map(String.init) ?? "—")
                .font(Theme.figure(14))
                .foregroundColor(Theme.ink)
        }
    }
}

private struct RecoveryMediumView: View {
    let entry: RecoveryEntry
    var body: some View {
        HStack(spacing: 18) {
            HStack(spacing: 12) {
                ScoreRing(label: "Sleep", score: entry.sleepScore, lineWidth: 9).frame(width: 76, height: 76)
                ScoreRing(label: "Ready", score: entry.readinessScore, lineWidth: 9).frame(width: 76, height: 76)
            }
            VStack(alignment: .leading, spacing: 12) {
                StatTile(label: "Resting HR", value: entry.rhr,
                         delta: entry.rhrDelta, lowerIsBetter: true)
                StatTile(label: "HRV", value: entry.hrv,
                         delta: entry.hrvDelta, lowerIsBetter: false)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}

struct RecoveryWidgetView: View {
    @Environment(\.widgetFamily) private var family
    let entry: RecoveryEntry

    var body: some View {
        if #available(iOS 16.0, *), family.isAccessory {
            RecoveryAccessoryView(entry: entry).accessoryContainer()
        } else {
            content
                .widgetURL(WidgetConstants.ouraURL)
                .widgetBackground()
        }
    }

    @ViewBuilder private var content: some View {
        switch entry.status {
        case .loggedOut:
            RecoveryMessageView(title: "Autome", subtitle: "Open the app to sign in")
        case .error:
            RecoveryMessageView(title: "Recovery", subtitle: "Tap to open")
        case .ok:
            switch family {
            case .systemSmall: RecoverySmallView(entry: entry)
            default: RecoveryMediumView(entry: entry)
            }
        }
    }
}

struct RecoveryProvider: TimelineProvider {
    func placeholder(in context: Context) -> RecoveryEntry { .sample }

    func getSnapshot(in context: Context, completion: @escaping (RecoveryEntry) -> Void) {
        if context.isPreview {
            completion(.sample)
            return
        }
        Task { completion(await RecoveryWidgetAPI.load()) }
    }

    func getTimeline(in context: Context, completion: @escaping (Timeline<RecoveryEntry>) -> Void) {
        Task {
            let entry = await RecoveryWidgetAPI.load()
            let next = Calendar.current.date(
                byAdding: .minute, value: WidgetConstants.recoveryRefreshMinutes, to: Date()
            ) ?? Date().addingTimeInterval(Double(WidgetConstants.recoveryRefreshMinutes) * 60)
            completion(Timeline(entries: [entry], policy: .after(next)))
        }
    }
}

struct RecoveryWidget: Widget {
    let kind = "RecoveryWidget"
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: kind, provider: RecoveryProvider()) { entry in
            RecoveryWidgetView(entry: entry)
        }
        .configurationDisplayName("Recovery")
        .description("Sleep & readiness scores with resting heart rate and HRV.")
        .supportedFamilies(supportedWidgetFamilies)
    }
}
