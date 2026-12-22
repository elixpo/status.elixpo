#!/usr/bin/env python3
"""Lumi's status watcher: posts Elixpo service health changes to Discord.

Reads the public feed at https://status.elixpo.com/api/status, compares each
product's health with the previous run (kept in a small JSON state file), and
posts one message per change. A change must be seen on two runs in a row
before it is posted, so one noisy reading does not page anyone.

Lumi posts them herself with DISCORD_BOT_TOKEN, so the server shows one bot:

- #status gets a short line per change (LUMI_STATUS_CHANNEL overrides the channel).
- #infra-alerts gets the same change with error counts (LUMI_ALERTS_CHANNEL).

Without the bot token, the old LUMI_STATUS_WEBHOOK and LUMI_ALERTS_WEBHOOK still
work, so the feed never goes quiet during the switch.

Optional LUMI_EMOJIS: a JSON object of custom emoji codes, for example
{"status_ok": "<:status_ok:123>"}; plain emoji are used otherwise.
The first run only records the current state and posts nothing.
Standard library only.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

FEED = os.environ.get("STATUS_FEED", "https://status.elixpo.com/api/status")
STATE = Path(os.environ.get("STATE_FILE", ".lumi-state/status.json"))
UA = "elixpo-lumi-status-watch (+https://github.com/elixpo/status.elixpo)"
DISCORD_API = "https://discord.com/api/v10"
STATUS_CHANNEL = "1582126800463593636"  # #status in the Elixpo server
ALERTS_CHANNEL = "1582126805949882418"  # #infra-alerts

# health -> (emoji name, fallback, colour, words)
LOOK = {
    "operational": ("status_ok", "🟢", 0x2EA043, "is back to normal"),
    "degraded": ("status_warn", "🟡", 0xD9A21B, "is degraded"),
    "outage": ("status_down", "🔴", 0xDA3633, "is down"),
    "idle": ("status_info", "⚪", 0x4F7BD9, "has no traffic"),
}


def get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as res:
        return json.load(res)


def post(target: str, payload: dict, token: str = "") -> bool:
    """Posts as Lumi when `token` is set (`target` is a channel id), else to the webhook URL `target`."""
    body = json.dumps({"allowed_mentions": {"parse": []}, **payload}).encode()
    headers = {"Content-Type": "application/json", "User-Agent": UA}
    if token:
        target = f"{DISCORD_API}/channels/{target}/messages"
        headers["Authorization"] = f"Bot {token}"
    req = urllib.request.Request(target, data=body, method="POST", headers=headers)
    try:
        urllib.request.urlopen(req, timeout=30).close()
        return True
    except urllib.error.HTTPError as exc:  # never print the token or the webhook URL
        print(f"Discord rejected a post: HTTP {exc.code}", file=sys.stderr)
        return False
    except (urllib.error.URLError, TimeoutError) as exc:
        print(f"Discord post failed: {type(exc).__name__}", file=sys.stderr)
        return False


def load_state() -> dict | None:
    if not STATE.exists():
        return None
    raw = json.loads(STATE.read_text())
    if "posted" not in raw:  # older flat format
        raw = {"posted": raw, "seen": raw}
    return {
        "posted": dict(raw.get("posted") or {}),
        "seen": dict(raw.get("seen") or {}),
        "feed_failures": int(raw.get("feed_failures", 0) or 0),
        "feed_alerted": bool(raw.get("feed_alerted", False)),
    }


def save_state(posted: dict, seen: dict, feed_failures: int, feed_alerted: bool) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(
        json.dumps(
            {
                "posted": posted,
                "seen": seen,
                "feed_failures": feed_failures,
                "feed_alerted": feed_alerted,
            },
            indent=1,
            sort_keys=True,
        )
    )


def main() -> int:
    token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    if token:
        status_hook = os.environ.get("LUMI_STATUS_CHANNEL") or STATUS_CHANNEL
        alerts_hook = os.environ.get("LUMI_ALERTS_CHANNEL") or ALERTS_CHANNEL
    else:
        status_hook = os.environ.get("LUMI_STATUS_WEBHOOK", "")
        alerts_hook = os.environ.get("LUMI_ALERTS_WEBHOOK", "")
    try:
        emojis = json.loads(os.environ.get("LUMI_EMOJIS") or "{}")
    except json.JSONDecodeError:
        emojis = {}

    state = load_state()
    feed_failures = 0 if state is None else state["feed_failures"]
    feed_alerted = False if state is None else state["feed_alerted"]
    prev_posted = {} if state is None else state["posted"]
    prev_seen = {} if state is None else state["seen"]

    post_failed = False
    feed_error: str | None = None
    data: dict | None = None
    try:
        fetched = get_json(FEED)
        if not isinstance(fetched, dict):
            feed_error = "Status feed returned unexpected JSON."
        else:
            data = fetched
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        feed_error = f"Could not read the status feed: {exc}"

    if feed_error is None and not data.get("monitoringAvailable", True):
        feed_error = "Monitoring data unavailable."

    if feed_error is not None:
        feed_failures += 1
        print(f"{feed_error} (failure {feed_failures} in a row)", file=sys.stderr)
        if feed_failures >= 2 and not feed_alerted:
            if not alerts_hook:
                print("No alerts channel or webhook configured; cannot alert.", file=sys.stderr)
                post_failed = True
            else:
                ok = post(
                    alerts_hook,
                    {
                        "embeds": [
                            {
                                "title": "Status monitoring unavailable",
                                "url": "https://status.elixpo.com",
                                "color": LOOK["outage"][2],
                                "description": (
                                    f"{emojis.get('status_down', '🔴')} {feed_error}\n"
                                    f"Consecutive failed runs: **{feed_failures}**."
                                ),
                            }
                        ]
                    },
                    token,
                )
                if ok:
                    feed_alerted = True
                else:
                    post_failed = True
        save_state(prev_posted, prev_seen, feed_failures, feed_alerted)
        return 1 if post_failed else 0

    prev_feed_failures = feed_failures
    if feed_alerted:
        if not alerts_hook:
            print("No alerts channel or webhook configured; cannot post recovery.", file=sys.stderr)
            post_failed = True
        else:
            ok = post(
                alerts_hook,
                {
                    "embeds": [
                        {
                            "title": "Status monitoring recovered",
                            "url": "https://status.elixpo.com",
                            "color": LOOK["operational"][2],
                            "description": (
                                f"{emojis.get('status_ok', '🟢')} Status feed is readable and "
                                f"monitoring is available again after **{prev_feed_failures}** "
                                "failed run(s)."
                            ),
                        }
                    ]
                },
                token,
            )
            if ok:
                feed_alerted = False
                feed_failures = 0
            else:
                post_failed = True
    else:
        feed_failures = 0
        feed_alerted = False

    now = {}
    detail = {}
    for p in data.get("products", []):
        if not p.get("healthAvailable", True):
            continue
        name = p.get("label") or p.get("domain") or "?"
        now[name] = p.get("health", "idle")
        detail[name] = p

    first = state is None or (not prev_posted and not prev_seen)
    posted = dict(now) if first else dict(prev_posted)
    seen = {} if first else prev_seen

    if first:
        save_state(posted, now, feed_failures, feed_alerted)
        print(f"First run: recorded {len(now)} products, posted nothing.")
        return 1 if post_failed else 0

    changes = []
    for n, h in sorted(now.items()):
        if n not in posted:  # a new product: start tracking quietly
            posted[n] = h
        elif h != posted[n] and seen.get(n) == h:  # confirmed on two runs in a row
            changes.append((n, posted[n], h))

    sent = 0
    for name, old, new in changes:
        ename, fallback, colour, words = LOOK.get(new, LOOK["idle"])
        icon = emojis.get(ename, fallback)
        p = detail[name]
        where = f" ({p['domain']})" if p.get("domain") else ""
        line = f"{icon} **{name}**{where} {words}: {old} → {new}"
        results = []
        if status_hook:
            results.append(post(status_hook, {"content": line}, token))
        if alerts_hook:
            recent = p.get("recent") or {}
            fields = [
                {"name": "Last 2 h", "value": f"{recent.get('errors', 0)} errors / {recent.get('total', 0)} requests", "inline": True},
                {"name": "24 h uptime", "value": f"{p.get('uptime24hPct', 0):.2f}%", "inline": True},
                {"name": "30 d uptime", "value": f"{p.get('uptimePct', 0):.2f}%", "inline": True},
            ]
            results.append(
                post(
                    alerts_hook,
                    {
                        "embeds": [
                            {
                                "title": f"{name} {words}",
                                "url": "https://status.elixpo.com",
                                "color": colour,
                                "description": f"{icon} {old} → **{new}**{where}",
                                "fields": fields,
                            }
                        ]
                    },
                    token,
                )
            )
        if not results:
            print("No Discord channel or webhook configured; cannot post.", file=sys.stderr)
            post_failed = True
            continue
        if not all(results):
            post_failed = True
        if any(results):
            posted[name] = new
            sent += 1

    # Save state after posting so a change is only persisted as posted once accepted.
    save_state(posted, now, feed_failures, feed_alerted)
    if post_failed:
        print(f"{sent} of {len(changes)} change(s) posted; one or more posts failed.", file=sys.stderr)
        return 1
    print(f"{sent} change(s) posted." if sent else "No changes.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
