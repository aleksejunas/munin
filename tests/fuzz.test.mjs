// Run: node --test tests/fuzz.test.mjs
// Feeds every parser and the level logic random and hostile input, with a
// fixed seed (FUZZ_SEED to change it, FUZZ_RUNS for more). Nothing may
// throw, and what comes out must keep its shape: finite, non-negative
// numbers, valid levels, plain strings without control characters.
import { test } from "node:test"
import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import vm from "node:vm"

const source = readFileSync(new URL("../Model.js", import.meta.url), "utf8")
  .replace(/^\.pragma library\s*/, "")
const M = {}
vm.runInNewContext(source + "\nObject.assign(out, this)", { out: M })

const SEED = Number(process.env.FUZZ_SEED || 20261217)
const RUNS = Number(process.env.FUZZ_RUNS || 3000)

// mulberry32: small, fast and the same everywhere.
function rng(seed) {
  let a = seed >>> 0
  return () => {
    a = (a + 0x6d2b79f5) >>> 0
    let t = a
    t = Math.imul(t ^ (t >>> 15), t | 1)
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61)
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

const NASTY_NUMBERS = ["0", "-1", "1e309", "-1e309", "NaN", "Infinity", "9".repeat(40),
  "0x10", "1e-400", "", " ", "18446744073709551616", "-0", "1.5e3", "١٢٣"]
const NASTY_TEXT = ["<b>x</b>", "‮", "\u0000", "\n\n", "\t", "%1%2", "\\", "\"", "'",
  "$(id)", "`id`", "${x}", "<img src=x>", "\ud800", "🧠", "a".repeat(5000)]

function generator(random) {
  const pick = (list) => list[Math.floor(random() * list.length)]
  const int = (n) => Math.floor(random() * n)
  const number = () => {
    switch (int(6)) {
      case 0: return pick(NASTY_NUMBERS)
      case 1: return String(int(1e6))
      case 2: return String(-int(1e6))
      case 3: return String(random() * 1e12)
      case 4: return String(2 ** int(70))
      default: return String(int(100))
    }
  }
  const text = () => {
    let out = ""
    const n = int(40)
    for (let i = 0; i < n; i++) {
      switch (int(5)) {
        case 0: out += pick(NASTY_TEXT); break
        case 1: out += String.fromCharCode(int(0x3000)); break
        case 2: out += pick([" ", "\t", "\n", ":", "=", "/"]); break
        default: out += number()
      }
    }
    return out
  }
  const value = (depth = 0) => {
    switch (int(depth > 2 ? 6 : 9)) {
      case 0: return null
      case 1: return undefined
      case 2: return random() < 0.5
      case 3: return Number(number())
      case 4: return text()
      case 5: return number()
      case 6: { const a = []; for (let i = int(4); i > 0; i--) a.push(value(depth + 1)); return a }
      default: {
        const o = {}
        for (let i = int(5); i > 0; i--) o[pick(["total", "available", "size", "used", "memUsed",
          "someAvg10", "pollSeconds", "zramFullPercent", "swapGrowthMiB", "availCritPercent", "level", "auto",
          "name", "__proto__", "constructor", text().slice(0, 8)])] = value(depth + 1)
        return o
      }
    }
  }
  // Text shaped like the real file, with fields swapped for nasty ones.
  const shaped = {
    meminfo: () => ["MemTotal", "MemAvailable", "Shmem", "SwapTotal", pick(NASTY_TEXT)]
      .map((k) => `${k}: ${number()} ${pick(["kB", "", "MB", text().slice(0, 3)])}`).join("\n"),
    swaps: () => "Filename\tType\tSize\tUsed\tPriority\n" + Array.from({ length: int(5) }, () =>
      [pick(["/dev/zram0", "/swap/swapfile", "/dev/zram9", text().slice(0, 12), "/dev/zram0\n"]),
        pick(["partition", "file", text().slice(0, 6)]), number(), number(), number()].join("\t")).join("\n"),
    mmStat: () => Array.from({ length: int(10) }, number).join(pick([" ", "  ", "\t", "\n"])),
    psi: () => ["some", "full", pick(NASTY_TEXT)].map((k) =>
      `${k} avg10=${number()} avg60=${number()} avg300=${number()} total=${number()}`).join("\n"),
    statfs: () => [number(), number(), number()].join(pick([" ", "\n", ""])),
  }
  return { pick, int, number, text, value, shaped }
}

const LEVELS = new Set([M.LEVEL_OK, M.LEVEL_WARNING, M.LEVEL_CRITICAL])

function assertCleanNumbers(object, path = "") {
  if (object === null || object === undefined) return
  if (typeof object === "number") {
    assert.ok(Number.isFinite(object), `${path} is ${object}`)
    assert.ok(object >= 0, `${path} is negative: ${object}`)
    return
  }
  if (typeof object === "object")
    for (const [key, v] of Object.entries(object)) assertCleanNumbers(v, `${path}.${key}`)
}

test(`parsers survive hostile text (seed ${SEED}, ${RUNS} runs)`, () => {
  const g = generator(rng(SEED))
  for (let i = 0; i < RUNS; i++) {
    const inputs = {
      meminfo: i % 2 ? g.shaped.meminfo() : g.text(),
      swaps: i % 2 ? g.shaped.swaps() : g.text(),
      mmStat: i % 2 ? g.shaped.mmStat() : g.text(),
      psi: i % 2 ? g.shaped.psi() : g.text(),
      statfs: i % 2 ? g.shaped.statfs() : g.text(),
    }
    const context = `run ${i}: ${JSON.stringify(inputs).slice(0, 300)}`
    try {
      const memory = M.parseMeminfo(inputs.meminfo)
      const swaps = M.parseSwaps(inputs.swaps)
      const mm = M.parseMmStat(inputs.mmStat)
      const psi = M.parsePsi(inputs.psi)
      const tmp = M.parseStatfs(inputs.statfs)
      for (const parsed of [memory, swaps, mm, psi, tmp]) assertCleanNumbers(parsed)
      const m = { time: 1, memory, zram: swaps && swaps.zram, disk: swaps && swaps.disk, psi, tmp }
      const percent = M.zramPercent(m)
      assert.ok(Number.isFinite(percent) && percent >= 0, `zramPercent ${percent}`)
      const result = M.evaluate(m, M.config(null))
      assert.ok(LEVELS.has(result.level))
      const figure = M.barFigure(m, result.reasons)
      assert.ok(Number.isFinite(figure.value), `barFigure ${figure.value}`)
      assert.ok(Number.isFinite(M.pollMs(m, result.level, M.config(null))))
    } catch (error) {
      error.message = `${error.message}\n${context}`
      throw error
    }
  }
})

test(`settings and helper output survive hostile values (seed ${SEED})`, () => {
  const g = generator(rng(SEED + 1))
  const keys = Object.keys(M.DEFAULTS)
  for (let i = 0; i < RUNS; i++) {
    const entry = g.value()
    const context = `run ${i}: ${JSON.stringify(entry)?.slice(0, 300)}`
    try {
      const c = M.config(entry && typeof entry === "object" ? entry : { [g.pick(keys)]: entry })
      for (const key of keys) {
        assert.equal(typeof c[key], typeof M.DEFAULTS[key], `${key} is ${c[key]}`)
        if (typeof c[key] === "number") assert.ok(Number.isFinite(c[key]), `${key} is ${c[key]}`)
      }
      assert.ok(c.zramFullPercent >= 50 && c.zramFullPercent <= 100)
      assert.ok(c.swapGrowthMiB >= 1)
      assert.ok(c.availCritPercent <= c.availWarnPercent)
      assert.ok(c.pollSeconds >= 1)

      const parsed = M.parseHelper(g.int(2) ? JSON.stringify(entry) : g.text())
      assert.ok(parsed === null || typeof parsed === "object")

      for (const v of [entry, g.text(), g.number()]) {
        const p = M.plain(v, 80)
        assert.equal(typeof p, "string")
        assert.ok(p.length <= 80, `plain() returned ${p.length} chars`)
        assert.ok(!/[\u0000-\u001f\u007f‪-‮⁦-⁩]/.test(p), `plain() kept ${JSON.stringify(p)}`)
        assert.equal(typeof M.validWorkspaceId(v), "boolean")
        assert.equal(typeof M.validParkedKey(v), "boolean")
        const t = M.validTargets(Array.isArray(v) ? v : [v])
        assert.ok(Array.isArray(t) && t.every((x) => /^[1-9][0-9]{0,9}:[0-9]{1,20}$/.test(x)))
      }
    } catch (error) {
      error.message = `${error.message}\n${context}`
      throw error
    }
  }
})

test(`a simulation never lowers any real number (seed ${SEED})`, () => {
  const g = generator(rng(SEED + 2))
  const c = M.config(null)
  for (let i = 0; i < RUNS; i++) {
    const total = 2 ** (28 + g.int(8))
    const real = {
      time: 1,
      memory: { total, available: Math.round(total * g.int(101) / 100), shmem: 0 },
      zram: { size: total, used: Math.round(total * g.int(101) / 100), memUsed: g.int(1e9) },
      disk: g.int(2) ? { size: 0, used: 0, growth: 0 } : { size: 2 ** 33, used: g.int(2 ** 33), growth: g.int(2 ** 30) },
      psi: { someAvg10: g.int(10000) / 100, fullAvg10: 0 },
      tmp: { size: 2 ** 33, used: g.int(2 ** 31) },
    }
    for (const name of M.SIMULATIONS) {
      const sim = M.simulate(name, real)
      assert.ok(M.evaluate(sim, c).level >= M.evaluate(real, c).level, `run ${i} ${name}`)
      assert.ok(sim.memory.available <= real.memory.available)
      assert.ok(sim.zram.used >= real.zram.used)
      assert.ok(sim.disk.used >= real.disk.used && sim.disk.used <= Math.max(sim.disk.size, real.disk.used))
      assert.ok(sim.psi.someAvg10 >= real.psi.someAvg10)
      assert.ok((sim.disk.growth || 0) >= (real.disk.growth || 0))
    }
    assert.equal(M.simulate(g.text(), real), null)
  }
})

test(`disk swap growth stays bounded and never negative (seed ${SEED})`, () => {
  const g = generator(rng(SEED + 4))
  for (let i = 0; i < RUNS; i++) {
    let history = g.int(4) ? [] : g.value()
    let t = g.int(1e6)
    for (let step = 0; step < 40; step++) {
      t += g.int(5) ? g.int(5000) : -g.int(100000)
      const used = g.int(4) ? g.int(2 ** 34) : g.value()
      history = M.recordSwap(history, g.int(10) ? t : g.value(), used)
      const growth = M.swapGrowth(history)
      assert.ok(Number.isFinite(growth) && growth >= 0, `run ${i}: growth ${growth}`)
      assert.ok(!Array.isArray(history) || history.length <= 128)
    }
  }
})

test(`levels only fall after the calm period (seed ${SEED})`, () => {
  const g = generator(rng(SEED + 3))
  for (let i = 0; i < RUNS; i++) {
    let state = { level: g.int(3), calm: 0 }
    const settle = 1 + g.int(12)
    let calmRun = 0
    for (let step = 0; step < 30; step++) {
      const measured = g.int(3)
      const next = M.nextLevel(state.level, measured, state.calm, settle)
      assert.ok(LEVELS.has(next.level))
      if (measured >= state.level) assert.equal(next.level, measured)
      calmRun = measured < state.level ? calmRun + 1 : 0
      if (next.level < state.level) assert.ok(calmRun >= settle, `fell after ${calmRun} < ${settle}`)
      if (next.level !== state.level) calmRun = 0
      state = next
    }
  }
})
