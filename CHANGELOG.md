# Changelog

## 0.1.0 (unreleased)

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
- English and Norwegian.
