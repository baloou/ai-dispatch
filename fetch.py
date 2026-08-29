#!/usr/bin/env python3
"""Collect AI-tooling news into data.json for index.html.

Focus: Claude Code, MCP, agent skills, vibe coding — tools that change how
you work day to day, not general AI commentary.

Run:  python3 fetch.py
"""

import html
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

WINDOW_DAYS = 30
NOW = int(time.time())
SINCE = NOW - WINDOW_DAYS * 86400

# Tooling terms, not "AI" — the broad query returns mostly op-eds.
HN_QUERIES = [
    "Claude Code", "MCP server", "Model Context Protocol", "agent skills",
    "vibe coding", "Cursor editor", "AI agents coding", "Codex CLI",
    "Claude agent SDK", "subagents",
]
HN_MIN_POINTS = 30

GITHUB_QUERIES = [
    "topic:claude-code", "topic:mcp-server", "topic:ai-agents",
    "topic:claude-skills", "topic:llm-tools", "vibe coding in:name,description",
]
GITHUB_MIN_STARS = 50

UA = {"User-Agent": "ai-dispatch/1.0"}

# The last run's file, still live while this run computes the new one — so
# "new since yesterday" needs no committed state.
PAGES_DATA = "https://baloou.github.io/AI-Update-Dashboard/data.json"
TG_MAX_ITEMS = 10
SOURCE_LABEL = {"hn": "HN", "github": "GitHub", "anthropic": "Anthropic",
                "x": "X"}


def get(url, headers=None):
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def item(source, title, url, ts, metric=None, blurb=None, extra_url=None,
         extra_label=None):
    return {
        "source": source, "title": title.strip(), "url": url, "ts": ts,
        "metric": metric, "blurb": blurb, "extra_url": extra_url,
        "extra_label": extra_label,
    }


def fetch_hn():
    out = []
    for q in HN_QUERIES:
        params = urllib.parse.urlencode({
            "query": q,
            "tags": "story",
            "numericFilters": f"created_at_i>{SINCE},points>{HN_MIN_POINTS}",
            "hitsPerPage": 30,
        })
        try:
            data = json.loads(get(f"https://hn.algolia.com/api/v1/search?{params}"))
        except Exception as e:
            print(f"  hn '{q}' failed: {e}", file=sys.stderr)
            continue
        for h in data.get("hits", []):
            thread = f"https://news.ycombinator.com/item?id={h['objectID']}"
            out.append(item(
                "hn", h.get("title") or "",
                h.get("url") or thread,          # self-posts have no url
                h["created_at_i"],
                metric=f"{h['points']} points",
                extra_url=thread,
                extra_label=f"{h.get('num_comments') or 0} comments",
            ))
    return out


def fetch_github():
    out = []
    since = datetime.fromtimestamp(SINCE, timezone.utc).strftime("%Y-%m-%d")
    for q in GITHUB_QUERIES:
        query = f"{q} created:>{since} stars:>{GITHUB_MIN_STARS}"
        url = ("https://api.github.com/search/repositories?"
               + urllib.parse.urlencode({"q": query, "sort": "stars",
                                         "order": "desc", "per_page": 15}))
        try:
            data = json.loads(get(url, {"Accept": "application/vnd.github+json"}))
        except Exception as e:
            print(f"  github '{q}' failed: {e}", file=sys.stderr)
            continue
        for r in data.get("items", []):
            ts = int(datetime.strptime(
                r["created_at"], "%Y-%m-%dT%H:%M:%SZ"
            ).replace(tzinfo=timezone.utc).timestamp())
            out.append(item(
                "github", r["full_name"], r["html_url"], ts,
                metric=f"{r['stargazers_count']:,} stars",
                blurb=r.get("description"),
            ))
        time.sleep(7)   # unauthenticated search is 10 req/min
    return out


def fetch_anthropic():
    """No RSS exists (all feed URLs 404), so read the news index via Jina."""
    try:
        md = get("https://r.jina.ai/https://www.anthropic.com/news")
    except Exception as e:
        print(f"  anthropic failed: {e}", file=sys.stderr)
        return []
    out = []
    pattern = r"\[([A-Z][a-z]{2} \d{1,2}, \d{4})\s+(\w+)\s+([^\]]+)\]\((https://www\.anthropic\.com/news/[a-z0-9-]+)\)"
    for date_s, category, title, url in re.findall(pattern, md):
        try:
            ts = int(datetime.strptime(date_s, "%b %d, %Y")
                     .replace(tzinfo=timezone.utc).timestamp())
        except ValueError:
            continue
        if ts >= SINCE:
            out.append(item("anthropic", title, url, ts, metric=category))
    return out


# Exa has no usable index of x.com itself, but it does index the thread
# mirrors, whose URLs carry the real post id — so we discover via the mirror
# and link to the original post.
X_QUERIES = [
    "threadreaderapp unrollnow thread Claude Code agent skills",
    "threadreaderapp unrollnow thread MCP servers developer workflow",
    "threadreaderapp unrollnow thread vibe coding AI tooling",
]
X_MIRROR_ID = re.compile(r"(?:unrollnow\.com/status/|threadreaderapp\.com/thread/)(\d+)")


def fetch_x():
    """X posts discovered through indexed thread mirrors.

    Not live X: coverage is whatever Exa crawled, and there are no
    like/repost counts. ponytail: swap this body for `twitter search` once
    cookies exist — the rest of the pipeline does not change.
    """
    out = []
    for query in X_QUERIES:
        try:
            raw = subprocess.run(
                ["mcporter", "call", "exa.web_search_exa",
                 f"query={query}", "numResults=20"],
                capture_output=True, text=True, timeout=300,
            ).stdout
        except Exception as e:
            print(f"  x '{query[:30]}' failed: {e}", file=sys.stderr)
            continue
        for block in raw.split("\n---\n"):
            url_m = re.search(r"^URL:\s*(.+)$", block, re.M)
            title_m = re.search(r"^Title:\s*(.+)$", block, re.M)
            if not (url_m and title_m):
                continue
            id_m = X_MIRROR_ID.search(url_m.group(1))
            if not id_m:
                continue          # not an X mirror, skip
            title = title_m.group(1).strip()
            author = re.search(r"(?:Thread [Bb]y|@)\s*@?(\w+)", title)
            # strip the mirror's chrome: "Thread By @user - <content>"
            title = re.sub(r"^Thread [Bb]y\s*@?\w+\s*[-–]\s*", "", title)
            title = re.sub(r"\s*(?:on Thread Reader App|[-–]\s*Thread Reader App)\s*$", "", title)
            # Snowflake ids encode post time — more reliable than the mirror's
            # own Published date, which is when the mirror crawled it.
            ts = ((int(id_m.group(1)) >> 22) + 1288834974657) // 1000
            if ts < SINCE:
                continue
            out.append(item(
                "x", title, f"https://x.com/i/status/{id_m.group(1)}", ts,
                metric=f"@{author.group(1)}" if author else None,
            ))
    return out


def _message(new):
    """Telegram HTML for the day's new items. Pure, so the selfcheck can read it."""
    lines = [f"<b>{len(new)} new in AI dispatch</b>"]
    for i in new[:TG_MAX_ITEMS]:
        src = SOURCE_LABEL.get(i["source"], i["source"])
        tail = f" — {html.escape(i['metric'])}" if i.get("metric") else ""
        lines.append(f'{src}: <a href="{html.escape(i["url"], quote=True)}">'
                     f'{html.escape(i["title"])}</a>{tail}')
    if len(new) > TG_MAX_ITEMS:
        lines.append(f"…and {len(new) - TG_MAX_ITEMS} more.")
    return "\n\n".join(lines)


def notify(items):
    """Send items not present in the previously published data.json.

    Silent when: creds unset (local runs), the previous file is unreachable
    (a first run would otherwise dump all 30 days), or nothing is new.
    """
    token, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not (token and chat):
        print("telegram: no creds, skipping")
        return
    try:
        old = {i["url"] for i in json.loads(get(PAGES_DATA))["items"]}
    except Exception as e:
        print(f"telegram: no previous data.json ({e}), skipping", file=sys.stderr)
        return
    new = [i for i in items if i["url"] not in old]
    if not new:
        print("telegram: nothing new")
        return
    body = json.dumps({
        "chat_id": chat, "text": _message(new), "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=body, headers={**UA, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            r.read()
        print(f"telegram: sent {len(new)} items")
    except Exception as e:
        print(f"telegram: send failed: {e}", file=sys.stderr)


def main():
    items = []
    for name, fn in [("hn", fetch_hn), ("github", fetch_github),
                     ("anthropic", fetch_anthropic), ("x", fetch_x)]:
        got = fn()
        print(f"{name}: {len(got)}")
        items += got

    seen, unique = set(), []
    for it in sorted(items, key=lambda i: i["ts"], reverse=True):
        if it["url"] in seen or not it["title"]:
            continue
        seen.add(it["url"])
        unique.append(it)

    payload = {"generated": NOW, "items": unique}
    with open("data.json", "w") as f:
        json.dump(payload, f, indent=1)
    print(f"wrote data.json: {len(unique)} items")
    inject(payload)
    notify(unique)


def inject(payload):
    """Inline the data into index.html so the page is self-contained.

    A published Artifact cannot fetch a sibling file, and file:// blocks it
    too, so the JSON lives in the page.
    """
    html = open("index.html").read()
    # </script> inside the JSON would close the tag early
    blob = json.dumps(payload, separators=(",", ":")).replace("</", "<\\/")
    # lambda repl: the JSON contains \u escapes that re.sub would misread
    new = re.sub(r"/\*DATA\*/.*?/\*DATA\*/",
                 lambda _: f"/*DATA*/{blob}/*DATA*/", html, flags=re.S)
    assert new != html or blob in html, "DATA markers not found in index.html"
    open("index.html", "w").write(new)
    print("injected into index.html")


def _selfcheck():
    """The normalizer is the only real logic here — check it holds."""
    it = item("hn", " Title ", "https://x", 123, metric="1 point",
              extra_url="https://y", extra_label="2 comments")
    assert it["title"] == "Title", "title not stripped"
    assert set(it) == {"source", "title", "url", "ts", "metric", "blurb",
                       "extra_url", "extra_label"}, "shape drifted"
    # every fetcher must emit this exact shape or the page silently drops fields
    # the diff/format path is the only new logic; check escaping and the cap
    items = [item("hn", f"T{n} & <b>", f"https://x/{n}", 1, metric="9 points")
             for n in range(TG_MAX_ITEMS + 3)]
    msg = _message(items)
    assert "T0 &amp; &lt;b&gt;" in msg, "title not escaped"
    assert msg.count("<a href=") == TG_MAX_ITEMS, "item cap not applied"
    assert "and 3 more" in msg, "overflow not reported"
    assert len(msg) < 4096, "over Telegram message limit"
    print("selfcheck ok")


if __name__ == "__main__":
    if "--selfcheck" in sys.argv:
        _selfcheck()
    else:
        main()
