import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Model.js" as Model

// A quiet memory chip in the bar. Calm when all is well, yellow at the warning
// level and red at the critical one, with the number behind the alert
// beside it then (memory in use, zram fill, disk swap, pressure or /tmp).
// Left click opens the munin panel; right click snoozes (or wakes)
// alerts for 15 minutes.
BarWidget {
  id: root
  moduleName: Model.PLUGIN_ID

  readonly property var guard: bar && bar.shell && typeof bar.shell.serviceFor === "function"
    ? bar.shell.serviceFor(Model.PLUGIN_ID) : null

  // Bound to the service; `omarchy agent look plugin --set level=critical`
  // overrides them to look at each state without one.
  property string level: guard ? guard.levelName : "ok"
  property real zramPercent: guard ? guard.zramPercent : 0
  property bool snoozed: guard ? guard.snoozed : false
  property var metrics: guard ? guard.metrics : null
  property var reasons: guard ? guard.reasons : []

  readonly property bool alerting: level !== "ok"
  readonly property string glyph: snoozed ? "󰂠" : (level === "critical" ? "󰀦" : "󰍛")
  // Without real metrics (agent look --set zramPercent=95) the zram figure
  // stands in, so every state can still be looked at.
  readonly property var figure: metrics
    ? Model.barFigure(metrics, reasons)
    : { kind: "zram", value: zramPercent }
  readonly property string figureText: figure.kind === "swap" || figure.kind === "tmp"
    ? Model.bytes(figure.value, Commons.I18n.formatNumber)
    : strings.t("bar.percent").arg(Commons.I18n.formatNumber(Math.round(figure.value)))
  readonly property string label: alerting && !vertical ? glyph + " " + figureText : glyph

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  function fmt(value) { return Model.bytes(value, Commons.I18n.formatNumber) }

  function tooltip() {
    var m = root.metrics
    var head = strings.t("level." + root.level)
    if (root.snoozed) head += " · " + strings.t("bar.snoozed")
    if (!m || !m.memory) return head
    var lines = [head,
      strings.t("stat.available").arg(fmt(m.memory.available)).arg(fmt(m.memory.total))]
    if (m.zram) lines.push(strings.t("stat.zram")
      .arg(Commons.I18n.formatNumber(Math.round(Model.zramPercent(m))))
      .arg(fmt(m.zram.used)).arg(fmt(m.zram.memUsed)))
    if (m.disk && m.disk.size > 0) lines.push(strings.t("stat.disk").arg(fmt(m.disk.used)))
    if (m.tmp) lines.push(strings.t("stat.tmp").arg(fmt(m.tmp.used)))
    return lines.join("\n")
  }

  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: root.label
    active: root.alerting
    activeColor: root.level === "critical"
      ? (root.bar ? root.bar.urgent : Commons.Color.urgent)
      : Commons.Color.warning
    dimmed: !root.alerting
    tooltipText: root.tooltip()
    onPressed: function(mouseButton) {
      if (!root.guard) return
      if (mouseButton === Qt.RightButton) {
        if (root.guard.snoozed) root.guard.unsnooze()
        else root.guard.snooze(15)
      } else {
        root.guard.toggle()
      }
    }
  }
}
