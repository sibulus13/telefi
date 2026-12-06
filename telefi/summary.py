"""The weekly summary's facts: what reached the hub in one window, grouped into stories and classed by rule.

    build_facts(cfg, root, key=..., to=...)   the facts render.summary_html turns into the Monday message

No model and no keyword judgement: every class, join and count follows a written rule, so the same records always
give the same message.

Inputs, each read once per call (bounded like every other reader of these logs):
    outbox.jsonl (+ the newest rotated file)   one record per arrival; an unreadable line is counted in the window
                                                of the record after it (a last line: of the record before it)
    inbox.jsonl                                 taps and replies (`answered`)
    spool/state/acks.json                       /ack and Ack taps (`acknowledged`)
    spool/state/waiting.json, waiting-closed.jsonl   open and closed waiting items (`closed`, pinned stories)

The window runs from the last summary the hub sent (a pilot never counts), at most 28 days back, else 7 days back,
to `to`; both ends exclusive. Its week is the ISO week of the window key, never of the send time, so a late
catch-up keeps its week and covers up to the moment it sends.

Classes, per envelope, first match wins: the hub's own roll-ups and summaries are not counted; then
digest.summary_classes; then blocker or waiting=open (pinned decide), review (decide), a real failure (broken),
warn with a next step (decide), handled, healthy. A handled envelope (answered, acknowledged or closed after its
first record) no longer needs the owner.

Stories: one per source + title, then joined: J1, a configured follow-up prefix (digest.summary_joins) whose
rest of title names another story; J2, an open waiting item whose key or link matches one story's envelope.
"""
from __future__ import annotations

import hashlib
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from telefi import core, logs, waiting
from telefi.render import ELLIPSIS, HUB_SOURCE, PRIVATE_HTML, SEVERITY_ORDER, valid_link

DIGEST_KIND = "digest"
PILOT_PREFIX = "telefi:pilot:"
PILOT_KEY = PILOT_PREFIX + "weekly-summary:{week}"
INBOX_FILE = "inbox.jsonl"
ACKS_FILE = "acks.json"
DEFAULT_DAYS = 7                 # no earlier summary: the window opens this long before `to`
MAX_DAYS = 28                    # never more than this, however long ago the last summary was
LATE_AFTER_DAYS = 8              # a longer window skipped a sending day: say it is late
MIN_STEM = 24                    # the shortest title stem, cut with an ellipsis, that J1 trusts
BOILERPLATE_TITLES = 3           # an insight on this many stories with different titles is boilerplate
STRENGTH = {"pinned": 5, "broken": 4, "decide": 3, "alert": 2, "healthy": 1, "handled": 0}
CLASSES = ("decide", "broken", "healthy", "alert")
HOW_ANSWERED, HOW_ACKED, HOW_CLOSED = "answered", "acknowledged", "closed"
ID_LEN = 10


def week_of(key: str) -> str:
    """The ISO week of a window key ("2026-11-30T08:00" -> "2026-W49")."""
    year, week, _ = date.fromisoformat(key[:10]).isocalendar()
    return f"{year}-W{week:02d}"


def pilot_key(week: str) -> str:
    return PILOT_KEY.format(week=week)


def envelope(html_text: str, week: str, pilot: bool = False) -> dict:
    """The summary as a hub message: silent, kind digest, the rendered text in the private `_html` key."""
    env = core.envelope(source=HUB_SOURCE, kind=DIGEST_KIND, severity="info", title=f"Weekly summary · {week}",
                        silent=True, dedup_key=pilot_key(week) if pilot else None)
    env[PRIVATE_HTML] = html_text
    return env


# ---------------------------------------------------------------- inputs


def _read_inputs(root: Path) -> dict:
    home = root.parent
    records, unreadable = logs.read_counted(core.outbox_path(root), last=core.OUTBOX_SCAN_LINES)   # positions
    return {"records": records, "unreadable": unreadable,
            "inbox": logs.read(home / INBOX_FILE, last=core.OUTBOX_SCAN_LINES),
            "acks": core.read_state(root, ACKS_FILE),
            "waiting": list(core.read_state(root, waiting.STATE_FILE).values()),
            "closed": logs.read(waiting.closed_path(root), last=core.OUTBOX_SCAN_LINES)}


def _at(raw: object) -> datetime | None:
    return core._when(raw) if isinstance(raw, str) else None


def _is_summary_send(rec: dict) -> bool:
    env = rec.get("envelope") or {}
    return (env.get("source") == HUB_SOURCE and env.get("kind") == DIGEST_KIND and bool(rec.get("sent"))
            and not str(env.get("dedup_key") or "").startswith(PILOT_PREFIX))


def window(cfg: dict, records: list[dict], key: str, to: datetime) -> dict:
    """The window's bounds: from the last summary sent before `to` (at most MAX_DAYS back), else DEFAULT_DAYS back."""
    to = to.astimezone(timezone.utc)
    last = max((t for r in records if _is_summary_send(r) and (t := _at(r.get("at"))) and t < to), default=None)
    start = max(last, to - timedelta(days=MAX_DAYS)) if last else to - timedelta(days=DEFAULT_DAYS)
    late = (core.local_now(cfg, to).date() > date.fromisoformat(key[:10])
            or to - start > timedelta(days=LATE_AFTER_DAYS))
    return {"key": key, "week": week_of(key), "from": _iso(start), "to": _iso(to), "late": late,
            "from_local": _iso(core.local_now(cfg, start)), "to_local": _iso(core.local_now(cfg, to))}


# ---------------------------------------------------------------- per envelope


def _matches(match: dict, env: dict) -> bool:
    return all(env.get(k) in v for k, v in match.items())


def _handled(env: dict, first: datetime, to: datetime, inp: dict, open_keys: set[str]) -> str:
    """How the owner already dealt with it after its first record and before `to`, or ""."""
    def inside(raw: object) -> bool:
        t = _at(raw)
        return t is not None and first < t < to
    for x in inp["inbox"]:
        ev = x.get("event") or {}
        if ev.get("envelope_id") == env["id"] and (x.get("result") or {}).get("ok") and inside(x.get("at")):
            return HOW_ANSWERED
    if env.get("dedup_key") and inside(inp["acks"].get(env["dedup_key"])):
        return HOW_ACKED
    key = waiting.key_of(env)
    if key not in open_keys and any(c.get("key") == key and inside(c.get("closed_at")) for c in inp["closed"]):
        return HOW_CLOSED
    return ""


def _class(env: dict, how: str, rules: list[dict]) -> str | None:
    """The envelope's class; "pinned" for a decision that must stay visible; None when it is not counted."""
    if env.get("source") == HUB_SOURCE and env.get("kind") == DIGEST_KIND:
        return None
    for rule in rules:
        if _matches(rule["match"], env):
            return rule["class"]
    kind, severity = env.get("kind"), env.get("severity")
    if not how and (kind == "blocker" or env.get("waiting") == waiting.OPEN):
        return "pinned"
    if not how and kind == "review":
        return "decide"
    if (kind == "failure" and severity != "info") or severity in ("error", "critical"):
        return "broken"
    if not how and severity == "warn" and env.get("next_step"):
        return "decide"
    return "handled" if how else "healthy"


def _open_items(inp: dict, to: datetime) -> dict[str, dict]:
    """Waiting items open at `to`: listed now and opened before it, or closed only after it. One per key."""
    out: dict[str, dict] = {}
    for item in inp["closed"]:
        opened, closed = _at(item.get("opened_at")), _at(item.get("closed_at"))
        if item.get("key") and opened and opened < to and closed and closed > to:
            out[item["key"]] = item
    for item in inp["waiting"]:
        opened = _at(item.get("opened_at"))
        if item.get("key") and opened and opened < to:
            out[item["key"]] = item
    return out


# ---------------------------------------------------------------- joins


def _stem(text: str) -> str:
    return text[:-1].rstrip() if text.endswith(ELLIPSIS) else text


def same_subject(a: str, b: str) -> bool:
    """Equal, or one is cut with an ellipsis and its stem (MIN_STEM characters or more) begins the other."""
    if a == b:
        return True
    if not (a.endswith(ELLIPSIS) or b.endswith(ELLIPSIS)):
        return False
    short, long_ = sorted((_stem(a), _stem(b)), key=len)
    return len(short) >= MIN_STEM and long_.startswith(short)


def _rest(source: str, title: str, joins: list[dict]) -> str | None:
    for rule in joins:
        if source == rule["source"] and title.startswith(rule["prefix"]):
            return title[len(rule["prefix"]):].strip()
    return None


def _join(stories: list[dict], joins: list[dict], log) -> list[list[dict]]:
    """J1: groups of stories that are one subject; transitive; an ambiguous follow-up joins nothing."""
    parent = list(range(len(stories)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    rests = [_rest(s["source"], s["title"], joins) for s in stories]
    for i, rest in enumerate(rests):
        if rest is None:
            continue
        roots = [j for j, s in enumerate(stories) if j != i and rests[j] is None and same_subject(rest, s["title"])]
        peers = [j for j in range(len(stories)) if j != i and rests[j] is not None and same_subject(rest, rests[j])]
        if len(roots) > 1:
            log("summary join ambiguous", title=stories[i]["title"])
            continue
        for j in roots + peers:
            parent[find(j)] = find(i)
    groups: dict[int, list[dict]] = {}
    for i, s in enumerate(stories):
        s["prefixed"] = rests[i] is not None
        groups.setdefault(find(i), []).append(s)
    return list(groups.values())


# ---------------------------------------------------------------- facts


def _iso(t: datetime) -> str:
    return t.isoformat(timespec="seconds")


def _first_url(env: dict) -> object:
    links = (env.get("evidence") or {}).get("links") or []
    return links[0].get("url") if links and isinstance(links[0], dict) else None


def _link(item: dict | None, envs: list[dict], line: str) -> str:
    """Where the story's source is: its waiting item's link, then the line envelope's first evidence link, then any
    member's, latest record first. The first valid one wins; an invalid one is skipped, never shortened."""
    latest = sorted(envs, key=lambda e: e["last"], reverse=True)
    candidates = [(item or {}).get("link")] + [_first_url(e["env"]) for e in latest if e["env"]["title"] == line] \
        + [_first_url(e["env"]) for e in latest]
    return next((url for url in candidates if valid_link(url)), "")


def _story(members: list[dict], item: dict | None) -> dict:
    envs = [e for m in members for e in m["envs"]]
    if not members:                                     # an open waiting item no envelope matched
        opened = item["opened_at"]
        root = {"source": item["source"], "title": item["title"], "first": _at(opened), "envs": []}
    else:
        unprefixed = [m for m in members if not m["prefixed"]]
        root = min(unprefixed or members, key=lambda m: m["first"])
    classes = [e["class"] for e in envs]
    strongest = "pinned" if item else max(classes, key=STRENGTH.get, default="healthy")
    live = [e for e in envs if e["class"] in ("pinned", "decide")]
    insight = next((e["env"]["insight"] for e in reversed(root["envs"]) if e["env"].get("insight")), "")
    first = min((e["first"] for e in envs), default=root["first"])
    last = max((e["last"] for e in envs), default=root["first"])
    line = item["title"] if item else (max(live, key=lambda e: e["last"])["env"]["title"] if live else root["title"])
    return {
        "id": "s-" + hashlib.sha1(f"{root['source']}\x1f{root['title']}".encode("utf-8")).hexdigest()[:ID_LEN],
        "source": root["source"], "title": root["title"], "insight": insight,
        "line": line, "link": _link(item, envs, line),
        "class": "decide" if strongest == "pinned" else strongest, "pinned": strongest == "pinned",
        "count": len(envs) if envs else int(item.get("seen", 1)),
        "days": sorted(set().union(*[e["days"] for e in envs])),
        "severity": max((e["env"].get("severity", "info") for e in envs), key=lambda s: SEVERITY_ORDER.get(s, 0),
                        default="warn"),
        "since": item["opened_at"] if item else _iso(first), "first_at": _iso(first), "last_at": _iso(last),
        "members": [{"source": m["source"], "title": m["title"]} for m in members],
        "handled": [{"title": e["env"]["title"], "how": e["how"]} for e in envs if e["how"]],
        "healthy": classes.count("healthy"), "broken": classes.count("broken"), "alerts": classes.count("alert"),
        "waiting": item, "envelope_ids": [e["env"]["id"] for e in envs],
    }


def build_facts(cfg: dict, root: Path, *, key: str, to: datetime) -> dict:
    """The facts of the window ending at `to` for the window key `key`."""
    inp = _read_inputs(root)
    d = cfg.get("digest", {})
    win = window(cfg, inp["records"], key, to)
    start, end = core._when(win["from"]), core._when(win["to"])
    by_id: dict[str, list[tuple[datetime, dict]]] = {}
    rejected: set[str] = set()
    inside = [bool((t := _at(r.get("at"))) and start < t < end) for r in inp["records"]]
    unreadable = sum(1 for p in inp["unreadable"] if (inside[p] if p < len(inside) else bool(p and inside[p - 1])))
    for rec, within in zip(inp["records"], inside):
        t, env = _at(rec.get("at")), rec.get("envelope")
        if not (within and isinstance(env, dict)):
            continue
        if rec.get("rejected"):
            rejected.add(str(env.get("id")))
        elif env.get("id") and env.get("source") and env.get("title"):
            by_id.setdefault(env["id"], []).append((t, env))
    open_items = _open_items(inp, end)
    stories: dict[tuple[str, str], dict] = {}
    for eid, seen in sorted(by_id.items(), key=lambda kv: min(t for t, _ in kv[1])):
        env = max(seen, key=lambda x: x[0])[1]          # the latest record's envelope
        first, last = min(t for t, _ in seen), max(t for t, _ in seen)
        how = _handled(env, first, end, inp, set(open_items))
        cls = _class(env, how, d.get("summary_classes", []))
        if cls is None:
            continue
        story = stories.setdefault((env["source"], env["title"]),
                                   {"source": env["source"], "title": env["title"], "first": first, "envs": []})
        story["envs"].append({"env": env, "class": cls, "how": how, "first": first, "last": last,
                              "days": {core.local_now(cfg, t).date().isoformat() for t, _ in seen}})

    def log(event: str, **fields) -> None:
        core.append_jsonl(root.parent / "hub.log", {"at": core.now_iso(), "event": event, **fields})
    groups = _join(list(stories.values()), d.get("summary_joins", []), log)
    attached: dict[int, dict] = {}
    alone = []
    for item in open_items.values():
        hits = [i for i, g in enumerate(groups) if any(_item_matches(item, e["env"]) for m in g for e in m["envs"])]
        if len(hits) == 1 and hits[0] not in attached:
            attached[hits[0]] = item
        else:
            alone.append(item)
    facts_stories = [_story(g, attached.get(i)) for i, g in enumerate(groups)] + [_story([], item) for item in alone]
    _drop_boilerplate(facts_stories, stories.values())
    return {"window": win, "stories": facts_stories,
            "counts": {"envelopes": sum(len(s["envelope_ids"]) for s in facts_stories),
                       "rejected": len(rejected), "unreadable": unreadable,
                       "alerts": sum(s["alerts"] for s in facts_stories)}}


def _item_matches(item: dict, env: dict) -> bool:
    links = (env.get("evidence") or {}).get("links") or []
    return env.get("dedup_key") == item["key"] or bool(item.get("link") and links and links[0].get("url") == item["link"])


def _drop_boilerplate(facts_stories: list[dict], raw: object) -> None:
    """An insight that sits on BOILERPLATE_TITLES or more stories with different titles says nothing about any."""
    titles: dict[str, set[str]] = {}
    for story in raw:
        for e in story["envs"]:
            if e["env"].get("insight"):
                titles.setdefault(e["env"]["insight"], set()).add(story["title"])
    for s in facts_stories:
        if len(titles.get(s["insight"], ())) >= BOILERPLATE_TITLES:
            s["insight"] = ""
