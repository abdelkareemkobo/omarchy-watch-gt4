import QtQuick

Canvas {
  id: route
  required property var points
  required property color ink
  required property color accent
  required property string label
  Accessible.role: Accessible.Graphic
  Accessible.name: label

  onPointsChanged: requestPaint()
  onInkChanged: requestPaint()
  onAccentChanged: requestPaint()
  onWidthChanged: requestPaint()
  onHeightChanged: requestPaint()

  onPaint: {
    const ctx = getContext("2d")
    ctx.reset()
    if (points.length < 2) return
    const [latitude, longitude] = points[0]
    const cosine = Math.cos(latitude * Math.PI / 180)
    const coords = points.map(point => [((point[1] - longitude + 540) % 360 - 180) * cosine, latitude - point[0]])
    const xs = coords.map(point => point[0])
    const ys = coords.map(point => point[1])
    const left = Math.min(...xs)
    const top = Math.min(...ys)
    const spanX = Math.max(...xs) - left
    const spanY = Math.max(...ys) - top
    const scale = Math.min((width - 20) / Math.max(spanX, 1e-9), (height - 20) / Math.max(spanY, 1e-9))
    const xOffset = (width - spanX * scale) / 2
    const yOffset = (height - spanY * scale) / 2
    const screen = coords.map(([x, y]) => [(x - left) * scale + xOffset, (y - top) * scale + yOffset])
    ctx.lineWidth = 2.5
    ctx.lineCap = "round"
    ctx.lineJoin = "round"
    ctx.strokeStyle = accent
    ctx.beginPath()
    ctx.moveTo(screen[0][0], screen[0][1])
    screen.slice(1).forEach(point => ctx.lineTo(point[0], point[1]))
    ctx.stroke()
    const end = screen[screen.length - 1]
    ctx.beginPath()
    ctx.arc(screen[0][0], screen[0][1], 4, 0, 2 * Math.PI)
    ctx.fillStyle = ink
    ctx.fill()
    ctx.beginPath()
    ctx.arc(end[0], end[1], 4, 0, 2 * Math.PI)
    ctx.fillStyle = accent
    ctx.fill()
  }
}
