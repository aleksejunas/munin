# Changelog

## 0.2.0 (unreleased)

Calmer alerts. 0.1 judged how full things were and complained on busy
machines that ran fine.

- Levels follow what says the machine is in trouble now: little available
  memory, PSI stalls, and disk swap growing in the last minute. Pages that
  sit in swap, a full zram on its own, and a big `/tmp` no longer alert;
  the panel still shows them. Full zram turns low memory critical.
- Only the critical level sends a notification; a warning colours the bar.
  `notifyWarning` brings warning notifications back.
- New defaults: warning below 10 % available, critical below 6 %, but never
  below 768 MiB and 384 MiB, since the page cache can run out between two
  samples on any machine. 30 minutes between repeated alerts, and a level
  falls after 30 calm seconds.
- Settings: `zramWarnPercent`, `zramCritPercent`, `swapWarnMiB`,
  `swapCritMiB` and `tmpWarnMiB` are gone; `zramFullPercent`,
  `swapGrowthMiB` and `notifyWarning` are new.
- The panel's disk swap shows how much it grew in the last minute.

## 0.1.1 (2026-12-18)

Fixes from the marketplace review of 0.1.0.

- A partial restore no longer deletes the parked layout. It is kept until
  every tab, pane and session is back, and the panel says how many steps
  failed.
- Force's second click only fires for the exact processes it was armed for.
  A refreshed list that changes them disarms it.
- Scratchpad cleanup deletes nothing when it cannot tell whether a folder is
  in use: when processes cannot be listed, or when one of your processes
  hides its open files. The panel names the process.

## 0.1.0 (2026-12-17)

First public version.

- Bar widget, service and panel that warn about memory pressure before the
  machine pages to disk: zram fill, disk swap, PSI and the size of `/tmp`.
- Notification and an automatic panel at the critical level, with cooldown
  and a 15-minute snooze. The automatic panel never takes the keyboard.
- Park and restore herdr workspaces (through `hproj` when it is installed).
- Quit or force-quit the biggest apps, grouped by process tree, with
  pidfd-based signalling and a protected list for the desktop itself.
- Delete old Claude Code scratchpads in `/tmp/claude-$UID/s` that nothing
  has open.
- IPC through `omarchy-shell munin`: open, close, toggle, status, refresh,
  snooze, unsnooze, simulate and resetAlerts.
- Warns on low available memory as well, sampling every second when memory
  gets tight; tested under real pressure on a stock Omarchy VM.
- English and Norwegian.
