"""Local inbox page for the listener. It is not Instagram and it never calls a model."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time
from urllib.parse import urlsplit


PAGE = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>fixture</title>
<style>
  html, body { margin: 0; width: 1280px; height: 720px; background: #fff; overflow: hidden; }
  #threads { position: absolute; left: 0; top: 0; width: 300px; height: 720px; }
  a.who { position: absolute; left: 320px; top: 8px; }
  #pane { position: absolute; left: 300px; top: 40px; width: 980px; height: 580px;
          overflow-y: auto; direction: ltr; }
  #bar { position: absolute; left: 300px; top: 620px; width: 980px; height: 100px; }
  #composer { position: absolute; left: 140px; top: 32px; width: 640px; height: 36px; }
  #send { position: absolute; left: 800px; top: 32px; width: 72px; height: 36px; }
  article { display: block; width: 220px; margin-top: 8px; }
  article.in { margin-left: 16px; }
  article.out { margin-left: 740px; }
</style></head>
<body data-account="__ACCOUNT__" data-username="__USERNAME__">
<div id="threads" aria-label="Thread list"></div>
<a class="who" href="/__USERNAME__/">__USERNAME__</a>
<div id="pane" role="log" aria-label="Messages">__MESSAGES__</div>
<div id="bar">
  <div id="composer" contenteditable="true" aria-label="Message"></div>
  <button id="send" type="button">Send</button>
</div>
<script>
const THREAD = __THREAD__;
let gen = __GEN__;
async function tick() {
  try {
    const state = await fetch("state.json", {cache: "no-store"}).then(r => r.json());
    window.__shadowDrop = !!state.drop_watch;
    if (state.drop_watch && window.__shadowWake && window.__shadowWake.observer) {
      window.__shadowWake.observer.disconnect();
      window.__shadowWake.observer = null;
    }
    if (typeof state.account === "string") document.body.dataset.account = state.account;
    if (state.generation !== gen) {
      gen = state.generation;
      document.getElementById("pane").innerHTML = state.html;
    }
    if (state.drop_watch && window.__shadowWake && window.__shadowWake.observer) {
      window.__shadowWake.observer.disconnect();
      window.__shadowWake.observer = null;
    }
  } catch (err) {}
}
setInterval(tick, 100);
// Like Instagram, Send exists only while the composer has text.
const sendButton = document.getElementById("send");
const syncSend = () => {
  sendButton.style.display = document.getElementById("composer").innerText.trim() ? "" : "none";
};
document.getElementById("composer").addEventListener("input", syncSend);
setInterval(syncSend, 50);
syncSend();
document.getElementById("send").addEventListener("click", async () => {
  const composer = document.getElementById("composer");
  const text = composer.innerText.trim();
  if (!text) return;
  composer.innerText = "";
  await fetch("send", {method: "POST", headers: {"content-type": "application/json"},
    body: JSON.stringify({thread: THREAD, text})});
});
</script>
</body></html>
"""


def _html_messages(messages):
    parts = []
    for message in messages:
        side = "out" if message["side"] == "out" else "in"
        text = (message.get("text") or "").replace("&", "&amp;").replace("<", "&lt;")
        key = message.get("key") or ""
        arrived = message.get("arrived") or 0
        parts.append(
            f'<article role="article" class="{side}" data-shadow-key="{key}" data-arrived="{arrived}">'
            f'<div dir="auto">{text}</div></article>'
        )
    return "".join(parts)


class Board:
    def __init__(self, account, username="shadow.test"):
        self.account = account
        self.username = username
        self.lock = threading.Lock()
        self.generation = 1
        self.drop_watch = False
        self.drop_send = False
        now = time.time()
        self.threads = {
            "101": [{"key": "seed", "side": "out", "text": "hey", "arrived": now}],
            "202": [{"key": "other", "side": "in", "text": "unrelated-secret-token", "arrived": now}],
        }

    def inject(self, thread, side, text, key=None):
        with self.lock:
            message = {
                "key": key or f"m{self.generation}",
                "side": side, "text": text, "arrived": time.time(),
            }
            self.threads.setdefault(thread, []).append(message)
            self.generation += 1
            return message

    def send(self, thread, text):
        if self.drop_send:
            return None
        return self.inject(thread, "out", text, key=f"sent-{time.time_ns()}")

    def touch(self):
        with self.lock:
            self.generation += 1

    def snapshot(self, thread):
        with self.lock:
            messages = list(self.threads.get(thread, []))
            return {
                "generation": self.generation,
                "drop_watch": self.drop_watch,
                "messages": messages,
                "html": _html_messages(messages),
            }


class FixtureServer:
    def __init__(self, account="acct-a"):
        self.board = Board(account)
        board = self.board

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def _thread(self):
                parts = [part for part in urlsplit(self.path).path.split("/") if part]
                if len(parts) >= 3 and parts[0] == "direct" and parts[1] == "t" and parts[2].isdigit():
                    return parts[2], parts[3:]
                return None, []

            def do_GET(self):
                thread, rest = self._thread()
                if thread is None:
                    self.send_error(404)
                    return
                state = board.snapshot(thread)
                if rest == ["state.json"]:
                    body = json.dumps({
                        "generation": state["generation"], "html": state["html"],
                        "drop_watch": state["drop_watch"], "account": board.account,
                    }).encode()
                    self._send(200, body, "application/json")
                    return
                if rest:
                    self.send_error(404)
                    return
                page = (PAGE.replace("__ACCOUNT__", board.account)
                        .replace("__USERNAME__", board.username)
                        .replace("__MESSAGES__", state["html"])
                        .replace("__THREAD__", json.dumps(thread))
                        .replace("__GEN__", str(state["generation"])))
                self._send(200, page.encode(), "text/html; charset=utf-8")

            def do_POST(self):
                length = int(self.headers.get("content-length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    payload = json.loads(raw.decode() or "{}")
                except json.JSONDecodeError:
                    self.send_error(400)
                    return
                path = urlsplit(self.path).path
                if path == "/inject":
                    message = board.inject(str(payload.get("thread") or ""), payload.get("side") or "in",
                                           payload.get("text") or "", payload.get("key"))
                    self._send(200, json.dumps({"key": message["key"]}).encode(), "application/json")
                    return
                thread, rest = self._thread()
                if thread and rest == ["send"]:
                    message = board.send(thread, payload.get("text") or "")
                    if message is None:
                        self._send(200, b'{"ignored":true}', "application/json")
                        return
                    self._send(200, json.dumps({"key": message["key"]}).encode(), "application/json")
                    return
                self.send_error(404)

            def _send(self, status, body, content_type):
                self.send_response(status)
                self.send_header("content-type", content_type)
                self.send_header("content-length", str(len(body)))
                self.send_header("cache-control", "no-store")
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self):
        host, port = self.server.server_address
        return f"http://{host}:{port}/direct/t/101/"

    def start(self):
        self.thread.start()
        return self.url

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
