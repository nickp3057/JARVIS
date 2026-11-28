import PhotosUI
import SwiftUI
import UIKit

/// Donna mode's colours: a soft, warm rose. Calm on purpose, nothing pulses.
enum DonnaTheme {
    private static func adaptive(_ light: UInt32, _ dark: UInt32) -> Color {
        Color(UIColor { $0.userInterfaceStyle == .dark ? UIColor(hex: dark) : UIColor(hex: light) })
    }
    static let backgroundTop = adaptive(0xFDF1F4, 0x2A141F)
    static let backgroundBottom = adaptive(0xF6DCE4, 0x1A0C13)
    static let rose = adaptive(0xC9506F, 0xF08AA6)
    static let bubble = adaptive(0xD9637F, 0x8E3653)
    static let card = adaptive(0xFFFFFF, 0x3A1D2B)
    static let border = adaptive(0xEBC3CF, 0x553040)
}

private extension UIColor {
    convenience init(hex: UInt32) {
        self.init(red: CGFloat((hex >> 16) & 0xFF) / 255, green: CGFloat((hex >> 8) & 0xFF) / 255,
                  blue: CGFloat(hex & 0xFF) / 255, alpha: 1)
    }
}

/// The whole of Donna mode: covers the app (tab bar included) until he leaves.
struct DonnaView: View {
    @EnvironmentObject private var settings: AppSettings
    @StateObject private var model: DonnaModel
    @ObservedObject private var presenter = DonnaPresenter.shared
    @FocusState private var composing: Bool
    @State private var unwound = false
    @State private var showingMemory = false
    @State private var showingImport = false
    @State private var ending = false
    @State private var pickingScreenshots = false
    @State private var picked: [PhotosPickerItem] = []
    /// Rebuilt whenever the box empties, so a long draft's height collapses
    /// and the keyboard can't commit a half-finished word back into it.
    @State private var composerID = UUID()
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.scenePhase) private var scenePhase

    init(settings: AppSettings) {
        _model = StateObject(wrappedValue: DonnaModel(settings: settings))
    }

    var body: some View {
        VStack(spacing: 0) {
            header
            transcript
            composer
        }
        .background {
            LinearGradient(colors: [DonnaTheme.backgroundTop, DonnaTheme.backgroundBottom],
                           startPoint: .top, endPoint: .bottom)
                .ignoresSafeArea()
        }
        .tint(DonnaTheme.rose)
        .task {
            // Unwind straight away; the load can take seconds (Core writes an
            // idle session's note first) and the rings used to sit until it returned.
            withAnimation(reduceMotion ? nil : .spring(duration: 1.1, bounce: 0.15)) { unwound = true }
            await model.load()
            model.pickUpShare()
        }
        .onChange(of: scenePhase) { _, phase in
            if phase == .active { Task { await model.refresh() } }
        }
        .onChange(of: presenter.shareArrived) { model.pickUpShare() }
        .photosPicker(isPresented: $pickingScreenshots, selection: $picked, maxSelectionCount: 10, matching: .screenshots)
        .onChange(of: picked) { _, items in
            guard !items.isEmpty else { return }
            picked = []
            Task {
                var images: [Data] = []
                for item in items {
                    if let data = try? await item.loadTransferable(type: Data.self), let image = UIImage(data: data),
                       let jpeg = DonnaShareInbox.jpeg(image) { images.append(jpeg) }
                }
                model.attach(images: images)
            }
        }
        .sheet(isPresented: $showingMemory) { DonnaMemoryView(model: model) }
        .sheet(isPresented: $showingImport) { DonnaImportView(model: model) }
    }

    // MARK: Header: the orb's rings unwind into one quiet line.

    private var header: some View {
        VStack(spacing: 10) {
            HStack {
                Button { leave() } label: {
                    Image(systemName: "chevron.down").font(.body.weight(.semibold))
                        .frame(width: 44, height: 44)
                }
                .accessibilityLabel("Leave Donna")
                Spacer()
                Menu {
                    Button("End session", systemImage: "checkmark.circle") { end() }
                    Button("What Donna knows", systemImage: "book.closed") { showingMemory = true }
                    Button("Bring old chats over", systemImage: "square.and.arrow.down") { showingImport = true }
                } label: {
                    Image(systemName: "ellipsis.circle").font(.body.weight(.semibold))
                        .frame(width: 44, height: 44)
                }
                .accessibilityLabel("Donna options")
            }
            .foregroundStyle(DonnaTheme.rose)
            .padding(.horizontal, 8)
            .overlay {
                Capsule()
                    .stroke(DonnaTheme.rose, lineWidth: 2)
                    .frame(width: unwound ? 150 : 54, height: unwound ? 2 : 54)
                    .opacity(unwound ? 0.9 : 0.6)
                    .contentShape(Rectangle().inset(by: -16))
                    .onLongPressGesture(minimumDuration: 0.6) { leave() }
                    .accessibilityHidden(true)
            }
            Text("Donna")
                .font(.system(.title3, design: .serif).weight(.semibold))
                .foregroundStyle(DonnaTheme.rose)
                .opacity(unwound ? 1 : 0)
        }
        .padding(.bottom, 6)
    }

    // MARK: Transcript

    private var transcript: some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(spacing: 12) {
                    if model.messages.isEmpty && !model.loading {
                        welcome
                    }
                    ForEach(model.messages) { bubble($0).id($0.id) }
                    if model.thinking {
                        HStack(spacing: 8) {
                            ProgressView().tint(DonnaTheme.rose)
                            Text("Donna's thinking…").font(.footnote).foregroundStyle(.secondary)
                            Spacer()
                        }
                        .padding(.horizontal, 4)
                        .id("thinking")
                    }
                    if let error = model.error {
                        Label(error, systemImage: "exclamationmark.triangle")
                            .font(.footnote).foregroundStyle(.secondary)
                    }
                    Color.clear.frame(height: 1).id("bottom")
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 12)
            }
            .scrollDismissesKeyboard(.interactively)
            .onChange(of: model.messages.count) {
                withAnimation(.easeOut(duration: 0.25)) { proxy.scrollTo("bottom", anchor: .bottom) }
            }
            .onChange(of: model.thinking) {
                withAnimation(.easeOut(duration: 0.25)) { proxy.scrollTo("bottom", anchor: .bottom) }
            }
            .onAppear { proxy.scrollTo("bottom", anchor: .bottom) }
        }
    }

    private var welcome: some View {
        VStack(spacing: 10) {
            Text(model.hasCaseFile ? "Welcome back, Nick." : "Hi, Nick. I'm Donna.")
                .font(.system(.title2, design: .serif).weight(.semibold))
            Text(model.hasCaseFile ? "What's on your mind?"
                 : "This is just between us. Tell me what's going on, big or small.")
                .font(.subheadline).foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
        }
        .padding(.top, 60)
        .padding(.horizontal, 24)
    }

    @ViewBuilder private func bubble(_ message: DonnaMessage) -> some View {
        if let shared = message.shared {
            HStack {
                Spacer(minLength: 48)
                DonnaSharedThread(text: shared)
            }
        }
        if !message.fromNick && DonnaSuggestions.has(message.text) {
            HStack {
                DonnaSuggestions(text: message.text)
                Spacer(minLength: 32)
            }
        } else {
            plainBubble(message)
        }
    }

    private func plainBubble(_ message: DonnaMessage) -> some View {
        HStack {
            if message.fromNick { Spacer(minLength: 48) }
            Text(message.text)
                .font(.body)
                .foregroundStyle(message.fromNick ? Color.white : Color.primary)
                .padding(.horizontal, 14)
                .padding(.vertical, 10)
                .background(message.fromNick ? AnyShapeStyle(DonnaTheme.bubble) : AnyShapeStyle(DonnaTheme.card),
                            in: .rect(cornerRadius: 18))
                .overlay {
                    if !message.fromNick {
                        RoundedRectangle(cornerRadius: 18).strokeBorder(DonnaTheme.border)
                    }
                }
                .textSelection(.enabled)
            if !message.fromNick { Spacer(minLength: 32) }
        }
    }

    // MARK: Composer

    private var composer: some View {
        VStack(spacing: 8) {
            if !model.attachment.isEmpty { attachmentStrip }
            composerRow
        }
        .padding(.horizontal, 12)
        .padding(.top, 6)
        .padding(.bottom, 10)
    }

    /// What's going with the next message: screenshot thumbnails and/or the
    /// pasted thread, with an x to drop it all.
    private var attachmentStrip: some View {
        HStack(spacing: 8) {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 8) {
                    ForEach(Array(model.attachment.images.enumerated()), id: \.offset) { _, data in
                        if let image = UIImage(data: data) {
                            Image(uiImage: image).resizable().scaledToFill()
                                .frame(width: 44, height: 64).clipShape(.rect(cornerRadius: 8))
                                .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(DonnaTheme.border))
                        }
                    }
                    if !model.attachment.text.isEmpty {
                        Label("Texts", systemImage: "text.bubble")
                            .font(.footnote.weight(.semibold))
                            .padding(.horizontal, 10).frame(height: 64)
                            .background(DonnaTheme.card, in: .rect(cornerRadius: 8))
                            .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(DonnaTheme.border))
                    }
                }
            }
            Button { model.attachment = DonnaShareItem() } label: {
                Image(systemName: "xmark.circle.fill").font(.title3).foregroundStyle(.secondary)
            }
            .accessibilityLabel("Remove the shared conversation")
        }
        .accessibilityElement(children: .contain)
    }

    private var composerRow: some View {
        HStack(alignment: .bottom, spacing: 10) {
            Menu {
                Button("Screenshots", systemImage: "photo.on.rectangle") { pickingScreenshots = true }
                Button("Paste", systemImage: "doc.on.clipboard") { pasteConversation() }
            } label: {
                Image(systemName: "plus")
                    .font(.body.weight(.semibold))
                    .foregroundStyle(DonnaTheme.rose)
                    .frame(width: 44, height: 44)
                    .background(DonnaTheme.card, in: .circle)
                    .overlay(Circle().strokeBorder(DonnaTheme.border))
            }
            .accessibilityLabel("Share a conversation")
            .accessibilityHint("Screenshots or pasted texts for help replying")
            TextField(model.attachment.isEmpty ? "Talk to Donna" : "What do you want to say? (optional)",
                      text: $model.draft, axis: .vertical)
                .lineLimit(1...6)
                .focused($composing)
                .id(composerID)
                .onChange(of: model.draft) { old, new in
                    if model.isEcho(new) {
                        model.draft = ""
                    } else if new.isEmpty && !old.isEmpty {
                        resetComposer()
                    }
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 11)
                .background(DonnaTheme.card, in: .rect(cornerRadius: 22))
                .overlay(RoundedRectangle(cornerRadius: 22).strokeBorder(DonnaTheme.border))
            Button { model.send() } label: {
                Image(systemName: "arrow.up")
                    .font(.body.weight(.bold))
                    .foregroundStyle(.white)
                    .frame(width: 44, height: 44)
                    .background(DonnaTheme.rose, in: .circle)
            }
            .disabled(!model.canSend)
            .opacity(model.canSend ? 1 : 0.5)
            .accessibilityLabel("Send")
            .sensoryFeedback(.impact(weight: .light), trigger: model.messages.count)
        }
    }

    /// Paste: screenshots or copied texts from the clipboard.
    private func pasteConversation() {
        let board = UIPasteboard.general
        let images = (board.images ?? []).compactMap(DonnaShareInbox.jpeg)
        model.attach(images: images, text: images.isEmpty ? (board.string ?? "") : "")
    }

    // MARK: Actions

    /// A fresh text field: drops the old height and any pending keyboard
    /// text, then takes focus back so the keyboard stays up.
    private func resetComposer() {
        let wasFocused = composing
        composerID = UUID()
        if wasFocused { DispatchQueue.main.async { composing = true } }
    }

    private func leave() {
        composing = false
        withAnimation(reduceMotion ? nil : .easeInOut(duration: 0.45)) { unwound = false }
        withAnimation(reduceMotion ? nil : .easeInOut(duration: 0.5).delay(reduceMotion ? 0 : 0.15)) {
            presenter.showing = false
        }
    }

    /// "I'm done talking": Donna closes at once and locks; her note is
    /// written on Core in the background. If that call fails, Core still
    /// closes the session itself after half an hour idle, so nothing is lost.
    private func end() {
        guard !ending else { return }
        ending = true
        let model = model
        if !model.messages.isEmpty {
            Task { await model.endSession() }
        }
        leave()
    }
}

// MARK: - What Donna knows

struct DonnaMemoryView: View {
    @ObservedObject var model: DonnaModel
    @Environment(\.dismiss) private var dismiss
    @State private var memory: DonnaMemory?
    @State private var error: String?
    @State private var confirmingForget = false

    var body: some View {
        NavigationStack {
            List {
                if let memory {
                    Section("Case file") {
                        Text(memory.caseFile.isEmpty ? "Nothing yet. She starts one after your first session."
                                                     : memory.caseFile)
                            .font(.callout)
                            .foregroundStyle(memory.caseFile.isEmpty ? .secondary : .primary)
                            .textSelection(.enabled)
                    }
                    if !memory.followups.isEmpty {
                        Section("She'll ask about") {
                            ForEach(memory.followups) { Text($0.text).font(.callout) }
                        }
                    }
                    if !memory.moods.isEmpty {
                        Section("Mood") {
                            ScrollView(.horizontal, showsIndicators: false) {
                                HStack(alignment: .bottom, spacing: 6) {
                                    ForEach(memory.moods) { mood in
                                        VStack(spacing: 4) {
                                            RoundedRectangle(cornerRadius: 3)
                                                .fill(DonnaTheme.rose.opacity(0.35 + Double(mood.score) * 0.065))
                                                .frame(width: 14, height: CGFloat(mood.score) * 7)
                                            Text(Date(timeIntervalSince1970: mood.at), format: .dateTime.day())
                                                .font(.caption2).foregroundStyle(.secondary)
                                        }
                                        .accessibilityElement(children: .ignore)
                                        .accessibilityLabel("\(mood.score) out of 10")
                                    }
                                }
                                .padding(.vertical, 4)
                            }
                        }
                    }
                    Section("Session notes") {
                        if memory.notes.isEmpty {
                            Text("None yet.").foregroundStyle(.secondary)
                        }
                        ForEach(memory.notes) { note in
                            VStack(alignment: .leading, spacing: 4) {
                                Text(Date(timeIntervalSince1970: note.startedAt),
                                     format: .dateTime.weekday(.wide).month(.abbreviated).day())
                                    .font(.caption.weight(.semibold)).foregroundStyle(DonnaTheme.rose)
                                Text(note.note).font(.callout)
                            }
                            .padding(.vertical, 2)
                        }
                    }
                    // Out of the way on purpose: the last thing on the page.
                    Section {
                        Button("Erase Donna's memory") { confirmingForget = true }
                            .font(.footnote)
                            .foregroundStyle(.red.opacity(0.8))
                            .frame(maxWidth: .infinity)
                    }
                    .listRowBackground(Color.clear)
                } else if let error {
                    Text(error).foregroundStyle(.secondary)
                } else {
                    ProgressView()
                }
            }
            .scrollContentBackground(.hidden)
            .background(DonnaTheme.backgroundTop)
            .navigationTitle("What Donna knows")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
            .confirmationDialog("Erase everything Donna knows?", isPresented: $confirmingForget,
                                titleVisibility: .visible) {
                Button("Erase everything", role: .destructive) {
                    Task {
                        await model.forgetEverything()
                        dismiss()
                    }
                }
            } message: {
                Text("Her notes, your case file, moods and check-ins are deleted for good. This can't be undone.")
            }
            .task {
                do { memory = try await model.memory() } catch { self.error = error.localizedDescription }
            }
        }
        .tint(DonnaTheme.rose)
    }
}

// MARK: - Bring old chats over

struct DonnaImportView: View {
    @ObservedObject var model: DonnaModel
    @Environment(\.dismiss) private var dismiss
    @State private var text = ""
    @State private var working = false

    var body: some View {
        NavigationStack {
            VStack(alignment: .leading, spacing: 12) {
                Text("Paste a past conversation, like your Help Mk III chat. Donna reads it once and keeps a case file, so she doesn't start from zero. The chat itself isn't stored.")
                    .font(.footnote).foregroundStyle(.secondary)
                TextEditor(text: $text)
                    .scrollContentBackground(.hidden)
                    .padding(10)
                    .background(DonnaTheme.card, in: .rect(cornerRadius: 16))
                    .overlay(RoundedRectangle(cornerRadius: 16).strokeBorder(DonnaTheme.border))
                if let error = model.error, !working {
                    Text(error).font(.footnote).foregroundStyle(.secondary)
                }
            }
            .padding(16)
            .background(DonnaTheme.backgroundTop)
            .navigationTitle("Bring old chats over")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    if working { ProgressView() } else {
                        Button("Bring it over") {
                            working = true
                            Task {
                                let ok = await model.importHistory(text)
                                working = false
                                if ok { dismiss() }
                            }
                        }
                        .disabled(text.trimmingCharacters(in: .whitespacesAndNewlines).count < 50)
                    }
                }
            }
        }
        .tint(DonnaTheme.rose)
        .interactiveDismissDisabled(working)
    }
}


// MARK: - Help me reply

/// The conversation Nick shared, folded to one line; tap to read it as
/// Donna read it.
private struct DonnaSharedThread: View {
    let text: String
    @State private var open = false

    var body: some View {
        Button { withAnimation(.easeInOut(duration: 0.25)) { open.toggle() } } label: {
            VStack(alignment: .leading, spacing: 6) {
                Label(open ? "The conversation" : headline, systemImage: "text.bubble")
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(DonnaTheme.rose)
                    .lineLimit(1)
                if open {
                    Text(text).font(.footnote).foregroundStyle(.primary)
                        .multilineTextAlignment(.leading)
                        .textSelection(.enabled)
                }
            }
            .padding(.horizontal, 12).padding(.vertical, 8)
            .background(DonnaTheme.card.opacity(0.7), in: .rect(cornerRadius: 14))
            .overlay(RoundedRectangle(cornerRadius: 14).strokeBorder(DonnaTheme.border))
        }
        .buttonStyle(.plain)
        .accessibilityHint(open ? "Hides the conversation" : "Shows the conversation")
    }

    private var headline: String {
        let first = text.split(separator: "\n").first.map(String.init) ?? "Texts"
        return first.hasPrefix("Chat with ") || first.hasPrefix("Reading ") ? first : "Shared texts"
    }
}

/// Donna's answer when it offers replies: her read as normal text, and each
/// suggested reply (a line in quotes) as its own row that copies on a tap,
/// ready to paste into Messages.
struct DonnaSuggestions: View {
    let text: String
    @State private var copied: Int?

    enum Part: Hashable { case prose(String), reply(String) }

    static func reply(in line: Substring) -> String? {
        var t = line.trimmingCharacters(in: .whitespaces)
        for prefix in ["- ", "• ", "* "] where t.hasPrefix(prefix) { t.removeFirst(prefix.count) }
        if let dot = t.firstIndex(of: "."), t[..<dot].allSatisfy(\.isNumber), !t[..<dot].isEmpty {
            t = String(t[t.index(after: dot)...]).trimmingCharacters(in: .whitespaces)
        }
        let opens: Set<Character> = ["\"", "“"], closes: Set<Character> = ["\"", "”"]
        guard t.count > 2, let f = t.first, let l = t.last, opens.contains(f), closes.contains(l) else { return nil }
        let inner = String(t.dropFirst().dropLast()).trimmingCharacters(in: .whitespaces)
        return inner.isEmpty ? nil : inner
    }

    static func parts(_ text: String) -> [Part] {
        var out: [Part] = []
        var prose: [Substring] = []
        func flush() {
            let joined = prose.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
            if !joined.isEmpty { out.append(.prose(joined)) }
            prose = []
        }
        for line in text.split(separator: "\n", omittingEmptySubsequences: false) {
            if let r = reply(in: line) { flush(); out.append(.reply(r)) } else { prose.append(line) }
        }
        flush()
        return out
    }

    static func has(_ text: String) -> Bool {
        parts(text).contains { if case .reply = $0 { return true } else { return false } }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ForEach(Array(Self.parts(text).enumerated()), id: \.offset) { index, part in
                switch part {
                case .prose(let words):
                    Text(words).font(.body).textSelection(.enabled)
                case .reply(let words):
                    Button { copy(words, index) } label: {
                        HStack(alignment: .top, spacing: 10) {
                            Text(words).font(.body).foregroundStyle(.primary)
                                .multilineTextAlignment(.leading)
                                .frame(maxWidth: .infinity, alignment: .leading)
                            Image(systemName: copied == index ? "checkmark" : "doc.on.doc")
                                .font(.footnote.weight(.semibold))
                                .foregroundStyle(DonnaTheme.rose)
                                .padding(.top, 3)
                        }
                        .padding(.horizontal, 12).padding(.vertical, 9)
                        .background(DonnaTheme.rose.opacity(0.08), in: .rect(cornerRadius: 12))
                        .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(DonnaTheme.rose.opacity(0.35)))
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(words)
                    .accessibilityHint(copied == index ? "Copied" : "Copies this reply")
                }
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .background(DonnaTheme.card, in: .rect(cornerRadius: 18))
        .overlay(RoundedRectangle(cornerRadius: 18).strokeBorder(DonnaTheme.border))
        .sensoryFeedback(.success, trigger: copied)
    }

    private func copy(_ words: String, _ index: Int) {
        UIPasteboard.general.string = words
        copied = index
    }
}
