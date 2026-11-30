"""One Instagram DM worker. The same loop runs on a Mac or the server.

The Mac copy is for qualification. The server copy is the one that stays up.
They must not both be running: this process holds the storage lock, and it
answers only the thread it was given.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from shadow.dm_cursor import align, open_turn, project, turn_key
from shadow.gemini_client import ProviderFailure
from shadow.pair_reply import (
    GEMINI_MODEL, SONNET_MODEL, exchange, gemini_transport, kiro_transport, probe_routes,
)
from shadow.storage import StorageLocked, open_storage


# Frozen from a local agent-browser measurement before qualification:
# `wait --fn` returned in 0.012s when the observer counter had already moved,
# and a 1.2s timeout fired at 1.24s. A 15s reconcile therefore notices a missed
# event well inside 60s, without a model call while the inbox is idle.
RECONCILE_SECONDS = 15
TURN_RETRIES = 2
DETECT_P95_SECONDS = 5
RECOVER_SECONDS = 60


def control_path(directory):
    return Path(directory) / "dm-control.json"


def status_path(directory):
    return Path(directory) / "dm-status.json"


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload), encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(path)


class EvalBudget(Exception):
    """The live eval hit its provider-call cap before this case finished."""


def eval_scorecard(cases, run_case, path):
    """Append each finished case. A later run skips ids already in the file."""
    # ponytail: one writer; a lock if two evals share this file.
    from shadow.operations import private_destination

    path = private_destination(path, must_be_new=False)
    if path.exists():
        try:
            card = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            raise SystemExit("scorecard is unreadable; refusing to overwrite it")
        if type(card) is not dict or type(card.get("cases")) is not list:
            raise SystemExit("scorecard is unreadable; refusing to overwrite it")
    else:
        card = {"cases": []}
    done = {row.get("id") for row in card["cases"] if type(row) is dict}
    ran = 0
    for case in cases:
        if case["id"] in done:
            continue
        try:
            result = run_case(case)
        except EvalBudget:
            return card, ran, path
        proposals = result.get("proposals") or {}
        routes = result.get("routes") or []
        card["cases"].append({
            "id": case["id"],
            "gemini": proposals["a"] if "a" in proposals else None,
            "sonnet": proposals["b"] if "b" in proposals else None,
            "joint": result.get("reply"),
            "action": result.get("action"),
            "error": result.get("error"),
            "route_errors": [item.get("error") if type(item) is dict else None for item in routes],
            "calls": result.get("calls"),
            "tokens": result.get("tokens"),
            "provider_ms": result.get("provider_ms"),
        })
        write_json(path, card)
        done.add(case["id"])
        ran += 1
    return card, ran, path


def read_control(directory):
    data = read_json(control_path(directory), {"pause": False, "stop": False})
    return {"pause": bool(data.get("pause")), "stop": bool(data.get("stop"))}


def write_control(directory, **fields):
    current = read_control(directory)
    current.update(fields)
    write_json(control_path(directory), current)


def read_status(directory):
    return read_json(status_path(directory), {})


def _cursor(storage, account, thread):
    storage.conn.execute(
        "CREATE TABLE IF NOT EXISTS dm_cursor ("
        "account_id TEXT NOT NULL, thread_id TEXT NOT NULL, established INTEGER NOT NULL,"
        "stored_json TEXT NOT NULL, revision INTEGER NOT NULL, retries INTEGER NOT NULL,"
        "retry_not_before REAL NOT NULL, PRIMARY KEY (account_id, thread_id))")
    row = storage.conn.execute(
        "SELECT * FROM dm_cursor WHERE account_id = ? AND thread_id = ?",
        (account, thread)).fetchone()
    if row is None:
        return {"established": 0, "stored": [], "revision": 0, "retries": 0, "retry_not_before": 0.0}
    return {
        "established": row["established"], "stored": json.loads(row["stored_json"]),
        "revision": row["revision"], "retries": row["retries"],
        "retry_not_before": row["retry_not_before"],
    }


def _save_cursor(storage, account, thread, cursor):
    with storage.transaction() as conn:
        conn.execute(
            "INSERT INTO dm_cursor (account_id, thread_id, established, stored_json, revision,"
            " retries, retry_not_before) VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (account_id, thread_id) DO UPDATE SET established = excluded.established,"
            " stored_json = excluded.stored_json, revision = excluded.revision,"
            " retries = excluded.retries, retry_not_before = excluded.retry_not_before",
            (account, thread, int(cursor["established"]), json.dumps(cursor["stored"]),
             cursor["revision"], cursor["retries"], cursor["retry_not_before"]))


def _status(directory, **fields):
    current = read_status(directory)
    current.update(fields)
    current["updated_at"] = time.time()
    write_json(status_path(directory), current)


def _arrived(message, now):
    value = message.get("arrived") or 0
    try:
        value = float(value)
    except (TypeError, ValueError):
        return now
    if value > 10_000_000_000:
        value = value / 1000
    return value or now


def _media(turn):
    labels = [message.get("media") for message in turn if message.get("media")]
    if not labels:
        return None
    return {"labels": labels}


def _routes_public(result):
    return [
        {"provider": item.get("provider"), "requested": item.get("requested"),
         "returned": item.get("returned"), "confirmed": item.get("confirmed"),
         "ok": item.get("ok"), "latency_ms": item.get("latency_ms")}
        for item in result.get("routes") or []
    ]


def _paused(directory, storage):
    control = read_control(directory)
    runtime = storage.get_runtime() or {}
    if control_path(directory).exists():
        paused = control["pause"]
    else:
        paused = runtime.get("pause_reason") == "owner_pause"
    reason = "owner_pause" if paused else None
    if runtime.get("pause_reason") != reason or runtime.get("mode") != "autonomous":
        storage.set_runtime(
            account_id=(runtime.get("account_id") or ""),
            mode="autonomous", autonomy_scope="thread", pause_reason=reason,
            config_digest=runtime.get("config_digest"))
    return paused, control["stop"]


def _reconcile_outbox(storage, page, conversation_id, thread):
    """Confirm or hold attempts that may already have been submitted. Never clicks."""
    for item in storage.outbox_items(conversation_id):
        if item["state"] == "attempting":
            storage.transition(item["id"], "uncertain")
            item = storage.get_outbox_item(item["id"])
        if item["state"] != "uncertain":
            continue
        try:
            evidence = json.loads(item.get("evidence") or "{}")
        except json.JSONDecodeError:
            evidence = {}
        pre = evidence.get("pre_copies")
        origin = evidence.get("origin")
        if type(pre) is not int:
            storage.transition(item["id"], "held", evidence="missing_pre_send_count")
            continue
        found = page.confirm(item["text"], pre, origin, early_absent=True)
        if found["state"] == "confirmed":
            storage.confirm_send(item["id"], {"text": item["text"], "evidence": {"reloaded_thread": True}})
        elif found["state"] == "absent":
            storage.transition(item["id"], "held", evidence="not_in_fresh_view")


def _send(storage, page, conversation_id, revision, thread, account, text, routes, stored, expected,
          *, expected_handle=None):
    composed = page.compose(text)
    if not composed.get("ready"):
        return {"delivery": composed.get("reason") or "not_ready", "sends": 0, "clicks": 0}
    current = page.read()
    if current.get("thread") != thread or not _bound(current, account, expected_handle):
        page.clear_composer()
        return {"delivery": "stale", "sends": 0, "clicks": 0}
    fresh, problem = open_turn(align(stored, current["messages"]))
    if problem or turn_key(fresh) != expected:
        page.clear_composer()
        return {"delivery": "stale", "sends": 0, "clicks": 0}
    decision = storage.add_decision(
        conversation_id=conversation_id, source_revision=revision,
        record_json=json.dumps({"chars": len(text), "thread": thread}),
        versions_json=json.dumps({"routes": routes, "prompt": "dm-pair-1"}))
    item = storage.add_outbox_item(
        decision_id=decision, item_index=0, conversation_id=conversation_id,
        text=text, authority="autonomous", revision=revision)
    evidence = json.dumps({"pre_copies": composed["pre_copies"], "origin": composed["origin"], "thread": thread})
    storage.transition(item, "attempting", evidence=evidence)
    try:
        page.click_send(text)
    except Exception as exc:
        if "send_control_lost" in str(exc):
            storage.transition(item, "failed_before_submit", evidence="send_control_lost")
            try:
                page.clear_composer()
            except Exception:
                pass
            return {"delivery": "send_control_lost", "sends": 0, "clicks": 0}
        storage.transition(item, "uncertain", evidence=evidence)
        return {"delivery": "uncertain", "sends": 0, "clicks": 1, "exceptional": True}
    found = page.confirm(text, composed["pre_copies"], composed["origin"])
    if found["state"] == "confirmed":
        storage.confirm_send(item, {"text": text, "evidence": {"reloaded_thread": True}})
        return {"delivery": "confirmed", "sends": 1, "clicks": 1}
    storage.transition(item, "uncertain", evidence=evidence)
    return {"delivery": "uncertain", "sends": 0, "clicks": 1, "exceptional": True}


def _bound(view, account, expected_handle):
    """The fixture account marker and, on live Instagram, the signed-in profile handle."""
    if view.get("account") and view["account"] != account:
        return False
    if expected_handle is not None and (view.get("handle") or "") != expected_handle:
        return False
    return True


def run_worker(page, storage, *, directory, account, thread, reply, reconcile_s=RECONCILE_SECONDS,
               stop_flag=None, clock=None, max_cycles=None, expected_handle=None):
    """Listen, draft, and send for one thread. `reply` is the only model entry."""
    now = time.time if clock is None else clock
    directory = Path(directory)
    runtime = storage.get_runtime() or {}
    if runtime.get("account_id") not in (None, "", account):
        _status(directory, state="wrong_account", account=account, thread=thread, pid=os.getpid(),
                model_calls=0)
        return {"model_calls": 0, "metrics": [], "stop": "wrong_account"}
    storage.set_runtime(account_id=account, mode="autonomous", autonomy_scope="thread",
                        pause_reason=runtime.get("pause_reason"))
    conversation_id = storage.get_or_create_conversation(account, thread)
    try:
        page.open_thread()
    except Exception:
        _status(directory, state="offline", account=account, thread=thread, pid=os.getpid(), model_calls=0)
        return {"model_calls": 0, "metrics": [], "stop": "offline"}
    _reconcile_outbox(storage, page, conversation_id, thread)
    cursor = _cursor(storage, account, thread)
    model_calls = 0
    metrics = []

    def remember(metric):
        metrics.append(metric)
        with (directory / "dm-metrics.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(metric) + "\n")

    cycles = 0
    seq = 0
    while True:
        if max_cycles is not None and cycles >= max_cycles:
            break
        cycles += 1
        if stop_flag and stop_flag.get("stop"):
            break
        paused, stopped = _paused(directory, storage)
        if stopped or read_control(directory)["stop"]:
            break
        if paused:
            _status(directory, state="paused", account=account, thread=thread, pid=os.getpid(),
                    model_calls=model_calls, reconcile_seconds=reconcile_s)
            time.sleep(min(0.5, reconcile_s))
            continue
        signal_name = page.wait(seq, reconcile_s)
        view = page.read()
        seq = view.get("seq") or seq
        if not view.get("online"):
            _status(directory, state="offline", account=account, thread=thread, pid=os.getpid(),
                    model_calls=model_calls)
            continue
        if not view.get("signed_in"):
            _status(directory, state="login_required", account=account, thread=thread, pid=os.getpid(),
                    model_calls=model_calls)
            continue
        if not _bound(view, account, expected_handle):
            _status(directory, state="wrong_account", account=account, thread=thread, pid=os.getpid(),
                    model_calls=model_calls)
            continue
        if view.get("thread") != thread:
            try:
                page.open_thread()
            except Exception:
                _status(directory, state="offline", account=account, thread=thread, pid=os.getpid(),
                        model_calls=model_calls)
            continue
        if not view.get("watch"):
            try:
                installed = page.install()
                seq = installed.get("seq") or 0
            except Exception:
                _status(directory, state="offline", account=account, thread=thread, pid=os.getpid(),
                        model_calls=model_calls)
            view = page.read()
            signal_name = "reconcile"
        _status(directory, state="listening", account=account, thread=thread, pid=os.getpid(),
                model_calls=model_calls, reconcile_seconds=reconcile_s, last_source=signal_name,
                account_observed=("confirmed" if expected_handle is not None
                                  else view.get("account") or "unconfirmed"))
        if not cursor["established"]:
            cursor["stored"] = project(view["messages"])
            cursor["established"] = 1
            _save_cursor(storage, account, thread, cursor)
            continue
        if any(item["state"] in {"attempting", "uncertain"} for item in storage.outbox_items(conversation_id)):
            _reconcile_outbox(storage, page, conversation_id, thread)
            continue
        fresh = align(cursor["stored"], view["messages"])
        turn, problem = open_turn(fresh)
        if problem or not turn:
            if not problem:
                cursor["stored"] = project(view["messages"])
                cursor["retries"] = 0
                cursor["retry_not_before"] = 0
                _save_cursor(storage, account, thread, cursor)
            continue
        if cursor["retry_not_before"] and now() < cursor["retry_not_before"]:
            continue
        if view.get("composer"):
            continue
        stamp = now()
        arrival = min(_arrived(message, stamp) for message in turn)
        model_calls += 1
        try:
            result = reply(view["messages"], {"latest": [message["text"] for message in turn],
                                               "media": _media(turn)})
        except ProviderFailure as exc:
            result = {"action": "queued", "reply": "", "error": exc.code, "provider_ms": 0,
                      "calls": 0, "routes": [], "tokens": None}
        drafted = now()
        if result.get("action") == "queued":
            cursor["retries"] += 1
            if cursor["retries"] > TURN_RETRIES:
                cursor["stored"] = project(view["messages"])
                cursor["retries"] = 0
                cursor["retry_not_before"] = 0
                _save_cursor(storage, account, thread, cursor)
                remember(_metric(signal_name, arrival, stamp, drafted, None, None, "provider_hold", True))
            else:
                cursor["retry_not_before"] = now() + min(8, 2 ** cursor["retries"])
                _save_cursor(storage, account, thread, cursor)
                remember(_metric(signal_name, arrival, stamp, drafted, None, None, "queued", True))
            continue
        again = page.read()
        if again.get("thread") != thread or not _bound(again, account, expected_handle):
            continue
        if again.get("composer"):
            remember(_metric(signal_name, arrival, stamp, drafted, None, None, "owner", False))
            continue
        fresh_again, problem_again = open_turn(align(cursor["stored"], again["messages"]))
        if problem_again or turn_key(fresh_again) != turn_key(turn):
            remember(_metric(signal_name, arrival, stamp, drafted, None, None, "stale", False))
            continue
        if result.get("action") not in {"reply", "clarify"} or not result.get("reply"):
            cursor["stored"] = project(again["messages"])
            cursor["retries"] = 0
            cursor["retry_not_before"] = 0
            _save_cursor(storage, account, thread, cursor)
            remember(_metric(signal_name, arrival, stamp, drafted, None, None, result.get("action") or "hold",
                                   signal_name != "listener"))
            continue
        send_at = now()
        cursor["revision"] += 1
        retried = cursor["retries"] > 0
        delivery = _send(
            storage, page, conversation_id, cursor["revision"], thread, account, result["reply"],
            _routes_public(result), cursor["stored"], turn_key(turn),
            expected_handle=expected_handle)
        confirmed = now()
        if delivery["clicks"]:
            cursor["stored"] = project(again["messages"])
            cursor["retries"] = 0
            cursor["retry_not_before"] = 0
            _save_cursor(storage, account, thread, cursor)
        remember(_metric(
            signal_name, arrival, stamp, drafted, send_at, confirmed, delivery["delivery"],
            signal_name != "listener" or delivery.get("exceptional", False) or retried,
            provider_s=result.get("provider_ms", 0) / 1000))
    _status(directory, state="stopped", account=account, thread=thread, pid=os.getpid(),
            model_calls=model_calls, reconcile_seconds=reconcile_s)
    return {"model_calls": model_calls, "metrics": metrics, "stop": "stopped"}


def _metric(source, arrival, detected, drafted, send_at, confirmed, outcome, exceptional, provider_s=0):
    def gap(end):
        if end is None:
            return None
        return round(end - arrival, 4)
    return {
        "source": source, "exceptional": bool(exceptional), "outcome": outcome,
        "detect_s": gap(detected), "draft_s": gap(drafted), "send_s": gap(send_at),
        "confirmed_s": gap(confirmed), "provider_s": round(provider_s or 0, 4),
    }


def fixture_reply(bubbles, bundle):
    """Deterministic local answer. It never calls Gemini or Kiro."""
    latest = list(bundle.get("latest") or [])
    blob = json.dumps(bubbles, ensure_ascii=False) + json.dumps(bundle, ensure_ascii=False)
    if "unrelated-secret-token" in blob:
        raise AssertionError("another thread reached the fixture reply")
    if latest == ["timeout-please"] and not fixture_reply.used_timeout:
        fixture_reply.used_timeout = True
        raise ProviderFailure("timeout")
    if any(text in {"block-for-owner", "block-for-more"} for text in latest):
        gate = os.environ.get("SHADOW_FIXTURE_GATE")
        deadline = time.time() + 8
        while time.time() < deadline:
            if gate and Path(gate).exists():
                break
            time.sleep(0.05)
    text = "got " + " | ".join(latest)
    return {
        "action": "reply", "reply": text[:180], "why": "the latest fixture turn",
        "calls": 0, "provider_ms": 0, "tokens": None, "routes": [], "error": None,
    }


fixture_reply.used_timeout = False


def live_reply(bubbles, bundle):
    latest = bundle.get("latest") or []
    media = (bundle.get("media") or None)
    visible = [{"side": item["side"], "text": item["text"]}
               for item in bubbles if item.get("side") in {"in", "out"}]
    return exchange(visible, gemini_transport(GEMINI_MODEL), kiro_transport(SONNET_MODEL),
                    latest=latest, media=media)


def listen(directory, account, thread, *, url, profile, headed=False, reply=None,
           reconcile_s=RECONCILE_SECONDS, expected_handle=None):
    thread = str(thread).strip()
    if not thread.isdigit():
        raise SystemExit("a numeric thread id is required")
    from shadow.dm_browser import AgentPage, AgentSession
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    try:
        storage = open_storage(directory)
    except StorageLocked:
        _status(directory, state="overlap", account=account, thread=thread, pid=os.getpid(), model_calls=0)
        return 2
    session_name = f"shadow-dm-{os.getpid()}"
    profile = Path(profile)
    profile.mkdir(parents=True, exist_ok=True)
    session = AgentSession(session_name, profile, headed=headed)
    page = AgentPage(session, url, thread)
    stop_flag = {"stop": False}

    def _handle(signum, frame):
        stop_flag["stop"] = True

    previous = signal.signal(signal.SIGTERM, _handle)
    try:
        result = run_worker(page, storage, directory=directory, account=account, thread=str(thread),
                            reply=reply or live_reply, reconcile_s=reconcile_s, stop_flag=stop_flag,
                            expected_handle=expected_handle)
    finally:
        signal.signal(signal.SIGTERM, previous)
        page.close()
        storage.close()
    # 1 restarts under the service. 3 is a wrong signed-in account and must not spin.
    stop = result.get("stop") if isinstance(result, dict) else None
    return {"offline": 1, "wrong_account": 3}.get(stop, 0)


def supervise(command, directory, *, spawn=None, pause=None):
    """Restart the child after an ordinary exit. A stop file ends the loop."""
    starter = subprocess.Popen if spawn is None else spawn
    sleeper = time.sleep if pause is None else pause
    exits = []
    while True:
        if read_control(directory).get("stop"):
            return exits
        proc = starter(command)
        exits.append(proc.wait())
        if read_control(directory).get("stop"):
            return exits
        sleeper(0.2)


def _parser():
    parser = argparse.ArgumentParser(description="Listen to one Instagram DM thread and answer it once.")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_run(target):
        target.add_argument("--data-dir", type=Path, required=True)
        target.add_argument("--account", required=True)
        target.add_argument("--thread", required=True)
        target.add_argument("--fixture")
        target.add_argument("--live", action="store_true")
        target.add_argument("--headed", action=argparse.BooleanOptionalAction, default=False)
        target.add_argument("--expected-account",
                            default=os.environ.get("SHADOW_EXPECTED_ACCOUNT", ""),
                            help="Instagram handle that must be signed in. Required with --live.")
        target.add_argument("--profile", type=Path)
        target.add_argument("--reconcile-seconds", type=float, default=RECONCILE_SECONDS)
        target.add_argument("--reply-fixture", action="store_true",
                            help="Answer a local fixture with a fixed echo. Refused with --live.")
        return target

    add_run(sub.add_parser("run"))
    add_run(sub.add_parser("supervise"))
    for name in ("status", "pause", "resume", "stop"):
        item = sub.add_parser(name)
        item.add_argument("--data-dir", type=Path, required=True)
    sub.add_parser("routes")
    item = sub.add_parser("eval")
    item.add_argument("--scorecard", type=Path)
    item.add_argument("--scripted", action="store_true")
    item.add_argument("--limit", type=int)
    item.add_argument("--budget", type=int, help="Maximum provider calls for a live eval.")
    return parser


def _run_args(args):
    if not args.thread.isdigit():
        raise SystemExit("thread must be the numeric id from the Instagram URL")
    if bool(args.fixture) == bool(args.live):
        raise SystemExit("pass either --fixture URL or --live")
    expected = (args.expected_account or "").strip()
    if args.fixture:
        profile = args.profile or (args.data_dir / "fixture-profile")
        url = args.fixture
        expected = ""
    else:
        if not expected or any(char.isspace() for char in expected) or len(expected) > 30:
            raise SystemExit("live listening requires SHADOW_EXPECTED_ACCOUNT or --expected-account")
        from shadow.chromium import profile_path
        profile = args.profile or profile_path()
        url = f"https://www.instagram.com/direct/t/{args.thread}/"
    return profile, url, expected or None


def main(argv=None):
    args = _parser().parse_args(argv)
    if args.command == "routes":
        report = probe_routes()
        missing = [item.get("provider") for item in report
                   if not (item.get("ok") and item.get("confirmed"))]
        print(json.dumps({"routes": report, "missing": missing}))
        return 0 if report and not missing else 2
    if args.command == "eval":
        if not args.scripted and (
                not os.environ.get("GEMINI_API_KEY") or not os.environ.get("REPLY_LAB_KIRO_API_KEY")):
            print(json.dumps({
                "evidence": "not_run",
                "reason": "missing GEMINI_API_KEY or REPLY_LAB_KIRO_API_KEY",
                "owner_preference": "unverified",
            }))
            return 2
        if not args.scripted and (args.budget is None or args.budget < 1):
            raise SystemExit("set --budget to the maximum provider calls")
        from shadow.pair_cases import HELDOUT
        from shadow.settings import SettingsError, data_dir
        try:
            path = args.scorecard if args.scorecard else data_dir() / "dm-eval-scorecard.json"
        except SettingsError as exc:
            raise SystemExit(str(exc))
        cases = HELDOUT if args.limit is None else HELDOUT[:max(0, args.limit)]
        if args.scripted:
            from shadow.pair_eval import run_case

            def run(case):
                return run_case(case, sleep=lambda _s: None)

            evidence = "scripted_fixture"
        else:
            spent = {"n": 0}

            def metered(transport):
                def inner(system, user):
                    if spent["n"] >= args.budget:
                        raise EvalBudget()
                    spent["n"] += 1
                    return transport(system, user)
                return inner

            gemini, sonnet = metered(gemini_transport()), metered(kiro_transport())

            def run(case):
                return exchange(
                    case["bubbles"], gemini, sonnet, latest=case["latest"], media=case.get("media"))

            evidence = "live_models"
        try:
            card, ran, stored = eval_scorecard(cases, run, path)
        except ValueError as exc:
            raise SystemExit(str(exc))
        summary = {
            "evidence": evidence, "cases": len(card["cases"]), "ran": ran,
            "scorecard": str(stored),
            "note": "score these with the frozen rubric before treating them as a decision",
        }
        if evidence == "live_models":
            summary["provider_calls"] = spent["n"]
            summary["budget"] = args.budget
        print(json.dumps(summary))
        return 0
    directory = args.data_dir.expanduser().resolve()
    if args.command == "status":
        print(json.dumps(read_status(directory)))
        return 0
    if args.command == "pause":
        write_control(directory, pause=True, stop=False)
        return 0
    if args.command == "resume":
        write_control(directory, pause=False, stop=False)
        return 0
    if args.command == "stop":
        write_control(directory, stop=True)
        status = read_status(directory)
        pid = status.get("pid")
        if pid and pid != os.getpid():
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        return 0
    profile, url, expected_handle = _run_args(args)
    if args.command == "supervise":
        command = [sys.executable, "-m", "tools.dm_worker", "run",
                   "--data-dir", str(directory), "--account", args.account, "--thread", args.thread,
                   "--reconcile-seconds", str(args.reconcile_seconds)]
        if args.fixture:
            command.extend(["--fixture", args.fixture])
        else:
            command.append("--live")
        if not args.headed:
            command.append("--no-headed")
        if args.profile:
            command.extend(["--profile", str(args.profile)])
        if expected_handle:
            command.extend(["--expected-account", expected_handle])
        if args.reply_fixture:
            command.append("--reply-fixture")
        supervise(command, directory)
        return 0
    if args.reply_fixture and not args.fixture:
        raise SystemExit("--reply-fixture is only for the local fixture")
    return listen(directory, args.account, args.thread, url=url, profile=profile, headed=args.headed,
                  reply=fixture_reply if args.reply_fixture else None,
                  reconcile_s=args.reconcile_seconds, expected_handle=expected_handle)


def listen_cli(args):
    """Entry used by `python -m tools.screenshot_turn --listen`."""
    profile = args.profile
    expected = ""
    if args.fixture:
        url = args.fixture
        profile = profile or (args.data_dir / "fixture-profile")
    else:
        expected = (getattr(args, "expected_account", None)
                    or os.environ.get("SHADOW_EXPECTED_ACCOUNT", "")).strip()
        if not expected or any(char.isspace() for char in expected) or len(expected) > 30:
            raise SystemExit("live listening requires SHADOW_EXPECTED_ACCOUNT or --expected-account")
        from shadow.chromium import profile_path
        url = f"https://www.instagram.com/direct/t/{args.thread}/"
        profile = profile or profile_path()
    return listen(args.data_dir, args.account, args.thread, url=url, profile=profile, headed=False,
                  expected_handle=expected or None)
