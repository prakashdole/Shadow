# ![Shadow](docs/images/shadow.jpg)

**A self-hosted Instagram DM assistant built with Python, Chromium and [Vercel agent-browser](https://github.com/vercel-labs/agent-browser).** Shadow watches a conversation, asks Gemini and Claude Sonnet for independent replies, then reads the thread again. If you answered from your phone while the models were working, the draft should be discarded.

[Try it locally](#try-it-locally) · [Architecture](#anatomy-of-a-reply) · [Model collaboration](#how-two-models-write-one-reply) · [Reels](#inbox-navigation-and-reels) · [Results](#what-the-benchmark-measured) · [Operations](#running-a-listener)

> [!WARNING]
> **Experimental software.** The live listener can send real messages to one configured thread. Start with the local examples below. Unattended delivery across an inbox is still a development goal.

## Try it locally

Start with Python 3.11 or newer and [uv](https://docs.astral.sh/uv/getting-started/installation/). These examples use fictional conversations and require no Instagram login or model credentials.

```sh
git clone https://github.com/prakashdole/Shadow.git
cd Shadow
uv sync --locked --extra browser
```

### Follow three scripted conversations

```sh
demo_dir="$(mktemp -d)"
uv run --locked --extra browser python -m tools.dm_worker eval \
  --scripted --limit 3 --scorecard "$demo_dir/replies.json"
```

Look for `scripted_fixture` and three cases in the summary. Open `replies.json` to compare the two proposals, the selected reply and the action. This exercises the decision logic with scripted responses. Use a fresh scorecard for each experiment because the evaluator skips case IDs it already has.

### Explore Reply Lab

```sh
uv run --locked --extra browser python -m shadow.reply_lab --fake --dir "$(mktemp -d)"
```

Open [localhost:8765](http://127.0.0.1:8765), choose a conversation and compare drafts. Pick the strongest option from each model or mark that none fit. The fresh directory keeps the simulated lineup separate from saved provider settings. Press **Ctrl+C** to stop the lab.

### Exercise the browser

The listener expects [agent-browser](https://agent-browser.dev/installation) **0.45.0**. With npm available, install it in Shadow’s own cache and run the local browser fixture.

```sh
prefix="$HOME/.cache/shadow/agent-browser-0.45.0"
npm install --prefix "$prefix" agent-browser@0.45.0
export SHADOW_AGENT_BROWSER="$prefix/node_modules/.bin/agent-browser"
"$SHADOW_AGENT_BROWSER" install
uv run --locked --extra browser python -m unittest discover -s tests -p 'test_dm_browser.py'
```

The [browser fixture](tests/test_dm_browser.py) starts a local inbox and a disposable Chromium profile. It injects messages, drives the real composer on that page and checks the resulting replies. The reply function is a deterministic echo. The test covers bursts, owner replies, missed events, reloads and an interrupted click.

## Anatomy of a reply

The [listener](shadow/dm_worker.py) owns a persistent headless Chromium session. It works through the Instagram web interface. A browser event wakes the worker, and Python decides whether there is anything new to answer.

```mermaid
flowchart TD
    browser("Chromium via agent-browser") -->|Page change or 15 s check| worker["Python listener"]
    cursor[("SQLite cursor")] -->|Previous messages| worker
    worker -->|New turn| gemini["Gemini 3.5 Flash Lite"]
    worker -->|Same turn| sonnet["Sonnet 5.5 via Kiro"]
    gemini --> review["Compare drafts"]
    sonnet --> review
    review -->|Reply or clarification| fresh{"Still the same turn?"}
    review -->|Hold| skip("No send")
    fresh -->|Changed| skip
    fresh -->|Yes| outbox[("Record attempt in SQLite")]
    outbox --> send("Click Send and check a fresh tab")

    classDef host fill:#15244d,stroke:#8796cb,color:#fff5df
    classDef model fill:#e8e7ff,stroke:#8878c6,color:#17234b
    classDef check fill:#ffdfd1,stroke:#da7857,color:#472111
    class browser,worker,cursor,outbox,send host
    class gemini,sonnet,review model
    class fresh,skip check
```

1. **Watch.** A [MutationObserver](shadow/dm_browser.py) watches the page for changes. A 15-second fallback read catches missed events. Idle checks need no model calls.
2. **Find the unanswered turn.** The first read establishes a baseline. A [cursor](shadow/dm_cursor.py) records message identity, direction and text. The worker compares the next read with that history and groups fresh incoming messages after the last outgoing message.
3. **Draft.** Both models receive the visible conversation, the latest incoming messages and any media labels. A hold ends the turn without typing. A provider error follows a separate, bounded retry path.
4. **Read again.** The worker checks the account, thread, composer and latest messages. It checks again after inserting the draft because the page can change while it types.
5. **Record and verify.** The [SQLite outbox](shadow/storage.py) records an attempt before the click. A separate tab opens the thread and checks whether the matching text count increased by one. An inconclusive click can leave an `uncertain` record for reconciliation.

The final check has limits. Repeated text, a quote or a partially loaded thread can give misleading evidence. A local confirmation alone cannot establish what the recipient received.

## How two models write one reply

Suppose you wrote **“6 pm, gate 2”** and a friend asks **“which gate again?”** Both details are in the conversation. Only one answers the question.

| Illustrative proposal | Draft | Private reason |
| --- | --- | --- |
| Gemini | gate 2 | The friend asked for the entrance. |
| Sonnet | 6 pm | Six was the agreed meeting time. |

In this example Sonnet picks **“gate 2”** during review. Only the selected text goes into the composer.

The [exchange](shadow/pair_reply.py) runs both proposals in parallel. Identical drafts skip review. When they differ, Sonnet can select either draft, revise it, ask for clarification or hold. If the reviewer flags a change in meaning or a new fact, Gemini checks the candidate once more. A failed required call queues the turn instead of sending the surviving draft.

The listener asks for short, conversational replies that follow the language and familiarity of the exchange, including English and Hinglish. [Reply Lab](shadow/reply_lab.py) lets a person compare several samples per model. Its choices stay in the lab database. The listener does not automatically learn from those selections.

## Inbox navigation and reels

Shadow has two browser workflows. They answer different engineering questions.

| Workflow | What it does |
| --- | --- |
| [Continuous listener](shadow/dm_worker.py) | Watches one numeric thread with agent-browser. Uses the Gemini and Sonnet exchange. Receives media labels such as `reel`. |
| [Screenshot workflow](shadow/screenshot_loop.py) | Finds inbox rows, transcribes conversation crops, samples reel frames and saves drafts. Its original reply route uses GPT-4o mini with Gemini fallback. |

In the opt-in [navigation experiment](shadow/nav_phase.py), Python checks each row for an unread badge or accessibility label. With multiple unread rows, it compares visible ages or uses an explicit ordering cue. Equal ages use the lower row. Missing ages alone do not establish a tie.

For each reel decision, Shadow offers `gemini-decision-1` a screenshot and a bounded set of actions. An uncertain choice can trigger one closer look at the card and surrounding messages. The confidence floor stays at **0.80**. After a click, Shadow checks the resulting page.

The screenshot workflow uses `gemini-3.5-flash-lite` for transcription and `gemini-3.1-flash-lite` to describe sampled frames. These frames carry no audio. The continuous listener still needs this visual evidence connected to its reply path before it can answer questions about what happened in a clip.

## What the benchmark measured

The [Phase 2 report](plan/nav-phase-report.md) compares two procedures on the same 60 synthetic Instagram screens using real Gemini calls. Moving unread recognition into Python improved the inbox decisions.

| Reserve set | Baseline | Phase 2 |
| --- | ---: | ---: |
| Correct outcomes, including required holds | 45/60 | **58/60** |
| Actionable tasks completed | 25/40 | **40/40** |
| Inbox → reel → same thread | 20/20 | **20/20** |
| Wrong threads opened | 0 | 0 |
| Wrong targets clicked | 0 | 2 |
| Model calls | 98 | 60 |
| p95 time outside Gemini | 746 ms | 643 ms |

**The two misses were attachment cards.** Gemini selected each above the confidence floor, so the closer look never ran. The experiment sent no messages. These scores describe navigation on fixtures. Reply quality, live delivery and continuous server operation require separate evidence.

## Running a listener

For a provider check, supply `GEMINI_API_KEY` and `REPLY_LAB_KIRO_API_KEY` through a private environment. The Kiro gateway defaults to `http://127.0.0.1:8000/v1` on the worker’s host. Set `REPLY_LAB_KIRO_BASE_URL` for a different loopback port or path.

```sh
uv run --locked --extra browser python -m tools.dm_worker routes
```

This makes real provider requests with synthetic input and reports requested and returned model IDs. It does not open Instagram. Provider charges may apply.

Before using a signed-in account, read the [listener runbook](plan/runbook.md#listen) and inspect the [Linux service](deploy/shadow-listen.service).

- **Scope.** The service reads `SHADOW_ACCOUNT_ID`, `SHADOW_EXPECTED_ACCOUNT` and `SHADOW_ALLOW_THREAD`. Use an explicitly approved one-to-one test conversation. The listener’s `run --live` command enables sending.
- **One sender.** Keep the older [scheduled worker](deploy/shadow-drafts.service) and its [timer](deploy/shadow-drafts.timer) stopped during listener operation. That worker can reply across the inbox, including groups. A local database lock cannot coordinate two machines.
- **Controls.** Use `tools.dm_worker` with `status`, `pause`, `resume` or `stop` and the same `--data-dir` as the listener. Check the actual worker state before taking over. A pause can race with work already in progress.
- **Privacy.** The browser profile and SQLite data stay on the host. Live inference sends conversation content to the configured providers. Keep credentials, profiles, screenshots, scorecards and private conversations outside the checkout.

## Where to go next

| If you want to… | Start here |
| --- | --- |
| Trace an incoming message | [Browser adapter](shadow/dm_browser.py) · [Cursor](shadow/dm_cursor.py) · [Worker](shadow/dm_worker.py) |
| Change how replies are compared | [Pair protocol](shadow/pair_reply.py) · [Cases](shadow/pair_cases.py) · [Scoring](shadow/pair_eval.py) |
| Reproduce the navigation experiments | [Original pilot](plan/nav-observe-report.md) · [Phase 2 benchmark](tools/nav_phase_benchmark.py) |
| Understand the design and remaining work | [Product requirements](plan/prd.md) · [Screenshot architecture](plan/architecture.md) · [Technical requirements](plan/trd.md) |
