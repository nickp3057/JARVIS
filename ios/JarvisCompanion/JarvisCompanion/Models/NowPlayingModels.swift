import Foundation

/// What's playing (Core's `brain/now_playing.py`): Spotify on any device, Plex on the room TV.
struct NowPlaying: Decodable, Equatable {
    var items: [NowPlayingItem]
}

struct NowPlayingItem: Decodable, Equatable, Identifiable {
    let source: String  // "spotify" or "tv"
    let title: String
    let subtitle: String
    let art: String     // Spotify: an https URL; TV: a Plex path for /api/plex/poster
    let playing: Bool
    let device: String
    let progressMs: Int
    let durationMs: Int

    var id: String { source }
    var isTV: Bool { source == "tv" }
    var symbol: String { isTV ? "tv.fill" : "music.note" }

    enum CodingKeys: String, CodingKey {
        case source, title, subtitle, art, playing, device
        case progressMs = "progress_ms"
        case durationMs = "duration_ms"
    }

    /// Where it'd be `elapsed` seconds after the fetch, while playing.
    func progress(after elapsed: TimeInterval) -> Double {
        guard durationMs > 0 else { return 0 }
        let ms = Double(progressMs) + (playing ? elapsed * 1000 : 0)
        return min(1, max(0, ms / Double(durationMs)))
    }
}
