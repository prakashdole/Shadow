"""Drive one Chromium session with Vercel agent-browser. Playwright is not used."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time

from shadow.dom import JS_NAV_HANDLE, JS_RAW, thread_id_from_url


AGENT_BROWSER_VERSION = "0.45.0"
_BIN = None


class DriveError(RuntimeError):
    pass


def _agent_bin():
    global _BIN
    override = os.environ.get("SHADOW_AGENT_BROWSER")
    path = Path(override) if override else (
        Path.home() / ".cache/shadow/agent-browser-0.45.0/node_modules/.bin/agent-browser")
    if not path.is_file():
        raise DriveError("agent_browser_unavailable")
    if _BIN and not override:
        return _BIN
    try:
        proc = subprocess.run([str(path), "--version"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        raise DriveError("agent_browser_unavailable") from None
    if AGENT_BROWSER_VERSION not in (proc.stdout + proc.stderr):
        raise DriveError("agent_browser_version")
    if not override:
        _BIN = str(path)
    return str(path)


def default_launch_args():
    if sys.platform.startswith("linux"):
        return ["--no-sandbox", "--disable-dev-shm-usage"]
    return []


class AgentSession:
    def __init__(self, session, profile, *, headed=False, launch_args=None, executable=None):
        self.session = session
        self.profile = str(Path(profile))
        self.headed = headed
        self.launch_args = list(launch_args if launch_args is not None else default_launch_args())
        self.executable = executable
        self.bin = _agent_bin()

    def prefix(self):
        command = [self.bin, "--session", self.session, "--profile", self.profile,
                   "--headed", "true" if self.headed else "false"]
        if self.executable:
            command.extend(["--executable-path", self.executable])
        if self.launch_args:
            command.extend(["--args", ",".join(self.launch_args)])
        return command

    def run(self, args, timeout=30):
        try:
            proc = subprocess.run(
                [*self.prefix(), *args], capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise DriveError("agent_browser_timeout") from None
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip().splitlines()
            raise DriveError(detail[-1][:240] if detail else "agent_browser_failed")
        return proc

    def json(self, args, timeout=30):
        proc = self.run(["--json", *args], timeout=timeout)
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError:
            raise DriveError("agent_browser_failed") from None
        if not payload.get("success"):
            raise DriveError(str(payload.get("error") or "agent_browser_failed")[:240])
        return payload.get("data") or {}

    def eval(self, expression, timeout=30):
        return self.json(["eval", expression], timeout=timeout).get("result")

    def click(self, selector):
        self.run(["click", selector], timeout=15)

    def insert(self, text):
        self.run(["keyboard", "inserttext", "--", text], timeout=15)

    def close(self):
        try:
            self.run(["close"], timeout=20)
        except DriveError:
            pass


_INSTALL = r"""(() => {
  const list = document.querySelector('[aria-label="Thread list"]');
  const pane = document.querySelector('[aria-label="Messages"], [role="log"]');
  const scoped = !!(list || pane);
  const roots = [list, pane].filter(Boolean);
  if (!roots.length) roots.push(document.body);
  const previous = window.__shadowWake;
  if (previous && previous.observer && previous.scoped === scoped) {
    return {installed: true, seq: previous.seq, scoped};
  }
  if (previous && previous.observer) previous.observer.disconnect();
  const state = previous || {seq: 0};
  state.installed = true;
  state.scoped = scoped;
  const bump = () => { if (window.__shadowDrop) return; state.seq += 1; };
  const observer = new MutationObserver(bump);
  for (const root of roots) {
    observer.observe(root, {subtree: true, childList: true, characterData: true, attributes: true,
      attributeFilter: ['aria-label', 'aria-busy']});
  }
  state.observer = observer;
  window.__shadowWake = state;
  return {installed: true, seq: state.seq, scoped};
})()"""

_READ = (
    "(() => { const raw = (" + JS_RAW + ")();"
    " const nodes = [...document.querySelectorAll('[role=\"article\"]')];"
    " raw.marks = nodes.map(el => ({key: el.getAttribute('data-shadow-key') || '',"
    " arrived: Number(el.getAttribute('data-arrived') || 0)}));"
    " raw.account = (document.body && document.body.getAttribute('data-account')) || '';"
    " raw.username = (document.body && document.body.getAttribute('data-username')) || '';"
    " try { raw.handle = (" + JS_NAV_HANDLE + ")(); } catch (e) { raw.handle = null; }"
    " raw.online = navigator.onLine;"
    " raw.watch = !!(window.__shadowWake && window.__shadowWake.observer);"
    " raw.seq = window.__shadowWake ? window.__shadowWake.seq : 0;"
    " return raw; })()"
)

_ARM = r"""(() => {
  const bounds = el => el.getBoundingClientRect();
  const visible = el => {
    const r = bounds(el);
    return r.width > 0 && r.height > 0 && r.right > 0 && r.left < innerWidth
      && r.bottom > 0 && r.top < innerHeight;
  };
  const boxes = [...document.querySelectorAll('[contenteditable="true"]')].filter(el => {
    const r = bounds(el);
    return visible(el) && r.x > 370 && r.y > 480 && r.width > 110;
  });
  const composer = boxes.length === 1 ? boxes[0] : null;
  const buttons = [...document.querySelectorAll('button,[role="button"]')].filter(el => {
    const r = bounds(el);
    return visible(el) && r.x > 370 && r.y > 480 && !el.disabled
      && el.getAttribute('aria-disabled') !== 'true'
      && (el.getAttribute('aria-label') || el.innerText || '').trim() === 'Send';
  });
  document.querySelectorAll('[data-shadow-target]').forEach(el => el.removeAttribute('data-shadow-target'));
  if (composer) composer.setAttribute('data-shadow-target', 'composer');
  if (buttons.length === 1) buttons[0].setAttribute('data-shadow-target', 'send');
  return {composer: !!composer, send: buttons.length === 1,
          text: composer ? composer.innerText.trim() : null, origin: performance.timeOrigin};
})()"""


def _count_js(text):
    return (
        "((expected) => { const bounds = el => el.getBoundingClientRect();"
        " const visible = el => { const r = bounds(el); return r.width > 0 && r.height > 0; };"
        " const copies = [...document.querySelectorAll('div,span')].filter(el =>"
        " !el.children.length && visible(el) && bounds(el).x > 370"
        " && !el.closest('[contenteditable=\"true\"]') && el.textContent.trim() === expected).length;"
        " const composer = document.querySelector('[contenteditable=\"true\"]');"
        " return {copies, origin: performance.timeOrigin,"
        " text: composer ? composer.innerText.trim() : null}; })("
        + json.dumps(text) + ")"
    )


def messages_from_raw(raw):
    articles = raw.get("articles") or []
    marks = raw.get("marks") if len(raw.get("marks") or []) == len(articles) else [{} for _ in articles]
    pane = raw.get("pane") or {}
    right = pane.get("right") or 0
    left = pane.get("left") or 0
    mid = (left + right) / 2 if right else None
    messages = []
    for article, mark in zip(articles, marks):
        if not article.get("laid"):
            continue
        text = (article.get("text") or "").strip()
        media = article.get("media_label")
        if not text and not media:
            continue
        conflict = article.get("runtime_identity_conflict") or article.get("runtime_outgoing_conflict")
        if conflict:
            side = "unknown"
            key = ""
        elif article.get("runtime_outgoing") is True:
            side, key = "out", article.get("runtime_message_id") or ""
        elif article.get("runtime_outgoing") is False:
            side, key = "in", article.get("runtime_message_id") or ""
        elif article.get("sender_candidates") == ["owner"]:
            side, key = "out", article.get("runtime_message_id") or (mark or {}).get("key") or ""
        elif article.get("sender_candidates") == ["contact"]:
            side, key = "in", article.get("runtime_message_id") or (mark or {}).get("key") or ""
        elif mid is not None and article.get("centre") is not None:
            side = "out" if article["centre"] > mid else "in"
            key = article.get("runtime_message_id") or (mark or {}).get("key") or ""
        else:
            side, key = "unknown", ""
        messages.append({
            "key": key or "", "side": side, "text": text or (media or ""),
            "media": media, "arrived": (mark or {}).get("arrived") or 0,
        })
    return messages


def _signed_in(path):
    lowered = (path or "").lower()
    return not any(part in lowered for part in (
        "/accounts/login", "/challenge", "/checkpoint", "/suspended"))


class AgentPage:
    """One visible Chromium tab, observed and clicked through agent-browser."""

    def __init__(self, session, url, thread):
        self.session = session
        self.url = url
        self.thread = str(thread)
        self.inbox_tab = None
        self.raise_after_click = False
        self._verify_tabs = 0

    def _use_inbox(self):
        if self.inbox_tab:
            self.session.run(["tab", self.inbox_tab], timeout=15)

    def open_thread(self):
        self.session.run(["open", self.url], timeout=60)
        self.session.run(["set", "viewport", "1280", "720", "1"], timeout=15)
        needle = f"/direct/t/{self.thread}"
        tabs = self.session.json(["tab"], timeout=15).get("tabs") or []
        match = [tab for tab in tabs if needle + "/" in (tab.get("url") or "")
                 or (tab.get("url") or "").rstrip("/").endswith(needle)]
        if len(match) != 1:
            raise DriveError("inbox_tab")
        self.inbox_tab = match[0]["tabId"]
        self._use_inbox()
        try:
            self.session.run(["tab", "keep", "live", self.inbox_tab], timeout=15)
        except DriveError:
            pass
        return self.install()

    def install(self):
        self._use_inbox()
        return self.session.eval(_INSTALL) or {"installed": False, "seq": 0}

    def wait(self, seq, timeout_s):
        self._use_inbox()
        timeout_ms = max(200, int(timeout_s * 1000))
        expression = f"window.__shadowWake && window.__shadowWake.seq > {int(seq)}"
        try:
            proc = subprocess.run(
                [*self.session.prefix(), "wait", "--fn", expression, "--timeout", str(timeout_ms)],
                capture_output=True, text=True, timeout=timeout_s + 15)
        except subprocess.TimeoutExpired:
            return "detached"
        if proc.returncode == 0:
            return "listener"
        detail = (proc.stdout + proc.stderr).lower()
        if "timed out" in detail:
            return "reconcile"
        return "detached"

    def read(self):
        try:
            self._use_inbox()
            raw = self.session.eval(_READ, timeout=30) or {}
        except DriveError:
            return {"account": "", "username": "", "handle": "", "thread": "", "path": "",
                    "signed_in": False, "online": False, "composer": "", "messages": [],
                    "watch": False, "seq": 0}
        path = raw.get("path") or ""
        return {
            "account": raw.get("account") or "",
            "username": raw.get("username") or "",
            "handle": raw.get("handle") or "",
            "thread": thread_id_from_url(path) or "",
            "path": path,
            "signed_in": _signed_in(path),
            "online": bool(raw.get("online", True)),
            "composer": raw.get("composer_text") or "",
            "messages": messages_from_raw(raw),
            "watch": bool(raw.get("watch")),
            "seq": int(raw.get("seq") or 0),
        }

    def compose(self, text):
        self._use_inbox()
        info = self.session.eval(_ARM) or {}
        if not info.get("composer"):
            return {"ready": False, "reason": "composer_unavailable"}
        if info.get("text"):
            return {"ready": False, "reason": "owner_typing"}
        counted = self.session.eval(_count_js(text)) or {}
        self.session.click('[data-shadow-target="composer"]')
        self.session.insert(text)
        # Instagram renders Send only once the composer has text.
        typed = self.session.eval(_ARM) or {}
        if typed.get("text") != text:
            self.clear_composer()
            return {"ready": False, "reason": "text_not_entered"}
        if not typed.get("send"):
            self.clear_composer()
            return {"ready": False, "reason": "composer_unavailable"}
        return {"ready": True, "pre_copies": int(counted.get("copies") or 0), "origin": info.get("origin")}

    def clear_composer(self):
        self._use_inbox()
        # Instagram's Lexical editor ignores a textContent reset; select-all and delete clears it.
        if (self.session.eval(_ARM) or {}).get("composer"):
            self.session.click('[data-shadow-target="composer"]')
            self.session.run(["press", "Meta+a" if sys.platform == "darwin" else "Control+a"], timeout=15)
            self.session.run(["press", "Backspace"], timeout=15)
        self.session.eval(
            "document.querySelectorAll('[contenteditable=\"true\"]').forEach(el => {"
            " if (el.innerText.trim()) el.textContent = ''; })")

    def click_send(self, text):
        self._use_inbox()
        info = self.session.eval(_ARM) or {}
        if info.get("text") != text or not info.get("send"):
            raise DriveError("send_control_lost")
        self.session.click('[data-shadow-target="send"]')
        if self.raise_after_click:
            raise DriveError("interrupted_after_click")

    def confirm(self, text, pre_copies, origin, *, early_absent=False):
        self._verify_tabs += 1
        label = f"v{self._verify_tabs}"
        state, copies = "unknown", None
        try:
            self.session.run(["tab", "new", "--label", label, self.url], timeout=30)
            deadline = time.monotonic() + (1.5 if early_absent else 12)
            while time.monotonic() < deadline:
                try:
                    found = self.session.eval(_count_js(text)) or {}
                except DriveError:
                    found = {}
                copies = found.get("copies")
                fresh = found.get("origin") not in (None, origin)
                if fresh and copies == pre_copies + 1 and not found.get("text"):
                    state = "confirmed"
                    break
                if early_absent and fresh and copies == pre_copies and not found.get("text"):
                    state = "absent"
                    break
                time.sleep(0.25)
            if state != "confirmed":
                found = self.session.eval(_count_js(text)) or {}
                copies = found.get("copies")
                fresh = found.get("origin") not in (None, origin)
                if fresh and copies == pre_copies + 1 and not found.get("text"):
                    state = "confirmed"
                elif fresh and copies == pre_copies:
                    state = "absent"
        finally:
            try:
                self.session.run(["tab", "close", label], timeout=15)
            except DriveError:
                pass
            if self.inbox_tab:
                try:
                    self.session.run(["tab", self.inbox_tab], timeout=15)
                except DriveError:
                    pass
        return {"state": state, "copies": copies}

    def reload(self):
        self.session.run(["open", self.url], timeout=60)
        self.install()

    def close(self):
        self.session.close()
