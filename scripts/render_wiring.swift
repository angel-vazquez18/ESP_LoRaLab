// Render a local engineering SVG to PNG using macOS WebKit, without a server.
import AppKit
import WebKit

final class Renderer: NSObject, WKNavigationDelegate {
    let web = WKWebView(frame: NSRect(x: 0, y: 0, width: 1600, height: 1000))
    let destination: URL
    init(source: URL, destination: URL) {
        self.destination = destination
        super.init()
        web.navigationDelegate = self
        web.loadFileURL(source, allowingReadAccessTo: source.deletingLastPathComponent())
    }
    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        let config = WKSnapshotConfiguration()
        config.rect = NSRect(x: 0, y: 0, width: 1600, height: 1000)
        web.takeSnapshot(with: config) { image, error in
            guard error == nil, let tiff = image?.tiffRepresentation,
                  let bitmap = NSBitmapImageRep(data: tiff),
                  let png = bitmap.representation(using: .png, properties: [:]) else {
                fputs("Unable to render local wiring SVG\n", stderr); exit(1)
            }
            do { try png.write(to: self.destination, options: .atomic); exit(0) }
            catch { fputs("Unable to write wiring PNG\n", stderr); exit(1) }
        }
    }
    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        fputs("Local SVG navigation failed\n", stderr); exit(1)
    }
}

guard CommandLine.arguments.count == 3 else {
    fputs("Usage: render-wiring input.svg output.png\n", stderr); exit(2)
}
let app = NSApplication.shared
let renderer = Renderer(source: URL(fileURLWithPath: CommandLine.arguments[1]),
                        destination: URL(fileURLWithPath: CommandLine.arguments[2]))
DispatchQueue.main.asyncAfter(deadline: .now() + 30) { exit(3) }
app.run()
