# munin

Odin's raven of memory, for the Omarchy bar. munin watches memory pressure
and warns *before* your machine starts paging to disk, then gives you ways
to win the memory back: park idle herdr workspaces, quit the biggest apps
and clear old Claude Code scratchpads.

![munin at the critical level](preview.png)

## Why another memory plugin

Most memory widgets show one number, how full RAM is. On Omarchy, memory
runs out in stages: zram compresses what doesn't fit, a swapfile (if you
have one) takes the rest, and the kernel starts stalling programs. munin
watches each stage and warns at the first one that looks wrong:

1. **available memory**, as a share of RAM
2. **zram** fill, against the size of the zram device
3. **disk swap** in use, which is when things get slow
4. **PSI** (`/proc/pressure/memory`), the time tasks spend waiting on memory
5. **`/tmp`**, which lives in RAM

It turns yellow at the warning level and red at critical. At critical it
sends a notification and opens its panel, without taking your keyboard.

## Install

```sh
omarchy plugin add https://github.com/aleksejunas/munin --enable
omarchy bar put io.github.aleksejunas.munin --section right
```

Remove it again with:

```sh
omarchy plugin remove io.github.aleksejunas.munin
```

Needs Python 3 and coreutils, which Omarchy ships. herdr and `hproj` are
optional; without herdr the workspace section is hidden.

## Use

- **Left click** opens the panel. **Right click** snoozes alerts for 15
  minutes, or ends a snooze.
- In the panel: **Esc** closes, **R** refreshes, **S** snoozes.
- **Park** closes a herdr workspace and saves its layout. **Restore** opens
  it again and resumes the Claude Code sessions in it.
- **Quit** asks an app to end (SIGTERM). **Force** kills it (SIGKILL) on a
  second click.
- **Clean** deletes scratchpads in `/tmp/claude-$UID/s` that are older than
  the configured age and that nothing has open. If a process hides its open
  files from munin, nothing is deleted and the panel names the process.

The lists stop moving while the pointer is over them, so a click lands on
the row it aimed at.

## Settings

Change them in the bar settings, on munin's entry.

| Setting           | Default | Meaning                                    |
| ----------------- | ------- | ------------------------------------------ |
| `availWarnPercent`| 15      | Warn below this much available memory (%)  |
| `availCritPercent`| 7       | Critical below this much available (%)     |
| `zramWarnPercent` | 75      | Warn when zram is this full (%)            |
| `zramCritPercent` | 90      | Critical when zram is this full (%)        |
| `swapWarnMiB`     | 100     | Warn when disk swap holds more (MiB)       |
| `swapCritMiB`     | 512     | Critical when disk swap holds more (MiB)   |
| `tmpWarnMiB`      | 1536    | Warn when `/tmp` holds more (MiB)          |
| `psiWarn`         | 5       | Warn at PSI some avg10 (%)                 |
| `psiCrit`         | 15      | Critical at PSI some avg10 (%)             |
| `notify`          | true    | Notify when the level rises                |
| `autoOpen`        | true    | Open the panel by itself at critical       |
| `cooldownMinutes` | 10      | Minutes between repeated alerts            |
| `pollSeconds`     | 4       | Seconds between samples (1 when tight)     |
| `scratchAgeHours` | 12      | Scratchpads count as old after (hours)     |
| `processCount`    | 8       | Apps listed in the panel                   |

## IPC and a hotkey

```sh
omarchy-shell munin toggle        # open or close the panel
omarchy-shell munin status        # level and numbers as JSON
omarchy-shell munin snooze 30     # no alerts for 30 minutes
omarchy-shell munin unsnooze
omarchy-shell munin simulate critical   # try the alert; "off" or 10 min ends it
omarchy-shell munin resetAlerts   # forget cooldowns, for testing
```

None of these quit, park or delete anything. To open munin with a key, add
this to `~/.config/hypr/bindings.conf`:

```ini
bindd = SUPER ALT, M, munin, exec, omarchy-shell munin toggle
```

## Security

munin has no network access, never asks for elevated rights, runs every
command as an argument list and signals processes through pidfds after
checking their start time. See [SECURITY.md](SECURITY.md) for the details
and how to report a problem.

## Development

```sh
node --test tests/model.test.mjs tests/fuzz.test.mjs
python3 -I tests/test_helper.py
python3 -I tests/fuzz_helper.py
python3 -I tests/check_repo.py
omarchy plugin validate .
```

A pre-push hook runs the same tests before anything leaves your machine.
Turn it on once per clone:

```sh
git config core.hooksPath .githooks
```

CI runs the tests on every push, plus the marketplace's own security scan;
`tests/marketplace_baseline.mjs` explains how to run that by hand. A weekly
job installs munin on the current Omarchy release in a VM and fills its
memory for real (`tests/vm/`).

## Releasing

Write the notes under `## X.Y.Z (unreleased)` in `CHANGELOG.md`, then:

```sh
.github/scripts/release X.Y.Z
```

It runs every test, bumps the version, tags and pushes, waits for CI, and
then shows the marketplace's verification request for the new commit,
sending it only if you say yes. `.github/scripts/release --verify` does
that last step alone for the newest tag.

## License

[MIT](LICENSE)
