"""Cursor for one bound thread.

A stable key is the identity when the page exposes one. Otherwise messages
match in order by side and text, so two identical texts stay distinct and two
notifications of one visible message stay one message.
"""

from __future__ import annotations


def project(messages):
    """Keep the fields the cursor is allowed to store."""
    stored = []
    for message in messages:
        stored.append({
            "key": message.get("key") or "",
            "side": message.get("side") or "unknown",
            "text": message.get("text") or "",
        })
    return stored


def _same(old, new, *, keyed):
    old_key = old.get("key") or ""
    new_key = new.get("key") or ""
    if keyed and (old_key or new_key):
        return bool(old_key) and old_key == new_key
    return old.get("side") == new.get("side") and old.get("text") == new.get("text")


def _align(stored, visible, *, keyed):
    start = 0
    fresh = []
    for message in visible:
        found = None
        for index in range(start, len(stored)):
            if _same(stored[index], message, keyed=keyed):
                found = index
                break
        if found is None:
            fresh.append(message)
        else:
            start = found + 1
    return fresh


def align(stored, visible):
    """Messages in `visible` that are not already in `stored`, in order."""
    fresh = _align(stored, visible, keyed=True)
    if stored and len(fresh) == len(visible):
        fallback = _align(stored, visible, keyed=False)
        if len(fallback) < len(fresh):
            return fallback
    return fresh


def open_turn(fresh):
    """Trailing inbound run. An outbound message closes everything before it."""
    if any(message.get("side") == "unknown" for message in fresh):
        return [], "unknown_sender"
    last_out = -1
    for index, message in enumerate(fresh):
        if message.get("side") == "out":
            last_out = index
    turn = [message for message in fresh[last_out + 1:] if message.get("side") == "in"]
    return turn, None


def turn_key(turn):
    return tuple((message.get("key") or "", message.get("side"), message.get("text") or "")
                 for message in turn)
