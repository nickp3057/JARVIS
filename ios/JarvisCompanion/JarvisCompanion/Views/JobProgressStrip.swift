import SwiftUI

/// Progress bars on the iPad's Room screen for anything running (Nick,
/// 2026-11-29): downloads moving in qBittorrent and jobs that report to
/// Core (`GET /api/progress`). Sits under the island players in the same
/// black style, only while something's running; at most two bars so the
/// panel never scrolls ("+ N more" for the rest).
struct JobProgressStrip: View {
    @EnvironmentObject private var settings: AppSettings
    @Environment(\.scenePhase) private var scenePhase
    @State private var progress: JobProgress?

    static let visible = 2

    private var items: [JobProgressItem] { Array((progress?.items ?? []).prefix(Self.visible)) }
    private var hidden: Int { max(0, (progress?.items.count ?? 0) - Self.visible) + (progress?.more ?? 0) }

    var body: some View {
        VStack(spacing: 10) {
            ForEach(items) { row($0) }
            if hidden > 0 {
                Text("+ \(hidden) more").font(.caption).foregroundStyle(.white.opacity(0.5))
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .padding(.horizontal, 16).padding(.vertical, items.isEmpty ? 0 : 12)
        .background(Color.black.opacity(items.isEmpty ? 0 : 0.85), in: .rect(cornerRadius: 22))
        .overlay(RoundedRectangle(cornerRadius: 22).strokeBorder(.white.opacity(items.isEmpty ? 0 : 0.08)))
        .padding(.top, items.isEmpty ? 0 : 10)
        .animation(.spring(duration: 0.4), value: items.map(\.id))
        .task(id: scenePhase) {
            guard scenePhase == .active else { return }
            while !Task.isCancelled {
                await refresh()
                try? await Task.sleep(for: .seconds(5))
            }
        }
    }

    private func row(_ item: JobProgressItem) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                Image(systemName: item.symbol).foregroundStyle(JarvisTheme.cyan)
                Text(item.title).font(.subheadline.weight(.semibold)).lineLimit(1)
                Spacer(minLength: 6)
                Text(item.trailing).font(.caption).monospacedDigit().foregroundStyle(.white.opacity(0.6))
            }
            // No number yet: an empty track, not a spinner (no pulsing on the panel).
            ProgressView(value: item.fraction ?? 0).tint(JarvisTheme.cyan)
        }
        .foregroundStyle(.white)
        .transition(.opacity)
        .accessibilityElement(children: .combine)
        .accessibilityLabel("\(item.title), \(item.trailing.isEmpty ? "running" : item.trailing)")
    }

    private func refresh() async {
        guard let client = try? JarvisAPIClient.make(from: settings),
              let fresh = try? await client.jobProgress() else { return }
        if fresh != progress { progress = fresh }
    }
}
