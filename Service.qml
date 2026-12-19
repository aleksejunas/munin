import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import "Model.js" as Model

// Watches memory pressure and warns when the machine is short on memory,
// stalling on it, or paging to disk right now (see Model.evaluate).
//
// Every few seconds it reads /proc/meminfo, /proc/swaps, zram's mm_stat and
// /proc/pressure/memory straight from the kernel (no processes), and /tmp's
// usage with one `stat -f` every 15 seconds. A warning colours the bar; the
// critical level notifies and opens the panel, within a cooldown and the
// snooze.
//
//   omarchy-shell munin open | close | toggle | status | refresh
//   omarchy-shell munin snooze 15 | unsnooze
//   omarchy-shell munin simulate warning | critical | off
//   omarchy-shell munin resetAlerts
//
// None of these can quit, park or delete anything: every destructive action
// needs a click in the panel.
Item {
  id: root

  property var shell: null
  property var manifest: null
  property string omarchyPath: Quickshell.env("OMARCHY_PATH")

  readonly property string pluginId: Model.PLUGIN_ID
  readonly property string helperPath: Qt.resolvedUrl("bin/munin").toString().replace(/^file:\/\//, "")

  readonly property var entry: Model.findEntry(shell ? shell.barConfig : null, pluginId)
  readonly property var config: Model.config(entry)

  // The latest sample; null until the first one lands.
  property var metrics: null
  // "warning" or "critical" while `simulate` is driving the numbers.
  property string simulation: ""
  property double simulationUntil: 0
  property int level: Model.LEVEL_OK
  property var reasons: []
  property int calmSamples: 0
  property int sampleCount: 0
  property double lastTmpSample: 0
  // Disk swap over the last minute, to tell paging now from old pages.
  property var swapHistory: []
  // Faster sampling near the warning line (see Model.pollMs).
  readonly property int pollMs: Model.pollMs(metrics, level, config)
  property double now: Date.now()

  readonly property string levelName: Model.levelName(level)
  readonly property bool snoozed: persisted.snoozeUntil > now
  readonly property double zramPercent: Model.zramPercent(metrics)

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  PersistentProperties {
    id: persisted
    reloadableId: "munin"
    property double snoozeUntil: 0
    property double lastAutoOpen: 0
    property double lastWarnNotified: 0
    property double lastCritNotified: 0
  }

  FileView { id: meminfoFile; path: "/proc/meminfo"; blockLoading: true; printErrors: false }
  FileView { id: swapsFile; path: "/proc/swaps"; blockLoading: true; printErrors: false }
  FileView { id: psiFile; path: "/proc/pressure/memory"; blockLoading: true; printErrors: false }
  FileView {
    id: mmStatFile
    // Follows whichever zram device /proc/swaps lists first.
    property string device: "zram0"
    path: "/sys/block/" + device + "/mm_stat"
    blockLoading: true
    printErrors: false
  }

  property var tmpUsage: ({ size: 0, used: 0 })

  Process {
    id: tmpProcess
    command: ["stat", "-f", "-c", "%b %f %S", "/tmp"]
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.tmpUsage = Model.parseStatfs(text)
    }
  }

  function sample() {
    meminfoFile.reload()
    swapsFile.reload()
    psiFile.reload()
    var swap = Model.parseSwaps(swapsFile.text())
    if (swap.zram) {
      var dev = swap.zram.name.replace(/^\/dev\//, "")
      if (/^zram[0-9]+$/.test(dev) && dev !== mmStatFile.device) mmStatFile.device = dev
    }
    mmStatFile.reload()

    // /tmp moves slowly; a `stat -f` every 15 seconds is plenty, however
    // fast the rest is sampled.
    var started = Date.now()
    if (started - lastTmpSample >= 15000 && !tmpProcess.running) {
      lastTmpSample = started
      tmpProcess.running = true
    }
    sampleCount++

    var zram = swap.zram
    if (zram) {
      var mm = Model.parseMmStat(mmStatFile.text())
      zram = { name: zram.name, size: zram.size, used: zram.used,
               orig: mm.orig, compressed: mm.compressed, memUsed: mm.memUsed }
    }
    var time = Date.now()
    swapHistory = Model.recordSwap(swapHistory, time, swap.disk.used)
    var m = {
      time: time,
      memory: Model.parseMeminfo(meminfoFile.text()),
      zram: zram,
      disk: { size: swap.disk.size, used: swap.disk.used, growth: Model.swapGrowth(swapHistory) },
      psi: Model.parsePsi(psiFile.text()),
      tmp: tmpUsage
    }
    if (simulation && m.time > simulationUntil) simulation = ""
    if (simulation) m = Model.simulate(simulation, m) || m
    metrics = m
    now = m.time
    applyLevel(Model.evaluate(m, config))
  }

  function applyLevel(result) {
    var previous = level
    // A level falls only after about 30 calm seconds, at any sample rate, so
    // numbers hovering on a line don't flicker the bar or alert again.
    var next = Model.nextLevel(level, result.level, calmSamples, Math.max(3, Math.ceil(30000 / pollMs)))
    calmSamples = next.calm
    reasons = Model.shownReasons(reasons, result, next.level)
    if (next.level === level) return
    level = next.level

    var state = {
      snoozeUntil: persisted.snoozeUntil,
      lastAutoOpen: persisted.lastAutoOpen,
      lastNotified: { 1: persisted.lastWarnNotified, 2: persisted.lastCritNotified }
    }
    var alerts = Model.alertsFor(previous, level, now, config, state)
    if (alerts.notify) sendNotification()
    if (alerts.open) {
      persisted.lastAutoOpen = now
      open(true)
    }
  }

  function reasonText() {
    var parts = []
    for (var i = 0; i < reasons.length; i++) parts.push(strings.t("reason." + reasons[i]))
    return parts.join(" · ")
  }

  function sendNotification() {
    var critical = level === Model.LEVEL_CRITICAL
    if (critical) persisted.lastCritNotified = now
    else persisted.lastWarnNotified = now
    var m = metrics || {}
    var available = m.memory ? Model.bytes(m.memory.available, Commons.I18n.formatNumber) : "?"
    var body = strings.t(critical ? "notify.criticalBody" : "notify.warningBody")
      .arg(available).arg(reasonText())
    Quickshell.execDetached([
      root.omarchyPath + "/bin/omarchy-notification-send",
      "--app-name", "munin",
      "-g", critical ? "󰀦" : "󰍛",
      "-u", critical ? "critical" : "normal",
      strings.t(critical ? "notify.criticalTitle" : "notify.warningTitle"),
      body,
      "--action", strings.t("notify.open"), "omarchy-shell", "munin", "open"
    ])
  }

  // auto: opened by the service itself, so the panel must not take the
  // keyboard from whatever the user is typing into.
  function open(auto) {
    if (shell && typeof shell.summon === "function")
      shell.summon(pluginId, JSON.stringify({ auto: auto === true }))
  }

  function close() {
    if (shell && typeof shell.hide === "function") shell.hide(pluginId)
  }

  function toggle() {
    if (shell && typeof shell.toggle === "function") shell.toggle(pluginId, "{}")
  }

  function snooze(minutes) {
    var m = Number(minutes)
    if (isNaN(m) || m <= 0) m = 15
    persisted.snoozeUntil = Date.now() + Math.min(m, 24 * 60) * 60000
    now = Date.now()
  }

  function unsnooze() {
    persisted.snoozeUntil = 0
    now = Date.now()
  }

  // A simulation ends by itself after ten minutes, so a forgotten one
  // doesn't keep the bar red (it can never hide real pressure: see
  // Model.simulate).
  function simulate(name) {
    simulation = Model.SIMULATIONS.indexOf(name) !== -1 ? name : ""
    simulationUntil = simulation ? Date.now() + 10 * 60000 : 0
    sample()
  }

  function resetAlerts() {
    persisted.lastAutoOpen = 0
    persisted.lastWarnNotified = 0
    persisted.lastCritNotified = 0
  }

  function statusJson() {
    return JSON.stringify({
      level: levelName,
      simulation: simulation || null,
      reasons: reasons,
      snoozedUntil: snoozed ? new Date(persisted.snoozeUntil).toISOString() : null,
      zramPercent: Math.round(zramPercent * 10) / 10,
      metrics: metrics
    })
  }

  Timer {
    interval: root.pollMs
    running: true
    repeat: true
    triggeredOnStart: true
    onTriggered: root.sample()
  }

  ShellIpc {
    target: "munin"

    function open(): void { root.open() }
    function close(): void { root.close() }
    function toggle(): void { root.toggle() }
    function status(): string { return root.statusJson() }
    function refresh(): string { root.sample(); return root.statusJson() }
    function snooze(minutes: string): string { root.snooze(minutes); return root.statusJson() }
    function unsnooze(): string { root.unsnooze(); return root.statusJson() }
    function simulate(level: string): string { root.simulate(level); return root.statusJson() }
    function resetAlerts(): string { root.resetAlerts(); return root.statusJson() }
  }
}
