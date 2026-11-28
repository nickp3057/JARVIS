import ImageIO
import UIKit
import UniformTypeIdentifiers

/// "Jarvis" in the share sheet: screenshots of a text thread (or the text
/// itself) go to Donna for help with what to say back. Nothing is sent from
/// here: the items are saved to the app group's DonnaShare folder (screenshots
/// shrunk to 1600 px JPEGs) and the app opens on Donna with them attached, so
/// Face ID, the server route and the token all stay in the app.
final class ShareViewController: UIViewController {
    static let appGroup = "group.com.nickolaspearson.JarvisCompanion"
    static let openURL = URL(string: "jarvis://donna-share")!

    private let status = UILabel()

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        status.text = "Sending to Donna…"
        status.font = .preferredFont(forTextStyle: .headline)
        status.textAlignment = .center
        status.numberOfLines = 0
        status.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(status)
        NSLayoutConstraint.activate([
            status.centerXAnchor.constraint(equalTo: view.centerXAnchor),
            status.centerYAnchor.constraint(equalTo: view.centerYAnchor),
            status.leadingAnchor.constraint(greaterThanOrEqualTo: view.leadingAnchor, constant: 24),
        ])
        Task { await collect() }
    }

    private func collect() async {
        let providers = (extensionContext?.inputItems as? [NSExtensionItem] ?? []).flatMap { $0.attachments ?? [] }
        var images: [Data] = []
        var texts: [String] = []
        for provider in providers {
            if provider.hasItemConformingToTypeIdentifier(UTType.image.identifier) {
                if images.count < 10, let jpeg = await Self.loadImage(provider) { images.append(jpeg) }
            } else if provider.hasItemConformingToTypeIdentifier(UTType.plainText.identifier)
                        || provider.hasItemConformingToTypeIdentifier(UTType.text.identifier) {
                if let text = await Self.loadText(provider), !text.isEmpty { texts.append(text) }
            }
        }
        guard !images.isEmpty || !texts.isEmpty else {
            return finish("Nothing Donna can read here. Share screenshots or text.")
        }
        guard let root = FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: Self.appGroup) else {
            return finish("Couldn't reach the Jarvis app.")
        }
        let folder = root.appendingPathComponent("DonnaShare", isDirectory: true)
            .appendingPathComponent("\(Int(Date().timeIntervalSince1970 * 1000))", isDirectory: true)
        do {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            for (index, data) in images.enumerated() {
                try data.write(to: folder.appendingPathComponent(String(format: "%02d.jpg", index)))
            }
            if !texts.isEmpty {
                try texts.joined(separator: "\n\n").write(to: folder.appendingPathComponent("text.txt"),
                                                          atomically: true, encoding: .utf8)
            }
        } catch {
            return finish("Couldn't save that for Donna.")
        }
        if openApp() {
            extensionContext?.completeRequest(returningItems: nil)
        } else {
            finish("Saved. Open Jarvis and Donna will have it.")
        }
    }

    private func finish(_ message: String) {
        status.text = message
        Task {
            try? await Task.sleep(for: .seconds(1.6))
            extensionContext?.completeRequest(returningItems: nil)
        }
    }

    /// Share extensions can't call UIApplication.open directly; the app
    /// object is in the responder chain, so call it from there.
    private func openApp() -> Bool {
        typealias Open = @convention(c) (NSObject, Selector, URL, NSDictionary, Any?) -> Void
        let selector = NSSelectorFromString("openURL:options:completionHandler:")
        var responder: UIResponder? = self
        while let current = responder {
            if current.isKind(of: NSClassFromString("UIApplication") ?? NSNull.self),
               current.responds(to: selector) {
                let open = unsafeBitCast(current.method(for: selector), to: Open.self)
                open(current, selector, Self.openURL, NSDictionary(), nil)
                return true
            }
            responder = current.next
        }
        return false
    }

    // MARK: - Loading

    private static func loadImage(_ provider: NSItemProvider) async -> Data? {
        await withCheckedContinuation { done in
            provider.loadFileRepresentation(forTypeIdentifier: UTType.image.identifier) { url, _ in
                if let url, let data = shrink(CGImageSourceCreateWithURL(url as CFURL, nil)) {
                    return done.resume(returning: data)
                }
                // Some apps (a fresh screenshot's editor) hand over data or a UIImage instead.
                provider.loadItem(forTypeIdentifier: UTType.image.identifier) { item, _ in
                    switch item {
                    case let data as Data:
                        done.resume(returning: shrink(CGImageSourceCreateWithData(data as CFData, nil)))
                    case let image as UIImage:
                        done.resume(returning: image.pngData().flatMap { shrink(CGImageSourceCreateWithData($0 as CFData, nil)) })
                    case let url as URL:
                        done.resume(returning: shrink(CGImageSourceCreateWithURL(url as CFURL, nil)))
                    default:
                        done.resume(returning: nil)
                    }
                }
            }
        }
    }

    /// At most 1600 px on the long side, JPEG: plenty for reading text bubbles,
    /// small enough for the extension's memory limit and the upload.
    private static func shrink(_ source: CGImageSource?) -> Data? {
        guard let source else { return nil }
        let options: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: 1600,
        ]
        guard let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary) else { return nil }
        return UIImage(cgImage: image).jpegData(compressionQuality: 0.75)
    }

    private static func loadText(_ provider: NSItemProvider) async -> String? {
        await withCheckedContinuation { done in
            let type = provider.hasItemConformingToTypeIdentifier(UTType.plainText.identifier)
                ? UTType.plainText.identifier : UTType.text.identifier
            provider.loadItem(forTypeIdentifier: type) { item, _ in
                switch item {
                case let text as String: done.resume(returning: text)
                case let data as Data: done.resume(returning: String(data: data, encoding: .utf8))
                case let url as URL: done.resume(returning: try? String(contentsOf: url, encoding: .utf8))
                default: done.resume(returning: nil)
                }
            }
        }
    }
}
