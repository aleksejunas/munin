"""Adversarial tests for bin/munin. Run: python3 -I tests/test_helper.py

The only processes ever signalled are children this file starts itself.
herdr and hproj are replaced by fake executables that record their argv, and
every filesystem test runs in its own temporary directory.
"""

import errno
import importlib.machinery
import importlib.util
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

# Keep __pycache__ out of the plugin folder: the shell reloads on any change.
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
HELPER = os.path.join(HERE, "..", "bin", "munin")

loader = importlib.machinery.SourceFileLoader("munin", HELPER)
spec = importlib.util.spec_from_loader("munin", loader)
mg = importlib.util.module_from_spec(spec)
loader.exec_module(mg)

# Safe defaults for every test: no real herdr or hproj, and all state under a
# throwaway directory. Tests that need a tool or a folder patch it in.
SANDBOX = tempfile.mkdtemp(prefix="munin-test-")
mg.HERDR = ""
mg.HPROJ = ""
mg.PARKED_DIR = os.path.join(SANDBOX, "munin", "parked")
mg.HPROJ_PARKED_DIR = os.path.join(SANDBOX, "hproj", "parked")
mg.SCRATCH_PARENT = os.path.join(SANDBOX, "claude")
mg.SCRATCH_ROOT = os.path.join(SANDBOX, "claude", "s")

UUID = "6dbc47d1-bee5-40cb-8b87-92dd42f6e38a"
HOSTILE = [
    '<img src="https://example.invalid/tracker">',
    "$(rm -rf ~)",
    "`id`",
    "a; reboot",
    "x\n--focus",
    "‮evil",
    "../../etc/passwd",
    "-rf",
    "x" * 5000,
]


def child(code="import time; time.sleep(60)"):
    """A throwaway python child, optionally renaming itself first."""
    proc = subprocess.Popen([sys.executable, "-I", "-c", code])
    deadline = time.time() + 5
    while time.time() < deadline and mg.start_time(proc.pid) == 0:
        time.sleep(0.01)
    return proc


def renamed_child(comm):
    code = (f"open('/proc/self/comm', 'wb').write({comm.encode()!r}); "
            "import time; time.sleep(60)")
    proc = child(code)
    deadline = time.time() + 5
    while time.time() < deadline and mg.comm_of(proc.pid) in ("python3", "python"):
        time.sleep(0.01)
    return proc


def token(pid):
    return f"{pid}:{mg.start_time(pid)}"


def stop(proc):
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=5)


# ------------------------------------------------------------------ signals

class SignalTests(unittest.TestCase):
    def test_rejects_malformed_targets_without_signalling(self):
        with mock.patch.object(mg.signal, "pidfd_send_signal") as send:
            result = mg.cmd_signal(["TERM", "abc", "$(id)", "1;2", "0:1", "-1:0",
                                    "1:2:3", " 12:3", "99999999999:1"])
        self.assertEqual(result["sent"], [])
        self.assertTrue(all(s["reason"] in ("invalid", "gone") for s in result["skipped"]))
        send.assert_not_called()

    def test_rejects_unknown_signal(self):
        with mock.patch.object(mg.signal, "pidfd_send_signal") as send:
            self.assertFalse(mg.cmd_signal(["HUP", "1:1"])["ok"])
            self.assertFalse(mg.cmd_signal([])["ok"])
        send.assert_not_called()

    def test_never_signals_a_process_of_another_user(self):
        with mock.patch.object(mg.signal, "pidfd_send_signal") as send:
            result = mg.cmd_signal(["KILL", token(1)])
        self.assertEqual(result["skipped"][0]["reason"], "not-owned")
        send.assert_not_called()

    def test_terminates_an_owned_unprotected_child(self):
        proc = child()
        try:
            result = mg.cmd_signal(["TERM", token(proc.pid)])
            self.assertEqual(result["sent"], [proc.pid])
            self.assertEqual(proc.wait(timeout=5), -signal.SIGTERM)
        finally:
            stop(proc)

    def test_skips_a_recycled_start_time(self):
        proc = child()
        try:
            stale = f"{proc.pid}:{mg.start_time(proc.pid) + 1}"
            result = mg.cmd_signal(["KILL", stale])
            self.assertEqual(result["skipped"][0]["reason"], "recycled")
            self.assertIsNone(proc.poll())
        finally:
            stop(proc)

    def test_a_dead_process_is_gone_not_hit(self):
        proc = child()
        old = token(proc.pid)
        stop(proc)
        result = mg.cmd_signal(["KILL", old])
        self.assertEqual(result["sent"], [])
        self.assertIn(result["skipped"][0]["reason"], ("gone", "recycled"))

    def test_a_process_named_hyprland_is_protected(self):
        proc = renamed_child("Hyprland")
        try:
            self.assertEqual(mg.comm_of(proc.pid), "Hyprland")
            result = mg.cmd_signal(["KILL", token(proc.pid)])
            self.assertEqual(result["skipped"][0]["reason"], "protected")
            self.assertIsNone(proc.poll())
        finally:
            stop(proc)

    def test_never_signals_its_own_ancestors(self):
        with mock.patch.object(mg.signal, "pidfd_send_signal") as send:
            result = mg.cmd_signal(["TERM", token(os.getpid())])
        self.assertEqual(result["skipped"][0]["reason"], "protected")
        send.assert_not_called()

    def test_checks_identity_after_opening_the_pidfd(self):
        # The start time must be read after pidfd_open; a check before it would
        # leave a window for the PID to be recycled.
        proc = child()
        calls = []
        real_open, real_start = os.pidfd_open, mg.start_time
        try:
            with mock.patch.object(mg.os, "pidfd_open", side_effect=lambda p: calls.append("open") or real_open(p)), \
                 mock.patch.object(mg, "start_time", side_effect=lambda p: calls.append("start") or real_start(p)):
                mg.signal_target(f"{proc.pid}:{real_start(proc.pid)}", signal.SIGTERM, set())
            self.assertEqual(calls[0], "open")
            self.assertIn("start", calls[1:])
        finally:
            stop(proc)

    def test_caps_the_number_of_targets(self):
        with mock.patch.object(mg, "signal_target", return_value="gone") as target:
            mg.cmd_signal(["TERM"] + ["1:1"] * 500)
        self.assertEqual(target.call_count, 64)


class PatternTests(unittest.TestCase):
    def test_a_trailing_newline_never_passes(self):
        # Python's $ also matches before a final newline; every pattern must
        # anchor with \Z instead.
        for pattern, good in ((mg.WORKSPACE_ID, "wQ"), (mg.PANE_ID, "wQ:p1"),
                              (mg.PID_TOKEN, "12:34"), (mg.UUID, UUID),
                              (mg.PARKED_KEY, "munin:a")):
            self.assertTrue(pattern.match(good))
            self.assertIsNone(pattern.match(good + "\n"), pattern.pattern)


class ProtectedTests(unittest.TestCase):
    def test_desktop_names(self):
        for name in ("Hyprland", "quickshell", "herdr", "systemd-oomd", "pipewire",
                     "tmux: server", "polkit-agent-he", "kwalletd6", "xdg-desktop-por"):
            self.assertTrue(mg.is_protected(name, 999999, set()), name)
        for name in ("chromium", "claude", "python3", "zen-bin"):
            self.assertFalse(mg.is_protected(name, 999999, set()), name)


# ------------------------------------------------------------------ grouping

def proc_entry(pid, ppid, name, rss=100, protected=None, workspace=None, scope=""):
    return {"pid": pid, "ppid": ppid, "start": pid * 10, "name": name,
            "rss": rss * 1024 * 1024, "swap": 0,
            "protected": mg.is_protected(name, pid, set()) if protected is None else protected,
            "workspace": workspace, "scope": scope}


def table_of(*entries):
    return {e["pid"]: e for e in entries}


class GroupingTests(unittest.TestCase):
    def test_same_name_in_unrelated_trees_stays_apart(self):
        # The old comm grouping quit every python3 on the machine at once.
        table = table_of(
            proc_entry(1, 0, "systemd", protected=True),
            proc_entry(10, 1, "python3", rss=300),
            proc_entry(20, 1, "python3", rss=200),
        )
        groups = mg.app_groups(table, 10)
        self.assertEqual(sorted(g["count"] for g in groups if g["name"] == "python3"), [1, 1])

    def test_herdr_panes_group_per_pane_named_after_the_agent(self):
        table = table_of(
            proc_entry(1, 0, "herdr", protected=True),
            proc_entry(10, 1, "zsh", rss=5, workspace="wQ"),
            proc_entry(11, 10, "claude", rss=300, workspace="wQ"),
            proc_entry(12, 11, "node-MainThread", rss=400, workspace="wQ"),
            proc_entry(20, 1, "zsh", rss=5, workspace="w3"),
            proc_entry(21, 20, "claude", rss=200, workspace="w3"),
        )
        groups = {g["workspace"]: g for g in mg.app_groups(table, 10) if g["workspace"]}
        self.assertEqual(groups["wQ"]["name"], "claude")
        self.assertEqual(groups["wQ"]["count"], 3)
        self.assertEqual(groups["w3"]["count"], 2)

    def test_children_of_a_protected_process_are_not_listed_under_it(self):
        table = table_of(
            proc_entry(1, 0, "quickshell", rss=500),
            proc_entry(10, 1, "bash", rss=50),
            proc_entry(11, 10, "worker", rss=80),
        )
        groups = {g["name"]: g for g in mg.app_groups(table, 10)}
        self.assertTrue(groups["quickshell"]["protected"])
        self.assertEqual(groups["quickshell"]["targets"], [])
        self.assertEqual(groups["worker"]["count"], 2)

    def test_terminal_tabs_are_separate_groups(self):
        table = table_of(
            proc_entry(1, 0, "ghostty", rss=300, scope="xdg-terminal-exec"),
            proc_entry(10, 1, "zsh", rss=5, scope="xdg-terminal-exec"),
            proc_entry(11, 10, "nvim", rss=100, scope="xdg-terminal-exec"),
            proc_entry(20, 1, "zsh", rss=5, scope="xdg-terminal-exec"),
            proc_entry(21, 20, "cargo", rss=900, scope="xdg-terminal-exec"),
        )
        names = sorted(g["name"] for g in mg.app_groups(table, 10))
        self.assertEqual(names, ["cargo", "ghostty", "nvim"])

    def test_a_ppid_cycle_terminates(self):
        table = table_of(proc_entry(10, 11, "a"), proc_entry(11, 10, "b"))
        self.assertTrue(mg.app_groups(table, 10))

    def test_hostile_comm_is_cleaned_and_json_safe(self):
        proc = renamed_child("<b>x‮\n")
        try:
            table = mg.scan_processes()
            name = table[proc.pid]["name"]
            self.assertNotIn("‮", name)
            self.assertNotIn("\n", name)
            self.assertEqual(name, "<b>x")
            json.loads(json.dumps(mg.app_groups(table, 20)))
        finally:
            stop(proc)

    def test_targets_are_tokens_and_bounded(self):
        groups = mg.app_groups(mg.scan_processes(), 20)
        for group in groups:
            self.assertLessEqual(len(group["targets"]), 64)
            self.assertLessEqual(len(group["members"]), 12)
            for target in group["targets"]:
                self.assertRegex(target, mg.PID_TOKEN)


# ------------------------------------------------------------------ herdr

# Parses options the way the real herdr does (checked against herdr itself):
# a value option takes the next argument whatever it looks like, and
# --option=value or an unknown option is an error. A fake that accepted more
# than herdr would pass tests that herdr fails.
FAKE_HERDR = r'''#!/usr/bin/env python3
import json, os, sys
VALUE = {"--cwd", "--label", "--workspace", "--direction", "--env"}
FLAGS = {"--focus", "--no-focus"}
log = os.environ["FAKE_LOG"]
with open(log, "a") as h:
    h.write(json.dumps(sys.argv[1:]) + "\n")
args, options, i = sys.argv[3:], {}, 0
while i < len(args):
    arg = args[i]
    if arg in VALUE and i + 1 < len(args):
        options[arg] = args[i + 1]
        i += 2
        continue
    if arg in FLAGS:
        options[arg] = True
    elif arg.startswith("-"):
        print("unknown option: " + arg, file=sys.stderr)
        sys.exit(2)
    i += 1
with open(log + ".options", "a") as h:
    h.write(json.dumps(options) + "\n")
fixtures = json.load(open(os.environ["FAKE_FIXTURES"]))
key = " ".join(sys.argv[1:3])
out = fixtures.get(key)
if out is None:
    sys.exit(1)
sys.stdout.write(out if isinstance(out, str) else json.dumps(out))
'''


class FakeHerdr:
    def __init__(self, test, fixtures):
        self.dir = tempfile.mkdtemp()
        test.addCleanup(lambda: subprocess.run(["rm", "-rf", self.dir], check=False))
        self.log = os.path.join(self.dir, "log")
        self.path = os.path.join(self.dir, "herdr")
        with open(self.path, "w") as handle:
            handle.write(FAKE_HERDR)
        os.chmod(self.path, 0o755)
        fixture_path = os.path.join(self.dir, "fixtures.json")
        with open(fixture_path, "w") as handle:
            json.dump(fixtures, handle)
        env = mock.patch.dict(os.environ, {"FAKE_LOG": self.log, "FAKE_FIXTURES": fixture_path})
        env.start()
        test.addCleanup(env.stop)
        for name, value in (("HERDR", self.path), ("HPROJ", "")):
            patcher = mock.patch.object(mg, name, value)
            patcher.start()
            test.addCleanup(patcher.stop)

    def options(self):
        if not os.path.exists(self.log + ".options"):
            return []
        with open(self.log + ".options") as handle:
            return [json.loads(line) for line in handle]

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as handle:
            return [json.loads(line) for line in handle]


def isolated_state(test):
    state = tempfile.mkdtemp()
    test.addCleanup(lambda: subprocess.run(["rm", "-rf", state], check=False))
    os.chmod(state, 0o700)
    parked = os.path.join(state, "munin", "parked")
    # Never read or touch the real hproj parked workspaces.
    for name, value in (("PARKED_DIR", parked), ("HPROJ", ""),
                        ("HPROJ_PARKED_DIR", os.path.join(state, "hproj", "parked"))):
        patcher = mock.patch.object(mg, name, value)
        patcher.start()
        test.addCleanup(patcher.stop)
    return parked


def pane(ws, tab, n, cwd, agent=None, session=None):
    entry = {"workspace_id": ws, "tab_id": f"{ws}:t{tab}", "pane_id": f"{ws}:p{n}", "cwd": cwd}
    if agent:
        entry["agent"] = agent
        entry["agent_session"] = {"value": session}
    return entry


class HerdrListTests(unittest.TestCase):
    def test_hostile_workspace_list_is_filtered_and_cleaned(self):
        workspaces = [{"workspace_id": "wQ", "label": label, "pane_count": "9" * 50,
                       "focused": "yes"} for label in HOSTILE]
        workspaces += [{"workspace_id": bad, "label": "x"}
                       for bad in ["w1;rm", "$(id)", "", None, 7, ["w1"], "W1", "w" + "a" * 40]]
        workspaces += ["not a dict", None, 12]
        FakeHerdr(self, {"workspace list": {"result": {"workspaces": workspaces}},
                         "agent list": {"result": {"agents": [{"workspace_id": "wQ", "agent": HOSTILE[0]}]}}})
        result = mg.herdr_workspaces({})
        self.assertTrue(result["available"])
        self.assertEqual({w["id"] for w in result["workspaces"]}, {"wQ"})
        for ws in result["workspaces"]:
            self.assertLessEqual(len(ws["label"]), mg.MAX_LABEL)
            self.assertNotIn("\n", ws["label"])
            self.assertNotIn("‮", ws["label"])
            self.assertFalse(ws["focused"])
            self.assertEqual(ws["panes"], 999)

    def test_garbage_and_oversized_output_is_ignored(self):
        FakeHerdr(self, {"workspace list": "not json"})
        self.assertFalse(mg.herdr_workspaces({})["available"])
        FakeHerdr(self, {"workspace list": '{"result": {"workspaces": [' + '{"a": 1},' * 600000 + '{}]}}'})
        self.assertFalse(mg.herdr_workspaces({})["available"])
        FakeHerdr(self, {"workspace list": [1, 2, 3]})
        self.assertFalse(mg.herdr_workspaces({})["available"])

    def test_not_installed(self):
        with mock.patch.object(mg, "HERDR", ""):
            self.assertEqual(mg.herdr_workspaces({}), {"installed": False, "available": False, "workspaces": []})


class ParkTests(unittest.TestCase):
    def fixtures(self, label="draupnir", session=UUID, cwd="/tmp"):
        return {
            "workspace get": {"result": {"workspace": {"label": label}}},
            "tab list": {"result": {"tabs": [{"tab_id": "wQ:t1", "label": label}]}},
            "pane list": {"result": {"panes": [pane("wQ", 1, 1, cwd, "claude", session)]}},
            "workspace close": {"result": {}},
        }

    def test_rejects_hostile_ids_without_running_anything(self):
        parked = isolated_state(self)
        fake = FakeHerdr(self, self.fixtures())
        for bad in HOSTILE + ["", "w", "wQ wR", "wQ\n"]:
            self.assertFalse(mg.cmd_park([bad])["ok"], bad)
        self.assertFalse(mg.cmd_park(["wQ", "extra"])["ok"])
        self.assertEqual(fake.calls(), [])
        self.assertFalse(os.path.exists(parked))

    def test_parks_privately_then_closes(self):
        parked = isolated_state(self)
        fake = FakeHerdr(self, self.fixtures(label=HOSTILE[1]))
        result = mg.cmd_park(["wQ"])
        self.assertTrue(result["ok"], result)
        calls = fake.calls()
        self.assertEqual(calls[-1], ["workspace", "close", "wQ"])
        self.assertEqual(stat.S_IMODE(os.stat(parked).st_mode), 0o700)
        files = os.listdir(parked)
        self.assertEqual(len(files), 1)
        self.assertRegex(files[0], r"^[A-Za-z0-9._-]+\.json$")
        path = os.path.join(parked, files[0])
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        with open(path) as handle:
            record = json.load(handle)
        self.assertEqual(record["name"], HOSTILE[1])
        self.assertEqual(record["tabs"][0]["panes"][0]["session"], UUID)

    def test_does_not_close_when_the_park_dir_is_unsafe(self):
        parked = isolated_state(self)
        os.makedirs(os.path.dirname(parked), exist_ok=True)
        os.symlink("/tmp", parked)
        fake = FakeHerdr(self, self.fixtures())
        self.assertFalse(mg.cmd_park(["wQ"])["ok"])
        self.assertNotIn(["workspace", "close", "wQ"], fake.calls())

    def test_does_not_close_when_the_park_dir_is_open_to_others(self):
        parked = isolated_state(self)
        os.makedirs(parked)
        os.chmod(parked, 0o777)
        fake = FakeHerdr(self, self.fixtures())
        self.assertFalse(mg.cmd_park(["wQ"])["ok"])
        self.assertNotIn(["workspace", "close", "wQ"], fake.calls())

    def test_uses_hproj_with_argv_when_installed(self):
        done = mock.Mock(returncode=0, stdout="Parked x\n", stderr="")
        with mock.patch.object(mg, "HPROJ", "/opt/hproj"), \
             mock.patch.object(mg.subprocess, "run", return_value=done) as run:
            self.assertTrue(mg.cmd_park(["wQ"])["ok"])
        self.assertEqual(run.call_args.args[0], ["/opt/hproj", "park", "wQ"])
        self.assertNotIn("shell", run.call_args.kwargs)


class RestoreTests(unittest.TestCase):
    def write(self, parked, name, record):
        os.makedirs(parked, mode=0o700, exist_ok=True)
        path = os.path.join(parked, name + ".json")
        with open(path, "w") as handle:
            json.dump(record, handle)
        return path

    def herdr(self):
        return FakeHerdr(self, {
            "workspace create": {"result": {"workspace": {"workspace_id": "wZ"}, "root_pane": {"pane_id": "wZ:p1"}}},
            "tab create": {"result": {"root_pane": {"pane_id": "wZ:p2"}}},
            "pane split": {"result": {"pane": {"pane_id": "wZ:p3"}}},
            "pane run": {"result": {}},
        })

    def test_restores_a_claude_session(self):
        parked = isolated_state(self)
        path = self.write(parked, "draupnir-1", {"name": "draupnir", "tabs": [
            {"label": "1", "panes": [{"cwd": "/tmp", "agent": "claude", "session": UUID}]}]})
        fake = self.herdr()
        self.assertTrue(mg.cmd_restore(["munin:draupnir-1"])["ok"])
        self.assertIn(["pane", "run", "wZ:p1", f"claude --resume {UUID}"], fake.calls())
        self.assertFalse(os.path.exists(path))

    # Marketplace review of 0.1.0: a restore that created the workspace but
    # lost a tab, a pane or a resume still deleted the parked record, so what
    # failed could never be tried again.
    def test_a_partial_restore_keeps_the_record_and_says_what_failed(self):
        record = {"name": "draupnir", "tabs": [
            {"label": "1", "panes": [{"cwd": "/tmp", "agent": "claude", "session": UUID},
                                     {"cwd": "/tmp", "agent": "claude", "session": UUID}]},
            {"label": "2", "panes": [{"cwd": "/tmp"}]}]}
        for missing in ("tab create", "pane split", "pane run"):
            with self.subTest(missing=missing):
                parked = isolated_state(self)
                path = self.write(parked, "draupnir-1", record)
                fake = self.herdr()
                fixtures = json.loads(open(os.environ["FAKE_FIXTURES"]).read())
                del fixtures[missing]
                with open(os.environ["FAKE_FIXTURES"], "w") as handle:
                    json.dump(fixtures, handle)
                result = mg.cmd_restore(["munin:draupnir-1"])
                self.assertFalse(result["ok"], result)
                self.assertTrue(result["partial"], result)
                self.assertEqual(result["workspace"], "wZ")
                self.assertTrue(result["failed"], result)
                for step in result["failed"]:
                    self.assertRegex(step, r"^tab [0-9]+( pane [0-9]+)?: (create|split|resume)$")
                self.assertTrue(os.path.exists(path), missing)
                self.assertIn("munin:draupnir-1", [e["key"] for e in mg.parked_entries()])
                self.assertTrue(fake.calls())

    def test_a_refused_workspace_keeps_the_record(self):
        parked = isolated_state(self)
        path = self.write(parked, "draupnir-1", {"name": "draupnir", "tabs": [
            {"label": "1", "panes": [{"cwd": "/tmp"}]}]})
        FakeHerdr(self, {})
        result = mg.cmd_restore(["munin:draupnir-1"])
        self.assertFalse(result["ok"])
        self.assertFalse(result.get("partial", False))
        self.assertTrue(os.path.exists(path))

    def test_hostile_sessions_and_paths_are_never_run(self):
        parked = isolated_state(self)
        panes = [{"cwd": cwd, "agent": "claude", "session": session}
                 for cwd, session in [("relative/dir", "x; rm -rf ~"), ("/nonexistent/x", "$(id)"),
                                      ("/tmp\n", UUID + " && reboot"), (7, None),
                                      ("/tmp/../etc", None), ("//tmp", None), ("/tmp/", None)]]
        panes.append({"cwd": "/tmp", "agent": "$(id)", "session": UUID})
        self.write(parked, "evil", {"name": HOSTILE[0], "tabs": [{"label": HOSTILE[1], "panes": panes}]})
        fake = self.herdr()
        mg.cmd_restore(["munin:evil"])
        calls = fake.calls()
        self.assertFalse([c for c in calls if c[:2] == ["pane", "run"]], calls)
        for options in fake.options():
            if "--cwd" in options:
                self.assertIn(options["--cwd"], ("/tmp", mg.HOME))

    def test_values_from_files_are_never_read_as_flags(self):
        parked = isolated_state(self)
        hostile = ["--focus", "-x", "--env", "--help"]
        self.write(parked, "flags", {"name": hostile[0], "tabs": [
            {"label": label, "panes": [{"cwd": "/tmp"}]} for label in hostile]})
        fake = self.herdr()
        self.assertTrue(mg.cmd_restore(["munin:flags"])["ok"])
        labels = [o.get("--label") for o in fake.options() if "--label" in o]
        self.assertEqual(labels, ["--focus", "-x", "--env", "--help"])
        self.assertNotIn("--env", [k for o in fake.options() for k in o])

    def test_rejects_hostile_keys(self):
        isolated_state(self)
        fake = self.herdr()
        for key in ["../../etc/passwd", "munin:../x", "evil:x", "munin:", "munin:a/b",
                    "munin:" + "x" * 200, "hproj:../../x"] + HOSTILE:
            self.assertFalse(mg.cmd_restore([key])["ok"], key)
            self.assertFalse(mg.cmd_forget([key])["ok"], key)
        self.assertEqual(fake.calls(), [])

    def test_corrupt_and_linked_files_are_skipped(self):
        parked = isolated_state(self)
        os.makedirs(parked, mode=0o700)
        with open(os.path.join(parked, "bad.json"), "w") as handle:
            handle.write("{not json")
        with open(os.path.join(parked, "list.json"), "w") as handle:
            json.dump([1, 2], handle)
        os.symlink("/etc/passwd", os.path.join(parked, "link.json"))
        self.assertEqual(mg.parked_entries(), [])
        self.assertFalse(mg.cmd_restore(["munin:link"])["ok"])

    def test_a_broken_hproj_gives_an_answer_not_a_traceback(self):
        parked = isolated_state(self)
        hproj_dir = os.path.join(os.path.dirname(parked), "hproj")
        os.makedirs(hproj_dir, mode=0o700)
        with open(os.path.join(hproj_dir, "frigg.json"), "w") as handle:
            json.dump({"name": "frigg", "path": "/tmp", "tabs": []}, handle)
        broken = os.path.join(os.path.dirname(parked), "hproj-bin")
        with open(broken, "w") as handle:
            handle.write("not a program")
        os.chmod(broken, 0o644)
        with mock.patch.object(mg, "HPROJ", broken), mock.patch.object(mg, "HPROJ_PARKED_DIR", hproj_dir):
            self.assertFalse(mg.cmd_forget(["hproj:frigg"])["ok"])
            self.assertFalse(mg.cmd_restore(["hproj:frigg"])["ok"])
            self.assertFalse(mg.cmd_park(["wQ"])["ok"])

    def test_forget_refuses_a_symlink(self):
        parked = isolated_state(self)
        os.makedirs(parked, mode=0o700)
        fd, victim = tempfile.mkstemp()
        os.close(fd)
        self.addCleanup(os.unlink, victim)
        os.symlink(victim, os.path.join(parked, "link.json"))
        self.assertFalse(mg.cmd_forget(["munin:link"])["ok"])
        self.assertTrue(os.path.exists(victim))


# ------------------------------------------------------------------ /tmp

class ScratchTests(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp()
        self.addCleanup(lambda: subprocess.run(["chmod", "-R", "u+rwx", self.base], check=False)
                        or subprocess.run(["rm", "-rf", self.base], check=False))
        self.parent = os.path.join(self.base, "claude-x")
        self.root = os.path.join(self.parent, "s")
        os.makedirs(self.root)
        os.chmod(self.parent, 0o700)
        os.chmod(self.root, 0o700)
        for name, value in (("SCRATCH_PARENT", self.parent), ("SCRATCH_ROOT", self.root)):
            patcher = mock.patch.object(mg, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        # The scan sees only this test process and the children a test
        # starts, never the host's own processes: a btop running on the
        # machine must not decide what a test deletes.
        self.pids = [os.getpid()]

        def own_pids(strict=False):
            try:
                os.listdir("/proc")
            except OSError:
                if strict:
                    raise
                return
            yield from self.pids
        patcher = mock.patch.object(mg, "own_pids", side_effect=own_pids)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.victim = os.path.join(self.base, "victim")
        os.makedirs(self.victim)
        with open(os.path.join(self.victim, "keep"), "w") as handle:
            handle.write("precious")

    def make(self, name, hours_old):
        path = os.path.join(self.root, name)
        os.makedirs(path)
        with open(os.path.join(path, "f"), "w") as handle:
            handle.write("x" * 4096)
        then = time.time() - hours_old * 3600
        for p in (os.path.join(path, "f"), path):
            os.utime(p, (then, then))
        return path

    def test_deletes_only_old_unused_folders(self):
        old = self.make("old", 48)
        fresh = self.make("fresh", 1)
        result = mg.cmd_clean_scratch(["--scratch-age-hours", "12"])
        self.assertEqual(result["removed"], 1)
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(fresh))

    def test_a_folder_in_use_is_kept(self):
        old = self.make("busy", 48)
        handle = open(os.path.join(old, "f"))
        self.addCleanup(handle.close)
        mg.cmd_clean_scratch(["--scratch-age-hours", "12"])
        self.assertTrue(os.path.exists(old))

    def test_links_inside_are_removed_not_followed(self):
        old = self.make("old", 48)
        link = os.path.join(old, "escape")
        os.symlink(self.victim, link)
        then = time.time() - 48 * 3600
        os.utime(link, (then, then), follow_symlinks=False)
        os.utime(old, (then, then))
        mg.cmd_clean_scratch(["--scratch-age-hours", "12"])
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(os.path.join(self.victim, "keep")))

    def test_a_linked_entry_is_never_touched(self):
        os.symlink(self.victim, os.path.join(self.root, "link"))
        self.assertEqual([d["name"] for d in mg.scratch_dirs(0, set(), mg.Budget(5))], [])
        mg.cmd_clean_scratch(["--scratch-age-hours", "1"])
        self.assertTrue(os.path.exists(os.path.join(self.victim, "keep")))

    def test_refuses_a_root_others_can_write(self):
        old = self.make("old", 48)
        os.chmod(self.root, 0o777)
        result = mg.cmd_clean_scratch(["--scratch-age-hours", "12"])
        self.assertFalse(result["ok"])
        self.assertTrue(os.path.exists(old))
        self.assertFalse(mg.tmp_details(12, mg.Budget(5))["scratchRootSafe"])

    def test_refuses_a_linked_root(self):
        self.make("old", 48)
        os.rename(self.root, self.root + "-real")
        os.symlink(self.root + "-real", self.root)
        self.assertFalse(mg.cmd_clean_scratch(["--scratch-age-hours", "12"])["ok"])
        self.assertTrue(os.path.exists(os.path.join(self.root + "-real", "old")))

    def test_swap_to_link_between_scan_and_delete(self):
        old = self.make("old", 48)
        real_scan = mg.scratch_dirs

        def scan_then_swap(*args):
            entries = real_scan(*args)
            subprocess.run(["rm", "-rf", old], check=True)
            os.symlink(self.victim, old)
            return entries

        with mock.patch.object(mg, "scratch_dirs", side_effect=scan_then_swap):
            result = mg.cmd_clean_scratch(["--scratch-age-hours", "12"])
        self.assertEqual(result["removed"], 0)
        self.assertTrue(os.path.exists(os.path.join(self.victim, "keep")))

    def test_an_exhausted_budget_marks_nothing_safe(self):
        self.make("old", 48)
        budget = mg.Budget(0)
        self.assertTrue(all(not d["safe"] for d in mg.scratch_dirs(12, set(), budget)))
        self.assertTrue(budget.exhausted)

    def test_hostile_folder_names_are_not_deleted(self):
        self.make("old‮", 48)
        entries = mg.scratch_dirs(12, set(), mg.Budget(5))
        self.assertTrue(all(not d["safe"] for d in entries))


    # Marketplace review of 0.1.0: a /proc that could not be listed, or a
    # process whose open files could not be read, looked like "nothing holds
    # this folder", and cleanup deleted it.
    def listdir_failing(self, failing):
        real = os.listdir

        def listdir(path="."):
            if path in failing:
                kind = failing[path]
                code = errno.EACCES if kind is PermissionError else errno.ENOENT
                raise kind(code, os.strerror(code), path)
            return real(path)
        return mock.patch.object(mg.os, "listdir", side_effect=listdir)

    def test_an_unlistable_proc_deletes_nothing(self):
        old = self.make("old", 48)
        with self.listdir_failing({"/proc": PermissionError}):
            result = mg.cmd_clean_scratch(["--scratch-age-hours", "12"])
            details = mg.tmp_details(12, mg.Budget(5))
        self.assertFalse(result["ok"], result)
        self.assertTrue(os.path.exists(old))
        self.assertFalse(details["scanComplete"])
        self.assertEqual(details["safeCount"], 0)

    def test_a_process_whose_files_cannot_be_read_blocks_cleanup(self):
        old = self.make("old", 48)
        proc = renamed_child("btop")
        self.addCleanup(stop, proc)
        self.pids.append(proc.pid)
        with self.listdir_failing({f"/proc/{proc.pid}/fd": PermissionError}):
            result = mg.cmd_clean_scratch(["--scratch-age-hours", "12"])
            details = mg.tmp_details(12, mg.Budget(5))
        self.assertFalse(result["ok"], result)
        self.assertIn("btop", result["unchecked"])
        self.assertTrue(os.path.exists(old))
        self.assertFalse(details["scanComplete"])
        self.assertIn("btop", details["unchecked"])
        self.assertTrue(all(not d["safe"] for d in details["scratch"]))

    def test_a_process_that_exits_mid_scan_does_not_block(self):
        old = self.make("old", 48)
        proc = child()
        self.addCleanup(stop, proc)
        self.pids.append(proc.pid)
        with self.listdir_failing({f"/proc/{proc.pid}/fd": FileNotFoundError}):
            result = mg.cmd_clean_scratch(["--scratch-age-hours", "12"])
        self.assertTrue(result["ok"], result)
        self.assertFalse(os.path.exists(old))

    def test_only_the_users_service_manager_is_exempt(self):
        def check(processes, pid):
            # processes: pid -> (comm, ppid, uid)
            comm = mock.patch.object(mg, "comm_of", side_effect=lambda p: processes.get(p, ("",))[0])
            status = mock.patch.object(mg, "process_status", side_effect=lambda p: (
                {"PPid": str(processes[p][1]), "Uid": f"{processes[p][2]}\t{processes[p][2]}"}
                if p in processes else {}))
            with comm, status:
                return mg.unreadable_is_harmless(pid)
        me, other = mg.UID, mg.UID + 1
        self.assertTrue(check({10: ("systemd", 1, me)}, 10))
        self.assertTrue(check({11: ("(sd-pam)", 10, me), 10: ("systemd", 1, me)}, 11))
        self.assertFalse(check({10: ("systemd", 500, me)}, 10))
        self.assertFalse(check({10: ("systemd", 1, other)}, 10))
        self.assertFalse(check({11: ("(sd-pam)", 10, me), 10: ("systemd", 500, me)}, 11))
        self.assertFalse(check({11: ("(sd-pam)", 10, me), 10: ("bash", 1, me)}, 11))
        self.assertFalse(check({11: ("(sd-pam)", 10, me), 10: ("systemd", 1, other)}, 11))
        self.assertFalse(check({12: ("btop", 10, me), 10: ("systemd", 1, me)}, 12))
        self.assertFalse(check({}, 99))


class ProcScanTests(unittest.TestCase):
    # The scratch tests stand in for own_pids; this holds the real one to
    # failing loudly when /proc cannot be listed.
    def test_an_unlistable_proc_raises_instead_of_looking_empty(self):
        real = os.listdir

        def listdir(path="."):
            if path == "/proc":
                raise PermissionError(errno.EACCES, "simulated", path)
            return real(path)
        with mock.patch.object(mg.os, "listdir", side_effect=listdir):
            with self.assertRaises(OSError):
                list(mg.own_pids(strict=True))
            with self.assertRaises(OSError):
                mg.open_paths(mg.Budget(5))
            self.assertEqual(list(mg.own_pids()), [])

    def test_this_process_is_found(self):
        self.assertIn(os.getpid(), list(mg.own_pids(strict=True)))

# ------------------------------------------------------------------ output

class OutputTests(unittest.TestCase):
    def test_clean_text(self):
        self.assertEqual(mg.clean_text(HOSTILE[0] + "\x1b[31m\n", 200), HOSTILE[0] + "[31m")
        self.assertEqual(mg.clean_text("a‮b​c", 10), "abc")
        self.assertEqual(len(mg.clean_text("x" * 500, 64)), 64)

    def test_metrics_shape(self):
        m = mg.metrics()
        for key in ("memory", "zram", "disk", "psi", "tmp"):
            self.assertIn(key, m)
        self.assertGreater(m["memory"]["total"], 0)

    def test_details_shape_and_speed(self):
        with mock.patch.object(mg, "HERDR", ""), mock.patch.object(mg, "HPROJ", ""):
            started = time.monotonic()
            d = mg.cmd_details(["--top", "5"])
            self.assertLess(time.monotonic() - started, 3)
        self.assertLessEqual(len(d["apps"]), 5)
        self.assertFalse(d["herdr"]["installed"])
        self.assertIn("partial", d)
        json.dumps(d)

    def test_cli_prints_one_json_object(self):
        out = subprocess.run([HELPER, "metrics"], capture_output=True, text=True, timeout=10)
        self.assertEqual(out.returncode, 0)
        self.assertIsInstance(json.loads(out.stdout), dict)
        self.assertEqual(subprocess.run([HELPER, "nope"], capture_output=True, timeout=10).returncode, 2)


class IsolationTests(unittest.TestCase):
    def test_suite_never_points_at_real_state_or_tools(self):
        home = os.path.expanduser("~")
        for path in (mg.PARKED_DIR, mg.HPROJ_PARKED_DIR, mg.SCRATCH_PARENT):
            self.assertFalse(path.startswith(home), path)
            self.assertNotEqual(path, f"/tmp/claude-{os.getuid()}")
        self.assertEqual((mg.HERDR, mg.HPROJ), ("", ""))


if __name__ == "__main__":
    try:
        unittest.main(verbosity=1)
    finally:
        subprocess.run(["rm", "-rf", SANDBOX], check=False)
