"""Headed Chromium fixture qualification through agent-browser.

This is the local inbox, not Instagram. Live delivery is a separate proof.
"""

import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from shadow.dm_browser import AgentPage, AgentSession, _agent_bin, default_launch_args
from shadow.dm_fixture import FixtureServer
from shadow.dm_worker import fixture_reply, read_status, run_worker, write_control
from shadow.storage import open_storage


ROOT = Path(__file__).resolve().parents[1]


def _cpu(pid):
    stat = Path(f"/proc/{pid}/stat")
    if stat.exists():
        raw = stat.read_text()
        rest = raw[raw.rfind(")") + 2:].split()
        return (int(rest[11]) + int(rest[12])) / os.sysconf("SC_CLK_TCK")
    # macOS: `ps` prints [[DD-]HH:]MM:SS.ss
    raw = subprocess.run(["ps", "-o", "time=", "-p", str(pid)], capture_output=True, text=True,
                         check=True).stdout.strip()
    days, _, clock = raw.rpartition("-")
    seconds = 0.0
    for part in clock.split(":"):
        seconds = seconds * 60 + float(part)
    return seconds + int(days or 0) * 86400


def _pct(values, percent):
    ordered = sorted(values)
    index = max(0, int(__import__("math").ceil(percent / 100 * len(ordered))) - 1)
    return ordered[min(index, len(ordered) - 1)]


class BrowserQualificationTests(TestCase):
    def test_cli_worker_answers_the_fixture_once_per_turn(self):
        server = FixtureServer()
        url = server.start()
        try:
            self._run_cli(server, url)
        finally:
            server.stop()

    def _run_cli(self, server, url):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            profile = directory / "profile"
            gate = directory / "gate"
            log = open(directory / "worker.log", "w")
            env = os.environ.copy()
            env["PYTHONPATH"] = str(ROOT)
            env["SHADOW_FIXTURE_GATE"] = str(gate)
            command = [
                sys.executable, "-m", "tools.dm_worker", "run",
                "--data-dir", str(directory), "--account", "acct-a", "--thread", "101",
                "--fixture", url, "--reply-fixture", "--reconcile-seconds", "2",
                "--no-headed", "--profile", str(profile),
            ]
            proc = subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                self._established(directory)
                for index in range(40):
                    server.board.inject("101", "in", f"plain-{index}", key=f"p{index}")
                    self._expect(server, f"got plain-{index}")
                server.board.inject("101", "in", "while-open", key="open")
                self._expect(server, "got while-open")
                before = self._texts(server)
                server.board.touch()
                time.sleep(0.8)
                self.assertEqual(self._texts(server), before)
                self._burst(server, directory, [("same", "same-a"), ("same", "same-b")], "got same | same")
                self._burst(server, directory, [("fast-a", "fast-a"), ("fast-b", "fast-b")],
                            "got fast-a | fast-b")
                self._cancel_for_owner(server, gate)
                self._extend_during_draft(server, gate)
                self._missed(server, directory)
                self._timeout(server)
                self._unrelated(server)
                self._wrong_account(server)
                self._background(server, directory, profile)
                self._dropped_submit(server, directory)
                idle = self._idle(server, directory, 12)
                before = self._texts(server)
                self._stop(proc, directory)
                server.board.inject("101", "in", "while-down", key="down")
                write_control(directory, pause=False, stop=False)
                proc = subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT)
                self._expect(server, "got while-down", timeout=20)
                self.assertEqual(self._texts(server).count("got plain-0"), 1)
                self.assertEqual(self._texts(server)[:len(before)], before)
                report = self._report(directory, idle)
                print("FIXTURE_REPORT", json.dumps(report))
                self.assertGreaterEqual(report["ordinary_samples"], 40)
                self.assertLess(report["ordinary_p95_detect_s"], 5)
                self.assertGreaterEqual(report["reconcile_confirmed"], 1)
                self.assertEqual(idle["model_calls_delta"], 0)
                self.assertEqual(idle["sends_delta"], 0)
            finally:
                self._stop(proc, directory)
                log.close()
                if proc.poll() not in (0, None, -15):
                    tail = (directory / "worker.log").read_text(errors="ignore")[-2000:]
                    print(tail)

    def test_reload_and_click_interruption_stay_one_send(self):
        server = FixtureServer()
        url = server.start()
        try:
            self._run_reload(server, url)
        finally:
            server.stop()

    def _run_reload(self, server, url):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            profile = directory / "profile"
            session = AgentSession("shadow-dm-reload", profile, headed=False)
            page = AgentPage(session, url, "101")
            stop = {"stop": False}
            box = {}

            def run():
                storage = open_storage(directory)
                try:
                    box["result"] = run_worker(
                        page, storage, directory=directory, account="acct-a", thread="101",
                        reply=fixture_reply, reconcile_s=1, stop_flag=stop)
                except Exception as exc:
                    box["error"] = exc
                finally:
                    storage.close()

            thread = threading.Thread(target=run, daemon=True)
            thread.start()
            try:
                self._established(directory)
                server.board.inject("101", "in", "before-cut", key="before-cut")
                self._expect(server, "got before-cut")
                page.raise_after_click = True
                server.board.inject("101", "in", "cut-after-click", key="cut")
                self._expect(server, "got cut-after-click")
                time.sleep(1.2)
                self.assertEqual(self._texts(server).count("got cut-after-click"), 1)
                page.raise_after_click = False
                write_control(directory, pause=True, stop=False)
                self._status(directory, "paused")
                page.reload()
                server.board.inject("101", "in", "after-reload", key="reload")
                write_control(directory, pause=False, stop=False)
                self._expect(server, "got after-reload", timeout=15)
                self.assertEqual(self._texts(server).count("got before-cut"), 1)
            finally:
                stop["stop"] = True
                thread.join(8)
                page.close()
                if box.get("error"):
                    raise box["error"]

    def _texts(self, server):
        return [message["text"] for message in server.board.snapshot("101")["messages"]]

    def _expect(self, server, text, timeout=12):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if text in self._texts(server):
                self.assertEqual(self._texts(server).count(text), 1)
                return
            time.sleep(0.05)
        self.fail(f"missing {text}; tail={self._texts(server)[-5:]}")

    def _established(self, directory):
        deadline = time.time() + 20
        while time.time() < deadline:
            path = directory / "shadow.sqlite3"
            if path.exists():
                conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
                try:
                    row = conn.execute("SELECT established FROM dm_cursor").fetchone()
                except sqlite3.OperationalError:
                    row = None
                finally:
                    conn.close()
                if row and row[0]:
                    return
            time.sleep(0.05)
        self.fail("cursor was not established")

    def _status(self, directory, state):
        deadline = time.time() + 8
        while time.time() < deadline:
            if read_status(directory).get("state") == state:
                return
            time.sleep(0.05)
        self.fail(read_status(directory))

    def _burst(self, server, directory, pairs, expected):
        write_control(directory, pause=True, stop=False)
        self._status(directory, "paused")
        for text, key in pairs:
            server.board.inject("101", "in", text, key=key)
        write_control(directory, pause=False, stop=False)
        self._expect(server, expected)

    def _cancel_for_owner(self, server, gate):
        gate.unlink(missing_ok=True)
        server.board.inject("101", "in", "block-for-owner", key="owner-block")
        time.sleep(0.6)
        server.board.inject("101", "out", "i answered", key="owner-out")
        time.sleep(0.4)
        gate.write_text("go")
        time.sleep(1.5)
        self.assertNotIn("got block-for-owner", self._texts(server))
        gate.unlink(missing_ok=True)

    def _extend_during_draft(self, server, gate):
        gate.unlink(missing_ok=True)
        server.board.inject("101", "in", "block-for-more", key="more")
        time.sleep(0.6)
        server.board.inject("101", "in", "and-this", key="more-2")
        time.sleep(0.4)
        gate.write_text("go")
        self._expect(server, "got block-for-more | and-this")
        self.assertNotIn("got block-for-more", self._texts(server))
        gate.unlink(missing_ok=True)

    def _missed(self, server, directory):
        server.board.drop_watch = True
        time.sleep(0.4)
        started = time.monotonic()
        before = len(self._metrics(directory))
        server.board.inject("101", "in", "missed-one", key="miss")
        self._expect(server, "got missed-one", timeout=20)
        self.assertLess(time.monotonic() - started, 60)
        server.board.drop_watch = False
        deadline = time.time() + 8
        while time.time() < deadline:
            found = [
                item for item in self._metrics(directory)[before:]
                if item["source"] == "reconcile" and item["outcome"] == "confirmed"
            ]
            if found:
                self.assertLess(found[0]["detect_s"], 60)
                return
            time.sleep(0.05)
        self.fail(self._metrics(directory)[before:])

    def _timeout(self, server):
        started = time.monotonic()
        server.board.inject("101", "in", "timeout-please", key="timeout")
        self._expect(server, "got timeout-please", timeout=12)
        self.assertGreater(time.monotonic() - started, 1.5)
        self.assertEqual(self._texts(server).count("got timeout-please"), 1)

    def _unrelated(self, server):
        before = len(self._texts(server))
        server.board.inject("202", "in", "unrelated-secret-token", key="secret-2")
        server.board.touch()
        time.sleep(1.2)
        self.assertEqual(len(self._texts(server)), before)
        self.assertNotIn("unrelated-secret-token", self._texts(server))
        outs = [message for message in server.board.snapshot("202")["messages"] if message["side"] == "out"]
        self.assertEqual(outs, [])

    def _wrong_account(self, server):
        server.board.account = "acct-b"
        server.board.touch()
        time.sleep(0.4)
        server.board.inject("101", "in", "wrong-account", key="wrong")
        time.sleep(1.0)
        self.assertNotIn("got wrong-account", self._texts(server))
        server.board.account = "acct-a"
        server.board.touch()
        self._expect(server, "got wrong-account")

    def _background(self, server, directory, profile):
        """Cover the inbox, then let the worker select it again. One driver at a time."""
        write_control(directory, pause=True, stop=False)
        self._status(directory, "paused")
        pid = read_status(directory)["pid"]
        prefix = [
            _agent_bin(), "--session", f"shadow-dm-{pid}", "--profile", str(profile),
            "--headed", "false",
            "--args", ",".join(default_launch_args()),
        ]
        subprocess.run([*prefix, "tab", "new", "--label", "cover", "about:blank"],
                       check=True, capture_output=True, text=True, timeout=20)
        try:
            server.board.inject("101", "in", "while-covered", key="covered")
            time.sleep(0.6)
        finally:
            subprocess.run([*prefix, "tab", "close", "cover"],
                           check=False, capture_output=True, text=True, timeout=20)
        write_control(directory, pause=False, stop=False)
        self._expect(server, "got while-covered")

    def _dropped_submit(self, server, directory):
        server.board.drop_send = True
        server.board.inject("101", "in", "drop-submit", key="drop")
        deadline = time.time() + 20
        held = False
        while time.time() < deadline:
            if ("got drop-submit", "held") in self._outbox(directory):
                held = True
                break
            time.sleep(0.1)
        server.board.drop_send = False
        self.assertTrue(held, self._outbox(directory))
        self.assertNotIn("got drop-submit", self._texts(server))
        server.board.inject("101", "in", "after-drop", key="after-drop")
        self._expect(server, "got after-drop")

    def _idle(self, server, directory, seconds):
        deadline = time.time() + 15
        last = None
        stable = 0
        while time.time() < deadline:
            calls = read_status(directory).get("model_calls")
            if calls == last:
                stable += 1
                if stable >= 10:
                    break
            else:
                stable = 0
                last = calls
            time.sleep(0.1)
        else:
            self.fail(f"model calls did not settle: {read_status(directory)}")
        status = read_status(directory)
        pid = status["pid"]
        calls = status.get("model_calls")
        sent = len(self._texts(server))
        cpu = _cpu(pid)
        time.sleep(seconds)
        status = read_status(directory)
        return {
            "seconds": seconds,
            "model_calls_delta": status.get("model_calls") - calls,
            "sends_delta": len(self._texts(server)) - sent,
            "cpu_seconds": round(_cpu(pid) - cpu, 3),
            "reconcile_seconds": status.get("reconcile_seconds"),
            "pid": pid,
        }

    def _stop(self, proc, directory):
        if proc.poll() is None:
            write_control(directory, stop=True)
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)

    def _metrics(self, directory):
        path = directory / "dm-metrics.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]

    def _outbox(self, directory):
        conn = sqlite3.connect(f"file:{directory / 'shadow.sqlite3'}?mode=ro", uri=True)
        try:
            return conn.execute("SELECT text, state FROM outbox").fetchall()
        except sqlite3.OperationalError:
            return []
        finally:
            conn.close()

    def _report(self, directory, idle):
        metrics = self._metrics(directory)
        ordinary = [
            item["detect_s"] for item in metrics
            if item["outcome"] == "confirmed" and item["source"] == "listener" and not item["exceptional"]
            and item["detect_s"] is not None
        ]
        exceptional = [item for item in metrics if item["exceptional"]]
        return {
            "ordinary_samples": len(ordinary),
            "ordinary_p50_detect_s": None if not ordinary else round(_pct(ordinary, 50), 4),
            "ordinary_p95_detect_s": None if not ordinary else round(_pct(ordinary, 95), 4),
            "exceptional": len(exceptional),
            "idle": idle,
            "confirmed": sum(1 for item in metrics if item["outcome"] == "confirmed"),
            "uncertain": sum(1 for item in metrics if item["outcome"] == "uncertain"),
            "reconcile_confirmed": sum(
                1 for item in metrics if item["source"] == "reconcile" and item["outcome"] == "confirmed"),
        }
