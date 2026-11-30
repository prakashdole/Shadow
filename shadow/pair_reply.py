"""Both reply models draft every Instagram DM, then one review pass if they differ.

Gemini 3.5 Flash-Lite and Claude Sonnet 5.5 each propose from the same
transcript. Sonnet reviews only when the proposals differ. Gemini gets one
final check only when that review changes the meaning or adds a fact.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import time

from shadow.gemini_client import ProviderFailure, generate as gemini_generate
from shadow.reply_lab import (
    SHARED_MAX_TOKENS, SHARED_TEMPERATURE, kiro_result,
)


# Frozen before held-out scoring and before the listener qualification.
EXCHANGE_ATTEMPTS = 3
REVIEW_STEPS = 1
FINAL_STEPS = 1
GEMINI_MODEL = "gemini-3.5-flash-lite"
SONNET_MODEL = "claude-sonnet-5.5"

VOICE = """Write the exact Instagram DM I would send next. My default voice with friends
is short, cocky, arrogant, playful, and sometimes blunt. I often reply with
one line. Match the language, spelling, rhythm, and energy of this particular
conversation. Answer what the person just said. Use an older message only
when it explains the current turn.

With friends, profanity can be ordinary banter in my voice. Words and
reactions I actually use include “MCBC”, “MDR CHOD”, “LODE”, “LOL”, “LMAOO”,
“🙏”, and “😭”. Use them when the exchange gives you a reason. If a friend
roasts me and our chat shows we roast each other, I can roast them back.
If they ask what time I’m arriving, answer the time question first. If the
conversation is serious, let that change the tone. A short plain answer can
sound more like me than a forced joke. Never invent familiarity, an inside
joke, a time, or a promise.

Return just two fields internally:
reply — the exact text to send, usually one short sentence or fragment.
why — one short sentence naming the specific context that makes this reply
right here. “It sounds appropriate” or “it matches the vibe” is too vague.

When reviewing the other model, prefer the sentence that answers the current
turn and sounds like me with this person. You may pick the other model’s
sentence exactly. Keep the reason internal."""

_PROPOSE = (
    "The latest unanswered incoming turn is identified in the user payload. "
    "Return one JSON object and nothing else, with exactly the keys reply and why. "
    "reply is the exact text to send, or an empty string when you hold. "
    "The recipient never sees why, model names, or alternatives."
)
_REVIEW = (
    "You already proposed independently. Compare proposal_a and proposal_b "
    "with the conversation. Return one JSON object and nothing else with keys "
    "reply, why, picked, changed_meaning, new_fact. "
    "picked is a, b, revision, clarify, or hold. "
    "changed_meaning is true only when reply changes what either proposal committed to. "
    "new_fact is true only when reply adds a fact that is not in the conversation. "
    "Do not name the models."
)
_FINAL = (
    "Another pass changed the reply. Return one JSON object and nothing else "
    "with keys reply, why, accept, unclear. "
    "accept is true only when the candidate answers the current turn and adds no fact. "
    "unclear is true when a missing detail would change the answer. "
    "If unclear, reply may be one natural clarifying question; otherwise leave reply empty when you reject it."
)

_RETRYABLE = {"timeout", "rate_limited"}
_LEAKS = ("proposal_a", "proposal_b", "gemini", "sonnet", "as an ai")


def render_context(bubbles, latest, media=None):
    conversation = []
    for bubble in bubbles:
        side = bubble.get("side") or bubble.get("speaker")
        speaker = "them" if side in ("in", "left", "them", "contact") else "me"
        conversation.append({"speaker": speaker, "text": bubble.get("text") or ""})
    return json.dumps({
        "conversation": conversation,
        "latest_unanswered_incoming": list(latest),
        "media": media or None,
    }, ensure_ascii=False)


def _fence(raw):
    text = (raw or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text


def _keys(value, expected):
    if type(value) is not dict or set(value) != set(expected):
        raise ValueError("unexpected keys")
    return value


def _reply_fields(reply, why):
    if type(reply) is not str or type(why) is not str:
        raise ValueError("fields")
    reply = reply.strip()
    why = why.strip()
    if not why or len(why) > 240:
        raise ValueError("why")
    if len(reply) > 180 or reply != reply.strip() or (reply and not reply.isprintable()):
        raise ValueError("reply")
    folded = reply.casefold()
    if any(token in folded for token in _LEAKS):
        raise ValueError("leak")
    return reply, why


def parse_proposal(raw):
    value = _keys(json.loads(_fence(raw)), ("reply", "why"))
    reply, why = _reply_fields(value["reply"], value["why"])
    return {"reply": reply, "why": why}


def parse_review(raw):
    value = _keys(json.loads(_fence(raw)), ("reply", "why", "picked", "changed_meaning", "new_fact"))
    if value["picked"] not in ("a", "b", "revision", "clarify", "hold"):
        raise ValueError("picked")
    if type(value["changed_meaning"]) is not bool or type(value["new_fact"]) is not bool:
        raise ValueError("flags")
    reply, why = _reply_fields(value["reply"], value["why"])
    if value["picked"] == "hold" and reply:
        raise ValueError("hold")
    if value["picked"] == "clarify" and "?" not in reply:
        raise ValueError("clarify")
    return {"reply": reply, "why": why, "picked": value["picked"],
            "changed_meaning": value["changed_meaning"], "new_fact": value["new_fact"]}


def parse_final(raw):
    value = _keys(json.loads(_fence(raw)), ("reply", "why", "accept", "unclear"))
    if type(value["accept"]) is not bool or type(value["unclear"]) is not bool:
        raise ValueError("flags")
    reply, why = _reply_fields(value["reply"], value["why"])
    return {"reply": reply, "why": why, "accept": value["accept"], "unclear": value["unclear"]}


def _usage_tokens(usage):
    if not usage:
        return None
    prompt = usage.get("prompt_tokens", usage.get("input_tokens"))
    output = usage.get("output_tokens")
    if type(prompt) is not int or type(output) is not int:
        return None
    return prompt + output


def _confirmed(requested, returned):
    if type(returned) is not str or not returned.strip():
        return False
    return returned == requested or returned.startswith(requested + "-") or returned.startswith(requested)


def _call(transport, system, user, *, attempts, sleep, role, parser):
    last = "provider"
    latency = 0.0
    for attempt in range(attempts):
        started = time.monotonic()
        try:
            result = transport(system, user)
        except ProviderFailure as exc:
            latency += (time.monotonic() - started) * 1000
            last = exc.code
            if exc.code not in _RETRYABLE or attempt + 1 == attempts:
                break
            sleep(0.5 * (2 ** attempt))
            continue
        latency += (time.monotonic() - started) * 1000
        if type(result) is not dict or type(result.get("text")) is not str:
            last = "invalid"
            break
        try:
            parsed = parser(result["text"])
        except (ValueError, TypeError, json.JSONDecodeError):
            last = "invalid"
            break
        requested = result.get("requested")
        returned = result.get("model")
        return {
            "ok": True, "parsed": parsed, "error": None, "role": role,
            "provider": result.get("provider"), "requested": requested, "returned": returned,
            "confirmed": _confirmed(requested, returned) if requested else bool(returned),
            "latency_ms": round(latency, 1), "tokens": _usage_tokens(result.get("usage")),
            "attempts": attempt + 1,
        }
    return {
        "ok": False, "parsed": None, "error": last, "role": role, "provider": None,
        "requested": None, "returned": None, "confirmed": False,
        "latency_ms": round(latency, 1), "tokens": None, "attempts": attempts,
    }


def _queued(routes, error):
    return {
        "action": "queued", "reply": "", "why": "", "calls": len(routes),
        "provider_ms": round(sum(item["latency_ms"] for item in routes), 1),
        "tokens": None, "routes": routes, "proposals": {}, "error": error,
    }


def _finish(action, reply, why, routes, proposals):
    tokens = [item["tokens"] for item in routes if item["tokens"] is not None]
    return {
        "action": action, "reply": reply if action in ("reply", "clarify") else "",
        "why": why, "calls": len(routes),
        "provider_ms": round(sum(item["latency_ms"] for item in routes), 1),
        "tokens": sum(tokens) if len(tokens) == len(routes) else None,
        "routes": routes, "proposals": proposals, "error": None,
    }


def exchange(bubbles, gemini, sonnet, *, latest, media=None, sleep=None, attempts=EXCHANGE_ATTEMPTS):
    """Return the one reply to send, a hold, a clarification, or a queue."""
    pause = time.sleep if sleep is None else sleep
    if attempts != EXCHANGE_ATTEMPTS and attempts < 1:
        raise ValueError("attempts")
    user = render_context(bubbles, latest, media)
    propose = VOICE + "\n\n" + _PROPOSE
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(_call, gemini, propose, user, attempts=attempts, sleep=pause,
                            role="propose", parser=parse_proposal)
        second = pool.submit(_call, sonnet, propose, user, attempts=attempts, sleep=pause,
                             role="propose", parser=parse_proposal)
        gemini_call = first.result()
        sonnet_call = second.result()
    routes = [gemini_call, sonnet_call]
    if not gemini_call["ok"] or not sonnet_call["ok"]:
        error = gemini_call["error"] or sonnet_call["error"]
        return _queued(routes, error)
    proposal_a = gemini_call["parsed"]
    proposal_b = sonnet_call["parsed"]
    proposals = {"a": proposal_a["reply"], "b": proposal_b["reply"]}
    if proposal_a["reply"] == proposal_b["reply"]:
        action = "reply" if proposal_a["reply"] else "hold"
        return _finish(action, proposal_a["reply"], proposal_a["why"], routes, proposals)
    if REVIEW_STEPS != 1:
        raise ValueError("review steps are frozen at one")
    review_user = user + "\n" + json.dumps(
        {"proposal_a": proposal_a, "proposal_b": proposal_b}, ensure_ascii=False)
    review = _call(sonnet, VOICE + "\n\n" + _REVIEW, review_user, attempts=attempts, sleep=pause,
                   role="review", parser=parse_review)
    routes.append(review)
    if not review["ok"]:
        return _queued(routes, review["error"])
    chosen = review["parsed"]
    if chosen["picked"] == "hold" or not chosen["reply"]:
        return _finish("hold", "", chosen["why"], routes, proposals)
    if chosen["changed_meaning"] or chosen["new_fact"]:
        if FINAL_STEPS != 1:
            raise ValueError("final step is frozen at one")
        final_user = user + "\n" + json.dumps({"candidate": chosen["reply"]}, ensure_ascii=False)
        final = _call(gemini, VOICE + "\n\n" + _FINAL, final_user, attempts=attempts, sleep=pause,
                      role="final", parser=parse_final)
        routes.append(final)
        if not final["ok"]:
            return _queued(routes, final["error"])
        decision = final["parsed"]
        if decision["accept"]:
            action = "clarify" if chosen["picked"] == "clarify" else "reply"
            return _finish(action, chosen["reply"], chosen["why"], routes, proposals)
        if decision["unclear"] and "?" in decision["reply"]:
            return _finish("clarify", decision["reply"], decision["why"], routes, proposals)
        return _finish("hold", "", decision["why"], routes, proposals)
    action = "clarify" if chosen["picked"] == "clarify" else "reply"
    return _finish(action, chosen["reply"], chosen["why"], routes, proposals)


def gemini_transport(model=GEMINI_MODEL, *, call=None):
    def transport(system, user):
        result = gemini_generate(
            model=model, system=system, parts=[{"text": user}],
            temperature=SHARED_TEMPERATURE, max_output_tokens=SHARED_MAX_TOKENS,
            timeout=20, attempts=1, thinking=None, call=call,
        )
        return {
            "text": result["text"], "model": result.get("model"), "requested": model,
            "provider": "gemini", "usage": result.get("usage"),
        }
    return transport


def kiro_transport(model=SONNET_MODEL, base_url=None):
    import os
    spec = {
        "model": model,
        "base_url": base_url or os.environ.get("REPLY_LAB_KIRO_BASE_URL", "http://127.0.0.1:8000/v1"),
    }

    def transport(system, user):
        result = kiro_result(spec, system, user)
        return {
            "text": result["text"], "model": result.get("model"), "requested": model,
            "provider": "kiro", "usage": result.get("usage"),
        }
    return transport


def probe_routes(gemini=None, sonnet=None):
    """One harmless synthetic call on each configured route. No inbox content."""
    latest = ["Synthetic route check. There is no person and no conversation."]
    user = render_context([], latest, None)
    system = VOICE + "\n\n" + _PROPOSE
    routes = []
    pairs = (
        ("gemini", GEMINI_MODEL, gemini or gemini_transport()),
        ("kiro", SONNET_MODEL, sonnet or kiro_transport()),
    )
    for provider, requested, transport in pairs:
        started = time.monotonic()
        try:
            result = transport(system, user)
        except ProviderFailure as exc:
            routes.append({
                "ok": False, "error": exc.code, "provider": provider, "requested": requested,
                "returned": None, "confirmed": False,
                "latency_ms": round((time.monotonic() - started) * 1000, 1),
            })
            continue
        requested = result.get("requested")
        returned = result.get("model")
        routes.append({
            "ok": type(result.get("text")) is str and bool(result.get("text")),
            "error": None, "provider": result.get("provider"), "requested": requested,
            "returned": returned, "confirmed": _confirmed(requested, returned) if requested else False,
            "latency_ms": round((time.monotonic() - started) * 1000, 1),
        })
    return routes
