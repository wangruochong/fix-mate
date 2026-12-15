import Cocoa
import UserNotifications

// FixMate 通知小应用:用法 `open -g -a FixMateNotifier.app --args <标题> <正文> <点击后打开的地址>`。
// 发完通知就退出;用户点通知时 macOS 会重新启动它,这时打开通知里带的地址再退出。

final class AppDelegate: NSObject, NSApplicationDelegate, UNUserNotificationCenterDelegate {
    let args = Array(CommandLine.arguments.dropFirst())
    var clickedLaunch = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        let center = UNUserNotificationCenter.current()
        center.delegate = self
        guard args.count >= 3 else {
            // 没有参数:可能是被点击通知拉起的,等一下 didReceive;一直没有就退出
            DispatchQueue.main.asyncAfter(deadline: .now() + 3) { if !self.clickedLaunch { NSApp.terminate(nil) } }
            return
        }
        center.requestAuthorization(options: [.alert, .sound]) { granted, error in
            guard granted else {
                FileHandle.standardError.write(Data("通知没有授权:\(String(describing: error))\n".utf8))
                DispatchQueue.main.async { NSApp.terminate(nil) }
                return
            }
            let content = UNMutableNotificationContent()
            content.title = self.args[0]
            content.body = self.args[1]
            content.sound = UNNotificationSound(named: UNNotificationSoundName("Glass"))
            content.userInfo = ["url": self.args[2]]
            let request = UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil)
            center.add(request) { _ in
                DispatchQueue.main.asyncAfter(deadline: .now() + 1) { NSApp.terminate(nil) }
            }
        }
    }

    // 用户点了通知
    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                withCompletionHandler completionHandler: @escaping () -> Void) {
        clickedLaunch = true
        if let text = response.notification.request.content.userInfo["url"] as? String, let url = URL(string: text) {
            NSWorkspace.shared.open(url)
        }
        completionHandler()
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { NSApp.terminate(nil) }
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        completionHandler([.banner, .sound])
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
