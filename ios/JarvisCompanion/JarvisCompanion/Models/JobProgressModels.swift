import Foundation

/// Anything long-running (Core's `brain/progress.py`): moving downloads and
/// jobs that report themselves (Cleancut and the like).
struct JobProgress: Decodable, Equatable {
    var items: [JobProgressItem]
    var more: Int
}

struct JobProgressItem: Decodable, Equatable, Identifiable {
    let id: String
    let kind: String      // "download" or "job"
    let title: String
    let detail: String
    let fraction: Double? // nil while the job can't tell
    let etaS: Int?

    var symbol: String { kind == "download" ? "arrow.down.circle.fill" : "gearshape.2.fill" }

    /// "42%", plus "· 10 min left" when Core knows.
    var trailing: String {
        var parts: [String] = []
        if let fraction { parts.append("\(Int((fraction * 100).rounded(.down)))%") }
        if let etaS { parts.append(Self.left(etaS)) }
        return parts.joined(separator: " · ")
    }

    static func left(_ seconds: Int) -> String {
        if seconds < 60 { return "<1 min left" }
        if seconds < 3600 { return "\(seconds / 60) min left" }
        // A crawling torrent says "319 h 2 min": days read better past two of them.
        if seconds >= 48 * 3600 { return "\(Int((Double(seconds) / 86400).rounded())) days left" }
        let hours = seconds / 3600, minutes = (seconds % 3600) / 60
        return minutes == 0 ? "\(hours) h left" : "\(hours) h \(minutes) min left"
    }

    enum CodingKeys: String, CodingKey {
        case id, kind, title, detail, fraction
        case etaS = "eta_s"
    }
}
