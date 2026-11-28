import SwiftUI

@main
struct JarvisCompanionApp: App {
    @UIApplicationDelegateAdaptor(PushAppDelegate.self) private var pushDelegate
    @Environment(\.scenePhase) private var scenePhase
    @StateObject private var settings: AppSettings
    @StateObject private var chat: ChatViewModel
    @StateObject private var hub: HubViewModel

    init() {
        let settings = AppSettings()
        _settings = StateObject(wrappedValue: settings)
        _chat = StateObject(wrappedValue: ChatViewModel(settings: settings))
        _hub = StateObject(wrappedValue: HubViewModel(
            settings: settings,
            academicNotifications: AcademicNotificationScheduler()
        ))
        PushRegistrar.shared.attach(settings)
        PresenceGeofence.shared.attach(settings)  // before iOS hands a background crossing over
        ServerRoute.shared.start(settings)  // home or away, picked on its own
    }

    var body: some Scene {
        WindowGroup {
            RootView(chat: chat, hub: hub)
                .environmentObject(settings)
                // The share sheet's "Jarvis": a conversation for Donna to help answer.
                .onOpenURL { DonnaPresenter.shared.openForShare($0) }
                // onChange(of: scenePhase) misses the first .active at launch.
                .task {
                    VoicePresence.shared.start(settings)
                    await PresenceGeofence.shared.refresh()
                }
                .onChange(of: scenePhase) { _, phase in
                    switch phase {
                    case .active:
                        ServerRoute.shared.reevaluate()
                        chat.appBecameActive()
                        if settings.isConfigured { Task { await hub.refreshNow() } }
                        Task { await PushRegistrar.shared.refresh() }
                        Task { await PresenceGeofence.shared.refresh() }
                        VoicePresence.shared.start(settings)  // iPad: "Hey JARVIS" overlay
                        DonnaPresenter.shared.openForShare()  // a share the app couldn't be opened for
                    case .inactive, .background:
                        chat.appBecameInactive()
                        if phase == .background { VoicePresence.shared.stop() }
                    @unknown default:
                        break
                    }
                }
                .onChange(of: settings.connectionIdentity) {
                    VoicePresence.shared.stop()
                    VoicePresence.shared.start(settings)
                    PushRegistrar.shared.connectionChanged()
                    Task { await PushRegistrar.shared.refresh() }
                }
        }
        .commands { RootTabCommands() }
    }
}
