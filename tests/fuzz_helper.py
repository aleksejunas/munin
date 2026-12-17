"""Fuzzes bin/munin. Run: python3 -I tests/fuzz_helper.py

Random and hostile parked files, herdr answers, command lines and process
tokens, with a fixed seed (FUZZ_SEED to change it, FUZZ_RUNS for more). Real
signals, real herdr and real hproj are never reached: signals are recorded,
herdr is a function returning random JSON, and all state lives in a
throwaway folder. What must hold, whatever comes in:

- no command raises; every answer is a JSON object
- every string in an answer is printable, without bidi or zero-width marks,
  and bounded
- the only text herdr is ever asked to run is `claude --resume <uuid>`
- every folder handed to herdr is an absolute, existing, clean path
- no signal is sent to a token that does not name a live own process with
  its exact start time
"""

import importlib.machinery
import importlib.util
import json
import os
import random
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
HELPER = os.path.join(HERE, "..", "bin", "munin")
loader = importlib.machinery.SourceFileLoader("munin_fuzz", HELPER)
spec = importlib.util.spec_from_loader("munin_fuzz", loader)
mg = importlib.util.module_from_spec(spec)
loader.exec_module(mg)

SANDBOX = tempfile.mkdtemp(prefix="munin-fuzz-")
os.chmod(SANDBOX, 0o700)
mg.HERDR = "/nonexistent/herdr"
mg.HPROJ = ""
mg.PARKED_DIR = os.path.join(SANDBOX, "munin", "parked")
mg.HPROJ_PARKED_DIR = os.path.join(SANDBOX, "hproj", "parked")
mg.SCRATCH_PARENT = os.path.join(SANDBOX, "claude")
mg.SCRATCH_ROOT = os.path.join(SANDBOX, "claude", "s")

SEED = int(os.environ.get("FUZZ_SEED", "20261217"))
RUNS = int(os.environ.get("FUZZ_RUNS", "400"))
UUID = re.compile(r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
BAD_CHARS = re.compile("[\x00-\x1f\x7f-\x9f​-‏‪-‮⁠-⁯﻿]")

NASTY = ["--focus", "-x", "--help", "../..", "/etc/passwd", "~", "$(id)", "`id`", "; reboot",
         "a\nb", "‮exe.txt", "​", "\x00", "<b>x</b>", "%s%n", "\ud800", "🧠",
         "6dbc47d1-bee5-40cb-8b87-92dd42f6e38a", "6dbc47d1-bee5-40cb-8b87-92dd42f6e38a\n",
         "claude", "/tmp", "/tmp/", "/tmp/../etc", "", " ", "x" * 5000]


class Gen:
    def __init__(self, seed):
        self.r = random.Random(seed)

    def text(self):
        r = self.r
        kind = r.randrange(5)
        if kind == 0:
            return r.choice(NASTY)
        if kind == 1:
            return "".join(chr(r.randrange(0x20, 0x3000)) for _ in range(r.randrange(20)))
        if kind == 2:
            return "".join(r.choice(NASTY) for _ in range(r.randrange(1, 4)))
        if kind == 3:
            return str(r.randrange(-10**6, 10**20))
        return "".join(chr(r.randrange(0, 0x110000)) for _ in range(r.randrange(12)))

    def value(self, depth=0):
        r = self.r
        kind = r.randrange(9 if depth < 3 else 6)
        if kind == 0:
            return None
        if kind == 1:
            return r.random() < 0.5
        if kind == 2:
            return r.choice([0, -1, 1, 2**63, -2**63, 1e308, 3.5, 999999])
        if kind in (3, 4, 5):
            return self.text()
        if kind == 6:
            return [self.value(depth + 1) for _ in range(r.randrange(5))]
        keys = ["name", "path", "tabs", "panes", "label", "cwd", "agent", "session",
                "parked_at", "version", "result", "workspaces", "workspace_id",
                "workspace", "root_pane", "pane", "pane_id", "agent_status", "focused",
                "panes", "tab_id", self.text()[:10]]
        return {r.choice(keys): self.value(depth + 1) for _ in range(r.randrange(6))}

    def parked(self):
        """Mostly well-formed parked files with hostile fields, some junk."""
        r = self.r
        if r.random() < 0.2:
            return self.value()
        tabs = []
        for _ in range(r.randrange(4)):
            panes = [{"cwd": r.choice([self.text(), "/tmp", SANDBOX, os.path.expanduser("~")]),
                      "agent": r.choice(["claude", "codex", self.text(), None]),
                      "session": r.choice([self.text(), "6dbc47d1-bee5-40cb-8b87-92dd42f6e38a", None])}
                     if r.random() < 0.8 else self.value() for _ in range(r.randrange(4))]
            tabs.append({"label": self.value(), "panes": panes if r.random() < 0.9 else self.value()}
                        if r.random() < 0.85 else self.value())
        return {"version": self.value(), "name": self.value(), "path": self.value(),
                "parked_at": self.value(), "tabs": tabs}

    def herdr_answer(self):
        """What a confused or hostile herdr might print, as parsed JSON."""
        r = self.r
        if r.random() < 0.15:
            return None
        if r.random() < 0.3:
            return self.value() if isinstance(self.value(), dict) else {}
        pane_id = r.choice(["wZ:p1", "wZ:p2", self.text()])
        ws_id = r.choice(["wZ", "wA", self.text()])
        return {"result": {
            "workspace": {"workspace_id": ws_id, "label": self.value()},
            "root_pane": {"pane_id": pane_id},
            "pane": {"pane_id": pane_id},
            "workspaces": [{"workspace_id": r.choice(["wQ", "w3", self.text()]),
                            "label": self.value(), "focused": self.value(),
                            "pane_count": self.value(), "agent_status": self.value()}
                           for _ in range(r.randrange(6))],
            "tabs": [{"tab_id": self.value(), "label": self.value()} for _ in range(r.randrange(3))],
            "panes": [{"pane_id": self.value(), "cwd": self.value(), "agent": self.value(),
                       "agent_session": {"value": self.value()}} for _ in range(r.randrange(3))],
        }}


def check_strings(test, value, where):
    """Every string in an answer is clean and bounded."""
    if isinstance(value, str):
        test.assertIsNone(BAD_CHARS.search(value), f"{where}: {value!r}")
        test.assertLessEqual(len(value), 4096, where)
    elif isinstance(value, dict):
        for key, item in value.items():
            check_strings(test, key, where)
            check_strings(test, item, f"{where}.{key}")
    elif isinstance(value, list):
        for i, item in enumerate(value):
            check_strings(test, item, f"{where}[{i}]")
    else:
        test.assertTrue(value is None or isinstance(value, (bool, int, float)), f"{where}: {type(value)}")


class Recorder:
    """Stands in for herdr: answers at random and records what it was asked."""

    def __init__(self, gen):
        self.gen = gen
        self.calls = []

    def __call__(self, *args, timeout=5):
        self.calls.append(list(args))
        return self.gen.herdr_answer()


class HelperFuzz(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(os.path.join(SANDBOX, "munin"), ignore_errors=True)
        shutil.rmtree(os.path.join(SANDBOX, "hproj"), ignore_errors=True)
        self.sent = []
        patch = mock.patch.object(mg.signal, "pidfd_send_signal",
                                  lambda fd, sig, *a: self.sent.append(sig))
        patch.start()
        self.addCleanup(patch.stop)
        kill = mock.patch.object(mg.os, "kill", lambda pid, sig: self.sent.append((pid, sig)))
        kill.start()
        self.addCleanup(kill.stop)

    def answer(self, result, where):
        self.assertIsInstance(result, dict, where)
        json.dumps(result)
        check_strings(self, result, where)

    def check_herdr_calls(self, calls, where):
        for call in calls:
            if call[:2] == ["pane", "run"]:
                self.assertEqual(len(call), 4, f"{where}: {call}")
                command = call[3]
                self.assertTrue(command.startswith("claude --resume "), f"{where}: {call}")
                self.assertRegex(command[len("claude --resume "):], UUID, f"{where}: {call}")
            for i, arg in enumerate(call):
                if arg == "--cwd":
                    cwd = call[i + 1]
                    self.assertTrue(cwd.startswith("/") and os.path.isdir(cwd), f"{where}: {cwd!r}")
                    self.assertEqual(os.path.normpath(cwd), cwd.rstrip("/") or "/", f"{where}: {cwd!r}")
                    self.assertIsNone(BAD_CHARS.search(cwd), f"{where}: {cwd!r}")
                if arg == "--label":
                    self.assertIsNone(BAD_CHARS.search(call[i + 1]), f"{where}: {call}")

    def test_parked_files_and_herdr_answers(self):
        gen = Gen(SEED)
        for run in range(RUNS):
            where = f"seed {SEED} run {run}"
            os.makedirs(mg.PARKED_DIR, mode=0o700, exist_ok=True)
            name = f"p{run}"
            data = gen.parked()
            # surrogatepass: junk text lands as invalid UTF-8 on disk.
            with open(os.path.join(mg.PARKED_DIR, name + ".json"), "w",
                      encoding="utf-8", errors="surrogatepass") as handle:
                if gen.r.random() < 0.1:
                    handle.write(gen.text())
                else:
                    json.dump(data, handle)
            herdr = Recorder(gen)
            with mock.patch.object(mg, "herdr_run", herdr):
                try:
                    self.answer(mg.cmd_parked([]), where + " parked")
                    self.answer(mg.cmd_restore([f"munin:{name}"]), where + " restore")
                    self.answer(mg.cmd_forget([f"munin:{name}"]), where + " forget")
                except AssertionError:
                    raise
                except Exception as error:
                    raise AssertionError(f"{where}: {type(error).__name__}: {error}\n"
                                         f"data: {json.dumps(data)[:400]}") from error
            self.check_herdr_calls(herdr.calls, where)
        self.assertEqual(self.sent, [])

    def test_herdr_workspace_answers(self):
        gen = Gen(SEED + 1)
        table = mg.scan_processes()
        for run in range(RUNS):
            where = f"seed {SEED + 1} run {run}"
            herdr = Recorder(gen)
            with mock.patch.object(mg, "herdr_run", herdr):
                try:
                    result = mg.herdr_workspaces(table)
                except Exception as error:
                    raise AssertionError(f"{where}: {type(error).__name__}: {error}") from error
            self.answer(result, where)
            for ws in result.get("workspaces") or []:
                self.assertRegex(ws["id"], mg.WORKSPACE_ID, where)

    def test_command_lines(self):
        gen = Gen(SEED + 2)
        commands = list(mg.COMMANDS) + ["", "nope", "--help"]
        for run in range(RUNS):
            argv = ["munin", gen.r.choice(commands)] + [gen.text() for _ in range(gen.r.randrange(4))]
            if gen.r.random() < 0.3:
                argv[2:2] = [gen.r.choice(["--top", "--scratch-age-hours", "TERM", "KILL", "munin:x"])]
            where = f"seed {SEED + 2} run {run}: {argv!r}"[:300]
            herdr = Recorder(gen)
            out = tempfile.TemporaryFile("w+")
            with mock.patch.object(mg, "herdr_run", herdr), mock.patch.object(sys, "stdout", out), \
                    mock.patch.object(sys, "stderr", open(os.devnull, "w")) as err:
                try:
                    code = mg.main(argv)
                except Exception as error:
                    raise AssertionError(f"{where}: {type(error).__name__}: {error}") from error
                finally:
                    err.close()
            out.seek(0)
            text = out.read()
            out.close()
            if code == 0:
                self.answer(json.loads(text), where)
            else:
                self.assertEqual(code, 2, where)
            self.check_herdr_calls(herdr.calls, where)
        self.assertEqual(self.sent, [], "a random command line sent a signal")

    def test_signal_tokens(self):
        gen = Gen(SEED + 3)
        me = os.getpid()
        for run in range(RUNS):
            tokens = [gen.r.choice([gen.text(), f"{me}:{gen.r.randrange(10**12)}",
                                    f"{gen.r.randrange(1, 2**22)}:{gen.r.randrange(10**9)}",
                                    f"1:{mg.start_time(1) or 0}", f"{me}:{mg.start_time(me)}x",
                                    f"0{me}:{mg.start_time(me)}", f"{me}:{mg.start_time(me)}\n"])
                      for _ in range(gen.r.randrange(1, 6))]
            sig = gen.r.choice(["TERM", "KILL", "HUP", gen.text()])
            result = mg.cmd_signal([sig] + tokens)
            self.answer(result, f"run {run}: {tokens!r}")
        self.assertEqual(self.sent, [], "a token that does not name a live own process got a signal")

    def test_clean_text(self):
        gen = Gen(SEED + 4)
        for _ in range(RUNS * 20):
            value = gen.value()
            limit = gen.r.choice([0, 1, 20, 80, 4096])
            text = mg.clean_text(value, limit)
            self.assertIsInstance(text, str)
            self.assertLessEqual(len(text), limit)
            self.assertIsNone(BAD_CHARS.search(text), repr(text))


if __name__ == "__main__":
    try:
        unittest.main(verbosity=1)
    finally:
        shutil.rmtree(SANDBOX, ignore_errors=True)
