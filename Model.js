.pragma library

// Pure functions for munin: parsing /proc and /sys text, settings, and
// deciding the warning level. Kept free of QML so tests/model.test.mjs can
// run them under node.

// The plugin id, as in manifest.json. Every QML file reads it from here.
var PLUGIN_ID = "io.github.aleksejunas.munin"

var LEVEL_OK = 0
var LEVEL_WARNING = 1
var LEVEL_CRITICAL = 2

var MIB = 1024 * 1024

var DEFAULTS = {
  pollSeconds: 4,
  availWarnPercent: 10,
  availCritPercent: 6,
  zramFullPercent: 90,
  swapGrowthMiB: 64,
  psiWarn: 5,
  psiCrit: 15,
  notify: true,
  notifyWarning: false,
  autoOpen: true,
  cooldownMinutes: 30,
  scratchAgeHours: 12,
  processCount: 8
}

function num(value, fallback, min, max) {
  // Numbers, or text holding one; anything else falls back.
  var n = typeof value === "number" ? value
    : (typeof value === "string" && value.trim() !== "" ? Number(value) : NaN)
  if (!isFinite(n)) n = fallback
  return Math.min(max, Math.max(min, n))
}

function bool(value, fallback) {
  return typeof value === "boolean" ? value : fallback
}

// The widget's settings live on its entry in the bar layout (shell.json).
function findEntry(barConfig, id) {
  var layout = barConfig && barConfig.layout
  if (!layout || typeof layout !== "object") return null
  for (var section in layout) {
    var list = layout[section]
    if (!Array.isArray(list)) continue
    for (var i = 0; i < list.length; i++)
      if (list[i] && list[i].id === id) return list[i]
  }
  return null
}

function config(entry) {
  var e = entry || {}
  var d = DEFAULTS
  var c = {
    pollSeconds: num(e.pollSeconds, d.pollSeconds, 2, 30),
    availWarnPercent: num(e.availWarnPercent, d.availWarnPercent, 1, 50),
    availCritPercent: num(e.availCritPercent, d.availCritPercent, 1, 50),
    zramFullPercent: num(e.zramFullPercent, d.zramFullPercent, 50, 100),
    swapGrowthMiB: num(e.swapGrowthMiB, d.swapGrowthMiB, 1, 1048576),
    psiWarn: num(e.psiWarn, d.psiWarn, 0, 100),
    psiCrit: num(e.psiCrit, d.psiCrit, 0, 100),
    notify: bool(e.notify, d.notify),
    notifyWarning: bool(e.notifyWarning, d.notifyWarning),
    autoOpen: bool(e.autoOpen, d.autoOpen),
    cooldownMinutes: num(e.cooldownMinutes, d.cooldownMinutes, 1, 240),
    scratchAgeHours: num(e.scratchAgeHours, d.scratchAgeHours, 1, 720),
    processCount: Math.round(num(e.processCount, d.processCount, 3, 12))
  }
  // A critical threshold below its warning would skip the warning step.
  c.availCritPercent = Math.min(c.availCritPercent, c.availWarnPercent)
  return c
}

// ------------------------------------------------------------------ parsing

// A count from a kernel file: plain digits only, never negative, never
// past what a double holds exactly. Anything else (1e309, NaN, -1, hex) is 0,
// so one odd field can't turn a percentage into Infinity or hide pressure.
function count(text, scale) {
  var s = String(text === undefined || text === null ? "" : text)
  if (!/^[0-9]{1,16}$/.test(s)) return 0
  return Math.min(Number(s) * (scale || 1), Number.MAX_SAFE_INTEGER)
}

function parseMeminfo(text) {
  var values = {}
  var lines = String(text || "").split("\n")
  for (var i = 0; i < lines.length; i++) {
    var m = /^(\w+):\s+(\d+)/.exec(lines[i])
    if (m) values[m[1]] = count(m[2], 1024)
  }
  return {
    total: values.MemTotal || 0,
    available: values.MemAvailable || 0,
    shmem: values.Shmem || 0
  }
}

// /proc/swaps sizes are KiB. zram goes first by name; everything else is
// counted as disk swap.
function parseSwaps(text) {
  var result = { zram: null, disk: { size: 0, used: 0 } }
  var lines = String(text || "").split("\n")
  for (var i = 1; i < lines.length; i++) {
    var parts = lines[i].trim().split(/\s+/)
    if (parts.length < 5) continue
    if (!/^[0-9]+$/.test(parts[2]) || !/^[0-9]+$/.test(parts[3])) continue
    var size = count(parts[2], 1024)
    var used = Math.min(count(parts[3], 1024), size)
    if (parts[0].indexOf("/dev/zram") === 0) {
      if (!result.zram) result.zram = { name: parts[0], size: size, used: used }
    } else {
      result.disk.size += size
      result.disk.used += used
    }
  }
  return result
}

// mm_stat: orig_data_size compr_data_size mem_used_total ...
function parseMmStat(text) {
  var parts = String(text || "").trim().split(/\s+/)
  function at(i) { return count(parts[i]) }
  return { orig: at(0), compressed: at(1), memUsed: at(2) }
}

function parsePsi(text) {
  var result = { someAvg10: 0, fullAvg10: 0 }
  var lines = String(text || "").split("\n")
  for (var i = 0; i < lines.length; i++) {
    var m = /^(some|full)\s.*avg10=([0-9]{1,3}(\.[0-9]{1,4})?)(\s|$)/.exec(lines[i])
    if (m) result[m[1] + "Avg10"] = Math.min(Number(m[2]), 100)
  }
  return result
}

// `stat -f -c '%b %f %S' /tmp`: total blocks, free blocks, block size.
function parseStatfs(text) {
  var parts = String(text || "").trim().split(/\s+/)
  if (parts.length < 3) return { size: 0, used: 0 }
  var blocks = count(parts[0]), free = Math.min(count(parts[1]), blocks), bsize = count(parts[2])
  return {
    size: Math.min(blocks * bsize, Number.MAX_SAFE_INTEGER),
    used: Math.min((blocks - free) * bsize, Number.MAX_SAFE_INTEGER)
  }
}

function zramPercent(m) {
  return m && m.zram && m.zram.size > 0 ? m.zram.used / m.zram.size * 100 : 0
}

// ------------------------------------------------------------------ levels

// The available-memory lines in bytes: the configured share of RAM, but
// never below 768 MiB (warning) and 384 MiB (critical). Once the page cache
// is gone, MemAvailable falls by hundreds of MiB between two samples on any
// machine; how fast depends on the programs, not on the size of RAM.
var AVAIL_WARN_FLOOR = 768 * MIB
var AVAIL_CRIT_FLOOR = 384 * MIB

function availableLines(memory, c) {
  if (!memory || !(memory.total > 0)) return { warn: 0, crit: 0 }
  return {
    warn: Math.max(memory.total * c.availWarnPercent / 100, AVAIL_WARN_FLOOR),
    crit: Math.max(memory.total * c.availCritPercent / 100, AVAIL_CRIT_FLOOR)
  }
}

// Returns the level the numbers call for and the reasons behind it, as
// catalog keys ("reason.zram", ...), most serious first.
//
// Levels follow whether the machine is short or stalling now, never how full
// something is: many open apps leave zram full, old pages in disk swap and a
// big /tmp on a machine that runs fine. So:
//   - little available memory (what is left after zram and caches),
//   - PSI, the share of time tasks stall waiting for memory,
//   - disk swap growing now (pages written to disk in the last minute),
//   - zram full turns a memory shortage critical: nothing left to compress.
function evaluate(m, c) {
  var crit = [], warn = []
  if (!m) return { level: LEVEL_OK, reasons: [] }
  var lines = availableLines(m.memory, c)
  var available = m.memory ? m.memory.available : Infinity
  var growthMiB = m.disk && m.disk.growth > 0 ? m.disk.growth / MIB : 0
  var psiSome = m.psi ? m.psi.someAvg10 : 0
  var short = available < lines.warn

  if (short && m.zram && zramPercent(m) >= c.zramFullPercent) crit.push("zram")

  if (available < lines.crit) crit.push("available")
  else if (short) warn.push("available")

  if (c.psiCrit > 0 && psiSome >= c.psiCrit) crit.push("psi")
  else if (c.psiWarn > 0 && psiSome >= c.psiWarn) warn.push("psi")

  if (growthMiB >= c.swapGrowthMiB) warn.push("swap")

  var level = crit.length ? LEVEL_CRITICAL : (warn.length ? LEVEL_WARNING : LEVEL_OK)
  return { level: level, reasons: crit.concat(warn) }
}

// How much disk swap grew within the last minute. history is a list of
// { t, used } samples, kept by recordSwap.
var SWAP_WINDOW_MS = 60000

function swapSample(e) {
  return !!e && typeof e.t === "number" && isFinite(e.t)
    && typeof e.used === "number" && isFinite(e.used) && e.used >= 0
}

function recordSwap(history, t, used) {
  var list = Array.isArray(history) ? history : []
  var sample = { t: t, used: used }
  var valid = swapSample(sample)
  var out = []
  for (var i = 0; i < list.length; i++) {
    var e = list[i]
    if (!swapSample(e)) continue
    // Entries from a clock that has since jumped back are dropped too.
    if (valid && (e.t < t - SWAP_WINDOW_MS || e.t > t)) continue
    out.push({ t: e.t, used: e.used })
  }
  if (valid) out.push(sample)
  return out.length > 128 ? out.slice(out.length - 128) : out
}

function swapGrowth(history) {
  if (!Array.isArray(history)) return 0
  var low = Infinity, last = null
  for (var i = 0; i < history.length; i++) {
    if (!swapSample(history[i])) continue
    low = Math.min(low, history[i].used)
    last = history[i].used
  }
  return last === null ? 0 : Math.max(0, last - low)
}

// Rising is immediate; falling waits for `settle` calm samples in a row so a
// level hovering on a threshold doesn't flap the bar icon or re-notify.
function nextLevel(current, measured, calmSamples, settle) {
  if (measured >= current) return { level: measured, calm: 0 }
  var calm = calmSamples + 1
  if (calm >= settle) return { level: measured, calm: 0 }
  return { level: current, calm: calm }
}

function levelName(level) {
  return level === LEVEL_CRITICAL ? "critical" : (level === LEVEL_WARNING ? "warning" : "ok")
}

function levelFromName(name) {
  return name === "critical" ? LEVEL_CRITICAL : (name === "warning" ? LEVEL_WARNING : LEVEL_OK)
}

// Whether to notify, and whether to open the panel, for a level change.
// `state` carries { lastNotified: {1: ms, 2: ms}, lastAutoOpen: ms,
// snoozeUntil: ms }.
function alertsFor(previous, level, now, c, state) {
  var out = { notify: false, open: false }
  if (level <= previous || level === LEVEL_OK) return out
  if (now < (state.snoozeUntil || 0)) return out
  var cooldown = c.cooldownMinutes * 60000
  var last = (state.lastNotified && state.lastNotified[level]) || 0
  // A warning colours the bar; only critical interrupts, unless asked to.
  var wanted = level === LEVEL_CRITICAL ? c.notify : c.notifyWarning
  out.notify = wanted && now - last >= cooldown
  out.open = level === LEVEL_CRITICAL && c.autoOpen
    && now - (state.lastAutoOpen || 0) >= cooldown
  return out
}

// ------------------------------------------------------------------ format

// Bytes as "1.4 GiB" / "512 MiB". formatNumber localises the digits.
function bytes(value, formatNumber) {
  var n = Number(value) || 0
  var fmt = typeof formatNumber === "function" ? formatNumber : function(v, d) { return v.toFixed(d) }
  if (n >= 1024 * MIB) return fmt(n / (1024 * MIB), n >= 10 * 1024 * MIB ? 0 : 1) + " GiB"
  if (n >= MIB) return fmt(n / MIB, 0) + " MiB"
  return fmt(n / 1024, 0) + " KiB"
}

// Settings and labels never reach a shell, but values from the helper are
// still bounded before they are shown.
function plain(value, limit) {
  // Text and numbers only: anything else from outside shows as nothing.
  var s = typeof value === "string" ? value
    : (typeof value === "number" && isFinite(value) ? String(value) : "")
  // Control characters, and the invisible ones that reorder or hide text
  // (bidi overrides, zero-width marks), which can make a name look like
  // another.
  s = s.replace(/[\u0000-\u001f\u007f-\u009f\u00ad\u061c\u180e\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff\ufff9-\ufffb]/g, "")
  return s.length > limit ? s.slice(0, limit) : s
}

function parseHelper(text) {
  try {
    var data = JSON.parse(String(text || ""))
    return data && typeof data === "object" ? data : null
  } catch (e) {
    return null
  }
}

var WORKSPACE_ID = /^w[A-Za-z0-9]{1,16}$/
var PID_TOKEN = /^[1-9][0-9]{0,9}:[0-9]{1,20}$/

function validWorkspaceId(id) { return typeof id === "string" && WORKSPACE_ID.test(id) }

function validTargets(list) {
  var out = []
  if (!Array.isArray(list)) return out
  for (var i = 0; i < list.length && out.length < 64; i++)
    if (typeof list[i] === "string" && PID_TOKEN.test(list[i])) out.push(list[i])
  return out
}

// The Force confirmation names the exact processes it was armed for, sorted,
// so a second click after the group gained, lost or replaced a process arms
// again instead of killing the new list.
function killConfirmKey(app) {
  if (!app || typeof app.key !== "string") return ""
  var targets = validTargets(app.targets)
  if (targets.length === 0) return ""
  return "kill:" + plain(app.key, 200) + "|" + targets.slice().sort().join(",")
}

// Whether an armed Force confirmation still matches a group in a fresh
// process list. Other confirmations (Forget) are not about processes.
function confirmStillValid(confirmKey, apps) {
  if (typeof confirmKey !== "string" || confirmKey.indexOf("kill:") !== 0) return true
  if (!Array.isArray(apps)) return false
  for (var i = 0; i < apps.length; i++)
    if (killConfirmKey(apps[i]) === confirmKey) return true
  return false
}

// ------------------------------------------------------------------ simulate

var SIMULATIONS = ["warning", "critical"]

// Synthetic numbers for `omarchy-shell munin simulate <level>`: the real
// sample with just enough pressure added to reach that level under the
// default thresholds. Returns null for anything else ("off").
function simulate(name, real) {
  if (SIMULATIONS.indexOf(name) === -1) return null
  var m = JSON.parse(JSON.stringify(real || {}))
  var GiB = 1024 * MIB
  m.memory = m.memory || { total: 16 * GiB, available: 0, shmem: 0 }
  m.zram = m.zram || { name: "/dev/zram0", size: 8 * GiB, used: 0, orig: 0, compressed: 0, memUsed: 0 }
  m.disk = m.disk || { size: 16 * GiB, used: 0, growth: 0 }
  m.psi = m.psi || { someAvg10: 0, fullAvg10: 0 }
  m.tmp = m.tmp || { size: 8 * GiB, used: 0 }
  // Only ever worse than the real numbers, so a simulation, forgotten or
  // started by another program, can never hide real pressure.
  var critical = name === "critical"
  m.zram.used = Math.max(m.zram.used, Math.round(m.zram.size * (critical ? 0.95 : 0.8)))
  m.zram.memUsed = Math.max(m.zram.memUsed, Math.round(m.zram.used / 3))
  m.memory.available = Math.min(m.memory.available, Math.round(m.memory.total * (critical ? 0.03 : 0.09)))
  if (critical) {
    // Only a machine with a swapfile can page to it.
    if (m.disk.size > 0) {
      m.disk.used = Math.min(m.disk.size, Math.max(m.disk.used, 700 * MIB))
      m.disk.growth = Math.max(m.disk.growth || 0, 128 * MIB)
    }
    m.psi.someAvg10 = Math.max(m.psi.someAvg10, 22)
  }
  m.simulated = name
  return m
}

var PARKED_KEY = /^(munin|hproj):[A-Za-z0-9._-]{1,128}$/

function validParkedKey(key) { return typeof key === "string" && PARKED_KEY.test(key) }

// The figure the bar shows beside its glyph while alerting: the number
// behind the most serious reason, so the bar never shows a calm zram 10 %
// while memory runs out. Returns { kind, value }: "used" and "zram" and
// "psi" are percentages, "swap" is bytes.
function barFigure(m, reasons) {
  var top = reasons && reasons.length ? reasons[0] : "zram"
  if (!m) return { kind: "zram", value: 0 }
  if (top === "available" && m.memory && m.memory.total > 0)
    return { kind: "used", value: 100 - 100 * m.memory.available / m.memory.total }
  if (top === "swap" && m.disk) return { kind: "swap", value: m.disk.used }
  if (top === "psi" && m.psi) return { kind: "psi", value: m.psi.someAvg10 }
  return { kind: "zram", value: zramPercent(m) }
}

// How long until the next sample. Reading /proc is cheap, so once available
// memory is under twice the warning line, or an alert is up, munin samples
// every second: fast enough to see a runaway process cross the warning band.
function pollMs(m, level, c) {
  var slow = c.pollSeconds * 1000
  if (level !== LEVEL_OK) return 1000
  if (m && m.memory && m.memory.available < 2 * availableLines(m.memory, c).warn) return 1000
  return slow
}

// The reasons to show for a level. While a level is held up by the calm
// period, the measurement alone would say "nothing wrong" under a red title
// and a 0 % bar; the reasons that raised the level stay until it falls.
function shownReasons(previous, measured, shownLevel) {
  if (shownLevel > measured.level && previous && previous.length) return previous
  return measured.reasons
}
