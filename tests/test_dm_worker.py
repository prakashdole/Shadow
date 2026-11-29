"""One worker, one thread, one send. The page here is in memory; the browser suite is separate."""

import io
import json
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from unittest.mock import MagicMock, patch
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import shadow.dm_browser
import shadow.dm_worker
import shadow.pair_reply
from shadow.dm_worker import (
    DETECT_P95_SECONDS, RECONCILE_SECONDS, RECOVER_SECONDS, TURN_RETRIES,
    eval_scorecard, listen, main, read_status, run_worker, supervise, write_control,
)
from shadow.gemini_client import ProviderFailure
from shadow.storage import StorageLocked, open_storage


class MemoryPage:
    def __init__(self):
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.messages = [{"key": "seed", "side": "out", "text": "hey", "arrived": time.time()}]
        self.other = []
        self.seq = 0
        self.installed = True
        self.composer = ""
        self.account = "acct-a"
        self.handle = ""
        self.thread = "101"
        self.online = True
        self.signed_in = True
        self.clicks = 0
        self.fail_click = None
        self.lose_send = False
        self.sent = []
        self.drop_wake = False
        self.reads = 0
        self.opens = 0
        self.background = False
        self.waiting = False
        self.wait_seq = None

    def open_thread(self):
        with self.lock:
            self.opens += 1
            self.thread = "101"
            self.installed = True
            return {"installed": True, "seq": self.seq}

    def install(self):
        with self.lock:
            self.installed = True
            return {"installed": True, "seq": self.seq}

    def wait(self, seq, timeout_s):
        with self.lock:
            self.waiting = True
            self.wait_seq = seq
        deadline = time.monotonic() + timeout_s
        try:
            while time.monotonic() < deadline:
                with self.lock:
                    if not self.installed:
                        return "detached"
                    if self.seq > seq:
                        return "listener"
                if self.wake.wait(0.01):
                    self.wake.clear()
            with self.lock:
                if not self.installed:
                    return "detached"
                if self.seq > seq:
                    return "listener"
            return "reconcile"
        finally:
            with self.lock:
                self.waiting = False

    def read(self):
        with self.lock:
            self.reads += 1
            return {
                "account": self.account, "username": "shadow.test", "handle": self.handle,
                "thread": self.thread,
                "path": f"/direct/t/{self.thread}/", "signed_in": self.signed_in,
                "online": self.online, "composer": self.composer,
                "messages": [dict(message) for message in self.messages],
                "watch": self.installed, "seq": self.seq,
            }

    def inject(self, side, text, key=None, thread="101", twice=False):
        message = {"key": key or f"k{time.time_ns()}", "side": side, "text": text, "arrived": time.time()}
        with self.lock:
            if thread != "101":
                self.other.append(message)
            else:
                self.messages.append(message)
            if not self.drop_wake:
                self.seq += 1
                if twice:
                    self.seq += 1
        self.wake.set()
        return message

    def compose(self, text):
        with self.lock:
            if self.composer:
                return {"ready": False, "reason": "owner_typing"}
            pre = sum(1 for message in self.messages if message["side"] == "out" and message["text"] == text)
            self.composer = text
            self._armed = text
            self._pre = pre
            return {"ready": True, "pre_copies": pre, "origin": time.monotonic()}

    def clear_composer(self):
        with self.lock:
            self.composer = ""

    def click_send(self, text=None):
        with self.lock:
            if self.lose_send or (text is not None and text != getattr(self, "_armed", None)):
                raise RuntimeError("send_control_lost")
            self.clicks += 1
            if self.fail_click == "before":
                self.composer = ""
                raise RuntimeError("before")
            self.messages.append({
                "key": f"sent-{self.clicks}", "side": "out", "text": self._armed, "arrived": time.time(),
            })
            self.sent.append(self._armed)
            self.composer = ""
            self.seq += 1
            failed_after = self.fail_click == "after"
        self.wake.set()
        if failed_after:
            raise RuntimeError("after")

    def confirm(self, text, pre, origin, early_absent=False):
        with self.lock:
            copies = sum(1 for message in self.messages if message["side"] == "out" and message["text"] == text)
        if copies == pre + 1:
            return {"state": "confirmed", "copies": copies}
        if copies == pre:
            return {"state": "absent", "copies": copies}
        return {"state": "unknown", "copies": copies}

    def reload(self):
        with self.lock:
            self.installed = False
            self.seq = 0
        self.wake.set()

    def close(self):
        self.wake.set()


class Replier:
    def __init__(self):
        self.calls = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self.timeouts = 0

    def __call__(self, bubbles, bundle):
        blob = json.dumps({"bubbles": bubbles, "bundle": bundle}, ensure_ascii=False)
        if "unrelated-secret-token" in blob:
            raise AssertionError("another thread reached the model")
        latest = list(bundle.get("latest") or [])
        self.calls.append(latest)
        if any(text in {"block-for-owner", "block-for-more"} for text in latest):
            self.entered.set()
            if not self.release.is_set():
                self.release.wait(5)
        if latest == ["timeout-please"] and self.timeouts < 1:
            self.timeouts += 1
            raise ProviderFailure("timeout")
        return {
            "action": "reply", "reply": "got " + " | ".join(latest), "why": "the latest fixture turn",
            "calls": 1, "provider_ms": 4, "tokens": 1, "routes": [], "error": None,
        }


def _p95(values):
    ordered = sorted(values)
    index = max(0, int(__import__("math").ceil(0.95 * len(ordered))) - 1)
    return ordered[index]


class WorkerTests(TestCase):
    def test_modules_do_not_import_playwright(self):
        self.assertNotIn("playwright", sys.modules)
        self.assertNotIn("playwright.sync_api", sys.modules)
        self.assertNotIn("playwright.async_api", sys.modules)

    def test_targets_are_frozen(self):
        self.assertEqual(RECONCILE_SECONDS, 15)
        self.assertEqual(DETECT_P95_SECONDS, 5)
        self.assertEqual(RECOVER_SECONDS, 60)
        self.assertEqual(TURN_RETRIES, 2)

    def test_qualification_matrix(self):
        page = MemoryPage()
        replier = Replier()
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            stop, thread, box = self._start(page, directory, replier)
            try:
                self._wait(box, lambda: page.reads >= 1)
                self.assertEqual(page.sent, [])
                for index in range(40):
                    page.inject("in", f"plain-{index}", key=f"p{index}")
                    self._wait(box, lambda i=index: f"got plain-{i}" in page.sent)
                page.background = True
                page.inject("in", "while-open", key="open")
                self._wait(box, lambda: "got while-open" in page.sent)
                page.inject("in", "dupnote", key="dup", twice=True)
                self._wait(box, lambda: page.sent.count("got dupnote") == 1)
                self._burst(box, page, directory, ["same", "same"], "got same | same")
                self._burst(box, page, directory, ["fast-a", "fast-b"], "got fast-a | fast-b")
                self._owner_during_draft(box, page, replier)
                self._extra_during_draft(box, page, replier)
                page.reload()
                page.inject("in", "after-reload", key="reload")
                self._wait(box, lambda: "got after-reload" in page.sent)
                before = list(page.sent)
                self._stop(stop, page, thread)
                stop, thread, box = self._start(page, directory, replier)
                page.inject("in", "after-restart", key="restart")
                self._wait(box, lambda: "got after-restart" in page.sent)
                self.assertEqual(page.sent[:len(before)], before)
                self._wait(box, lambda: page.waiting and page.wait_seq == page.seq)
                started = time.monotonic()
                page.drop_wake = True
                page.inject("in", "missed-one", key="miss")
                self._wait(box, lambda: "got missed-one" in page.sent, timeout=RECOVER_SECONDS)
                self.assertLess(time.monotonic() - started, RECOVER_SECONDS)
                page.drop_wake = False
                page.inject("in", "timeout-please", key="timeout")
                self._wait(box, lambda: "got timeout-please" in page.sent, timeout=8)
                self.assertEqual(page.sent.count("got timeout-please"), 1)
                clicks = page.clicks
                page.fail_click = "after"
                page.inject("in", "interrupt-after", key="after")
                self._wait(box, lambda: "got interrupt-after" in page.sent)
                time.sleep(0.4)
                self.assertEqual(page.clicks, clicks + 1)
                page.fail_click = "before"
                page.inject("in", "interrupt-before", key="before")
                self._wait(box, lambda: ("got interrupt-before", "held") in _outbox(directory), timeout=4)
                self.assertNotIn("got interrupt-before", page.sent)
                self.assertEqual(page.clicks, clicks + 2)
                page.fail_click = None
                sent = len(page.sent)
                calls = len(replier.calls)
                page.inject("in", "unrelated-secret-token", key="secret", thread="202")
                time.sleep(0.5)
                self.assertEqual(len(page.sent), sent)
                self.assertEqual(len(replier.calls), calls)
                page.account = "acct-b"
                page.inject("in", "wrong-account", key="wrong")
                time.sleep(0.4)
                self.assertNotIn("got wrong-account", page.sent)
                page.account = "acct-a"
                self._wait(box, lambda: "got wrong-account" in page.sent)
                page.composer = "still typing"
                page.inject("in", "while-typing", key="typing")
                time.sleep(0.4)
                self.assertNotIn("got while-typing", page.sent)
                page.composer = ""
                self._wait(box, lambda: "got while-typing" in page.sent)
                calls = len(replier.calls)
                sent = len(page.sent)
                time.sleep(1.0)
                self.assertEqual(len(replier.calls), calls)
                self.assertEqual(len(page.sent), sent)
                self.assertEqual(page.opens, 2)
                metrics = [
                    json.loads(line)
                    for line in (directory / "dm-metrics.jsonl").read_text(encoding="utf-8").splitlines()
                ]
                ordinary = [
                    item["detect_s"] for item in metrics
                    if item["outcome"] == "confirmed" and item["source"] == "listener" and not item["exceptional"]
                    and item["detect_s"] is not None
                ]
                self.assertGreaterEqual(len(ordinary), 40)
                self.assertLess(_p95(ordinary), DETECT_P95_SECONDS)
                missed = [item for item in metrics if item["outcome"] == "confirmed" and item["source"] == "reconcile"]
                self.assertTrue(missed)
                states = _outbox(directory)
                self.assertIn(("got interrupt-before", "held"), states)
                self.assertTrue(all(state == "confirmed" for text, state in states if text != "got interrupt-before"))
                self.assertEqual(len(page.sent), 52)
            finally:
                self._stop(stop, page, thread)

    def test_pause_survives_restart_and_blocks_sends(self):
        page = MemoryPage()
        replier = Replier()
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            stop, thread, box = self._start(page, directory, replier)
            self._wait(box, lambda: page.reads >= 1)
            write_control(directory, pause=True, stop=False)
            self._wait(box, lambda: read_status(directory).get("state") == "paused")
            page.inject("in", "while-paused", key="paused")
            time.sleep(0.6)
            self.assertNotIn("got while-paused", page.sent)
            self._stop(stop, page, thread)
            stop, thread, box = self._start(page, directory, replier)
            time.sleep(0.6)
            self.assertNotIn("got while-paused", page.sent)
            self.assertEqual(read_status(directory).get("state"), "paused")
            write_control(directory, pause=False, stop=False)
            self._wait(box, lambda: "got while-paused" in page.sent)
            self._stop(stop, page, thread)

    def test_second_opener_is_refused(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            held = open_storage(directory)
            try:
                with self.assertRaises(StorageLocked):
                    open_storage(directory)
                code = listen(directory, "acct-a", "101", url="http://127.0.0.1/direct/t/101/",
                              profile=directory / "profile")
                self.assertEqual(code, 2)
                self.assertEqual(read_status(directory)["state"], "overlap")
            finally:
                held.close()

    def test_supervise_restarts_until_stop(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            exits = []

            def spawn(command):
                exits.append(list(command))

                class Proc:
                    def wait(self):
                        if len(exits) == 2:
                            write_control(directory, stop=True)
                        return 1

                return Proc()

            result = supervise(["python", "-m", "tools.dm_worker", "run"], directory,
                               spawn=spawn, pause=lambda _s: None)
            self.assertEqual(result, [1, 1])
            self.assertEqual(len(exits), 2)
            self.assertEqual(supervise(["python"], directory, spawn=spawn, pause=lambda _s: None), [])

    def test_commands_do_not_take_the_storage_lock(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            self.assertEqual(main(["pause", "--data-dir", tmp]), 0)
            self.assertTrue(json.loads((directory / "dm-control.json").read_text())["pause"])
            self.assertEqual(main(["resume", "--data-dir", tmp]), 0)
            self.assertFalse(json.loads((directory / "dm-control.json").read_text())["pause"])
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                self.assertEqual(main(["status", "--data-dir", tmp]), 0)
            self.assertEqual(json.loads(buffer.getvalue()), {})
            with self.assertRaises(SystemExit):
                main(["run", "--data-dir", tmp, "--account", "acct-a", "--thread", "101",
                      "--live", "--reply-fixture"])

    def test_non_numeric_thread_exits_before_the_browser(self):
        with TemporaryDirectory() as tmp:
            missing = Path(tmp) / "absent"
            with self.assertRaises(SystemExit) as caught:
                listen(missing, "acct-a", " ", url="http://127.0.0.1/", profile=missing / "profile")
            self.assertIn("numeric", str(caught.exception))
            self.assertFalse(missing.exists())

    def test_startup_failures_use_distinct_exit_codes(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            with open_storage(directory) as storage:
                storage.set_runtime(account_id="other", mode="observe", autonomy_scope="thread")
            with patch("shadow.dm_browser.AgentSession", return_value=MagicMock()), \
                    patch("shadow.dm_browser.AgentPage", return_value=MagicMock()):
                code = listen(directory, "acct-a", "101", url="http://127.0.0.1/direct/t/101/",
                              profile=directory / "profile")
            self.assertEqual(code, 3)
            self.assertEqual(read_status(directory)["state"], "wrong_account")
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            page = MagicMock()
            page.open_thread.side_effect = OSError("down")
            with patch("shadow.dm_browser.AgentSession", return_value=MagicMock()), \
                    patch("shadow.dm_browser.AgentPage", return_value=page):
                code = listen(directory, "acct-a", "101", url="http://127.0.0.1/direct/t/101/",
                              profile=directory / "profile")
            self.assertEqual(code, 1)
            self.assertEqual(read_status(directory)["state"], "offline")

    def test_route_and_eval_commands_report_missing_credentials(self):
        if any(os.environ.get(name) for name in (
                "GEMINI_API_KEY", "GEMINI_API_KEY_2", "GEMINI_API_KEY_3", "REPLY_LAB_KIRO_API_KEY")):
            self.skipTest("credentials are present")
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = main(["routes"])
        report = json.loads(buffer.getvalue())
        self.assertEqual(code, 2)
        self.assertEqual(set(report["missing"]), {"gemini", "kiro"})
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = main(["eval"])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(buffer.getvalue())["evidence"], "not_run")

    def test_eval_scorecard_resumes_after_exit(self):
        root = Path(__file__).resolve().parents[1]
        inside = root / "dm-eval-scorecard.json"
        self.assertFalse(inside.exists())
        try:
            with self.assertRaises(SystemExit) as caught:
                main(["eval", "--scripted", "--limit", "1", "--scorecard", str(inside)])
            self.assertIn("outside", str(caught.exception))
            self.assertFalse(inside.exists())
        finally:
            inside.with_suffix(inside.suffix + ".tmp").unlink(missing_ok=True)
            inside.unlink(missing_ok=True)
        from shadow.settings import REPO_ROOT, data_dir
        target = data_dir() / "dm-eval-scorecard.json"
        self.assertNotIn(REPO_ROOT, target.parents)

        def run_cli(limit, scorecard):
            env = os.environ.copy()
            for name in ("GEMINI_API_KEY", "GEMINI_API_KEY_2", "GEMINI_API_KEY_3",
                         "REPLY_LAB_KIRO_API_KEY"):
                env.pop(name, None)
            done = subprocess.run(
                [sys.executable, "-m", "tools.dm_worker", "eval", "--scripted",
                 "--limit", str(limit), "--scorecard", str(scorecard)],
                cwd=root, env=env, capture_output=True, text=True,
            )
            self.assertEqual(done.returncode, 0, done.stderr[-400:])
            try:
                return json.loads(done.stdout)
            except json.JSONDecodeError:
                self.fail("eval summary was not json")

        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            path = directory / "scorecard.json"
            report = run_cli(1, path)
            self.assertEqual(report["evidence"], "scripted_fixture")
            self.assertEqual(report["ran"], 1)
            self.assertEqual(report["cases"], 1)
            self.assertNotIn(str(root), report["scorecard"])
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            saved = json.loads(path.read_text(encoding="utf-8"))
            row = saved["cases"][0]
            self.assertEqual(set(row), {
                "id", "gemini", "sonnet", "joint", "action", "error", "route_errors",
                "calls", "tokens", "provider_ms",
            })
            self.assertEqual(type(row["gemini"]).__name__, "str")
            self.assertEqual(type(row["sonnet"]).__name__, "str")
            self.assertEqual(type(row["joint"]).__name__, "str")
            self.assertIsNone(row["error"])
            self.assertIsNotNone(row["tokens"])
            self.assertTrue(all(item is None for item in row["route_errors"]))
            raw = path.read_text(encoding="utf-8")
            for banned in ('"bubbles"', '"reference"', '"latest"', '"gemini_reply"', "API_KEY"):
                self.assertNotIn(banned, raw)

            kill_path = directory / "killed.json"
            script = (
                "import sys, time\n"
                "from shadow.dm_worker import eval_scorecard\n"
                "from shadow.pair_cases import HELDOUT\n"
                "from shadow.pair_eval import run_case\n"
                "def run(case):\n"
                "    if case['id'] != HELDOUT[0]['id']:\n"
                "        time.sleep(60)\n"
                "    return run_case(case, sleep=lambda _s: None)\n"
                "eval_scorecard(HELDOUT[:3], run, sys.argv[1])\n"
            )
            env = os.environ.copy()
            for name in ("GEMINI_API_KEY", "GEMINI_API_KEY_2", "GEMINI_API_KEY_3",
                         "REPLY_LAB_KIRO_API_KEY"):
                env.pop(name, None)
            killer = subprocess.Popen(
                [sys.executable, "-c", script, str(kill_path)],
                cwd=root, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            )
            try:
                seen = False
                deadline = time.time() + 20
                while time.time() < deadline:
                    if killer.poll() is not None:
                        err = killer.stderr.read().decode("utf-8", "replace")
                        self.fail("eval exited before the kill: " + err[-400:])
                    if kill_path.exists():
                        try:
                            count = len(json.loads(kill_path.read_text(encoding="utf-8")).get("cases", []))
                        except json.JSONDecodeError:
                            time.sleep(0.05)
                            continue
                        if count >= 1:
                            seen = True
                            break
                    time.sleep(0.05)
                self.assertTrue(seen)
                killer.send_signal(signal.SIGKILL)
                killer.wait(timeout=5)
            finally:
                if killer.poll() is None:
                    killer.kill()
                    killer.wait(timeout=5)
                killer.stderr.close()
            killed = json.loads(kill_path.read_text(encoding="utf-8"))
            self.assertEqual(len(killed["cases"]), 1)
            self.assertEqual(kill_path.stat().st_mode & 0o777, 0o600)
            before = killed["cases"][0]
            resumed = run_cli(3, kill_path)
            self.assertEqual(resumed["ran"], 2)
            self.assertEqual(resumed["cases"], 3)
            after = json.loads(kill_path.read_text(encoding="utf-8"))["cases"]
            self.assertEqual(len(after), 3)
            self.assertEqual(len({item["id"] for item in after}), 3)
            self.assertEqual(after[0]["id"], before["id"])
            self.assertEqual(after[0]["calls"], before["calls"])
            self.assertEqual(after[0]["tokens"], before["tokens"])
            self.assertEqual(after[0]["provider_ms"], before["provider_ms"])
            self.assertEqual(kill_path.stat().st_mode & 0o777, 0o600)

            from shadow.pair_cases import DEV
            from shadow.pair_eval import run_case
            hold = next(case for case in DEV if case["expect"] == "hold")
            hold_path = directory / "hold.json"
            card, ran, _stored = eval_scorecard(
                [hold], lambda case: run_case(case, sleep=lambda _s: None), hold_path)
            self.assertEqual(ran, 1)
            self.assertEqual(card["cases"][0]["action"], "hold")
            self.assertEqual(card["cases"][0]["joint"], "")
            self.assertIsNone(card["cases"][0]["error"])

            def blank(case):
                return {
                    "action": "queued", "reply": "", "error": "timeout", "calls": 1,
                    "tokens": None, "provider_ms": 1.5, "proposals": {},
                    "routes": [{"error": "timeout"}, {"error": None}],
                }

            null_path = directory / "null.json"
            card, ran, _stored = eval_scorecard([{"id": "missing-fields"}], blank, null_path)
            self.assertIsNone(card["cases"][0]["gemini"])
            self.assertIsNone(card["cases"][0]["sonnet"])
            self.assertIsNone(card["cases"][0]["tokens"])
            self.assertEqual(card["cases"][0]["route_errors"], ["timeout", None])
            seen_ids = []
            card, ran, _stored = eval_scorecard(
                [{"id": "missing-fields"}, {"id": "second"}],
                lambda case: seen_ids.append(case["id"]) or blank(case), null_path)
            self.assertEqual(seen_ids, ["second"])
            self.assertEqual(ran, 1)
            self.assertIsNone(card["cases"][0]["gemini"])

            bad = directory / "bad.json"
            bad.write_text("{", encoding="utf-8")
            with self.assertRaises(SystemExit):
                eval_scorecard([{"id": "x"}], lambda case: {}, bad)
            self.assertEqual(bad.read_text(encoding="utf-8"), "{")

    def test_live_requires_the_signed_in_handle(self):
        with TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit) as caught:
                main(["run", "--data-dir", tmp, "--account", "acct-a", "--thread", "101", "--live"])
        self.assertIn("SHADOW_EXPECTED_ACCOUNT", str(caught.exception))

    def test_signed_in_handle_gates_replies(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            page = MemoryPage()
            page.handle = "other"
            replier = Replier()
            stop, thread, box = self._start(page, directory, replier, expected_handle="owner")
            try:
                self._wait(box, lambda: read_status(directory).get("state") == "wrong_account")
                page.inject("in", "while-wrong", key="wrong-handle")
                time.sleep(0.5)
                self.assertEqual(replier.calls, [])
                self.assertEqual(page.sent, [])
                page.handle = "owner"
                page.wake.set()
                self._wait(box, lambda: read_status(directory).get("state") == "listening")
                time.sleep(0.4)
                page.inject("in", "after-confirm", key="after")
                self._wait(box, lambda: "got after-confirm" in page.sent)
                self.assertNotIn("got while-wrong", page.sent)
                self.assertTrue(all("while-wrong" not in "".join(call) for call in replier.calls))
            finally:
                self._stop(stop, page, thread)
            self.assertNotIn("error", box)

    def test_lost_send_control_does_not_click(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            page = MemoryPage()
            page.lose_send = True
            replier = Replier()
            stop, thread, box = self._start(page, directory, replier)
            try:
                self._wait(box, lambda: read_status(directory).get("state") == "listening")
                time.sleep(0.4)
                clicks = page.clicks
                page.inject("in", "arm-missing", key="arm")
                self._wait(box, lambda: ("got arm-missing", "failed_before_submit") in _outbox(directory))
                self.assertEqual(page.clicks, clicks)
                self.assertEqual(page.sent, [])
                page.lose_send = False
                self._wait(box, lambda: page.sent.count("got arm-missing") == 1)
                self.assertEqual(page.clicks, clicks + 1)
            finally:
                self._stop(stop, page, thread)
            self.assertNotIn("error", box)

    def test_listen_flag_rejects_a_scheduled_send(self):
        from tools.screenshot_turn import main as screenshot_main
        with TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit):
                screenshot_main(["--data-dir", tmp, "--listen", "--deliver", "--live",
                                 "--allow-live-model", "--thread", "101"])

    def _start(self, page, directory, replier, expected_handle=None):
        stop = {"stop": False}
        box = {}

        def run():
            storage = open_storage(directory)
            try:
                box["result"] = run_worker(
                    page, storage, directory=directory, account="acct-a", thread="101",
                    reply=replier, reconcile_s=0.25, stop_flag=stop,
                    expected_handle=expected_handle)
            except Exception as exc:
                box["error"] = exc
            finally:
                storage.close()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return stop, thread, box

    def _stop(self, stop, page, thread):
        stop["stop"] = True
        page.wake.set()
        thread.join(3)

    def _wait(self, box, predicate, timeout=4):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if box.get("error"):
                raise box["error"]
            if predicate():
                return
            time.sleep(0.02)
        if box.get("error"):
            raise box["error"]
        raise AssertionError("timed out")

    def _burst(self, box, page, directory, texts, expected):
        write_control(directory, pause=True, stop=False)
        self._wait(box, lambda: read_status(directory).get("state") == "paused")
        for index, text in enumerate(texts):
            page.inject("in", text, key=f"burst-{text}-{index}-{time.time_ns()}")
        write_control(directory, pause=False, stop=False)
        self._wait(box, lambda: expected in page.sent)
        self.assertEqual(page.sent.count(expected), 1)

    def _owner_during_draft(self, box, page, replier):
        replier.release.clear()
        replier.entered.clear()
        page.inject("in", "block-for-owner", key="owner-block")
        self._wait(box, lambda: replier.entered.is_set())
        page.inject("out", "i answered", key="owner-out")
        replier.release.set()
        time.sleep(0.5)
        self.assertNotIn("got block-for-owner", page.sent)

    def _extra_during_draft(self, box, page, replier):
        replier.release.clear()
        replier.entered.clear()
        page.inject("in", "block-for-more", key="more-block")
        self._wait(box, lambda: replier.entered.is_set())
        page.inject("in", "and-this", key="more-extra")
        replier.release.set()
        self._wait(box, lambda: "got block-for-more | and-this" in page.sent)
        self.assertNotIn("got block-for-more", page.sent)


def _outbox(directory):
    path = directory / "shadow.sqlite3"
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return conn.execute("SELECT text, state FROM outbox ORDER BY id").fetchall()
    finally:
        conn.close()
