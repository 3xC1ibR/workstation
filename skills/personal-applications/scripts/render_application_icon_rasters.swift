// Render each built-in SVG application icon to a 180x180 PNG beside it.
// iOS ignores SVG when adding a page to the Home Screen and falls back to the
// directory origin's own apple-touch-icon, so every built-in mark needs a raster.
//
// Usage: swift scripts/render_application_icon_rasters.swift [assets/icons] [180]
import AppKit

let arguments = CommandLine.arguments
let directory = URL(fileURLWithPath: arguments.count > 1 ? arguments[1] : "assets/icons")
let size = arguments.count > 2 ? Int(arguments[2])! : 180

let sources = try FileManager.default.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil)
    .filter { $0.pathExtension == "svg" }
    .sorted { $0.lastPathComponent < $1.lastPathComponent }

for source in sources {
    guard let image = NSImage(contentsOf: source) else {
        FileHandle.standardError.write("Unreadable icon: \(source.lastPathComponent)\n".data(using: .utf8)!)
        exit(1)
    }
    let bitmap = NSBitmapImageRep(
        bitmapDataPlanes: nil, pixelsWide: size, pixelsHigh: size, bitsPerSample: 8,
        samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
        bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: bitmap)
    NSGraphicsContext.current?.imageInterpolation = .high
    image.draw(in: NSRect(x: 0, y: 0, width: size, height: size), from: .zero, operation: .copy, fraction: 1)
    NSGraphicsContext.restoreGraphicsState()
    let target = source.deletingPathExtension().appendingPathExtension("png")
    try bitmap.representation(using: .png, properties: [:])!.write(to: target)
    print("Rendered \(target.lastPathComponent)")
}
