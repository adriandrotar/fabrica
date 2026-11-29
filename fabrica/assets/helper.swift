// Fabrica's small Mac helper, built on the person's own Mac by `fabrica finder install`. It gives Finder's Quick Actions
// what a script can't: notifications under Fabrica's own name and icon (clicking one shows the result in Finder),
// native choice dialogs, and the app icon itself.
//
//   Fabrica notify TITLE MESSAGE [PATH]   a notification; clicking it reveals PATH in Finder (never asks permission)
//   Fabrica welcome TITLE MESSAGE         the same, asking macOS's permission first if it hasn't been given yet
//   Fabrica ask JSON                      a dialog: {"title","message","button","fields":[{"label","options","chosen"}]}
//                                         prints the chosen option of each field, one per line; exit 1 if cancelled
//   Fabrica icon OUT.png                  renders the app icon at 1024 px
//
// Exit codes: 0 done, 1 cancelled, 2 notifications are off for Fabrica, 3 macOS refused, 64 bad usage.
import AppKit
import UserNotifications

let app = NSApplication.shared
app.setActivationPolicy(.accessory)  // no Dock icon: it lives only as long as one notification or dialog
let args = CommandLine.arguments

func fail(_ message: String, _ code: Int32) -> Never {
    FileHandle.standardError.write((message + "\n").data(using: .utf8)!)
    exit(code)
}

// MARK: notifications

final class Clicks: NSObject, UNUserNotificationCenterDelegate {
    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                withCompletionHandler done: @escaping () -> Void) {
        if let path = response.notification.request.content.userInfo["reveal"] as? String,
           FileManager.default.fileExists(atPath: path) {
            NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
        }
        done()
        exit(0)
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                withCompletionHandler done: @escaping (UNNotificationPresentationOptions) -> Void) {
        done([.banner, .list])
    }
}

// Only touched when a notification is involved: outside an app bundle (while the icon is drawn) macOS aborts on it.
let clicks = Clicks()

func notify(title: String, message: String, reveal: String?, mayAsk: Bool) -> Never {
    let center = UNUserNotificationCenter.current()
    center.delegate = clicks
    var status: Int32 = 0

    func post() {
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = message
        if let reveal { content.userInfo = ["reveal": reveal] }
        center.add(UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil)) { error in
            exit(error == nil ? 0 : 3)
        }
    }

    center.getNotificationSettings { settings in
        switch settings.authorizationStatus {
        case .authorized, .provisional:
            post()
        case .notDetermined where mayAsk:
            // Only `fabrica finder install` asks, while the person is there to answer; a Quick Action never waits.
            center.requestAuthorization(options: [.alert]) { granted, _ in
                if granted { post() } else { exit(2) }
            }
        default:
            status = 2
            exit(status)
        }
    }
    DispatchQueue.main.asyncAfter(deadline: .now() + (mayAsk ? 300 : 10)) { exit(3) }
    app.run()
    exit(status)
}

// MARK: dialogs

struct Field: Decodable { let label: String; let options: [String]; let chosen: Int? }
struct Question: Decodable { let title: String; let message: String; let button: String; let fields: [Field] }

func ask(_ json: String) -> Never {
    guard let question = try? JSONDecoder().decode(Question.self, from: Data(json.utf8)),
          !question.fields.isEmpty else { fail("ask: expected a question as JSON", 64) }
    app.activate(ignoringOtherApps: true)
    let alert = NSAlert()
    alert.messageText = question.title
    alert.informativeText = question.message
    alert.addButton(withTitle: question.button)
    alert.addButton(withTitle: "Cancel")
    var popups: [NSPopUpButton] = []
    let rows: [[NSView]] = question.fields.map { field in
        let popup = NSPopUpButton(frame: .zero, pullsDown: false)
        popup.addItems(withTitles: field.options)
        popup.selectItem(at: min(max(field.chosen ?? 0, 0), field.options.count - 1))
        popups.append(popup)
        let label = NSTextField(labelWithString: field.label)
        label.alignment = .right
        return [label, popup]
    }
    let grid = NSGridView(views: rows)
    grid.rowSpacing = 10
    grid.columnSpacing = 8
    grid.column(at: 0).xPlacement = .trailing
    grid.rowAlignment = .firstBaseline
    grid.frame = NSRect(origin: .zero, size: grid.fittingSize)
    alert.accessoryView = grid
    alert.window.initialFirstResponder = popups.first
    guard alert.runModal() == .alertFirstButtonReturn else { exit(1) }
    print(popups.map { $0.titleOfSelectedItem ?? "" }.joined(separator: "\n"))
    exit(0)
}

// MARK: the icon

func icon(_ out: String) -> Never {
    let size = 1024.0
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: Int(size), pixelsHigh: Int(size), bitsPerSample: 8,
                               samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                               bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    // Apple's icon grid: an 824 px rounded square centred in 1024. A warm workshop tone, one white mark.
    let tile = NSBezierPath(roundedRect: NSRect(x: 100, y: 100, width: 824, height: 824), xRadius: 185, yRadius: 185)
    NSGradient(starting: NSColor(srgbRed: 0.93, green: 0.45, blue: 0.20, alpha: 1),
               ending: NSColor(srgbRed: 0.78, green: 0.27, blue: 0.13, alpha: 1))!.draw(in: tile, angle: -90)
    NSColor(white: 1, alpha: 0.12).setStroke()
    tile.lineWidth = 4
    tile.stroke()
    if let symbol = NSImage(systemSymbolName: "wand.and.stars", accessibilityDescription: nil),
       let glyph = symbol.withSymbolConfiguration(NSImage.SymbolConfiguration(pointSize: 440, weight: .semibold)
           .applying(NSImage.SymbolConfiguration(paletteColors: [.white]))) {
        let fit = min(500 / glyph.size.width, 500 / glyph.size.height)
        let drawn = NSSize(width: glyph.size.width * fit, height: glyph.size.height * fit)
        glyph.draw(in: NSRect(x: (size - drawn.width) / 2, y: (size - drawn.height) / 2, width: drawn.width,
                              height: drawn.height))
    }
    NSGraphicsContext.restoreGraphicsState()
    guard let png = rep.representation(using: .png, properties: [:]),
          (try? png.write(to: URL(fileURLWithPath: out))) != nil else { fail("icon: couldn't write \(out)", 3) }
    exit(0)
}

// MARK: main

switch args.dropFirst().first {
case "notify" where args.count == 4 || args.count == 5:
    notify(title: args[2], message: args[3], reveal: args.count == 5 ? args[4] : nil, mayAsk: false)
case "welcome" where args.count == 4:
    notify(title: args[2], message: args[3], reveal: nil, mayAsk: true)
case "ask" where args.count == 3:
    ask(args[2])
case "icon" where args.count == 3:
    icon(args[2])
case nil:
    // Started by macOS because a notification was clicked: the delegate shows the file, then it quits.
    UNUserNotificationCenter.current().delegate = clicks
    DispatchQueue.main.asyncAfter(deadline: .now() + 10) { exit(0) }
    app.run()
default:
    fail("usage: Fabrica notify TITLE MESSAGE [PATH] | welcome TITLE MESSAGE | ask JSON | icon OUT.png", 64)
}
