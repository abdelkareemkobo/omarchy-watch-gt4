import QtQuick
import QtQuick.Layouts
import qs.Commons as Commons
import qs.Ui as Ui

Ui.PopupCard {
  id: panel
  required property var controller
  required property var words
  anchorItem: controller
  owner: controller
  bar: controller.bar
  open: controller.popupOpen
  contentWidth: fittedContentWidth(dp(368))
  contentHeight: fittedContentHeight(content.implicitHeight)

  readonly property color background: Commons.Color.popups.background
  readonly property color ink: Commons.Color.popups.text
  readonly property color accent: Commons.Color.accent
  readonly property color secondary: mix(background, ink, 0.72)
  readonly property color tile: mix(background, ink, 0.055)
  readonly property var watch: controller.watch
  readonly property var readings: controller.readings
  readonly property var glyph: ({
    watch: "\u{F0897}", connected: "\u{F00B1}", disconnected: "\u{F00B2}",
    today: "\u{F154E}", sleep: "\u{F0594}", workouts: "\u{F070E}", trends: "\u{F012A}",
    steps: "\u{F0583}", distance: "\u{F08F0}", calories: "\u{F0238}",
    heart: "\u{F05F6}", oxygen: "\u{F058E}", bell: "\u{F009C}", queue: "\u{F051F}", sync: "\u{F04E6}",
    music: "\u{F0387}"
  })
  readonly property var sleepStages: ["light", "deep", "rem", "awake", "nap"]
  readonly property int queuedAlerts: watch?.notificationsQueued ?? 0
  property string page: "today"
  property real expandedWorkout: 0
  readonly property var archive: watch?.archiveError ? null : watch?.archive
  readonly property var history: page === "sleep" ? archive?.sleep ?? readings.sleepHistory
    : archive?.workouts ?? readings.workoutHistory
  readonly property bool historyError: (page === "sleep" ? readings.sleepHistoryError : readings.workoutHistoryError) === true

  function dp(value) { return Commons.Style.space(value) }

  function mix(base, tint, strength) {
    return Qt.rgba(base.r + (tint.r - base.r) * strength, base.g + (tint.g - base.g) * strength,
      base.b + (tint.b - base.b) * strength, 1)
  }

  function localNumber(value, decimals) { return Commons.I18n.formatNumber(value, decimals) }

  function batteryGlyph(value) {
    if (value <= 20) return "\u{F007B}"
    if (value <= 50) return "\u{F007E}"
    return value <= 80 ? "\u{F0081}" : "\u{F0079}"
  }

  function localTime(timestamp) {
    return new Date(timestamp * 1000).toLocaleString(Qt.locale(Commons.I18n.formatLocale), Locale.ShortFormat)
  }

  function localDate(timestamp) {
    return new Date(timestamp * 1000).toLocaleDateString(Qt.locale(Commons.I18n.formatLocale), Locale.ShortFormat)
  }

  function shortSyncTime(timestamp) {
    const date = new Date(timestamp * 1000)
    return date.toDateString() === new Date().toDateString()
      ? date.toLocaleTimeString(Qt.locale(Commons.I18n.formatLocale), Locale.ShortFormat)
      : localTime(timestamp)
  }

  function minutesText(minutes) {
    if (!Number.isFinite(minutes)) return "—"
    if (minutes < 60) return words.t("minutes").arg(localNumber(minutes))
    const hours = localNumber(Math.floor(minutes / 60))
    const rest = minutes % 60
    return rest ? words.t("sleepLength").arg(hours).arg(localNumber(rest)) : words.t("hours").arg(hours)
  }

  function sleepDetails(stages) {
    if (!stages) return ""
    return sleepStages.filter(stage => stages[stage] > 0)
      .map(stage => words.t("sleepStage_" + stage).arg(minutesText(stages[stage]))).join(" · ")
  }

  function sleepStageColor(stage) {
    const colors = {
      light: mix(background, accent, 0.56), deep: accent,
      rem: mix(accent, Commons.Color.warning, 0.52), awake: Commons.Color.muted, nap: Commons.Color.warning
    }
    return colors[stage]
  }

  function workoutIcon(type) {
    if ([2, 13].includes(type)) return glyph.steps
    if ([3, 7].includes(type)) return "\u{F00A3}"
    if ([4, 14].includes(type)) return "\u{F0D7F}"
    if ([6, 8].includes(type)) return "\u{F04E3}"
    return type === 140 ? "\u{F01E6}" : glyph.workouts
  }

  function workoutDetails(record) {
    const values = []
    if (Number.isFinite(record.distance) && record.distance > 0)
      values.push(words.t("kilometres").arg(localNumber(record.distance / 1000, 2)))
    if (Number.isFinite(record.calories))
      values.push(words.t("kilocalories").arg(localNumber(record.calories)))
    return values.join(" · ")
  }

  function workoutMetrics(record) {
    const fields = [
      ["averageHeartRate", "averageHeartRate", "beats", 0],
      ["peakHeartRate", "peakHeartRate", "beats", 0],
      ["lowestHeartRate", "lowestHeartRate", "beats", 0],
      ["elevationGain", "elevationGain", "metres", 0],
      ["elevationLoss", "elevationLoss", "metres", 0],
      ["trainingLoad", "trainingLoad", "", 0],
      ["recoveryMinutes", "recoveryTime", "duration", 0],
      ["aerobicEffect", "aerobicEffect", "", 1],
      ["anaerobicEffect", "anaerobicEffect", "", 1],
      ["steps", "workoutSteps", "", 0]
    ]
    return fields.filter(field => Number.isFinite(record[field[0]])).map(field => {
      const raw = record[field[0]]
      const number = localNumber(raw, field[3])
      const value = field[2] === "duration" ? minutesText(raw)
        : field[2] ? words.t(field[2]).arg(number) : number
      return { label: words.t(field[1]), value: value }
    })
  }

  function notificationStatus() {
    if (!watch?.notifications) return words.t("notificationsOff")
    if (queuedAlerts > 0)
      return words.t(watch?.forwarding ? "notificationsSending" : "notificationsQueued").arg(localNumber(queuedAlerts))
    if (watch?.forwarding) return words.t("notificationsOn")
    return words.t(watch?.notificationMonitor ? "notificationsWaiting" : "notificationsPaused")
  }

  ColumnLayout {
    id: content
    width: parent.width
    spacing: panel.dp(10)

    Rectangle {
      Layout.fillWidth: true
      implicitHeight: Math.max(panel.dp(66), summary.implicitHeight + panel.dp(20))
      radius: panel.dp(12)
      color: panel.mix(panel.background, panel.accent, 0.13)

      RowLayout {
        id: summary
        anchors.fill: parent
        anchors.margins: panel.dp(10)
        spacing: panel.dp(10)

        IconTile {
          size: panel.dp(42)
          icon: panel.glyph.watch
        }

        ColumnLayout {
          Layout.fillWidth: true
          spacing: panel.dp(3)
          Body {
            text: panel.words.t("panelTitle")
            font.pixelSize: Commons.Style.font.heading
            font.weight: Font.Bold
          }
          RowLayout {
            Layout.fillWidth: true
            spacing: panel.dp(5)
            Glyph {
              text: panel.controller.connected ? panel.glyph.connected : panel.glyph.disconnected
              color: panel.controller.connected ? panel.accent : panel.secondary
            }
            Body {
              text: panel.words.t(panel.controller.connected && panel.watch?.setup !== "complete"
                ? "dataConnected" : panel.watch?.phase || "serviceOffline")
              color: panel.secondary
            }
          }
        }

        Rectangle {
          visible: Number.isFinite(panel.readings.battery)
          implicitWidth: charge.implicitWidth + panel.dp(14)
          implicitHeight: charge.implicitHeight + panel.dp(10)
          radius: panel.dp(7)
          color: panel.mix(panel.background, panel.ink, 0.08)
          Accessible.role: Accessible.StaticText
          Accessible.name: visible ? panel.words.t("battery").arg(panel.localNumber(panel.readings.battery)) : ""
          RowLayout {
            id: charge
            anchors.centerIn: parent
            spacing: panel.dp(4)
            Glyph {
              text: panel.batteryGlyph(panel.readings.battery)
              color: panel.readings.battery <= 20 ? Commons.Color.urgent : panel.accent
            }
            Body {
              Layout.fillWidth: false
              text: Number.isFinite(panel.readings.battery)
                ? panel.words.t("batteryPercent").arg(panel.localNumber(panel.readings.battery)) : ""
              font.weight: Font.Bold
            }
          }
        }
      }
    }

    RowLayout {
      Layout.fillWidth: true
      spacing: panel.dp(4)
      Repeater {
        model: ["today", "sleep", "workouts", "trends"]
        delegate: Button {
          required property string modelData
          Layout.fillWidth: true
          Layout.preferredWidth: 1
          text: panel.words.t(modelData)
          iconText: panel.glyph[modelData]
          selected: panel.page === modelData
          Accessible.role: Accessible.PageTab
          onClicked: {
            historyScroll.contentY = 0
            if (panel.page !== modelData) panel.expandedWorkout = 0
            panel.page = modelData
          }
        }
      }
    }

    GridLayout {
      visible: panel.page === "today" && (panel.readings.battery !== undefined || panel.readings.steps !== undefined)
      Layout.fillWidth: true
      columns: 2
      columnSpacing: panel.dp(7)
      rowSpacing: panel.dp(7)

      Metric {
        icon: panel.glyph.steps
        label: panel.words.t("steps")
        value: panel.readings.steps === undefined ? "—" : panel.localNumber(panel.readings.steps)
      }
      Metric {
        icon: panel.glyph.distance
        label: panel.words.t("distance")
        value: Number.isFinite(panel.readings.distance)
          ? panel.words.t("kilometres").arg(panel.localNumber(panel.readings.distance / 1000, 2)) : "—"
      }
      Metric {
        icon: panel.glyph.calories
        label: panel.words.t("calories")
        value: Number.isFinite(panel.readings.calories)
          ? panel.words.t("kilocalories").arg(panel.localNumber(panel.readings.calories)) : "—"
      }
      Metric {
        icon: panel.glyph.sleep
        label: panel.words.t("recentSleep")
        value: Number.isInteger(panel.readings.sleepMinutes) ? panel.minutesText(panel.readings.sleepMinutes) : "—"
      }
      Metric {
        icon: panel.glyph.heart
        visible: panel.readings.heartRate !== undefined
        label: panel.words.t("heartRate")
        value: visible ? panel.words.t("beats").arg(panel.localNumber(panel.readings.heartRate)) : ""
        detail: visible ? panel.shortSyncTime(panel.readings.heartRateTime) : ""
      }
      Metric {
        icon: panel.glyph.oxygen
        visible: panel.readings.oxygen !== undefined
        label: panel.words.t("oxygen")
        value: visible ? panel.words.t("batteryPercent").arg(panel.localNumber(panel.readings.oxygen)) : ""
        detail: visible ? panel.shortSyncTime(panel.readings.oxygenTime) : ""
      }
    }

    ColumnLayout {
      visible: panel.page === "sleep" || panel.page === "workouts"
      Layout.fillWidth: true
      spacing: panel.dp(6)
      Body {
        text: panel.words.t(panel.archive ? "savedHistory" : panel.page === "sleep" ? "sleepWindow" : "workoutWindow")
        color: panel.secondary
      }
      Body {
        visible: panel.historyError || !panel.history?.length || panel.watch?.historyBusy === true
        text: panel.words.t(panel.watch?.historyBusy ? "historySyncing"
          : panel.historyError ? "historyError" : !panel.history
            ? panel.controller.connected ? "historyPending" : "historyDisconnected"
          : panel.page === "sleep" ? "sleepEmpty" : "workoutsEmpty")
        color: panel.historyError ? Commons.Color.urgent : panel.secondary
      }
      Flickable {
        id: historyScroll
        visible: (panel.history?.length ?? 0) > 0
        Layout.fillWidth: true
        Layout.preferredHeight: Math.min(entries.implicitHeight, panel.dp(340),
          Math.max(panel.dp(100), panel.availableCardHeight - panel.dp(225)))
        contentWidth: width
        contentHeight: entries.implicitHeight
        boundsBehavior: Flickable.StopAtBounds
        clip: true
        Ui.WheelScroll { flickable: historyScroll }
        ColumnLayout {
          id: entries
          width: historyScroll.width
          spacing: panel.dp(6)
          Repeater {
            model: panel.page === "sleep" || panel.page === "workouts" ? panel.history ?? [] : []
            delegate: HistoryRow {
              required property var modelData
              icon: panel.page === "sleep" ? panel.glyph.sleep : panel.workoutIcon(modelData.type)
              stages: panel.page === "sleep" ? modelData.stages : null
              expandable: panel.page === "workouts"
              expanded: expandable && panel.expandedWorkout === modelData.start
              routeStart: modelData.start
              routeAvailable: expandable && modelData.hasRoute === true
              metrics: expanded ? panel.workoutMetrics(modelData) : []
              onDetailsToggled: panel.expandedWorkout = expanded ? 0 : modelData.start
              heading: panel.page === "sleep" ? panel.localDate(modelData.end)
                : panel.words.t("sport" + modelData.type, panel.words.t("workout"))
              duration: panel.minutesText(panel.page === "sleep" ? modelData.minutes
                : Math.floor(modelData.seconds / 60))
              detail: panel.page === "sleep" ? [panel.sleepDetails(modelData.stages),
                Number.isFinite(modelData.score) ? panel.words.t("sleepScore").arg(panel.localNumber(modelData.score)) : "",
                Number.isFinite(modelData.sleepBreathRate) ? panel.words.t("breathsPerMinute").arg(panel.localNumber(modelData.sleepBreathRate)) : ""
              ].filter(value => value).join(" · ")
                : [panel.localTime(modelData.start), panel.workoutDetails(modelData)].filter(value => value).join(" · ")
            }
          }
        }
      }
    }

    WatchTrends {
      visible: panel.page === "trends"
      Layout.fillWidth: true
      dashboard: panel
    }

    RowLayout {
      visible: panel.controller.connected
      Layout.fillWidth: true
      Body {
        readonly property var stamp: panel.page === "today" ? panel.readings.syncedAt : panel.readings.historySyncedAt
        text: stamp ? panel.words.t("synced").arg(panel.shortSyncTime(stamp)) : ""
        color: panel.secondary
      }
      Button {
        text: panel.words.t(panel.controller.syncing ? "syncing" : "sync")
        iconText: panel.glyph.sync
        enabled: !panel.controller.syncing
        onClicked: panel.controller.send("sync")
      }
    }

    Rectangle {
      visible: panel.page === "today" && (panel.controller.connected || panel.watch?.canReconnect === true
        || panel.watch?.notifications === true)
      Layout.fillWidth: true
      implicitHeight: notificationRow.implicitHeight + panel.dp(16)
      radius: panel.dp(8)
      color: panel.tile

      RowLayout {
        id: notificationRow
        anchors.fill: parent
        anchors.margins: panel.dp(8)
        spacing: panel.dp(7)
        IconTile {
          icon: panel.queuedAlerts > 0 && !panel.watch?.forwarding ? panel.glyph.queue : panel.glyph.bell
        }
        ColumnLayout {
          Layout.fillWidth: true
          spacing: panel.dp(2)
          Body { text: panel.words.t("notificationTitle"); font.weight: Font.Bold }
          Body { text: panel.notificationStatus(); color: panel.secondary }
        }
        Ui.ToggleSwitch {
          checked: panel.watch?.notifications === true
          busy: panel.controller.syncing
          rounded: true
          Accessible.name: panel.words.t("notificationTitle")
          Accessible.role: Accessible.CheckBox
          Accessible.checked: checked
          onToggled: panel.controller.send(checked ? "notifications-off" : "notifications-on")
        }
        Button {
          visible: panel.controller.connected
          text: panel.words.t("test")
          enabled: !panel.controller.syncing
          bordered: true
          onClicked: panel.controller.send("test")
        }
      }
    }

    Body {
      visible: panel.page === "today" && !!panel.watch?.notice
      text: panel.words.t("testSent")
      color: panel.accent
    }

    RowLayout {
      visible: panel.page === "today" && panel.controller.connected && panel.watch?.music?.supported === true
      Layout.fillWidth: true
      spacing: panel.dp(8)
      IconTile { icon: panel.glyph.music }
      ColumnLayout {
        Layout.fillWidth: true
        spacing: panel.dp(2)
        Body { text: panel.words.t("musicRemote"); font.weight: Font.Bold }
        Body { text: panel.words.t("musicRemoteHint"); color: panel.secondary }
      }
    }

    Body {
      visible: !!panel.watch?.message
      text: panel.watch?.message || ""
      color: Commons.Color.urgent
    }

    ColumnLayout {
      visible: panel.controller.connected && panel.watch?.setup !== "complete"
      Layout.fillWidth: true
      spacing: panel.dp(5)
      Body { text: panel.words.t("setupTitle"); font.weight: Font.Bold }
      Body { text: panel.words.t("setupHelp"); color: panel.secondary }
      Body {
        visible: !!panel.watch?.setupMessage
        text: panel.watch?.setupMessage || ""
        color: Commons.Color.urgent
      }
      RowLayout {
        Button {
          text: panel.words.t("findAccount")
          onClicked: Qt.openUrlExternally("https://gadgetbridge.org/basics/pairing/huawei-honor-pairing/#getting-the-account-id")
        }
        Button {
          text: panel.words.t(panel.watch?.setup === "checking" ? "checkingAccount" : "enterAccount")
          enabled: panel.watch?.setup !== "checking"
          onClicked: panel.controller.enterAccount()
        }
      }
    }

    ColumnLayout {
      visible: !panel.controller.connected && panel.watch?.paired === true && !panel.controller.syncing
      Layout.fillWidth: true
      spacing: panel.dp(4)
      Body { visible: !panel.watch?.canReconnect; text: panel.words.t("pairWarning"); color: panel.secondary }
      Button {
        Layout.fillWidth: true
        bordered: true
        text: panel.words.t(panel.watch?.canReconnect ? "reconnect" : "pairAction")
        onClicked: panel.controller.send("pair")
      }
    }
  }

  component Body: Text {
    Layout.fillWidth: true
    textFormat: Text.PlainText
    wrapMode: Text.WordWrap
    color: panel.ink
    font.family: "sans-serif"
    font.pixelSize: Commons.Style.font.body
  }

  component Button: Ui.Button {
    focusable: true
    fontFamily: panel.bar?.fontFamily ?? Commons.Style.font.family
    foreground: panel.ink
    accent: panel.accent
    horizontalPadding: panel.dp(7)
    verticalPadding: panel.dp(6)
  }

  component Glyph: Text {
    textFormat: Text.PlainText
    font.family: panel.bar?.fontFamily ?? Commons.Style.font.family
    font.pixelSize: Commons.Style.font.icon
    color: panel.accent
    Accessible.ignored: true
  }

  component IconTile: Rectangle {
    id: iconTile
    required property string icon
    property int size: panel.dp(29)
    implicitWidth: size
    implicitHeight: size
    radius: panel.dp(7)
    color: panel.mix(panel.background, panel.accent, 0.16)
    Glyph {
      anchors.centerIn: parent
      text: iconTile.icon
      font.pixelSize: Math.round(iconTile.size * 0.53)
    }
  }

  component HistoryRow: Rectangle {
    id: historyRow
    required property string icon
    required property string heading
    required property string duration
    required property string detail
    property var stages: null
    property bool expandable: false
    property bool expanded: false
    property var metrics: []
    property real routeStart: 0
    property bool routeAvailable: false
    readonly property var route: panel.watch?.route?.start === routeStart ? panel.watch.route : null
    signal detailsToggled()
    readonly property real stageMinutes: stages
      ? panel.sleepStages.reduce((total, stage) => total + (stages[stage] ?? 0), 0) : 0
    Layout.fillWidth: true
    implicitHeight: rowContent.implicitHeight + panel.dp(16)
    radius: panel.dp(8)
    color: panel.tile

    ColumnLayout {
      id: rowContent
      anchors.fill: parent
      anchors.margins: panel.dp(8)
      spacing: panel.dp(8)
      RowLayout {
        Layout.fillWidth: true
        spacing: panel.dp(8)
        IconTile { icon: historyRow.icon; Layout.alignment: Qt.AlignTop }
        ColumnLayout {
          Layout.fillWidth: true
          spacing: panel.dp(4)
          RowLayout {
            Layout.fillWidth: true
            Body { text: historyRow.heading; font.weight: Font.Bold }
            Body {
              Layout.fillWidth: false
              text: historyRow.duration
              color: panel.accent
              font.weight: Font.Bold
            }
          }
          Row {
            id: stageTrack
            visible: historyRow.stageMinutes > 0
            Layout.fillWidth: true
            Layout.preferredHeight: panel.dp(4)
            Accessible.ignored: true
            Repeater {
              model: stageTrack.visible ? panel.sleepStages : []
              delegate: Rectangle {
                required property string modelData
                height: stageTrack.height
                width: stageTrack.width * ((historyRow.stages?.[modelData] ?? 0) / Math.max(1, historyRow.stageMinutes))
                color: panel.sleepStageColor(modelData)
              }
            }
          }
          Body {
            visible: historyRow.detail !== ""
            text: historyRow.detail
            color: panel.secondary
          }
        }
        Button {
          visible: historyRow.expandable
          iconText: historyRow.expanded ? "\u{F0143}" : "\u{F0140}"
          tooltipText: panel.words.t(historyRow.expanded ? "hideWorkoutDetails" : "showWorkoutDetails")
          Accessible.name: tooltipText
          onClicked: historyRow.detailsToggled()
        }
      }
      Rectangle {
        visible: historyRow.expanded
        Layout.fillWidth: true
        Layout.preferredHeight: 1
        color: panel.mix(panel.tile, panel.ink, 0.14)
      }
      Body {
        visible: historyRow.expanded && !historyRow.metrics.length
        text: panel.words.t("noWorkoutDetails")
        color: panel.secondary
      }
      GridLayout {
        visible: historyRow.expanded && historyRow.metrics.length > 0
        Layout.fillWidth: true
        columns: 2
        columnSpacing: panel.dp(10)
        rowSpacing: panel.dp(7)
        Repeater {
          model: historyRow.metrics
          delegate: ColumnLayout {
            required property var modelData
            Layout.fillWidth: true
            Layout.preferredWidth: 1
            spacing: panel.dp(2)
            Body { text: modelData.label; color: panel.secondary }
            Body { text: modelData.value; font.weight: Font.Bold }
          }
        }
      }
      ColumnLayout {
        visible: historyRow.expanded && historyRow.routeAvailable
        Layout.fillWidth: true
        spacing: panel.dp(6)
        WatchRoute {
          Layout.fillWidth: true
          Layout.preferredHeight: panel.dp(120)
          visible: points.length > 1
          points: historyRow.route?.points ?? []
          ink: panel.ink
          accent: panel.accent
          label: panel.words.t("routePreview")
        }
        RowLayout {
          Layout.fillWidth: true
          Button {
            visible: !(historyRow.route?.points?.length > 1)
            enabled: !historyRow.route?.busy
            text: panel.words.t(historyRow.route?.busy ? "routeLoading" : "routeLoad")
            onClicked: panel.controller.send("route", historyRow.routeStart)
          }
          Button {
            visible: historyRow.route?.points?.length > 1
            enabled: !historyRow.route?.busy
            text: panel.words.t("routeExport")
            onClicked: panel.controller.send("route-gpx", historyRow.routeStart)
          }
          Body {
            visible: Boolean(historyRow.route?.exportPath || historyRow.route?.error)
            text: panel.words.t(historyRow.route?.error ?? "routeSaved")
            color: panel.secondary
          }
        }
      }
    }
  }

  component Metric: Rectangle {
    id: metric
    required property string icon
    required property string label
    required property string value
    property string detail: ""
    Layout.fillWidth: true
    Layout.fillHeight: true
    Layout.preferredWidth: 1
    implicitHeight: dataColumn.implicitHeight + panel.dp(16)
    radius: panel.dp(8)
    color: panel.tile

    ColumnLayout {
      id: dataColumn
      anchors.fill: parent
      anchors.margins: panel.dp(8)
      spacing: panel.dp(3)
      RowLayout {
        Layout.fillWidth: true
        spacing: panel.dp(5)
        Glyph { text: metric.icon }
        Body { text: metric.label; color: panel.secondary }
      }
      Body { text: metric.value; font.pixelSize: Commons.Style.font.heading; font.weight: Font.Bold }
      Body { visible: metric.detail !== ""; text: metric.detail; color: panel.secondary }
    }
  }
}
