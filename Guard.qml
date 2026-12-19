import QtQuick
import Quickshell
import Quickshell.Io
import Quickshell.Wayland
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Model.js" as Model

// The munin panel: a centred card over a scrim, in the spirit of macOS's
// "Your system has run out of application memory". A status line on top,
// then the ways to win memory back: park herdr workspaces (and bring them
// back), quit the biggest apps, and clear old Claude Code scratchpads.
//
// Summoned by the bar widget, by `omarchy-shell munin open`, and by the
// service at the critical level. Opened by the service it leaves the
// keyboard alone, so it never eats keystrokes meant for a terminal or a
// password field. Esc closes, R refreshes, S snoozes for 15 minutes; no key
// does anything destructive.
//
// Every action goes through bin/munin as an argv list; the helper validates
// workspace ids, parked keys, PIDs (through pidfds, with their start time)
// and the protected-process list again itself. While the pointer is over the
// lists they stop reordering, so a click always lands on the row it aimed at.
Item {
  id: root

  property var shell: null
  property var manifest: null

  readonly property string pluginId: Model.PLUGIN_ID
  readonly property string helperPath: Qt.resolvedUrl("bin/munin").toString().replace(/^file:\/\//, "")

  readonly property var guard: shell && typeof shell.serviceFor === "function"
    ? shell.serviceFor(pluginId) : null
  readonly property var config: guard ? guard.config : Model.config(null)
  readonly property int level: guard ? guard.level : Model.LEVEL_OK
  readonly property var metrics: guard && guard.metrics ? guard.metrics : (details ? details.metrics : null)

  property bool opened: false
  property bool autoOpened: false
  property var details: null
  property var pendingDetails: null
  property bool loading: false
  property string busyKey: ""
  property string confirmKey: ""
  property string message: ""
  property var doneKeys: ({})
  property var expanded: ({})

  readonly property bool frozen: listHover.hovered
  onFrozenChanged: if (!frozen) applyPending()

  readonly property var herdr: details && details.herdr ? details.herdr : null
  readonly property var workspaces: herdr && Array.isArray(herdr.workspaces) ? herdr.workspaces : []
  readonly property var parked: details && Array.isArray(details.parked) ? details.parked : []
  readonly property var apps: details && Array.isArray(details.apps) ? details.apps : []
  readonly property var tmpInfo: details && details.tmp ? details.tmp : null

  readonly property color fg: Commons.Color.menu.text
  readonly property color levelColor: level === Model.LEVEL_CRITICAL ? Commons.Color.urgent
    : (level === Model.LEVEL_WARNING ? Commons.Color.warning : Commons.Color.accent)

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  function fmt(value) { return Model.bytes(value, Commons.I18n.formatNumber) }
  function n(value) { return Commons.I18n.formatNumber(Math.round(Number(value) || 0)) }

  function open(payloadJson) {
    var payload = Model.parseHelper(payloadJson) || {}
    root.autoOpened = payload.auto === true
    root.opened = true
    root.message = ""
    root.confirmKey = ""
    root.refresh()
    if (!root.autoOpened) Qt.callLater(function() { keyCatcher.forceActiveFocus() })
  }

  function close() {
    root.opened = false
    root.confirmKey = ""
  }

  function dismiss() {
    root.close()
    if (root.shell && typeof root.shell.hide === "function") root.shell.hide(root.pluginId)
  }

  function refresh() {
    if (guard && typeof guard.sample === "function") guard.sample()
    if (detailsProcess.running) return
    detailsProcess.command = [root.helperPath, "details",
      "--top", String(root.config.processCount),
      "--scratch-age-hours", String(root.config.scratchAgeHours)]
    root.loading = true
    detailsProcess.running = true
  }

  function receive(data) {
    if (!data) return
    // Hold back updates while the pointer is over the lists, never the first
    // load: a panel that opens under a resting pointer would stay empty.
    if (root.frozen && root.details) root.pendingDetails = data
    else apply(data)
  }

  function apply(data) {
    // A fresh process list disarms a Force whose processes changed.
    if (!Model.confirmStillValid(root.confirmKey, data && Array.isArray(data.apps) ? data.apps : []))
      root.confirmKey = ""
    root.details = data
    root.pendingDetails = null
    root.doneKeys = ({})
  }

  function applyPending() {
    if (root.pendingDetails) apply(root.pendingDetails)
  }

  function snooze() {
    if (guard) guard.snooze(15)
    root.dismiss()
  }

  function run(key, args) {
    if (actionProcess.running) return
    root.busyKey = key
    root.confirmKey = ""
    actionProcess.command = [root.helperPath].concat(args)
    actionProcess.running = true
  }

  // A second click within four seconds confirms; the first only arms it.
  function confirmed(key) {
    if (root.confirmKey === key) return true
    root.confirmKey = key
    confirmTimer.restart()
    return false
  }

  function park(ws) {
    if (Model.validWorkspaceId(ws.id)) run("park:" + ws.id, ["park", ws.id])
  }

  function restore(entry) {
    if (Model.validParkedKey(entry.key)) run("restore:" + entry.key, ["restore", entry.key])
  }

  function forget(entry) {
    if (Model.validParkedKey(entry.key) && confirmed("forget:" + entry.key))
      run("forget:" + entry.key, ["forget", entry.key])
  }

  function quit(app, force) {
    var targets = Model.validTargets(app.targets)
    if (targets.length === 0) return
    var key = (force ? "kill:" : "term:") + app.key
    if (force && !confirmed(Model.killConfirmKey(app))) return
    run(key, ["signal", force ? "KILL" : "TERM"].concat(targets))
  }

  function cleanScratch() {
    run("clean", ["clean-scratch", "--scratch-age-hours", String(root.config.scratchAgeHours)])
  }

  function toggleExpanded(key) {
    var next = ({})
    for (var k in root.expanded) next[k] = root.expanded[k]
    next[key] = !next[key]
    root.expanded = next
  }

  function workspaceLabel(id) {
    for (var i = 0; i < root.workspaces.length; i++)
      if (root.workspaces[i].id === id) return Model.plain(root.workspaces[i].label, 80) || Model.plain(id, 20)
    return Model.plain(id, 20)
  }

  // Why cleanup holds back: the processes whose open files munin could not
  // read, or a process list it could not get at all.
  function uncheckedText(list) {
    var names = []
    if (Array.isArray(list))
      for (var i = 0; i < list.length && names.length < 4; i++) {
        var name = Model.plain(list[i], 32)
        if (name) names.push(name)
      }
    return names.length ? strings.t("tmp.unchecked").arg(names.join(", ")) : strings.t("tmp.scanFailed")
  }

  function describeResult(key, result) {
    if (!result) return strings.t("result.failed")
    if (key.indexOf("park:") === 0)
      return result.ok ? strings.t("result.parked") : strings.t("result.parkFailed")
    if (key.indexOf("restore:") === 0)
      return result.ok ? strings.t("result.restored")
        : (result.partial === true && Array.isArray(result.failed)
          ? strings.tn("result.restorePartial", result.failed.length).arg(n(result.failed.length))
          : strings.t("result.restoreFailed"))
    if (key.indexOf("forget:") === 0)
      return result.ok ? strings.t("result.forgotten") : strings.t("result.failed")
    if (key.indexOf("term:") === 0 || key.indexOf("kill:") === 0) {
      var sent = Array.isArray(result.sent) ? result.sent.length : 0
      var skipped = Array.isArray(result.skipped) ? result.skipped.length : 0
      var text = strings.tn("result.signalled", sent).arg(n(sent))
      if (skipped > 0) text += " · " + strings.tn("result.skipped", skipped).arg(n(skipped))
      return text
    }
    if (key === "clean" && !result.ok && !result.removed && Array.isArray(result.unchecked))
      return uncheckedText(result.unchecked)
    if (key === "clean")
      return result.ok || result.removed
        ? strings.tn("result.cleaned", result.removed || 0).arg(n(result.removed)).arg(fmt(result.freed))
        : strings.t("result.failed")
    return ""
  }

  Process {
    id: detailsProcess
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.receive(Model.parseHelper(text))
    }
    onExited: root.loading = false
  }

  Process {
    id: actionProcess
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        var result = Model.parseHelper(text)
        root.message = root.describeResult(root.busyKey, result)
        if (result && (result.ok || (Array.isArray(result.sent) && result.sent.length > 0))) {
          var done = ({})
          for (var k in root.doneKeys) done[k] = true
          done[root.busyKey.replace(/^[a-z]+:/, "")] = true
          root.doneKeys = done
        }
      }
    }
    onExited: {
      root.busyKey = ""
      // Give a quitting app a moment to let go of its memory first.
      refreshLater.restart()
    }
  }

  // A helper stuck on a thrashing machine must not leave the panel waiting.
  Timer {
    interval: 10000
    running: detailsProcess.running
    onTriggered: {
      detailsProcess.running = false
      root.message = strings.t("panel.timeout")
    }
  }
  Timer {
    interval: 60000
    running: actionProcess.running
    onTriggered: actionProcess.running = false
  }

  Timer { id: refreshLater; interval: 1200; onTriggered: if (root.opened) root.refresh() }
  Timer { id: confirmTimer; interval: 4000; onTriggered: root.confirmKey = "" }

  // Keep the lists current while the panel is up, but not while the pointer
  // is over them.
  Timer {
    interval: 8000
    repeat: true
    running: root.opened && root.busyKey === "" && !root.frozen
    onTriggered: root.refresh()
  }

  component Label: Text {
    textFormat: Text.PlainText
    color: root.fg
    font.family: Style.font.family
    font.pixelSize: Style.font.body
    elide: Text.ElideRight
  }

  component Caption: Label {
    font.pixelSize: Style.font.caption
    opacity: 0.7
  }

  component Stat: Column {
    property string caption: ""
    property string value: ""
    property string detail: ""
    property bool hot: false
    spacing: Style.space(2)
    Caption { text: parent.caption; width: parent.width }
    Label {
      text: parent.value
      font.pixelSize: Style.font.heading
      font.bold: true
      color: parent.hot ? root.levelColor : root.fg
      width: parent.width
    }
    Caption {
      text: parent.detail
      width: parent.width
      wrapMode: Text.WordWrap
      elide: Text.ElideNone
      visible: text !== ""
    }
  }

  // A row with a title and a caption on the reading side and its buttons on
  // the other. `done` dims a row whose action already went through.
  component ActionRow: Item {
    id: row
    property string title: ""
    property string caption: ""
    property bool done: false
    property bool expandable: false
    property bool isExpanded: false
    property string details: ""
    default property alias buttons: buttonRow.data
    signal titleClicked()

    width: body.width
    height: Math.max(buttonRow.implicitHeight, textColumn.implicitHeight)
    opacity: done ? 0.45 : 1

    Column {
      id: textColumn
      anchors.left: parent.left
      anchors.right: buttonRow.left
      anchors.rightMargin: Style.space(10)
      anchors.verticalCenter: parent.verticalCenter
      spacing: Style.space(1)

      Label {
        text: (row.expandable
          ? (row.isExpanded ? "󰅀 " : (Commons.I18n.rightToLeft ? "󰅁 " : "󰅂 ")) : "") + row.title
        font.bold: true
        width: parent.width
        MouseArea {
          anchors.fill: parent
          enabled: row.expandable
          cursorShape: row.expandable ? Qt.PointingHandCursor : Qt.ArrowCursor
          onClicked: row.titleClicked()
        }
      }
      Caption { text: row.caption; width: parent.width; visible: text !== "" }
      Caption {
        text: row.details
        width: parent.width
        visible: row.isExpanded && text !== ""
        wrapMode: Text.WordWrap
        elide: Text.ElideNone
        opacity: 0.6
      }
    }

    Row {
      id: buttonRow
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      spacing: Style.space(6)
      visible: !row.done
    }
  }

  component RowButton: Button {
    foreground: root.fg
    bordered: true
    enabled: root.busyKey === ""
    opacity: enabled ? 1 : 0.5
  }

  OverlayWindow {
    id: window
    shown: root.opened
    shownKeyboardFocus: root.autoOpened ? WlrKeyboardFocus.OnDemand : WlrKeyboardFocus.Exclusive
    WlrLayershell.namespace: "omarchy-munin"

    Rectangle {
      anchors.fill: parent
      color: Commons.Color.menu.scrim
    }

    MouseArea {
      anchors.fill: parent
      onClicked: root.dismiss()
    }

    BorderSurface {
      id: card
      readonly property real maxHeight: window.height - Style.gapsOut * 4
      width: Math.min(Style.space(600), window.width - Style.gapsOut * 2)
      height: Math.min(maxHeight, body.implicitHeight + footer.implicitHeight + contentTopInset + contentBottomInset + Style.space(12))
      anchors.centerIn: parent
      radius: Style.cornerRadius
      color: Commons.Color.menu.background
      borderSpec: Border.surfaceSpec("menu", "border", root.level === Model.LEVEL_OK ? Commons.Color.menu.border : root.levelColor, Math.max(1, Style.space(2)))
      padding: Style.spacing.panelPadding

      opacity: window.contentRevealed ? 1 : 0
      scale: window.contentRevealed ? 1 : 0.97
      Behavior on opacity { NumberAnimation { duration: Style.duration(180); easing.type: Easing.OutCubic } }
      Behavior on scale {
        NumberAnimation { duration: Style.duration(180); easing.type: Easing.Bezier; easing.bezierCurve: Style.easeOut }
      }

      MouseArea {
        anchors.fill: parent
        onClicked: keyCatcher.forceActiveFocus()
      }

      Item {
        id: keyCatcher
        anchors.fill: parent
        focus: !root.autoOpened
        Keys.priority: Keys.BeforeItem
        Keys.onPressed: function(event) {
          if (event.key === Qt.Key_Escape) { root.dismiss(); event.accepted = true }
          else if (event.key === Qt.Key_R) { root.refresh(); event.accepted = true }
          else if (event.key === Qt.Key_S) { root.snooze(); event.accepted = true }
        }
      }

      Flickable {
        id: flick
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.bottom: footer.top
        anchors.topMargin: card.contentTopInset
        anchors.leftMargin: card.contentLeftInset
        anchors.rightMargin: card.contentRightInset
        anchors.bottomMargin: Style.space(12)
        contentHeight: body.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds

        HoverHandler { id: listHover }

        Column {
          id: body
          width: flick.width
          spacing: Style.space(12)

          // ---------------------------------------------------------- header
          Row {
            width: parent.width
            spacing: Style.space(12)

            Label {
              id: headerGlyph
              text: root.level === Model.LEVEL_OK ? "󰍛" : "󰀦"
              color: root.levelColor
              font.pixelSize: Style.font.displayLarge
              anchors.verticalCenter: parent.verticalCenter
            }

            Column {
              width: parent.width - headerGlyph.width - Style.space(12)
              spacing: Style.space(2)
              anchors.verticalCenter: parent.verticalCenter

              Label {
                text: strings.t("panel.title." + Model.levelName(root.level))
                font.pixelSize: Style.font.heading
                font.bold: true
                width: parent.width
              }
              Label {
                text: root.guard && root.guard.reasons.length > 0
                  ? root.guard.reasonText()
                  : strings.t("panel.subtitle")
                font.pixelSize: Style.font.bodySmall
                opacity: 0.75
                wrapMode: Text.WordWrap
                width: parent.width
              }
              Caption {
                visible: !!(root.guard && root.guard.snoozed)
                text: strings.t("panel.snoozed")
                color: Commons.Color.warning
                opacity: 1
                width: parent.width
              }
              Caption {
                visible: !!(root.metrics && root.metrics.simulated)
                text: strings.t("panel.simulated")
                color: Commons.Color.warning
                opacity: 1
                width: parent.width
              }
            }
          }

          // ---------------------------------------------------------- status
          Row {
            id: stats
            width: parent.width
            spacing: Style.space(10)
            readonly property real cell: (width - spacing * 3) / 4
            readonly property var m: root.metrics
            readonly property var reasons: root.guard ? root.guard.reasons : []

            Stat {
              width: stats.cell
              caption: strings.t("status.available")
              value: stats.m && stats.m.memory ? root.fmt(stats.m.memory.available) : "–"
              detail: stats.m && stats.m.memory ? strings.t("status.ofTotal").arg(root.fmt(stats.m.memory.total)) : ""
              hot: root.level !== Model.LEVEL_OK
            }
            Stat {
              width: stats.cell
              caption: strings.t("status.zram")
              value: stats.m && stats.m.zram ? strings.t("bar.percent").arg(root.n(Model.zramPercent(stats.m))) : "–"
              detail: stats.m && stats.m.zram
                ? strings.t("status.zramDetail").arg(root.fmt(stats.m.zram.used)).arg(root.fmt(stats.m.zram.memUsed)) : ""
              hot: stats.reasons.indexOf("zram") !== -1
            }
            Stat {
              width: stats.cell
              caption: strings.t("status.disk")
              readonly property bool hasSwapfile: !!(stats.m && stats.m.disk && stats.m.disk.size > 0)
              value: hasSwapfile ? root.fmt(stats.m.disk.used) : "–"
              // Growing now is what matters; old pages in swap are harmless.
              detail: !hasSwapfile ? strings.t("status.noSwapfile")
                : (stats.m.disk.growth >= Model.MIB ? strings.t("status.diskGrowth").arg(root.fmt(stats.m.disk.growth))
                  : strings.t("status.ofTotal").arg(root.fmt(stats.m.disk.size)))
              hot: stats.reasons.indexOf("swap") !== -1
            }
            Stat {
              width: stats.cell
              caption: strings.t("status.tmp")
              value: stats.m && stats.m.tmp ? root.fmt(stats.m.tmp.used) : "–"
              detail: stats.m && stats.m.psi
                ? strings.t("status.psi").arg(Commons.I18n.formatNumber(stats.m.psi.someAvg10, 1)) : ""
              hot: stats.reasons.indexOf("psi") !== -1
            }
          }

          // ---------------------------------------------------------- herdr
          Column {
            width: parent.width
            spacing: Style.space(12)
            visible: !!(root.herdr && root.herdr.installed)

            PanelSeparator { foreground: root.fg }
            PanelSectionHeader { text: strings.t("section.herdr"); foreground: root.fg }

            Caption {
              visible: root.herdr !== null && (!root.herdr.available || root.workspaces.length === 0)
              text: root.herdr && root.herdr.available ? strings.t("herdr.none") : strings.t("herdr.unavailable")
              width: parent.width
            }

            Repeater {
              model: root.workspaces

              ActionRow {
                id: wsRow
                required property var modelData
                title: Model.plain(modelData.label, 80) || Model.plain(modelData.id, 20)
                done: !!root.doneKeys[modelData.id]
                caption: {
                  var ws = modelData
                  var parts = []
                  if (ws.agents && ws.agents.length) parts.push(Model.plain(ws.agents.join(", "), 60))
                  parts.push(strings.tn("herdr.panes", ws.panes).arg(root.n(ws.panes)))
                  parts.push(root.fmt(ws.total))
                  if (ws.focused) parts.push(strings.t("herdr.focused"))
                  return parts.join(" · ")
                }

                RowButton {
                  iconText: "󰏣"
                  text: root.busyKey === "park:" + wsRow.modelData.id ? strings.t("action.working") : strings.t("action.park")
                  onClicked: root.park(wsRow.modelData)
                }
              }
            }

            PanelSectionHeader {
              visible: root.parked.length > 0
              text: strings.t("section.parked")
              foreground: root.fg
            }

            Repeater {
              model: root.parked

              ActionRow {
                id: parkedRow
                required property var modelData
                title: Model.plain(modelData.name, 80)
                done: !!root.doneKeys[modelData.key]
                caption: strings.tn("herdr.panes", modelData.panes).arg(root.n(modelData.panes))
                  + (modelData.source === "hproj" ? " · " + strings.t("herdr.viaHproj") : "")

                RowButton {
                  iconText: "󰑓"
                  text: root.busyKey === "restore:" + parkedRow.modelData.key ? strings.t("action.working") : strings.t("action.restore")
                  onClicked: root.restore(parkedRow.modelData)
                }
                RowButton {
                  text: root.confirmKey === "forget:" + parkedRow.modelData.key ? strings.t("action.confirm") : strings.t("action.forget")
                  foreground: root.confirmKey === "forget:" + parkedRow.modelData.key ? Commons.Color.urgent : root.fg
                  tooltipText: strings.t("action.forgetTip")
                  onClicked: root.forget(parkedRow.modelData)
                }
              }
            }
          }

          // ---------------------------------------------------------- apps
          PanelSeparator { foreground: root.fg }
          PanelSectionHeader { text: strings.t("section.apps"); foreground: root.fg }

          Repeater {
            model: root.apps

            ActionRow {
              id: appRow
              required property var modelData
              readonly property string termKey: "term:" + modelData.key
              readonly property string killKey: "kill:" + modelData.key
              readonly property string killConfirm: Model.killConfirmKey(modelData)
              title: Model.plain(modelData.name, 64)
              done: !!root.doneKeys[modelData.key]
              expandable: Array.isArray(modelData.members) && modelData.members.length > 1
              isExpanded: !!root.expanded[modelData.key]
              onTitleClicked: root.toggleExpanded(modelData.key)
              caption: {
                var a = modelData
                var parts = [strings.tn("app.processes", a.count).arg(root.n(a.count)), root.fmt(a.total)]
                if (a.swap > 0) parts.push(strings.t("app.swapped").arg(root.fmt(a.swap)))
                if (a.workspace) parts.push(strings.t("app.inWorkspace").arg(root.workspaceLabel(a.workspace)))
                else if (a.scope) parts.push(Model.plain(a.scope, 40))
                if (a.protected) parts.push(strings.t("app.protected"))
                return parts.join(" · ")
              }
              details: {
                var lines = []
                var members = Array.isArray(modelData.members) ? modelData.members : []
                for (var i = 0; i < members.length; i++)
                  lines.push(Model.plain(members[i].name, 64) + " · " + root.fmt(members[i].total)
                    + (members[i].protected ? " · " + strings.t("app.protected") : ""))
                return lines.join("\n")
              }

              RowButton {
                visible: !appRow.modelData.protected
                text: root.busyKey === appRow.termKey ? strings.t("action.working") : strings.t("action.quit")
                tooltipText: strings.t("action.quitTip")
                onClicked: root.quit(appRow.modelData, false)
              }
              RowButton {
                visible: !appRow.modelData.protected
                text: root.confirmKey !== "" && root.confirmKey === appRow.killConfirm ? strings.t("action.confirm")
                  : (root.busyKey === appRow.killKey ? strings.t("action.working") : strings.t("action.force"))
                foreground: root.confirmKey !== "" && root.confirmKey === appRow.killConfirm ? Commons.Color.urgent : root.fg
                tooltipText: strings.t("action.forceTip")
                onClicked: root.quit(appRow.modelData, true)
              }
            }
          }

          // ---------------------------------------------------------- /tmp
          PanelSeparator { foreground: root.fg }
          PanelSectionHeader { text: strings.t("section.tmp"); foreground: root.fg }

          ActionRow {
            visible: !!(root.tmpInfo && root.tmpInfo.scratchExists)
            title: root.tmpInfo ? Model.plain(root.tmpInfo.scratchRoot, 80) : ""
            caption: !root.tmpInfo ? "" : (!root.tmpInfo.scratchRootSafe ? strings.t("tmp.unsafeRoot")
              : strings.tn("tmp.scratch", root.tmpInfo.scratchCount).arg(root.n(root.tmpInfo.scratchCount)).arg(root.fmt(root.tmpInfo.scratchSize))
                + " · " + (root.tmpInfo.scanComplete === false ? root.uncheckedText(root.tmpInfo.unchecked)
                  : strings.tn("tmp.safe", root.tmpInfo.safeCount).arg(root.n(root.tmpInfo.safeCount)).arg(root.fmt(root.tmpInfo.safeSize))))
            details: strings.t("tmp.rule").arg(root.n(root.config.scratchAgeHours))
            isExpanded: true

            RowButton {
              iconText: "󰗩"
              text: root.busyKey === "clean" ? strings.t("action.working") : strings.t("action.clean")
              enabled: root.busyKey === "" && !!root.tmpInfo && root.tmpInfo.scratchRootSafe && root.tmpInfo.safeCount > 0
              onClicked: root.cleanScratch()
            }
          }

          Caption {
            visible: root.tmpInfo !== null && !root.tmpInfo.scratchExists
              && (!Array.isArray(root.tmpInfo.big) || root.tmpInfo.big.length === 0)
            text: strings.t("tmp.nothing")
            width: body.width
          }

          Repeater {
            model: root.tmpInfo && Array.isArray(root.tmpInfo.big) ? root.tmpInfo.big : []

            Caption {
              required property var modelData
              text: strings.t(modelData.inUse ? "tmp.bigInUse" : "tmp.big")
                .arg(Model.plain(modelData.path, 120)).arg(root.fmt(modelData.size))
              width: body.width
            }
          }

          Label {
            visible: text !== ""
            text: root.message
            color: Commons.Color.accent
            font.pixelSize: Style.font.bodySmall
            wrapMode: Text.WordWrap
            width: parent.width
          }
        }
      }

      // ------------------------------------------------------------ footer
      Row {
        id: footer
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        anchors.rightMargin: card.contentRightInset
        anchors.bottomMargin: card.contentBottomInset
        spacing: Style.space(8)

        Caption {
          visible: text !== ""
          text: root.loading ? strings.t("panel.loading")
            : (root.frozen && root.pendingDetails ? strings.t("panel.frozen")
              : (root.details && root.details.partial ? strings.t("panel.partial") : ""))
          anchors.verticalCenter: parent.verticalCenter
        }
        Button {
          iconText: "󰑐"
          text: strings.t("action.refresh")
          foreground: root.fg
          bordered: true
          onClicked: root.refresh()
        }
        Button {
          iconText: "󰂠"
          text: strings.t("action.snooze")
          foreground: root.fg
          bordered: true
          onClicked: root.snooze()
        }
        Button {
          iconText: "󰅖"
          text: strings.t("action.close")
          foreground: root.fg
          bordered: true
          onClicked: root.dismiss()
        }
      }
    }
  }
}
