import QtQuick
import QtQuick.Dialogs
import QtQuick.Layouts
import qs.Commons as Commons
import qs.Ui as Ui

ColumnLayout {
  id: trends
  required property var dashboard
  readonly property var words: dashboard.words
  readonly property var archive: dashboard.watch?.archive
  readonly property var metrics: [
    { value: "steps", label: "stepsTrend", format: "stepCount", scale: 1 },
    { value: "distance", label: "distanceTrend", format: "kilometres", scale: 1000 },
    { value: "calories", label: "calories", format: "kilocalories", scale: 1 },
    { value: "sleepMinutes", label: "sleepTrend", format: "decimalHours", scale: 60 },
    { value: "heartRate", label: "heartTrend", format: "beats", scale: 1, line: true },
    { value: "oxygen", label: "oxygenTrend", format: "batteryPercent", scale: 1, line: true },
    { value: "workoutMinutes", label: "workoutTrend", format: "minutes", scale: 1 },
    { value: "stress", label: "stressTrend", format: "stressScore", scale: 1, line: true },
    { value: "skinTemperature", label: "skinTemperatureTrend", format: "degreesCelsius", scale: 1, line: true, decimals: 1 },
    { value: "sleepBreathRate", label: "sleepBreathTrend", format: "breathsPerMinute", scale: 1, line: true, decimals: 1 },
    { value: "sleepBreathingIndex", label: "sleepBreathingIndex", format: "stressScore", scale: 1, line: true }
  ]
  property string metric: "steps"
  property int dayCount: 30
  readonly property var chosen: metrics.find(item => item.value === metric) ?? metrics[0]
  readonly property var points: selectedPoints()
  readonly property var limits: chartLimits()
  readonly property string recorded: words.t(points.length === 1 ? "oneDayRecorded" : "daysRecorded")
    .arg(dashboard.localNumber(points.length))
  spacing: dashboard.dp(8)

  FileDialog {
    id: importDialog
    title: trends.words.t("importHuawei")
    nameFilters: [trends.words.t("huaweiFileTypes")]
    onAccepted: trends.dashboard.controller.importHuawei(selectedFile)
  }

  function dayIndex(value) { return Date.parse(value + "T00:00:00Z") / 86400000 }

  function axisDate(index) {
    const utc = new Date(index * 86400000)
    const local = new Date(utc.getUTCFullYear(), utc.getUTCMonth(), utc.getUTCDate())
    return local.toLocaleDateString(Qt.locale(Commons.I18n.formatLocale), Locale.ShortFormat)
  }

  function selectedPoints() {
    if (!archive?.days) return []
    const first = dayIndex(archive.today) - dayCount + 1
    return archive.days.filter(row => Number.isFinite(row[metric]))
      .map(row => ({ index: dayIndex(row.day) - first, value: row[metric] / chosen.scale }))
      .filter(point => point.index >= 0 && point.index < dayCount)
  }

  function chartLimits() {
    if (!points.length) return { min: 0, max: 1 }
    const values = points.map(point => point.value)
    const max = Math.max(...values)
    if (metric === "oxygen") {
      const min = Math.floor((Math.min(...values) - 2) / 5) * 5
      return { min: Math.max(0, min), max: 100 }
    }
    if (chosen.line) {
      const min = Math.max(0, Math.floor((Math.min(...values) - 5) / 5) * 5)
      return { min: min, max: Math.ceil((max + 5) / 5) * 5 }
    }
    const magnitude = Math.pow(10, Math.floor(Math.log10(max || 1)))
    return { min: 0, max: Math.ceil((max || 1) / magnitude) * magnitude }
  }

  function shownValue(value) {
    const decimals = chosen.decimals ?? (metric === "distance" || metric === "sleepMinutes" ? 1 : 0)
    return words.t(chosen.format).arg(dashboard.localNumber(value, decimals))
  }

  RowLayout {
    Layout.fillWidth: true
    Text {
      Layout.fillWidth: true
      text: trends.dashboard.controller.importResult ? trends.words.t(trends.dashboard.controller.importResult) : ""
      textFormat: Text.PlainText
      wrapMode: Text.WordWrap
      color: trends.dashboard.secondary
      font.pixelSize: Commons.Style.font.body
    }
    Ui.Button {
      text: trends.words.t(trends.dashboard.controller.importing ? "importingHuawei" : "importHuawei")
      enabled: !trends.dashboard.controller.importing && trends.dashboard.watch?.setup === "complete"
      focusable: true
      onClicked: importDialog.open()
    }
  }

  RowLayout {
    Layout.fillWidth: true
    spacing: trends.dashboard.dp(5)
    Ui.Dropdown {
      Layout.fillWidth: true
      fontFamily: trends.dashboard.bar?.fontFamily ?? Commons.Style.font.family
      label: trends.words.t("trendMetric")
      showLabel: false
      options: trends.metrics.map(item => ({ value: item.value, label: trends.words.t(item.label) }))
      value: trends.metric
      Accessible.name: label
      onChanged: value => trends.metric = value
    }
    Repeater {
      model: [7, 30, 90, 365]
      delegate: Ui.Button {
        required property int modelData
        text: trends.words.t("range" + modelData)
        selected: modelData === trends.dayCount
        focusable: true
        horizontalPadding: trends.dashboard.dp(5)
        onClicked: trends.dayCount = modelData
      }
    }
  }

  Rectangle {
    Layout.fillWidth: true
    implicitHeight: chartColumn.implicitHeight + trends.dashboard.dp(20)
    radius: trends.dashboard.dp(8)
    color: trends.dashboard.tile
    ColumnLayout {
      id: chartColumn
      anchors.fill: parent
      anchors.margins: trends.dashboard.dp(10)
      spacing: trends.dashboard.dp(5)

      RowLayout {
        visible: trends.points.length > 0
        Layout.fillWidth: true
        Label {
          Layout.fillWidth: true
          text: trends.shownValue(trends.points[trends.points.length - 1]?.value ?? 0)
          font.pixelSize: Commons.Style.font.heading
          font.weight: Font.Bold
        }
        Label { text: trends.recorded; color: trends.dashboard.secondary }
      }
      Label {
        visible: trends.points.length === 0
        Layout.fillWidth: true
        text: trends.words.t(trends.dashboard.watch?.archiveError ? "archiveError" : "trendEmpty")
        color: trends.dashboard.secondary
      }

      Canvas {
        id: chart
        visible: trends.points.length > 0
        Layout.fillWidth: true
        Layout.preferredHeight: trends.dashboard.dp(118)
        property var plottedPoints: trends.points
        property var bounds: trends.limits
        property color accent: trends.dashboard.accent
        property color labelInk: trends.dashboard.secondary
        property color gridInk: trends.dashboard.mix(trends.dashboard.tile, labelInk, 0.23)
        Accessible.role: Accessible.Graphic
        Accessible.name: trends.words.t(trends.chosen.label)
        Accessible.description: trends.recorded
        onPlottedPointsChanged: requestPaint()
        onBoundsChanged: requestPaint()
        onAccentChanged: requestPaint()
        onLabelInkChanged: requestPaint()
        onWidthChanged: requestPaint()
        onHeightChanged: requestPaint()

        onPaint: {
          const context = getContext("2d")
          context.clearRect(0, 0, width, height)
          if (!plottedPoints.length || width <= 0 || height <= 0) return
          const left = trends.dashboard.dp(36)
          const top = trends.dashboard.dp(8)
          const plotWidth = width - left - trends.dashboard.dp(5)
          const plotHeight = height - 2 * top
          const scaleX = plotWidth / trends.dayCount
          const y = value => top + (bounds.max - value) / (bounds.max - bounds.min) * plotHeight
          const x = index => left + (index + 0.5) * scaleX
          context.lineWidth = 1
          context.font = Commons.Style.font.caption + "px sans-serif"
          context.textAlign = "right"
          context.textBaseline = "middle"
          for (const fraction of [0, 0.5, 1]) {
            const value = bounds.min + fraction * (bounds.max - bounds.min)
            const level = y(value)
            context.beginPath()
            context.strokeStyle = gridInk
            context.moveTo(left, level)
            context.lineTo(left + plotWidth, level)
            context.stroke()
            context.fillStyle = labelInk
            const digits = bounds.max - bounds.min < 10 ? 1 : 0
            context.fillText(trends.dashboard.localNumber(value, digits), left - trends.dashboard.dp(5), level)
          }

          context.strokeStyle = accent
          context.fillStyle = accent
          if (trends.chosen.line) {
            context.lineWidth = trends.dashboard.dp(1.5)
            for (let index = 0; index < plottedPoints.length; index++) {
              const point = plottedPoints[index]
              const previous = plottedPoints[index - 1]
              if (previous && previous.index + 1 === point.index) {
                context.beginPath()
                context.moveTo(x(previous.index), y(previous.value))
                context.lineTo(x(point.index), y(point.value))
                context.stroke()
              }
              context.beginPath()
              context.arc(x(point.index), y(point.value), Math.min(scaleX / 2, trends.dashboard.dp(2)), 0, 2 * Math.PI)
              context.fill()
            }
          } else {
            const barWidth = Math.max(1, Math.min(scaleX * 0.68, trends.dashboard.dp(17)))
            for (const point of plottedPoints) {
              const pointY = y(point.value)
              context.fillRect(x(point.index) - barWidth / 2, pointY, barWidth, Math.max(1, y(0) - pointY))
            }
          }
        }
      }

      RowLayout {
        visible: trends.points.length > 0 && !!trends.archive?.today
        Layout.fillWidth: true
        Label {
          Layout.fillWidth: true
          text: trends.archive?.today ? trends.axisDate(trends.dayIndex(trends.archive.today) - trends.dayCount + 1) : ""
          color: trends.dashboard.secondary
        }
        Label {
          text: trends.archive?.today ? trends.axisDate(trends.dayIndex(trends.archive.today)) : ""
          color: trends.dashboard.secondary
        }
      }
    }
  }

  RowLayout {
    Layout.fillWidth: true
    Label {
      Layout.fillWidth: true
      text: trends.dashboard.watch?.exportError ? trends.words.t("exportError")
        : trends.dashboard.watch?.exportPath ? trends.words.t("exportSaved") : ""
      color: trends.dashboard.watch?.exportError ? Commons.Color.urgent : trends.dashboard.secondary
    }
    Ui.Button {
      visible: !!trends.dashboard.watch?.exportPath
      text: trends.words.t("openExport")
      focusable: true
      onClicked: {
        const path = trends.dashboard.watch.exportPath.split("/").map(encodeURIComponent).join("/")
        Qt.openUrlExternally("file://" + path)
      }
    }
    Ui.Button {
      iconText: "\u{F021D}"
      text: trends.words.t(trends.dashboard.watch?.exportBusy ? "exporting" : "exportCsv")
      focusable: true
      bordered: true
      enabled: !trends.dashboard.watch?.exportBusy && (trends.archive?.days?.length ?? 0) > 0
      onClicked: trends.dashboard.controller.send("export")
    }
  }

  component Label: Text {
    textFormat: Text.PlainText
    wrapMode: Text.WordWrap
    font.family: "sans-serif"
    font.pixelSize: Commons.Style.font.body
    color: trends.dashboard.ink
  }
}
