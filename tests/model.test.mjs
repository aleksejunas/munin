// Run: node --test tests/model.test.mjs
// Loads Model.js (a QML .pragma library) as plain JavaScript.
import { test } from "node:test"
import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import vm from "node:vm"

const source = readFileSync(new URL("../Model.js", import.meta.url), "utf8")
  .replace(/^\.pragma library\s*/, "")
const M = {}
vm.runInNewContext(source + "\nObject.assign(out, this)", { out: M })
// Values from the vm realm carry its prototypes; compare them as plain data.
const plain = (v) => JSON.parse(JSON.stringify(v))

const GiB = 1024 ** 3
const MiB = 1024 ** 2
const cfg = M.config(null)

function metrics({ zramUsed = 0, disk = 0, tmp = 0, psi = 0 } = {}) {
  return {
    memory: { total: 16 * GiB, available: 8 * GiB },
    zram: { size: 8 * GiB, used: zramUsed, memUsed: 0 },
    disk: { size: 16 * GiB, used: disk },
    tmp: { size: 8 * GiB, used: tmp },
    psi: { someAvg10: psi, fullAvg10: 0 }
  }
}

test("parses /proc/swaps into zram and disk swap", () => {
  const text = "Filename\tType\tSize\tUsed\tPriority\n" +
    "/swap/swapfile                          file\t\t16082020\t47644\t\t0\n" +
    "/dev/zram0                              partition\t8037884\t\t330740\t\t100\n"
  const s = M.parseSwaps(text)
  assert.equal(s.zram.name, "/dev/zram0")
  assert.equal(s.zram.size, 8037884 * 1024)
  assert.equal(s.disk.used, 47644 * 1024)
})

test("parses mm_stat, PSI, meminfo and statfs", () => {
  assert.deepEqual(plain(M.parseMmStat("124743680 56950420 60334080 0 4078780416 14")),
    { orig: 124743680, compressed: 56950420, memUsed: 60334080 })
  const psi = M.parsePsi("some avg10=12.50 avg60=1.00 avg300=0.00 total=1\nfull avg10=3.10 avg60=0 avg300=0 total=1\n")
  assert.equal(psi.someAvg10, 12.5)
  assert.equal(psi.fullAvg10, 3.1)
  const mem = M.parseMeminfo("MemTotal:       16076792 kB\nMemAvailable:   10135568 kB\n")
  assert.equal(mem.available, 10135568 * 1024)
  assert.deepEqual(plain(M.parseStatfs("2009600 1987470 4\n")), { size: 2009600 * 4, used: 22130 * 4 })
  assert.deepEqual(plain(M.parseStatfs("garbage")), { size: 0, used: 0 })
})

test("levels follow the default thresholds", () => {
  assert.equal(M.evaluate(metrics(), cfg).level, M.LEVEL_OK)
  assert.equal(M.evaluate(metrics({ zramUsed: 0.76 * 8 * GiB }), cfg).level, M.LEVEL_WARNING)
  assert.equal(M.evaluate(metrics({ disk: 101 * MiB }), cfg).level, M.LEVEL_WARNING)
  assert.equal(M.evaluate(metrics({ tmp: 1537 * MiB }), cfg).level, M.LEVEL_WARNING)
  assert.equal(M.evaluate(metrics({ zramUsed: 0.9 * 8 * GiB }), cfg).level, M.LEVEL_CRITICAL)
  assert.equal(M.evaluate(metrics({ disk: 513 * MiB }), cfg).level, M.LEVEL_CRITICAL)
  const r = M.evaluate(metrics({ psi: 15, tmp: 2 * GiB }), cfg)
  assert.equal(r.level, M.LEVEL_CRITICAL)
  assert.deepEqual(plain(r.reasons), ["psi", "tmp"])
})

test("falling levels wait for calm samples, rising ones don't", () => {
  assert.deepEqual(plain(M.nextLevel(0, 2, 0, 3)), { level: 2, calm: 0 })
  assert.deepEqual(plain(M.nextLevel(2, 0, 0, 3)), { level: 2, calm: 1 })
  assert.deepEqual(plain(M.nextLevel(2, 0, 2, 3)), { level: 0, calm: 0 })
})

test("alerts respect cooldown, snooze and settings", () => {
  const now = 10_000_000
  const fresh = { lastNotified: {}, lastAutoOpen: 0, snoozeUntil: 0 }
  assert.deepEqual(plain(M.alertsFor(0, 2, now, cfg, fresh)), { notify: true, open: true })
  assert.deepEqual(plain(M.alertsFor(0, 1, now, cfg, fresh)), { notify: true, open: false })
  assert.deepEqual(plain(M.alertsFor(2, 1, now, cfg, fresh)), { notify: false, open: false })
  assert.deepEqual(plain(M.alertsFor(0, 2, now, cfg, { ...fresh, snoozeUntil: now + 1 })), { notify: false, open: false })
  const recent = { lastNotified: { 2: now - 60_000 }, lastAutoOpen: now - 60_000 }
  assert.deepEqual(plain(M.alertsFor(1, 2, now, cfg, recent)), { notify: false, open: false })
  const quiet = M.config({ notify: false, autoOpen: false })
  assert.deepEqual(plain(M.alertsFor(0, 2, now, quiet, fresh)), { notify: false, open: false })
})

test("settings are clamped and critical never sits below warning", () => {
  const c = M.config({ zramWarnPercent: 95, zramCritPercent: 50, pollSeconds: 0, swapCritMiB: "x" })
  assert.equal(c.zramCritPercent, 95)
  assert.equal(c.pollSeconds, 2)
  assert.equal(c.swapCritMiB, 512)
})

test("finds the widget entry in the bar layout", () => {
  const bar = { layout: { right: [{ id: "x" }, { id: "io.github.aleksejunas.munin", swapWarnMiB: 200 }] } }
  assert.equal(M.config(M.findEntry(bar, "io.github.aleksejunas.munin")).swapWarnMiB, 200)
  assert.equal(M.findEntry(null, "io.github.aleksejunas.munin"), null)
})

test("markup-shaped and hostile values are neutralised before display or use", () => {
  // Text sinks are PlainText; plain() additionally strips control characters
  // and bounds length.
  const tag = '<img src="https://example.invalid/tracker">'
  assert.equal(M.plain(tag + "\u0007\n", 200), tag)
  assert.equal(M.plain("x".repeat(500), 64).length, 64)
  assert.equal(M.validWorkspaceId("w3"), true)
  for (const bad of ["w3;rm -rf ~", "$(id)", "", "w", "../w3", tag])
    assert.equal(M.validWorkspaceId(bad), false, bad)
  assert.deepEqual(plain(M.validTargets(["123:456", "0:1", "1:2;x", "$(id)", 7, "99:0"])), ["123:456", "99:0"])
  assert.equal(M.parseHelper("not json"), null)
})

test("formats bytes", () => {
  assert.equal(M.bytes(1.5 * GiB), "1.5 GiB")
  assert.equal(M.bytes(512 * MiB), "512 MiB")
  assert.equal(M.bytes(12 * GiB), "12 GiB")
})

test("PLUGIN_ID matches the manifest", () => {
  const manifest = JSON.parse(readFileSync(new URL("../manifest.json", import.meta.url), "utf8"))
  assert.equal(M.PLUGIN_ID, manifest.id)
})

test("simulate reaches each level and leaves real data alone", () => {
  const real = metrics()
  const warn = M.simulate("warning", real)
  const crit = M.simulate("critical", real)
  assert.equal(M.evaluate(warn, cfg).level, M.LEVEL_WARNING)
  assert.equal(M.evaluate(crit, cfg).level, M.LEVEL_CRITICAL)
  assert.equal(crit.simulated, "critical")
  assert.equal(real.zram.used, 0)
  assert.equal(M.simulate("off", real), null)
  assert.equal(M.simulate("<b>", real), null)
  assert.equal(M.evaluate(M.simulate("critical", null), cfg).level, M.LEVEL_CRITICAL)
})

test("parked keys are validated like the helper does", () => {
  assert.equal(M.validParkedKey("munin:draupnir-1797497413"), true)
  assert.equal(M.validParkedKey("hproj:Work_Code_Projects_frigg"), true)
  for (const bad of ["munin:../x", "evil:x", "munin:", "munin:a/b", "munin:a\n", "hproj:" + "x".repeat(200), 7])
    assert.equal(M.validParkedKey(bad), false, String(bad))
})

// Found on a stock Omarchy VM (zram only, no swapfile): with 210 MiB of
// 3.9 GiB available munin still said ok, because zram was only 12 % full
// and PSI was calm until the very end.
test("little available memory raises the level even when zram is calm", () => {
  const c = M.config(null)
  const total = 4091686912
  const at = (available) => M.evaluate({
    memory: { total, available },
    zram: { size: total, used: 485 * 1048576, memUsed: 200 * 1048576 },
    disk: { size: 0, used: 0 },
    psi: { someAvg10: 0.3, fullAvg10: 0 },
    tmp: { size: 0, used: 0 },
  }, c)
  assert.equal(at(total * 0.5).level, M.LEVEL_OK)
  assert.equal(at(918 * 1048576).level, M.LEVEL_OK)
  assert.equal(at(Math.round(total * 0.09)).level, M.LEVEL_WARNING)
  assert.deepEqual(plain(at(Math.round(total * 0.09)).reasons), ["available"])
  assert.equal(at(210 * 1048576).level, M.LEVEL_CRITICAL)
  assert.equal(at(210 * 1048576).reasons[0], "available")
})

test("available thresholds are clamped and ordered", () => {
  const c = M.config({ availWarnPercent: 3, availCritPercent: 8 })
  assert.ok(c.availCritPercent <= c.availWarnPercent)
  assert.equal(M.config({ availWarnPercent: 0 }).availWarnPercent >= 1, true)
})

test("simulating on a machine without a swapfile invents no disk swap", () => {
  const real = { memory: { total: 4 * 2 ** 30, available: 3 * 2 ** 30 }, zram: { size: 4 * 2 ** 30, used: 0, memUsed: 0 },
    disk: { size: 0, used: 0 }, psi: { someAvg10: 0 }, tmp: { size: 0, used: 0 } }
  const m = M.simulate("critical", real)
  assert.equal(m.disk.used, 0)
  assert.equal(M.evaluate(m, M.config(null)).level, M.LEVEL_CRITICAL)
})

test("the bar shows the number behind the most serious reason", () => {
  const m = { memory: { total: 4000, available: 87 }, zram: { size: 4000, used: 400 },
    disk: { size: 0, used: 0 }, psi: { someAvg10: 8.5 }, tmp: { used: 9 } }
  const r = M.evaluate(m, M.config(null)).reasons
  const f = M.barFigure(m, r)
  assert.equal(f.kind, "used")
  assert.ok(f.value > 97)
  assert.deepEqual(plain(M.barFigure(m, ["zram"])), { kind: "zram", value: 10 })
  assert.deepEqual(plain(M.barFigure(m, ["swap"])), { kind: "swap", value: 0 })
  assert.equal(M.barFigure(null, []).kind, "zram")
})

// Found on the VM: a process eating 100 MiB/s crossed the whole warning
// band (15 % to 7 % of 3.9 GiB) between two samples four seconds apart.
test("sampling speeds up once memory gets tight or an alert is up", () => {
  const c = M.config(null)
  const m = (availPercent) => ({ memory: { total: 1000, available: availPercent * 10 } })
  assert.equal(M.pollMs(m(60), M.LEVEL_OK, c), 4000)
  assert.equal(M.pollMs(m(24), M.LEVEL_OK, c), 1000)
  assert.equal(M.pollMs(m(60), M.LEVEL_WARNING, c), 1000)
  assert.equal(M.pollMs(null, M.LEVEL_OK, c), 4000)
  assert.equal(M.pollMs(m(60), M.LEVEL_OK, M.config({ pollSeconds: 10 })), 10000)
})

// Found on the VM: after the pressure eased, the panel said "running out of
// memory" over "nothing to worry about", and the bar said 0 %.
test("reasons stay while the level is held up by the calm period", () => {
  const calm = { level: M.LEVEL_OK, reasons: [] }
  assert.deepEqual(plain(M.shownReasons(["available"], calm, M.LEVEL_CRITICAL)), ["available"])
  assert.deepEqual(plain(M.shownReasons(["available"], calm, M.LEVEL_OK)), [])
  const now = { level: M.LEVEL_WARNING, reasons: ["psi"] }
  assert.deepEqual(plain(M.shownReasons(["available"], now, M.LEVEL_WARNING)), ["psi"])
})

// A simulation must never hide real pressure: "simulate warning" on a
// machine that is really critical has to stay critical.
test("a simulation only ever makes things look worse", () => {
  const c = M.config(null)
  const total = 4 * 2 ** 30
  const real = { memory: { total, available: Math.round(total * 0.02) },
    zram: { size: total, used: Math.round(total * 0.97), memUsed: 1 * 2 ** 30 },
    disk: { size: 8 * 2 ** 30, used: 2 * 2 ** 30 }, psi: { someAvg10: 40 }, tmp: { size: 0, used: 0 } }
  const sim = M.simulate("warning", real)
  assert.equal(M.evaluate(real, c).level, M.LEVEL_CRITICAL)
  assert.equal(M.evaluate(sim, c).level, M.LEVEL_CRITICAL)
  assert.ok(sim.memory.available <= real.memory.available)
  assert.ok(sim.zram.used >= real.zram.used)
  assert.ok(sim.psi.someAvg10 >= real.psi.someAvg10)
  assert.ok(sim.disk.used >= real.disk.used)
})

// Marketplace review of 0.1.0: Force was armed for an app group, and the
// second click killed whatever the refreshed group held by then. The
// confirmation names the exact processes, and a new list disarms it.
test("a Force confirmation is bound to the exact processes it was armed for", () => {
  const app = { key: "app:firefox", targets: ["200:9", "100:7"] }
  const armed = M.killConfirmKey(app)
  assert.ok(armed.startsWith("kill:"))
  assert.equal(M.killConfirmKey({ key: "app:firefox", targets: ["100:7", "200:9"] }), armed)
  for (const changed of [["100:7"], ["100:7", "200:9", "300:1"], ["100:8", "200:9"]])
    assert.notEqual(M.killConfirmKey({ key: "app:firefox", targets: changed }), armed, changed.join())
  assert.equal(M.killConfirmKey({ key: "app:firefox", targets: [] }), "")
  assert.equal(M.killConfirmKey({ key: "app:firefox", targets: ["$(id)"] }), "")
  assert.equal(M.killConfirmKey(null), "")

  assert.equal(M.confirmStillValid(armed, [app]), true)
  assert.equal(M.confirmStillValid(armed, [{ key: "app:firefox", targets: ["100:7", "200:9", "300:1"] }]), false)
  assert.equal(M.confirmStillValid(armed, []), false)
  assert.equal(M.confirmStillValid(armed, null), false)
  assert.equal(M.confirmStillValid("", []), true)
  assert.equal(M.confirmStillValid("forget:munin:x", []), true)
})
