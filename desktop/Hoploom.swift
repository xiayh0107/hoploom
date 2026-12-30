import AppKit
import WebKit

// Keep navigation in the window's own application. The transfer panel creates
// a same-origin blob after its authenticated fetch. Only a Save dialog may
// consume that blob, never a document navigation.
struct LocalWindow {
    let port: Int
    var origin: String { "http://127.0.0.1:\(port)" }

    func policy(_ url: URL, mainFrame: Bool, download: Bool) -> WKNavigationActionPolicy {
        if download && url.absoluteString.hasPrefix("blob:\(origin)/") { return .download }
        guard mainFrame, !download, url.scheme == "http", url.host == "127.0.0.1",
              url.port == port, url.user == nil, url.password == nil, url.path == "/",
              url.query == nil else { return .cancel }
        return .allow
    }
}

@main @MainActor
final class Hoploom: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate {
    private let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1260, height: 800),
        styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
    private let child = Process()
    private let input = Pipe()
    private var endpoint: LocalWindow?
    private var quitting = false
    private var failed = false
    private var ready = false
    private let smoke = CommandLine.arguments.contains("--smoke-test")

    static func main() {
        let app = NSApplication.shared
        let delegate = Hoploom()
        app.setActivationPolicy(delegate.smoke ? .accessory : .regular)
        app.delegate = delegate
        withExtendedLifetime(delegate) { app.run() }
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        buildMenus()
        window.title = "Hoploom"
        window.isReleasedWhenClosed = false
        window.minSize = NSSize(width: 800, height: 560)
        window.center()
        let status = NSTextField(labelWithString: "Opening local workspace…")
        status.alignment = .center
        let content = window.contentView!
        status.translatesAutoresizingMaskIntoConstraints = false
        content.addSubview(status)
        NSLayoutConstraint.activate([
            status.centerXAnchor.constraint(equalTo: content.centerXAnchor),
            status.centerYAnchor.constraint(equalTo: content.centerYAnchor)
        ])
        if !smoke {
            window.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
        }
        guard let resources = Bundle.main.resourceURL,
              let version = Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String else {
            return fail()
        }
        let output = Pipe()
        child.executableURL = resources.appendingPathComponent("python/bin/python3.13")
        child.arguments = ["-I", "-B", resources.appendingPathComponent("server.py").path]
        child.currentDirectoryURL = resources
        var environment = ProcessInfo.processInfo.environment
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        child.environment = environment
        child.standardInput = input
        child.standardOutput = output
        child.standardError = FileHandle.nullDevice
        child.terminationHandler = { [weak self] _ in
            DispatchQueue.main.async {
                guard let self else { return }
                if self.quitting { NSApp.reply(toApplicationShouldTerminate: true) }
                else { self.fail() }
            }
        }
        // Generate in the native process. Never place the proof in a URL,
        // log, file, command argument, environment variable or script.
        let proof = (0..<32).map { _ in String(format: "%02x", UInt8.random(in: 0...255)) }.joined()
        do {
            try child.run()
            try input.fileHandleForWriting.write(contentsOf: Data("\(version) \(proof)\n".utf8))
        } catch { return fail() }
        DispatchQueue.global().async { [weak self] in
            let bytes = output.fileHandleForReading.availableData
            DispatchQueue.main.async { [weak self] in
                guard let self, !self.quitting, !self.failed else { return }
                guard bytes.count <= 6, let frame = String(data: bytes, encoding: .ascii),
                      frame.last == "\n", let port = Int(frame.dropLast()), (1...65535).contains(port),
                      self.child.isRunning else { return self.fail() }
                self.connect(LocalWindow(port: port), proof: proof)
            }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 25) { [weak self] in
            if let self, !self.ready && !self.quitting { self.fail() }
        }
    }

    private func connect(_ local: LocalWindow, proof: String) {
        if smoke {
            let root = local.origin + "/"
            guard local.policy(URL(string: root)!, mainFrame: true, download: false) == .allow,
                  local.policy(URL(string: root)!, mainFrame: false, download: false) == .cancel,
                  local.policy(URL(string: "blob:" + root + "fixture")!, mainFrame: true, download: true) == .download
            else { return fail() }
            for external in ["https://example.invalid/", "http://127.0.0.1:0/", "blob:https://example.invalid/fixture", "file:///tmp/", root + "api/v1/hosts"] {
                guard local.policy(URL(string: external)!, mainFrame: true, download: false) == .cancel,
                      local.policy(URL(string: external)!, mainFrame: true, download: true) == .cancel
                else { return fail() }
            }
        }
        endpoint = local
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        config.preferences.javaScriptCanOpenWindowsAutomatically = false
        let web = WKWebView(frame: window.contentView!.bounds, configuration: config)
        web.navigationDelegate = self
        web.uiDelegate = self
        web.allowsBackForwardNavigationGestures = true
        window.contentView = web
        var request = URLRequest(url: URL(string: local.origin + "/")!)
        request.setValue(proof, forHTTPHeaderField: "X-Hoploom-Launch")
        web.load(request)
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard child.isRunning, let url = action.request.url, let local = endpoint else {
            decisionHandler(.cancel)
            return
        }
        decisionHandler(local.policy(url, mainFrame: action.targetFrame?.isMainFrame == true,
                                     download: action.shouldPerformDownload))
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        if smoke { checkLoaded(webView) }
        else { ready = true }
    }

    private func checkLoaded(_ web: WKWebView) {
        // Only the test runner uses this path with disposable state. Ask the
        // actual WebKit renderer for a boolean, never for any workspace data.
        let check = """
            location.search === '' && !document.cookie &&
            document.querySelector('main[data-section="hosts"] h1') !== null &&
            document.querySelector('.session-heading')?.textContent.includes('Desktop session')
            """
        web.evaluateJavaScript(check) { [weak self, weak web] result, _ in
            guard let self, let web, !self.failed, !self.quitting else { return }
            if result as? Bool == true {
                self.ready = true
                print("Hoploom Desktop smoke passed")
                NSApp.terminate(nil)
            } else {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) { self.checkLoaded(web) }
            }
        }
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!,
                 withError error: Error) { fail() }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) { fail() }

    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        guard frame.isMainFrame else { completionHandler(nil); return }
        let panel = NSOpenPanel()
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        panel.beginSheetModal(for: window) { choice in completionHandler(choice == .OK ? panel.urls : nil) }
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse,
                  suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = (suggestedFilename as NSString).lastPathComponent
        panel.beginSheetModal(for: window) { choice in
            guard choice == .OK, let url = panel.url else { completionHandler(nil); return }
            // WKDownload needs a new path. Never unlink a pre-existing file.
            if FileManager.default.fileExists(atPath: url.path) {
                completionHandler(nil)
                self.showError("File already exists. Download again with a new name.")
            } else { completionHandler(url) }
        }
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        if (error as NSError).code != NSURLErrorCancelled { showError("Could not save download.") }
    }

    private func showError(_ message: String) {
        let alert = NSAlert()
        alert.messageText = message
        alert.runModal()
    }

    private func fail() {
        guard !failed && !quitting else { return }
        failed = true
        window.contentView = NSView()
        if !smoke { showError("Local workspace unavailable. Quit and reopen Hoploom.") }
        NSApp.terminate(nil)
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard child.isRunning else { return .terminateNow }
        quitting = true
        try? input.fileHandleForWriting.close()
        DispatchQueue.main.asyncAfter(deadline: .now() + 6) { [weak self] in
            if let self, self.child.isRunning { self.child.terminate() }
        }
        return .terminateLater
    }

    func applicationWillTerminate(_ notification: Notification) {
        if smoke && (failed || !ready) { exit(EXIT_FAILURE) }
    }

    private func buildMenus() {
        let bar = NSMenu()
        func submenu(_ title: String) -> NSMenu {
            let item = NSMenuItem()
            bar.addItem(item)
            let menu = NSMenu(title: title)
            item.submenu = menu
            return menu
        }
        let app = submenu("Hoploom")
        app.addItem(withTitle: "About Hoploom", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        app.addItem(.separator())
        app.addItem(withTitle: "Quit Hoploom", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        let edit = submenu("Edit")
        for (label, selector, key) in [("Undo","undo:","z"), ("Cut","cut:","x"), ("Copy","copy:","c"),
                                       ("Paste","paste:","v"), ("Select All","selectAll:","a")] {
            edit.addItem(withTitle: label, action: Selector(selector), keyEquivalent: key)
        }
        let windows = submenu("Window")
        windows.addItem(withTitle: "Close", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        windows.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        NSApp.mainMenu = bar
    }
}
