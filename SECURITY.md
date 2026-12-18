# Security

munin runs inside the Omarchy shell, unsandboxed, with your user's rights.
It can end processes and delete folders, so it is built to refuse rather
than guess.

## Reporting a problem

Please report vulnerabilities privately through GitHub's
[private vulnerability reporting][report], not in a public issue. You will
get an answer within a week.

[report]: https://github.com/aleksejunas/munin/security/advisories/new

## What munin does and does not do

- **No network.** munin never opens a connection and downloads nothing.
- **No elevated rights.** It never asks for root and touches only your own
  processes and files.
- **No shell strings.** Every command runs as an argument list. The only
  command text munin builds is `claude --resume <uuid>` when it restores a
  parked herdr pane, and the uuid must be a well-formed UUID.
- **Nothing destructive over IPC.** `omarchy-shell munin ...` can open,
  close, snooze, refresh and simulate. Quitting apps, parking workspaces and
  deleting scratchpads need a click in the panel.
- **No keyboard theft.** When munin opens the panel by itself it does not
  take keyboard focus, and no key in the panel does anything destructive.

## Ending processes

- The panel sends a process group's PIDs together with each process's start
  time. The helper opens a pidfd for each PID first, then checks that the
  process is still yours, still has that start time and is not protected,
  and only then signals through the pidfd. A recycled PID is never hit.
- Protected: Hyprland, the Omarchy shell, herdr, systemd and its helpers,
  uwsm, portals, D-Bus, polkit, terminal multiplexers, sshd and munin
  itself. A process named like one of them is treated as one. The list only
  protects; renaming a process can make it unkillable from munin, never
  killable.
- Force-quit needs a second click within four seconds, on the same
  processes: the confirmation names them, and a refreshed list that adds,
  drops or replaces one disarms it.

## Deleting scratchpads

- Only folders directly under `/tmp/claude-$UID/s` are candidates, and only
  when that folder and its parent are yours, are not symlinks and are not
  writable by anyone else.
- A candidate must have been untouched for the configured age, have no
  open file or working directory in any of your processes, and have a name
  of plain characters.
- If munin cannot tell whether a folder is in use, it deletes nothing: when
  it cannot list processes, or when one of your processes refuses to show
  its open files (a program with file capabilities, such as btop). The
  panel names the process. Only `systemd --user` and its `(sd-pam)` helper
  are exempt; they run none of your code and are in every session.
- Deletion uses Python's symlink-safe `shutil.rmtree` and checks the folder
  again right before it starts.

## Parked workspaces

- A restore deletes the saved layout only when every tab, pane and session
  came back. After a partial restore the layout stays, and the panel says
  how many steps failed.

- Saved layouts live in `~/.local/state/munin/parked` (folder 0700, files
  0600), are written with `O_EXCL | O_NOFOLLOW` and read with `O_NOFOLLOW`
  and a size cap. Paths that are not clean, existing folders fall back to
  your home folder.

## Tests

- `tests/test_helper.py` attacks the helper with real child processes,
  hostile process names, symlink swaps, foreign folder modes, recycled
  start times, corrupt and linked state files, and a fake herdr that parses
  options exactly like the real one and returns hostile JSON.
- `tests/fuzz_helper.py` and `tests/fuzz.test.mjs` feed every parser, every
  command and the level logic random and hostile input from a fixed seed,
  and check that nothing raises, nothing unclean reaches the panel, nothing
  but `claude --resume <uuid>` is ever run, and no signal is ever sent to a
  process that was not named exactly.
- `tests/check_repo.py` keeps every text field plain and every runtime file
  free of what the marketplace's security baseline flags.
- CI runs all of these on every push, plus the marketplace's own security
  baseline, CodeQL and shellcheck; weekly, a VM test fills memory on the
  current Omarchy release and checks that munin warns, then goes critical,
  before the kernel has to kill anything.

## Limits

- The Omarchy marketplace's verification is a static check of one commit,
  not an audit.
- When `hproj` is installed, parking and restoring go through it, so munin
  trusts `hproj`.
- An idle Claude Code session keeps no files open in its scratchpad. If it
  has been untouched for longer than `scratchAgeHours`, munin may offer to
  delete it.
