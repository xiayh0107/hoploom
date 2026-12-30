import AppKit

// Match the terminal mark used in the shared sidebar at every icon size.
let output = URL(fileURLWithPath: CommandLine.arguments[1])
for points in [16, 32, 128, 256, 512] {
    for scale in [1, 2] {
        let pixels = points * scale
        let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: pixels, pixelsHigh: pixels,
            bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
            colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: bitmap)
        let context = NSGraphicsContext.current!.cgContext
        let unit = CGFloat(pixels) / 1024.0
        context.scaleBy(x: unit, y: unit)
        let tile = NSBezierPath(roundedRect: NSRect(x: 84, y: 84, width: 856, height: 856), xRadius: 192, yRadius: 192)
        NSGradient(starting: NSColor(srgbRed: 0.09, green: 0.25, blue: 0.25, alpha: 1),
                   ending: NSColor(srgbRed: 0.06, green: 0.08, blue: 0.10, alpha: 1))!.draw(in: tile, angle: -90)
        context.setLineWidth(68)
        context.setLineCap(.round)
        context.setLineJoin(.round)
        context.setStrokeColor(NSColor.white.cgColor)
        context.move(to: CGPoint(x: 274, y: 690))
        context.addLine(to: CGPoint(x: 452, y: 512))
        context.addLine(to: CGPoint(x: 274, y: 334))
        context.strokePath()
        context.setStrokeColor(NSColor(srgbRed: 0.33, green: 0.89, blue: 0.76, alpha: 1).cgColor)
        context.move(to: CGPoint(x: 540, y: 334))
        context.addLine(to: CGPoint(x: 750, y: 334))
        context.strokePath()
        NSGraphicsContext.restoreGraphicsState()
        let name = "icon_\(points)x\(points)" + (scale == 2 ? "@2x" : "") + ".png"
        try bitmap.representation(using: .png, properties: [:])!.write(to: output.appendingPathComponent(name))
    }
}
