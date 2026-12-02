import QtQuick
import Quickshell.Io
import qs.Commons as Commons
import qs.Ui as Ui

Ui.BarWidget {
  id: root
  moduleName: "kobo.watch-gt4"
  implicitWidth: mark.implicitWidth
  implicitHeight: mark.implicitHeight

  property bool popupOpen: false
  readonly property bool opened: popupOpen
  property var watch: null
  property string importResult: ""
  readonly property bool importing: importer.running
  readonly property var readings: watch?.readings ?? ({})
  readonly property bool connected: watch?.phase === "ready"
  readonly property bool syncing: watch?.busy === true || action.running
  readonly property int battery: readings.battery ?? -1
  readonly property string client: decodeURIComponent(Qt.resolvedUrl("watchctl.py").toString().replace(/^file:\/\//, ""))

  function open() { popupOpen = true }
  function close() { popupOpen = false }

  function send(command, value) {
    if (action.running) return
    action.command = ["python3", "-B", client, command].concat(value === undefined ? [] : [String(value)])
    action.running = true
  }

  function enterAccount() {
    if (action.running) return
    action.command = ["omarchy-launch-terminal", "--", "python3", "-B", client, "finish-setup"]
    action.running = true
  }

  function importHuawei(url) {
    if (importer.running || !url.toString().startsWith("file://")) return
    importResult = ""
    const path = decodeURIComponent(url.toString().replace(/^file:\/\//, ""))
    importer.command = ["python3", "-B", client, "import-huawei", path]
    importer.running = true
  }

  Process {
    id: observer
    command: ["python3", "-B", root.client, "watch"]
    running: root.bar !== null
    stdout: SplitParser {
      onRead: message => {
        try {
          root.watch = JSON.parse(message)
        } catch (error) {
          root.watch = null
        }
      }
    }
    onExited: {
      root.watch = null
      if (root.bar) retry.restart()
    }
  }

  Timer {
    id: retry
    interval: 3500
    onTriggered: if (root.bar) observer.running = true
  }

  Process { id: action }
  Process {
    id: importer
    onExited: (code, status) => root.importResult = code === 0 ? "importDone" : "importError"
  }

  Commons.Translations { id: labels; directory: Qt.resolvedUrl("i18n") }

  Ui.WidgetButton {
    id: mark
    anchors.fill: parent
    bar: root.bar
    text: "\u{F0897}"
    dimmed: !root.connected
    active: root.connected && root.battery >= 0 && root.battery <= 20
    tooltipText: root.connected && root.battery >= 0
      ? labels.t("battery").arg(Commons.I18n.formatNumber(root.battery))
      : (root.watch?.notificationsQueued ?? 0) > 0
        ? labels.t("notificationsQueued").arg(Commons.I18n.formatNumber(root.watch.notificationsQueued))
        : labels.t("title")
    onPressed: button => {
      if (button === Qt.LeftButton) root.popupOpen = !root.popupOpen
    }
  }

  Loader {
    active: root.bar !== null
    sourceComponent: WatchPanel {
      controller: root
      words: labels
    }
  }
}
