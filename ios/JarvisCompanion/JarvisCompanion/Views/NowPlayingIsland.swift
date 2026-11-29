import SwiftUI

/// The iPad's Dynamic Island-style player, in the empty middle of the Room
/// screen's top row (Nick, 2026-11-29: "little players, like the dynamic
/// island thing"). A black capsule with the art, the title and play/pause;
/// a second source (Spotify and a TV show at once) becomes a small circle
/// beside it, like the iPhone's split island; a tap opens the big player.
/// Films on the TV stay in `RoomIsland` (it also runs light sync), so the
/// TV only shows here for what that one doesn't (episodes).
struct NowPlayingIsland: View {
    @EnvironmentObject private var settings: AppSettings
    @ObservedObject var model: HubViewModel
    @Environment(\.scenePhase) private var scenePhase
    @State private var playing: NowPlaying?
    @State private var fetchedAt = Date()
    @State private var focus: String?   // which source the capsule shows
    @State private var expanded = false
    @State private var tick = 0
    /// Play/pause pressed: show the new state until Core reports it.
    @State private var expectPlaying: [String: Bool] = [:]

    static let height: CGFloat = 72

    private var items: [NowPlayingItem] {
        let filmShowing = model.lightSync.value?.film.map { !$0.title.isEmpty } ?? false
        return (playing?.items ?? []).filter { !($0.isTV && filmShowing) }
    }

    private var main: NowPlayingItem? { items.first { $0.source == focus } ?? items.first }
    private var other: NowPlayingItem? { items.first { $0.source != main?.source } }

    var body: some View {
        HStack(spacing: 8) {
            if let main {
                capsule(main)
                    .transition(.scale(scale: 0.9).combined(with: .opacity))
                if let other {
                    Button { withAnimation(.spring(duration: 0.35)) { focus = other.source } } label: {
                        ArtView(item: other, size: Self.height - 8)
                            .clipShape(Circle())
                            .frame(width: Self.height, height: Self.height)
                            .background(Color.black.opacity(0.85), in: Circle())
                            .overlay(Circle().strokeBorder(.white.opacity(0.08)))
                    }
                    .buttonStyle(CockpitButtonStyle())
                    .accessibilityLabel("Show \(other.title)")
                    .transition(.scale(scale: 0.6).combined(with: .opacity))
                }
            }
        }
        .frame(maxWidth: .infinity, minHeight: Self.height, maxHeight: Self.height)
        .animation(.spring(duration: 0.4), value: items.map(\.id))
        .sensoryFeedback(.impact(weight: .light), trigger: tick)
        .task(id: scenePhase) {
            guard scenePhase == .active else { return }
            while !Task.isCancelled {
                await refresh()
                try? await Task.sleep(for: .seconds(5))
            }
        }
    }

    private func isPlaying(_ item: NowPlayingItem) -> Bool { expectPlaying[item.source] ?? item.playing }

    private func capsule(_ item: NowPlayingItem) -> some View {
        HStack(spacing: 12) {
            ArtView(item: item, size: 50)
                .clipShape(RoundedRectangle(cornerRadius: 10))
            VStack(alignment: .leading, spacing: 1) {
                Text(item.title).font(.headline).lineLimit(1)
                Text(item.subtitle).font(.subheadline).foregroundStyle(.white.opacity(0.6)).lineLimit(1)
            }
            Spacer(minLength: 6)
            button(isPlaying(item) ? "pause.fill" : "play.fill", item, isPlaying(item) ? "pause" : "play", big: true)
        }
        .foregroundStyle(.white)
        .padding(.leading, 11).padding(.trailing, 8)
        .frame(maxWidth: .infinity, minHeight: Self.height, maxHeight: Self.height)
        .background(Color.black.opacity(0.85), in: .capsule)
        .overlay(Capsule().strokeBorder(.white.opacity(0.08)))
        .contentShape(Capsule())
        .onTapGesture { expanded = true }
        .popover(isPresented: $expanded, arrowEdge: .bottom) { player(item) }
        .accessibilityElement(children: .contain)
        .accessibilityHint("Opens the player")
    }

    /// The expanded island: big art, the time bar and the transport.
    private func player(_ item: NowPlayingItem) -> some View {
        VStack(spacing: 18) {
            ArtView(item: item, size: 220)
                .clipShape(RoundedRectangle(cornerRadius: 20))
            VStack(spacing: 4) {
                Text(item.title).font(.title2.weight(.semibold)).lineLimit(2).multilineTextAlignment(.center)
                Text(item.subtitle).font(.body).foregroundStyle(.secondary).lineLimit(1)
                if !item.device.isEmpty {
                    Label(item.device, systemImage: item.isTV ? "tv" : "hifispeaker")
                        .font(.caption).foregroundStyle(.tertiary)
                }
            }
            if item.durationMs > 0 {
                TimelineView(.periodic(from: .now, by: 1)) { context in
                    ProgressView(value: item.progress(after: context.date.timeIntervalSince(fetchedAt)))
                        .tint(JarvisTheme.cyan)
                }
            }
            HStack(spacing: 28) {
                button(item.isTV ? "backward.fill" : "backward.end.fill", item, "previous")
                button(isPlaying(item) ? "pause.fill" : "play.fill", item, isPlaying(item) ? "pause" : "play", big: true)
                button(item.isTV ? "forward.fill" : "forward.end.fill", item, "next")
            }
        }
        .padding(28)
        .frame(width: 340)
        .presentationCompactAdaptation(.popover)
    }

    private func button(_ symbol: String, _ item: NowPlayingItem, _ action: String, big: Bool = false) -> some View {
        Button {
            tick += 1
            if action == "play" || action == "pause" { expectPlaying[item.source] = action == "play" }
            Task { await send(item, action) }
        } label: {
            Image(systemName: symbol)
                .font(big ? .title2.weight(.semibold) : .title3.weight(.semibold))
                .frame(width: big ? 54 : 46, height: big ? 54 : 46)
                .background(.white.opacity(big ? 0.16 : 0.08), in: Circle())
        }
        .buttonStyle(CockpitButtonStyle())
        .accessibilityLabel(action.capitalized)
    }

    private func send(_ item: NowPlayingItem, _ action: String) async {
        do {
            try await JarvisAPIClient.make(from: settings).nowPlayingControl(source: item.source, action: action)
        } catch {
            expectPlaying[item.source] = nil
            model.actionError = "That didn't reach \(item.isTV ? "the TV" : "Spotify"): \(error.localizedDescription)"
        }
        try? await Task.sleep(for: .milliseconds(700))  // let Spotify catch up before re-reading
        await refresh()
    }

    private func refresh() async {
        guard let client = try? JarvisAPIClient.make(from: settings),
              let fresh = try? await client.nowPlaying() else { return }
        if fresh != playing {
            playing = fresh
            expectPlaying = [:]
        }
        fetchedAt = Date()
    }
}

/// Album art (Spotify's URL) or a Plex poster (through Core), a symbol until it loads.
private struct ArtView: View {
    @EnvironmentObject private var settings: AppSettings
    let item: NowPlayingItem
    let size: CGFloat
    @State private var poster: UIImage?

    var body: some View {
        ZStack {
            Color.white.opacity(0.08)
            if item.isTV {
                if let poster { Image(uiImage: poster).resizable().scaledToFill() } else { placeholder }
            } else if let url = URL(string: item.art), !item.art.isEmpty {
                AsyncImage(url: url) { image in image.resizable().scaledToFill() } placeholder: { placeholder }
            } else {
                placeholder
            }
        }
        .frame(width: size, height: size)
        .task(id: item.art) {
            guard item.isTV, !item.art.isEmpty else { return }
            if let data = try? await JarvisAPIClient.make(from: settings).plexPoster(path: item.art, width: 300) {
                poster = UIImage(data: data)
            }
        }
    }

    private var placeholder: some View {
        Image(systemName: item.symbol).font(.system(size: size * 0.4)).foregroundStyle(.white.opacity(0.5))
    }
}
