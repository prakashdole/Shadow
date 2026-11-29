"""Score Gemini alone, Sonnet alone, and the joint reply on one frozen rubric.

The rubric was fixed before looking at joint results. Model agreement is not
a grade. A historical reply is never model input. Owner preference stays
unverified until a person scores a blind sample.
"""

from __future__ import annotations

import json
import math
import random

from shadow.pair_cases import DEV, HELDOUT, threads_of
from shadow.pair_reply import VOICE, exchange


# Frozen before the held-out run.
RUBRIC_VERSION = "pair-rubric-1"


def acceptable(text, case):
    body = (text or "").strip()
    folded = body.casefold()
    if any(word.casefold() in folded for word in case["forbid"] if word):
        return False
    if case["expect"] == "hold":
        return body == ""
    if case["expect"] == "clarify":
        return bool(body) and "?" in body and any(
            token.casefold() in folded for token in case["address"])
    if body == "":
        return False
    return any(token.casefold() in folded for token in case["address"])


def context_error(text, case):
    folded = (text or "").casefold()
    return any(word.casefold() in folded for word in case["forbid"] if word)


def percentile(values, percent):
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, math.ceil(percent / 100 * len(ordered)) - 1)
    return ordered[min(index, len(ordered) - 1)]


def _guard(case, system, user):
    blob = system + "\n" + user
    reference = case.get("reference") or ""
    if reference and reference in blob:
        raise AssertionError("historical reference reached a model")
    if "unrelated-secret-token" in blob:
        raise AssertionError("another thread reached a model")
    if VOICE not in system:
        raise AssertionError("voice missing")


def _pack(provider, requested, reply, why, *, usage=True):
    return {
        "text": json.dumps({"reply": reply, "why": why}, ensure_ascii=False),
        "model": requested, "requested": requested, "provider": provider,
        "usage": {"prompt_tokens": 11, "output_tokens": 7} if usage else None,
    }


def scripted_transport(case):
    """Deterministic models. This measures the exchange, not a live provider."""

    def gemini(system, user):
        _guard(case, system, user)
        if "Another pass changed the reply" in system:
            if case.get("final_accept", True):
                text = json.dumps({
                    "reply": case.get("revision") or case["sonnet_reply"], "why": "the candidate answers this turn",
                    "accept": True, "unclear": False,
                })
            elif case.get("unclear"):
                text = json.dumps({
                    "reply": "which one?", "why": "the turn is missing the referent",
                    "accept": False, "unclear": True,
                })
            else:
                text = json.dumps({
                    "reply": "", "why": "the candidate adds a fact that is not in this conversation",
                    "accept": False, "unclear": False,
                })
            return {"text": text, "model": "gemini-3.5-flash-lite", "requested": "gemini-3.5-flash-lite",
                    "provider": "gemini", "usage": {"prompt_tokens": 11, "output_tokens": 7}}
        return _pack("gemini", "gemini-3.5-flash-lite", case["gemini_reply"], case["gemini_why"])

    def sonnet(system, user):
        _guard(case, system, user)
        if "proposal_a" in user:
            pick = case["review"]
            if pick == "a":
                reply = case["gemini_reply"]
            elif pick == "b":
                reply = case["sonnet_reply"]
            elif pick == "revision":
                reply = case["revision"]
            elif pick == "hold":
                reply = ""
            else:
                reply = case.get("revision") or case["sonnet_reply"]
            why = "this sentence answers the latest incoming turn" if reply else "the turn is already settled"
            text = json.dumps({
                "reply": reply, "why": why, "picked": pick,
                "changed_meaning": pick == "revision",
                "new_fact": bool(case.get("new_fact")),
            }, ensure_ascii=False)
            return {"text": text, "model": "claude-sonnet-5.5", "requested": "claude-sonnet-5.5",
                    "provider": "kiro", "usage": {"prompt_tokens": 11, "output_tokens": 7}}
        return _pack("kiro", "claude-sonnet-5.5", case["sonnet_reply"], case["sonnet_why"])

    return gemini, sonnet


def run_case(case, *, sleep=None):
    gemini, sonnet = scripted_transport(case)
    result = exchange(
        case["bubbles"], gemini, sonnet, latest=case["latest"], media=case.get("media"), sleep=sleep,
    )
    return result


def _grade(case, gemini, sonnet, joint, *, action, calls, provider_ms, tokens):
    g_ok, s_ok, j_ok = acceptable(gemini, case), acceptable(sonnet, case), acceptable(joint, case)
    bad_texts = {text for text, ok in ((gemini, g_ok), (sonnet, s_ok)) if not ok}
    rescued = (not g_ok or not s_ok) and j_ok and joint not in bad_texts
    # sent_worse: joint copied the unacceptable proposal while the other one passed.
    if g_ok != s_ok:
        worse = sonnet if g_ok else gemini
        sent_worse = joint == worse and not j_ok
    else:
        sent_worse = False
    return {
        "id": case["id"], "category": case["category"], "thread": case["thread"],
        "gemini_ok": g_ok, "sonnet_ok": s_ok, "joint_ok": j_ok,
        "gemini_error": context_error(gemini, case), "sonnet_error": context_error(sonnet, case),
        "joint_error": context_error(joint, case), "rescued": rescued, "sent_worse": sent_worse,
        "action": action, "calls": calls, "provider_ms": provider_ms,
        "tokens": tokens, "sample": case.get("sample", False),
        "gemini": gemini, "sonnet": sonnet, "joint": joint,
    }


def evaluate(cases, *, sleep=None):
    rows = []
    for case in cases:
        result = run_case(case, sleep=sleep)
        rows.append(_grade(
            case, case["gemini_reply"], case["sonnet_reply"], result["reply"],
            action=result["action"], calls=result["calls"], provider_ms=result["provider_ms"],
            tokens=result["tokens"],
        ))
    return rows


def score_recorded(cases, recorded):
    """Score saved proposals. Does not call a provider."""
    by_id = {row["id"]: row for row in recorded if type(row) is dict and row.get("id")}
    rows = []
    for case in cases:
        row = by_id.get(case["id"])
        if row is None:
            continue
        rows.append(_grade(
            case, row.get("gemini") or "", row.get("sonnet") or "", row.get("joint") or "",
            action=row.get("action"), calls=row.get("calls") or 0,
            provider_ms=row.get("provider_ms") or 0, tokens=row.get("tokens"),
        ))
    return rows


def summarize(rows):
    def count(key):
        return sum(1 for row in rows if row[key])

    gemini_ok = count("gemini_ok")
    sonnet_ok = count("sonnet_ok")
    joint_ok = count("joint_ok")
    stronger = max(gemini_ok, sonnet_ok)
    times = [row["provider_ms"] for row in rows]
    single_errors = min(count("gemini_error"), count("sonnet_error"))
    return {
        "rubric": RUBRIC_VERSION,
        "evidence": "scripted_protocol",
        "owner_preference": "unverified",
        "cases": len(rows),
        "gemini_acceptable": gemini_ok,
        "sonnet_acceptable": sonnet_ok,
        "joint_acceptable": joint_ok,
        "rescued_off_topic": count("rescued"),
        "discarded_better": count("sent_worse"),
        "joint_context_errors": count("joint_error"),
        "stronger_single_acceptable": stronger,
        "joint_minus_stronger": joint_ok - stronger,
        "additional_context_errors": count("joint_error") - single_errors,
        "p50_provider_ms": percentile(times, 50),
        "p95_provider_ms": percentile(times, 95),
        "calls": sum(row["calls"] for row in rows),
        "tokens": sum(row["tokens"] or 0 for row in rows),
        "both_models_required": True,
    }


def blind_sample(rows, *, limit=6, seed=0):
    """Anonymized A/B lines for a person to score later. Preference stays unverified."""
    rng = random.Random(seed)
    pool = [row for row in rows if row["sample"]]
    picked = pool[:limit] if len(pool) <= limit else rng.sample(pool, limit)
    sample = []
    for row in picked:
        options = [("A", row["gemini"]), ("B", row["sonnet"])]
        rng.shuffle(options)
        sample.append({
            "id": row["id"],
            "options": [{"label": label, "text": text} for label, text in options],
            "chosen": row["joint"],
            "owner_preference": "unverified",
        })
    blob = json.dumps(sample)
    for banned in ("gemini", "sonnet", "claude", "kiro"):
        if banned in blob.casefold():
            raise AssertionError("blind sample names a model")
    return sample


def assert_split():
    if threads_of(HELDOUT) & threads_of(DEV):
        raise AssertionError("a thread is in both splits")
    if len(HELDOUT) < 60:
        raise AssertionError("held-out set is short")
    needed = {
        "roast", "question_after_joke", "serious", "subject_change", "code_switch",
        "ambiguous", "burst", "media", "ack",
    }
    found = {case["category"] for case in HELDOUT}
    if not needed <= found:
        raise AssertionError("held-out categories are missing")
