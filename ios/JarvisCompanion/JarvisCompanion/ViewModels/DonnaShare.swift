import Foundation
import UIKit

/// What Nick shared with Donna from the share sheet ("Jarvis" there,
/// `JarvisShare`): screenshots and/or text of a conversation, waiting in the
/// app group's DonnaShare folder until Donna mode picks them up.
struct DonnaShareItem: Equatable {
    var images: [Data] = []
    var text = ""
    var isEmpty: Bool { images.isEmpty && text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
}

enum DonnaShareInbox {
    static let appGroup = "group.com.nickolaspearson.JarvisCompanion"
    static let url = URL(string: "jarvis://donna-share")!

    private static var folder: URL? {
        FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: appGroup)?
            .appendingPathComponent("DonnaShare", isDirectory: true)
    }

    /// Everything waiting (oldest share first), removed as it's read.
    static func take() -> DonnaShareItem? {
        guard let folder, let shares = try? FileManager.default.contentsOfDirectory(
            at: folder, includingPropertiesForKeys: nil) else { return nil }
        var item = DonnaShareItem()
        for share in shares.sorted(by: { $0.lastPathComponent < $1.lastPathComponent }) {
            let files = (try? FileManager.default.contentsOfDirectory(at: share, includingPropertiesForKeys: nil)) ?? []
            for file in files.sorted(by: { $0.lastPathComponent < $1.lastPathComponent }) {
                if file.pathExtension == "jpg", let data = try? Data(contentsOf: file) {
                    item.images.append(data)
                } else if file.lastPathComponent == "text.txt", let text = try? String(contentsOf: file, encoding: .utf8) {
                    item.text += (item.text.isEmpty ? "" : "\n\n") + text
                }
            }
            try? FileManager.default.removeItem(at: share)
        }
        item.images = Array(item.images.prefix(10))
        return item.isEmpty ? nil : item
    }

    static var hasWaiting: Bool {
        guard let folder else { return false }
        return !((try? FileManager.default.contentsOfDirectory(atPath: folder.path)) ?? []).isEmpty
    }

    /// A screenshot picked or pasted in the app: the same 1600 px JPEG the
    /// share sheet makes.
    static func jpeg(_ image: UIImage) -> Data? {
        let longest = max(image.size.width * image.scale, image.size.height * image.scale)
        let factor = min(1, 1600 / max(longest, 1))
        let size = CGSize(width: image.size.width * image.scale * factor, height: image.size.height * image.scale * factor)
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        let scaled = UIGraphicsImageRenderer(size: size, format: format).image { _ in
            image.draw(in: CGRect(origin: .zero, size: size))
        }
        return scaled.jpegData(compressionQuality: 0.75)
    }
}
