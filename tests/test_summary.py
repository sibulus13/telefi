"""The weekly summary (telefi/summary.py, render.summary_html, the digest.summary switch).

Fixtures: tests/fixtures/summary/week-2026-w49/ is the shape of one real week of a hub: every word and number is an
invented stand-in, while the structure is kept (equal titles, joins, cuts, kinds, severities and times);
expected-classes.json is the design probe's verdict on that week.
Every test runs in a temp home (conftest); the clock is passed in, never read."""
from __future__ import annotations

import json
import random
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest

from telefi import core, digest, render, schema, summary, wording
from telefi.__main__ import main
from telefi.adapters import MockAdapter

HERE = Path(__file__).resolve().parent
GOLDEN = HERE / "golden"
FIXTURES = HERE / "fixtures" / "summary"
UTC = timezone.utc
MOCK_ROUTES = [
    {"match": {"severity": ["critical"]}, "channels": ["telegram", "file"]},
    {"match": {"kind": ["blocker"]}, "channels": ["telegram", "file"]},
    {"match": {"severity": ["error", "warn"]}, "channels": ["telegram", "file"], "delivery": "batch"},
    {"match": {"kind": ["review", "result", "digest"]}, "channels": ["telegram", "file"], "delivery": "batch"},
    {"match": {}, "channels": ["file"]},
]
WEEKLY = {"schema": "telefi.hub_config.v1", "mode": "mock",
          "channels": core.DEFAULT_CONFIG["channels"], "routes": MOCK_ROUTES,
          "digest": {"windows": ["08:00"], "days": ["Mon"], "timezone": "UTC", "rollup": True}}
MONDAY_0805 = datetime(2026, 11, 30, 8, 5, tzinfo=UTC)
HELD = [  # (source, kind, severity, title, insight, next_step)
    ("assistant", "result", "info", "Price Watch run done", "8 items priced, no alerts", ""),
    ("assistant", "result", "info", "Price Watch run done", "8 items priced, no alerts", ""),
    ("assistant", "failure", "error", "Indexer stopped", "The input was refused, so no brief was written", "Retry it"),
    ("builder", "review", "info", "Pull request 4 is ready", "Adds the weekly export", "Review and merge it"),
    ("research", "result", "info", "Spread study finished", "No edge after costs", ""),
    ("newsdesk", "result", "warn", "Daily brief is short", "Two feeds were empty", "Check the feeds"),
]
W49_KEY = "2026-11-30T08:00"
W49_TO = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)          # Monday 08:00 in the fixture's zone (UTC-7)
SYNTH = {**WEEKLY, "digest": {**WEEKLY["digest"], "summary": "on"}}
SYNTH_KEY = "2026-11-30T08:00"
SYNTH_TO = datetime(2026, 11, 30, 8, 5, tzinfo=UTC)
T = "2026-11-24T10:00:00+00:00"
CLOCK = [MONDAY_0805]          # the hub stamps its records with the clock; the helpers move it to their `now`


@pytest.fixture(autouse=True)
def hub_clock(monkeypatch):
    CLOCK[0] = MONDAY_0805
    monkeypatch.setattr(core, "clock", lambda: CLOCK[0])


def _ads(tg=None):
    return {"telegram": tg or MockAdapter("telegram"), "file": MockAdapter("file")}


def _hold(root: Path, rows=HELD) -> None:
    """Put envelopes in the batch queue the way drain does, with fixed ids so the output is exact."""
    for n, (source, kind, severity, title, insight, step) in enumerate(rows):
        env = core.envelope(source=source, kind=kind, severity=severity, title=title, insight=insight,
                            next_step=step, delivery="batch", dedup_key=f"{source}:{n}")
        env["id"], env["created_at"] = f"{source}-{n:012d}", f"2026-11-2{n % 7}T10:00:00+00:00"
        core.publish(env, spool=root)
    CLOCK[0] = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
    core.drain(WEEKLY, adapters=_ads(), spool=root, now=CLOCK[0])


def _send(root: Path, cfg: dict, tg=None, now=MONDAY_0805):
    tg = tg or MockAdapter("telegram")
    CLOCK[0] = now
    rec = digest.send_if_due(cfg, adapters=_ads(tg), spool=root, now=now)
    return tg, rec


def _with(mode: str, **digest_keys) -> dict:
    return {**WEEKLY, "digest": {**WEEKLY["digest"], "summary": mode, **digest_keys}}


def _fixture(tmp_path: Path, name: str = "week-2026-w49") -> tuple[dict, Path]:
    home = tmp_path / "fx"
    shutil.copytree(FIXTURES / name, home)
    return json.loads((home / "hub.json").read_text(encoding="utf-8")), home / "spool"


def _w49(tmp_path: Path, name: str = "week-2026-w49") -> tuple[dict, dict]:
    cfg, root = _fixture(tmp_path, name)
    return cfg, summary.build_facts(cfg, root, key=W49_KEY, to=W49_TO)


def _env(title: str, source: str = "assistant", kind: str = "result", severity: str = "info", eid: str = "",
         **kw) -> dict:
    env = {"schema": "telefi.envelope.v1", "id": eid or f"{source}-{title[:20]}-{kind}", "source": source, "kind": kind,
           "severity": severity, "title": title, "created_at": T}
    return {**env, **kw}


def _rec(at: str, env: dict, **flags) -> dict:
    return {"at": at, "envelope": env, "deliveries": [{"channel": "telegram", "ok": True}], **flags}


def _outbox(root: Path, records: list[dict], extra_lines: tuple[str, ...] = ()) -> None:
    path = core.outbox_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(r, ensure_ascii=False) for r in records] + list(extra_lines)
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")


def _facts(root: Path, records: list[dict], cfg: dict = SYNTH, **kw) -> dict:
    _outbox(root, records, **kw)
    return summary.build_facts(cfg, root, key=SYNTH_KEY, to=SYNTH_TO)


def _story(facts: dict, title: str) -> dict:
    return next(s for s in facts["stories"] if s["title"] == title)


def _render(facts: dict, cfg: dict = SYNTH, **kw) -> tuple[str, dict]:
    return render.summary_html(facts, cfg["digest"].get("summary_labels", {}), **kw)


def _visible(html_text: str) -> list[str]:
    head = html_text.split("<blockquote", 1)[0]
    return [line for line in head.splitlines() if line.strip()]


def _details(html_text: str) -> list[str]:
    return html_text.split("<blockquote expandable>", 1)[1].removesuffix("</blockquote>").splitlines()[1:]


def _jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


# ---------------------------------------------------------------- classes


def test_classes_real_week(tmp_path):
    """Every story of the real week gets the design probe's class and pin."""
    expected = json.loads((FIXTURES / "expected-classes.json").read_text(encoding="utf-8"))
    _, facts = _w49(tmp_path)
    got = sorted(({"source": s["source"], "title": s["title"], "class": s["class"], "pinned": s["pinned"],
                   "members": max(len(s["members"]), 1)} for s in facts["stories"]), key=lambda s: (s["source"], s["title"]))
    assert got == expected


@pytest.mark.parametrize("env, cls", [
    (_env("ACME moved far above expectation", source="newsdesk", kind="failure", severity="critical"), "alert"),
    (_env("Daemon restarted itself", source="builder", kind="failure", severity="info"), "healthy"),
    (_env("Nightly audit: 2 new notes", kind="digest", severity="warn", next_step="Review them"), "decide"),
    (_env("Disk is getting full", kind="info", severity="warn"), "healthy"),
])
def test_class_look_alikes(root, env, cls):
    """Look-alikes: a configured stock move is an alert, a self-restart healthy, and so on."""
    cfg = _with("on", summary_classes=[{"match": {"source": ["newsdesk"], "kind": ["failure"]}, "class": "alert"}])
    facts = _facts(root, [_rec(T, env)], cfg)
    assert _story(facts, env["title"])["class"] == cls


def test_the_hubs_own_rollups_and_pilots_are_not_counted(root):
    """The hub's own roll-ups and pilots are not counted."""
    pilot = _env("Weekly summary", source="telefi", kind="digest", dedup_key="telefi:pilot:weekly-summary:2026-W48")
    rollup = _env("12 updates · 08:00", source="telefi", kind="digest", eid="telefi-2")
    facts = _facts(root, [_rec("2026-11-25T10:00:00+00:00", pilot, sent=True),
                          _rec("2026-11-26T10:00:00+00:00", rollup, sent=False)])
    assert facts["stories"] == []


# ---------------------------------------------------------------- arrival channels


def test_every_arrival_channel_counts_once(root):
    """Sent, held, deduplicated, acknowledged, file only, retried, given up: each envelope once; rejected and
    unreadable lines only raise their counts."""
    at = "2026-11-2{}T1{}:00:00+00:00".format
    sent, held = _env("Sent at once", eid="a-1"), _env("Held", eid="a-2")
    first, repeat = _env("Repeated job", eid="a-3", dedup_key="job"), _env("Repeated job", eid="a-4", dedup_key="job")
    acked, file_only = _env("Acked on arrival", eid="a-5", dedup_key="ak"), _env("File only", eid="a-6")
    retried, gave_up = _env("Retried", eid="a-7"), _env("Given up", eid="a-8")
    failing = [{"channel": "telegram", "ok": False}]
    records = [_rec(at(4, 1), sent), _rec(at(4, 2), held, digest_held=True, deliveries=[]),
               _rec(at(4, 3), first), _rec(at(6, 3), repeat, deduplicated=True, deliveries=[]),
               _rec(at(4, 4), acked, acknowledged=True, deliveries=[]),
               _rec(at(4, 5), file_only, deliveries=[{"channel": "file", "ok": True}]),
               _rec(at(4, 6), retried, retry_in_s=30, deliveries=failing),
               _rec(at(4, 7), retried, retry_in_s=60, deliveries=failing),
               _rec(at(4, 8), retried),
               _rec(at(5, 1), gave_up, retry_in_s=30, deliveries=failing),
               _rec(at(5, 2), gave_up, gave_up=10, deliveries=failing),
               _rec(at(5, 3), {"id": "bad-1"}, rejected=["$: missing source"], deliveries=[])]
    facts = _facts(root, records, extra_lines=("{not json",))
    counts = {s["title"]: s["count"] for s in facts["stories"]}
    assert counts == {"Sent at once": 1, "Held": 1, "Repeated job": 2, "Acked on arrival": 1, "File only": 1,
                      "Retried": 1, "Given up": 1}
    assert _story(facts, "Repeated job")["days"] == ["2026-11-24", "2026-11-26"]
    assert (facts["counts"]["rejected"], facts["counts"]["unreadable"]) == (1, 1)


def test_unreadable_lines_count_only_in_their_window(root):
    """An unreadable line belongs to the record after it (a last line, to the record before it): one old corrupt
    line is not reported every week."""
    lines = [_rec("2026-11-10T10:00:00+00:00", _env("Old")), "{old and corrupt",
             _rec("2026-11-11T10:00:00+00:00", _env("Old two")), "{just before the week",
             _rec(T, _env("Inside")), "{inside", _rec("2026-11-25T10:00:00+00:00", _env("Inside two")), "{the last line"]
    path = core.outbox_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join((x if isinstance(x, str) else json.dumps(x)) + "\n" for x in lines), encoding="utf-8")
    facts = summary.build_facts(SYNTH, root, key=SYNTH_KEY, to=SYNTH_TO)
    assert facts["counts"]["unreadable"] == 3


# ---------------------------------------------------------------- repeats collapse to days


def test_repeats_collapse_to_days(root):
    """5 records on 4 local dates (UTC-7) are one Broken line ending (4 days)."""
    cfg = _with("on", timezone="Etc/GMT+7")
    ats = ["2026-11-24T05:00:00+00:00", "2026-11-25T05:00:00+00:00", "2026-11-25T06:30:00+00:00",   # 23rd, 24th, 24th
           "2026-11-26T03:00:00+00:00", "2026-11-28T03:00:00+00:00"]                                # 25th, 27th
    records = [_rec(t, _env("The nightly scoring failed", source="research", kind="failure", severity="error",
                            eid=f"r-{n}", dedup_key="scoring"), **({"deduplicated": True} if n else {}))
               for n, t in enumerate(ats)]
    facts = _facts(root, records, cfg)
    lines = _visible(_render(facts, cfg)[0])
    assert _story(facts, "The nightly scoring failed")["days"] == ["2026-11-23", "2026-11-24", "2026-11-25", "2026-11-27"]
    assert [line for line in lines if line.startswith("Research:")] == ["Research: The nightly scoring failed (4 days)"]


# ---------------------------------------------------------------- the window


def _digest_rec(at: str, sent: bool = True, key: str = "") -> dict:
    env = _env("summary", source="telefi", kind="digest", eid=f"telefi-{at[:13]}", **({"dedup_key": key} if key else {}))
    return _rec(at, env, sent=sent)


def test_window_bounds(root):
    """The last sent summary opens the window; a pilot or a failed send does not."""
    records = [_digest_rec("2026-11-23T08:05:00+00:00"),
               _digest_rec("2026-11-26T12:00:00+00:00", key="telefi:pilot:weekly-summary:2026-W49"),
               _digest_rec("2026-11-27T08:05:00+00:00", sent=False),
               _rec("2026-11-23T08:05:00+00:00", _env("On the boundary")),
               _rec("2026-11-24T08:05:00+00:00", _env("Inside")),
               _rec("2026-11-30T08:05:00+00:00", _env("At the end"))]
    facts = _facts(root, records)
    assert facts["window"]["from"] == "2026-11-23T08:05:00+00:00"
    assert [s["title"] for s in facts["stories"]] == ["Inside"]


@pytest.mark.parametrize("last, start", [(None, "2026-11-23T08:05:00+00:00"),
                                         ("2026-10-21T08:05:00+00:00", "2026-11-02T08:05:00+00:00")])
def test_window_without_a_recent_summary(root, last, start):
    """No summary means 7 days back; an old one is capped at 28 days."""
    facts = _facts(root, [_digest_rec(last)] if last else [])
    assert facts["window"]["from"] == start


# ---------------------------------------------------------------- a late run


def test_late_run_keeps_its_week(root):
    """Monday missed, Tuesday 09:10 sends W49, late, covering up to its own send time."""
    _outbox(root, [_digest_rec("2026-11-23T08:05:00+00:00"),
                   _rec("2026-11-30T10:00:00+00:00", _env("Monday job failed", kind="failure", severity="error"))])
    core.write_state(root, digest.STATE_FILE, {"last_window": "2026-11-23T08:00"})
    tue, rec = _send(root, SYNTH, now=datetime(2026, 12, 1, 9, 10, tzinfo=UTC))
    text = tue.sent[0]["rendered"]["text"]
    assert (rec["summary"]["week"], rec["summary"]["key"], rec["summary"]["late"]) == ("2026-W49", "2026-11-30T08:00", True)
    assert "Monday job failed" in text and "Sent late: this covers Nov 23 to Dec 1." in text
    nxt, _ = _send(root, SYNTH, now=datetime(2026, 12, 7, 8, 5, tzinfo=UTC))
    assert "Monday job failed" not in nxt.sent[0]["rendered"]["text"]


def test_a_sleep_past_a_whole_week_covers_both_weeks(root):
    """A window longer than 8 days is late even when sent on its own date."""
    _outbox(root, [_digest_rec("2026-11-16T08:05:00+00:00"), _rec("2026-11-20T10:00:00+00:00", _env("Week one")),
                   _rec("2026-11-27T10:00:00+00:00", _env("Week two"))])
    core.write_state(root, digest.STATE_FILE, {"last_window": "2026-11-16T08:00"})
    tg, rec = _send(root, SYNTH)
    assert rec["summary"]["late"] is True and "covers Nov 16 to Nov 30." in tg.sent[0]["rendered"]["text"]


# ---------------------------------------------------------------- handled items leave Decide


def _blocker(title: str, eid: str, **kw) -> dict:
    return _env(title, kind="blocker", severity="warn", eid=eid, next_step="Decide it", **kw)


def _tap(at: str, eid: str, ok: bool = True) -> dict:
    return {"at": at, "event": {"kind": "action", "action_id": "x", "envelope_id": eid}, "result": {"ok": ok}}


def _closed(key: str, opened: str = T, closed: str = "2026-11-26T00:00:00+00:00") -> dict:
    return {"key": key, "source": "assistant", "title": "x", "action": "", "link": "", "opened_at": opened,
            "last_seen_at": opened, "seen": 1, "closed_at": closed, "reason": "r"}


def test_handled_items_leave_decide(root):
    """A Cancel tap, an Ack tap, /ack and the closed log each take an item off Decide;
    look-alikes stay on it."""
    envs = [_blocker("Cancelled pick", "h-1"), _blocker("Ack tapped", "h-2", dedup_key="k-acktap"),
            _blocker("Slash acked", "h-3", dedup_key="k-slash"), _blocker("Closed by hand", "h-4", dedup_key="k-closed"),
            _env("Answered review", kind="review", eid="h-5"),
            _env("Two-part review", kind="review", eid="l-1"), _blocker("Tap failed", "l-3"),
            _blocker("Old ack", "l-4", dedup_key="k-old"), _blocker("Reopened", "l-5", dedup_key="k-reopen"),
            _blocker("Tapped after", "l-6")]
    records = [_rec(T, e) for e in envs] + [_rec("2026-11-25T10:00:00+00:00", _env("Two-part review", kind="review", eid="l-2"))]
    day = "2026-11-25T00:00:00+00:00"
    _jsonl(root.parent / "inbox.jsonl", [_tap(day, "h-1"), _tap(day, "h-2"), _tap(day, "h-5"), _tap(day, "l-1"), _tap(day, "l-3", ok=False),
                                         _tap("2026-12-01T00:00:00+00:00", "l-6")])
    core.write_state(root, "acks.json", {"k-acktap": day, "k-slash": day, "k-old": "2026-11-20T00:00:00+00:00"})
    _jsonl(root.parent / "waiting-closed.jsonl", [_closed("k-closed"), _closed("k-reopen")])
    core.write_state(root, "waiting.json", {"k-reopen": {**_closed("k-reopen", opened="2026-11-27T00:00:00+00:00"),
                                                         "closed_at": None}})
    facts = _facts(root, records)
    hows = {s["title"]: [h["how"] for h in s["handled"]] for s in facts["stories"]}
    assert {k: hows[k] for k in ("Cancelled pick", "Ack tapped", "Slash acked", "Closed by hand", "Answered review")} == {
        "Cancelled pick": ["answered"], "Ack tapped": ["answered"], "Slash acked": ["acknowledged"],
        "Closed by hand": ["closed"], "Answered review": ["answered"]}
    assert {s["title"] for s in facts["stories"] if s["class"] == "decide"} == {
        "Two-part review", "Tap failed", "Old ack", "Reopened", "Tapped after"}
    taken = next(line for line in _details(_render(facts)[0]) if line.startswith("Taken off Decide"))
    assert "Cancelled pick (answered)" in taken and "Two-part review" not in taken


def test_waiting_closed_by_its_sender_takes_the_item_off(root, monkeypatch):
    """An envelope with waiting: closed closes the item, through the real drain."""
    cfg = {**SYNTH, "routes": [{"match": {}, "channels": ["file"]}]}
    opened = core.envelope(source="builder", kind="blocker", severity="warn", title="Build 7 waits for you",
                           next_step="Approve it", dedup_key="builder:7")
    closing = core.envelope(source="builder", kind="result", severity="info", title="Build 7 approved", dedup_key="builder:7")
    opened["waiting"], closing["waiting"] = "open", "closed"
    for env, now in ((opened, datetime(2026, 11, 24, 10, tzinfo=UTC)), (closing, datetime(2026, 11, 25, 10, tzinfo=UTC))):
        monkeypatch.setattr(core, "clock", lambda now=now: now)
        core.publish(env, spool=root)
        core.drain(cfg, adapters=_ads(), spool=root, now=now)
    facts = summary.build_facts(SYNTH, root, key=SYNTH_KEY, to=SYNTH_TO)
    assert [h["how"] for h in _story(facts, "Build 7 waits for you")["handled"]] == ["closed"]


# ---------------------------------------------------------------- joins and the dot


def test_joins_and_dot(tmp_path):
    """The real week's three bug chains are three stories; the waiting item joins by link."""
    cfg, facts = _w49(tmp_path)
    chains = [s for s in facts["stories"] if len(s["members"]) == 3]
    html_text, trace = _render(facts, cfg)
    assert [(s["source"], len(s["members"])) for s in chains] == [("assistant", 3)] * 3
    assert [s["title"][:2] for s in facts["stories"] if s["waiting"] and s["envelope_ids"]] == ["4 "]
    assert (len(trace["broken"]), html_text[:1]) == (2, "🟡")


JOIN = _with("on", summary_joins=[{"source": "builder", "prefix": "Fix failed: "}])
LINK = {"links": [{"label": "o", "url": "https://example.com/9"}]}
JOIN_NEGATIVES = {
    "ambiguous": [_env("Nightly scoring failed", eid="x1"), _env("Nightly scoring failed", source="research", eid="x2"),
                  _env("Fix failed: Nightly scoring failed", source="builder", eid="x3")],
    "stem_of_23": [_env("A stem of 23 characters and then more"),
                   _env("Fix failed: A stem of 23 characters…", source="builder")],
    "no_ellipsis": [_env("The export job failed"), _env("Fix failed: The export job failed twice", source="builder")],
    "other_source": [_env("The export job failed"), _env("Fix failed: The export job failed", source="research")],
    "waiting_two": [_env("First", eid="w1", evidence=LINK), _env("Second", eid="w2", evidence=LINK)],
}


@pytest.mark.parametrize("case", list(JOIN_NEGATIVES))
def test_join_look_alikes_stay_apart(root, case):
    """Look-alikes that must not join."""
    core.write_state(root, "waiting.json", {"k": {**_closed("k"), "title": "PR 9 waits", "link": "https://example.com/9",
                                                  "closed_at": None}} if case == "waiting_two" else {})
    facts = _facts(root, [_rec(T, e) for e in JOIN_NEGATIVES[case]], JOIN)
    assert sorted(len(s["members"]) for s in facts["stories"]) == [0] * (case == "waiting_two") + [1] * len(JOIN_NEGATIVES[case])


def test_an_ambiguous_join_is_logged(root):
    """An ambiguous follow-up says so in hub.log."""
    _facts(root, [_rec(T, e) for e in JOIN_NEGATIVES["ambiguous"]], JOIN)
    assert "summary join ambiguous" in (root.parent / "hub.log").read_text(encoding="utf-8")


def test_a_prefixed_title_cut_with_an_ellipsis_joins(root):
    """A stem of 24 characters or more ending in an ellipsis is the same subject."""
    facts = _facts(root, [_rec(T, _env("The weekly export of every ledger row failed", kind="failure", severity="error")),
                          _rec(T, _env("Fix failed: The weekly export of every…", source="builder"))], JOIN)
    assert [len(s["members"]) for s in facts["stories"]] == [2]


# ---------------------------------------------------------------- the golden message


def test_rule_text_golden(tmp_path):
    """The real week renders byte for byte as the approved layout; the wording check passes it
    and the quiet-week message."""
    cfg, facts = _w49(tmp_path)
    html_text, _ = _render(facts, cfg)
    quiet, _ = render.summary_html(summary.build_facts(SYNTH, tmp_path / "empty" / "spool", key=SYNTH_KEY, to=SYNTH_TO), {})
    envs = [{k: v for k, v in summary.envelope(t, "2026-W49").items() if k != render.PRIVATE_HTML} for t in (html_text, quiet)]
    assert html_text == (GOLDEN / "summary-2026-w49.html").read_text(encoding="utf-8")
    assert wording.check_stdin(json.dumps(envs)) == 0


# ---------------------------------------------------------------- nothing pinned or broken is hidden


def _story_facts(n: int, area: str, cls: str, pinned: bool = False, days: int = 1) -> dict:
    title = f"{area} {cls} story {n} " + "x" * (n % 7)
    at = f"2026-11-2{n % 7}T{n % 24:02d}:00:00+00:00"
    return {"id": f"s-{area}-{cls}-{n}", "source": area, "title": title, "line": title, "class": cls, "pinned": pinned,
            "count": 1 + n % 3, "days": [f"2026-11-{20 + d}" for d in range(days)],
            "severity": "error" if cls == "broken" else "warn", "since": at, "first_at": at, "last_at": at,
            "members": [], "handled": [], "insight": "", "waiting": None,
            "healthy": int(cls == "healthy"), "broken": int(cls == "broken")}


def _week(pinned: list[str], decide: int = 0, broken: tuple = (), healthy: int = 0, subjects: tuple = ()) -> dict:
    """Generated facts; decide story n gets the subject subjects[n % len] ("" for none), so folds can occur."""
    stories = [_story_facts(n, a, "decide", pinned=True) for n, a in enumerate(pinned)]
    stories += [_story_facts(n, "assistant", "decide") for n in range(decide)]
    for n, s in enumerate(stories):
        if subjects and subjects[n % len(subjects)]:
            s["title"] = s["line"] = f"{subjects[n % len(subjects)]}: {s['title']}"
    stories += [_story_facts(n, a, "broken", days=1 + n % 4) for n, a in enumerate(broken)]
    stories += [_story_facts(n, "assistant", "healthy") for n in range(healthy)]
    return {"window": {"key": SYNTH_KEY, "week": "2026-W49", "from": "2026-11-23T08:05:00+00:00",
                       "to": "2026-11-30T08:05:00+00:00", "late": False},
            "counts": {"envelopes": len(stories), "rejected": 0, "unreadable": 0, "alerts": 0}, "stories": stories}


def _hidden(facts: dict) -> dict:
    """What the visible part leaves out: pinned stories, decide stories and broken areas (empty when none)."""
    _, trace = render.summary_html(facts, {})
    pinned = {s["id"] for s in facts["stories"] if s["pinned"]}
    decide = {s["id"] for s in facts["stories"] if s["class"] == "decide"} - pinned
    on_lines = {i for line in trace["decide"] for i in line}
    broken = {s["source"] for s in facts["stories"] if s["class"] == "broken"}
    folded = {i for line, kind in zip(trace["decide"], trace["decide_kind"]) if kind != "single" for i in line}
    unlisted = set() if "needs_you" in trace["cut"] else folded - set(trace["needs_you"])
    return {k: v for k, v in {"too_many_lines": len(trace["decide"]) > 5, "pinned": pinned - on_lines,
                              "decide": decide - on_lines - set(trace["also_open"]), "not_in_needs_you": unlisted,
                              "broken": broken - {a for line in trace["broken"] for a in line}}.items() if v}


def test_nothing_pinned_or_broken_is_hidden(tmp_path):
    """The real pinned-overflow week (9 pinned in 3 areas), and 7 pinned in 7 areas."""
    cfg, facts = _w49(tmp_path, "week-2026-w49-overflow")
    html_text, _ = _render(facts, cfg)
    assert sum(s["pinned"] for s in facts["stories"]) == 9 and "need you" in html_text
    assert _hidden(facts) == {} and _hidden(_week([f"area{n}" for n in range(7)], decide=3)) == {}


def test_an_area_with_one_fold_keeps_its_fold_line():
    """Pinned overflow: an area whose stories fold into one unit keeps `{subject} ×{k}`; an area with two or more
    units becomes `{label}: {k} need you`, k its stories, with no titles on the line."""
    facts = _week(["area0", "area0", "area1", "area1", "area1", "area2", "area3", "area4"],
                  subjects=("Gate check", "Gate check", "Lint run", "Lint run", "", "", "", ""))
    lines = _visible(render.summary_html(facts, {})[0])[2:7]
    # area1 holds one fold of two and one single: two units, three stories, and the count is the stories
    assert lines[0] == "1. Gate check ×2" and "3. Area1: 3 need you" in lines and _hidden(facts) == {}


@pytest.mark.parametrize("seed", range(200))
def test_nothing_hidden_in_generated_weeks(seed):
    """200 generated weeks (up to 60 decide, 20 pinned in up to 12 areas, 20 broken)."""
    rng = random.Random(seed)
    areas = [f"area{n}" for n in range(rng.randint(1, 12))]
    facts = _week([rng.choice(areas) for _ in range(rng.randint(0, 20))], decide=rng.randint(0, 60),
                  broken=tuple(rng.choice(areas) for _ in range(rng.randint(0, 20))), healthy=rng.randint(0, 5),
                  subjects=tuple(rng.choice(["", "Gate check", "Sync"]) for _ in range(rng.randint(1, 4))))
    assert _hidden(facts) == {}


# ---------------------------------------------------------------- Broken lines


def test_broken_line_effect(tmp_path):
    """A Broken line is the lead story's root title with that story's own day
    count; the sender's insight is in Details."""
    cfg, facts = _w49(tmp_path)
    html_text, _ = _render(facts, cfg)
    market = next(line for line in _details(html_text) if line.startswith("📈 Markets:"))
    assert "📈 Markets: Naz vukub todi refutid gitiko (4 days)" in _visible(html_text)
    assert "Naz vukub todi refutid gitiko (4 reports): " in market


LONG_BROKEN = ("Export stopped: the ledger writer refused a row. " + "Every later row waited behind it " * 7
               + "until the job halted")          # 300 characters, clause boundaries early on


def test_a_long_broken_title_ends_at_a_clause_keeping_the_day_count(root):
    """A 300-character title ends at its longest clause within 120 characters; label and day count stay whole."""
    records = [_rec(f"2026-11-2{d}T10:00:00+00:00", _env(LONG_BROKEN, kind="failure", severity="error", eid=f"e-{d}"))
               for d in (4, 5)]
    line = next(line for line in _visible(_render(_facts(root, records))[0]) if line.startswith("Assistant:"))
    assert line == "Assistant: Export stopped: the ledger writer refused a row (2 days)"


def test_a_broken_title_with_no_clause_points_to_details(root):
    """No clean boundary within the budget: the effect says so, and Details holds the title."""
    title = "Export " + "word " * 58 + "end"
    records = [_rec(f"2026-11-2{d}T10:00:00+00:00", _env(title, kind="failure", severity="error", eid=f"e-{d}"))
               for d in (4, 5)]
    html_text = _render(_facts(root, records))[0]
    assert "Assistant: a fault, in Details or the hub log (2 days)" in _visible(html_text)
    assert title in "\n".join(_details(html_text))


# ---------------------------------------------------------------- complete top-level lines, never an ellipsis


@pytest.mark.parametrize("text, expected", [
    ("Pull request 4 is ready", "Pull request 4 is ready"),
    # 95 characters: ends at its longest boundary of at most 80; ", " is not a boundary
    ("Nightly mirror stopped: the queue held two copies of one row. Clear it first, then rerun it all",
     "Nightly mirror stopped: the queue held two copies of one row"),
    # a list after a colon: one list item never reads as the whole topic
    ("Sketch helper: tone, tempo and timing all drift once a take runs past the second minute mark", "Sketch helper"),
    # arrived cut by its sender: tag gone, ended before the cut at a clause boundary
    ("Helper build stopped: [nightly-sweep] Queue job left the old row in place, so…", "Helper build stopped"),
    ("Helper build stopped: [nightly-sweep] Queue job left the old row in place, so...", "Helper build stopped"),
    # a "..." mid-text is where the sender cut its own words
    ("Mirror check: the sync paused... then resumed on its own", "Mirror check"),
    ("[nightly-sweep] Queue job done", "Queue job done"),
    ("Unbroken" + " stretch of words" * 6, None),
    ("compare a[0] with b", "compare a[0] with b"),
    ("[x]", "[x]"),
])
def test_top_line(text, expected):
    """A top-level line is the text itself when it fits, else its longest complete clause; never an ellipsis."""
    assert render.top_line(text, render.DECIDE_LINE_MAX) == expected


@pytest.mark.parametrize("text, expected", [
    ("Helper build stopped: A", "Helper build stopped"),
    ("Helper build stopped: [nightly-sweep] B", "Helper build stopped"),
    ("[nightly-sweep] Helper build stopped: B", "Helper build stopped"),
    ("No colon in this one", None),
    ("Ab: too short a subject", None),
    ("Cut… before: the colon", None),
])
def test_subject(text, expected):
    """The subject a fold groups by: the part before the first ': ', 3 to 40 characters, not cut."""
    assert render.subject(text) == expected


@pytest.mark.parametrize("text, expected", [
    ("Helper build stopped: [nightly-sweep] Queue job left it, so…",
     "Helper build stopped: [nightly-sweep] Queue job left it, so (cut by sender)"),
    ("Paused...  then   resumed", "Paused... then resumed"),
    ("Ended cut ...", "Ended cut (cut by sender)"),
])
def test_details_text(text, expected):
    """Details show the text in full, tags kept; a sender's trailing cut reads (cut by sender)."""
    assert render.details_text(text) == expected


ARRIVED_CUT = "Helper build stopped: [nightly-sweep] Queue job left the old row in place, so…"
DECIDE_SHAPES = ["Nightly mirror stopped: the queue held two copies of one row. Clear it first, then rerun it all",
                 "Mirror check: the sync paused... then resumed on its own",
                 "Unbroken" + " stretch of words" * 6]


def _no_ellipsis(html_text: str) -> bool:
    visible = "\n".join(_visible(html_text))
    details = "\n".join(_details(html_text))
    return "…" not in visible and "..." not in visible and not any(f"…{end}" in details for end in (";", ".", "<"))


def test_lines_are_complete_without_ellipsis(root):
    """No visible line is cut with an ellipsis: long lines end at a clause, same-subject stories fold, a line with
    no clause points to Details, and every changed line's full text is in Details."""
    reviews = [_env(t, kind="review", eid=f"r-{n}") for n, t in enumerate(DECIDE_SHAPES)]
    reviews += [_env("Helper build stopped: A", kind="review", eid="fa"), _env("Helper build stopped: B", kind="review", eid="fb"),
                _env("Helper build stopped: C", source="research", kind="review", eid="fc")]
    broken = _env(LONG_BROKEN, kind="failure", severity="error", eid="lb")
    html_text = _render(_facts(root, [_rec(T, e) for e in reviews + [broken]]))[0]
    needs = next(line for line in _details(html_text) if line.startswith("Needs you: "))
    assert [line.split(". ", 1)[1] for line in _visible(html_text) if line[:1].isdigit()] == [
        "Nightly mirror stopped: the queue held two copies of one row", "Mirror check", "Assistant: 1 item, in Details or the hub log",
        "Helper build stopped ×2", "Helper build stopped: C"] and _no_ellipsis(html_text)
    assert all(t in needs for t in DECIDE_SHAPES + ["Helper build stopped: A", "Helper build stopped: B"])


def test_a_title_cut_by_its_sender_reads_whole(root):
    """A title cut by its sender shows its last whole clause; Details say the sender cut it."""
    html_text = _render(_facts(root, [_rec(T, _env(ARRIVED_CUT, kind="review", eid="c-1"))]))[0]
    assert "1. Helper build stopped" in _visible(html_text) and _no_ellipsis(html_text)
    assert ("Needs you: Helper build stopped: [nightly-sweep] Queue job left the old row in place, so (cut by sender)."
            in _details(html_text))


def test_the_real_week_has_no_ellipsis(tmp_path):
    """The real week's titles arrived cut by their senders; the summary still shows only complete lines."""
    cfg, facts = _w49(tmp_path)
    assert _no_ellipsis(_render(facts, cfg)[0])


# ---------------------------------------------------------------- a link per item


def _linked(url: str) -> dict:
    return {"links": [{"label": "source", "url": url}]}


LINK_LOOK_ALIKES = ["javascript:alert(1)", "ftp://example.com/a", "https://example.com/a b",
                    'https://example.com/"onmouseover=x', "https://example.com/a\n",
                    "https://example.com/x" + "&" * 36, ""]      # the 6th is 201 characters after escaping


def test_each_item_links_to_its_source(root):
    """The link is the waiting item's, then the line envelope's, then any member's, latest first; the Decide line,
    the Broken effect and each Details entry are anchored to it."""
    core.write_state(root, "waiting.json", {"k-gate": {**_closed("k-gate"), "title": "Gate 7 waits for you",
                                                       "link": "https://example.com/where-to-act", "closed_at": None}})
    records = [_rec(T, _blocker("Gate 7 waits for you", "g-1", dedup_key="k-gate", evidence=_linked("https://example.com/env"))),
               _rec(T, _env("Export job failed", kind="failure", severity="error", eid="x-1",
                            evidence=_linked("https://example.com/older?a=1&b=2"))),
               _rec("2026-11-25T10:00:00+00:00", _env("Fix failed: Export job failed", source="builder", kind="review", eid="x-2"))]
    html_text = _render(_facts(root, records, JOIN))[0]
    assert '1. <a href="https://example.com/where-to-act">Gate 7 waits for you</a>' in _visible(html_text)
    assert 'Assistant: <a href="https://example.com/older?a=1&amp;b=2">Export job failed</a> (2 days)' in _visible(html_text)
    assert '<a href="https://example.com/older?a=1&amp;b=2">Export job failed</a>' in _details(html_text)[0]


@pytest.mark.parametrize("bad", LINK_LOOK_ALIKES)
def test_a_look_alike_link_is_skipped_for_the_next(root, bad):
    """A look-alike URL never becomes an href; the next candidate is tried."""
    records = [_rec(T, _env("Pull request 4 is ready", kind="review", eid="p-1", evidence=_linked("https://example.com/p"))),
               _rec("2026-11-25T10:00:00+00:00", _env("Pull request 4 is ready", kind="review", eid="p-2", evidence=_linked(bad)))]
    assert _facts(root, records)["stories"][0]["link"] == "https://example.com/p"


def test_a_story_with_no_valid_link_renders_as_with_none(root):
    """Only look-alike links: byte-identical to the same facts with link empty, no anchor and no marker."""
    records = [_rec(T, _env("Pull request 4 is ready", kind="review", eid=f"p-{n}", evidence=_linked(bad)))
               for n, bad in enumerate(LINK_LOOK_ALIKES)]
    facts = _facts(root, records)
    plain = {**facts, "stories": [{**s, "link": ""} for s in facts["stories"]]}
    assert _render(facts)[0] == _render(plain)[0] and "<a " not in _render(facts)[0]


def test_folded_and_counted_lines_carry_no_anchor():
    """A fold, an area group and the +m line have no anchor; their stories are linked in Needs you."""
    facts = _week(["area0", "area0", "area1", "area1", "area2", "area3", "area4", "area5"])
    for n, s in enumerate(facts["stories"]):
        s["link"], s["since"] = f"https://example.com/s/{n}", f"2026-11-24T{n:02d}:00:00+00:00"
    for s in facts["stories"][:2]:
        s["line"] = s["title"] = "Gate check: " + s["id"]
    html_text, trace = render.summary_html(facts, {})
    assert trace["decide_kind"] == ["fold", "group", "single", "single", "more"]
    assert [line.count("<a ") for line in _visible(html_text)[2:7]] == [0, 0, 1, 1, 0]
    assert next(line for line in _details(html_text) if line.startswith("Needs you")).count("<a href=") == 6


# ---------------------------------------------------------------- limits and the cut order


STRESS_TITLE = "Stress item: {} has a long clause. " + "word " * 40


def test_limits_and_cut_order():
    """A stress week, every story with a 200-character link, keeps every visible line and anchor, stays inside
    Telegram's limits, and drops the Details anchors before any Details text."""
    facts = _week([f"area{n % 12}" for n in range(20)], decide=60, broken=tuple(f"area{n % 12}" for n in range(20)),
                  healthy=5)
    for s in facts["stories"]:
        s["title"] = s["line"] = (STRESS_TITLE.format(s["id"]) + "z" * 200)[:200]
        s["link"] = ("https://example.com/" + s["id"] + "/" + "a" * 200)[:200]
    html_text, trace = render.summary_html(facts, {})
    uncut, _ = render.summary_html(facts, {}, limit=10**6)
    assert len(_visible(html_text)) <= 14 and _visible(html_text) == _visible(uncut)
    assert "\n".join(_visible(html_text)).count("<a href") >= 2
    assert render.utf16_len(html_text) <= render.TELEGRAM_MAX_TEXT and render.entity_count(html_text) <= render.ENTITY_BUDGET
    assert trace["cut"][:2] == ["details_links", "also_open"]


def test_details_anchors_go_before_details_text():
    """Just over the limit, the Details anchors go and every Details word stays."""
    facts = _week(["assistant"], decide=12)
    for n, s in enumerate(facts["stories"]):
        s["link"] = f"https://example.com/item/{n}"
    full, _ = render.summary_html(facts, {})
    html_text, trace = render.summary_html(facts, {}, limit=render.utf16_len(full) - 1)
    assert trace["cut"] == ["details_links"] and "<a " not in "".join(_details(html_text))
    assert _visible(html_text) == _visible(full)


def test_also_open_is_cut_before_taken_off_decide():
    """The first cut is Also open from its end, with a pointer to the hub log."""
    facts = _week(["assistant"], decide=40)
    facts["stories"][0].update(handled=[{"title": "An answered pick", "how": "answered"}], pinned=False, **{"class": "handled"})
    full, _ = render.summary_html(facts, {})
    html_text, trace = render.summary_html(facts, {}, limit=render.utf16_len(full) - 1)
    details = "\n".join(_details(html_text))
    assert "more in the hub log" in details and "Taken off Decide: An answered pick (answered)." in details
    assert trace["cut"] == ["also_open"]


def test_a_pointer_to_details_stays_true_when_details_are_cut():
    """The '+k more' lines point to Details or the hub log, so a cut of the causes and Needs you cannot make them false."""
    facts = _week([f"area{n}" for n in range(9)] * 2, broken=tuple(f"area{n}" for n in range(6)))
    html_text, trace = render.summary_html(facts, {}, limit=800)
    more = [line for line in _visible(html_text) if "+" in line and " more " in line]
    assert {"causes", "needs_you"} <= set(trace["cut"]) and len(more) == 2
    assert all(line.endswith("in Details or the hub log") for line in more)


def test_one_severity_order_and_one_fit_check():
    """One severity order and one size check serve the roll-up and the summary."""
    assert "SEVERITY_RANK" not in vars(summary) and summary.SEVERITY_ORDER is render.SEVERITY_ORDER
    assert render.fits("<b>x</b>") and not render.fits("x" * (render.TELEGRAM_MAX_TEXT + 1))
    assert not render.fits("<b>x</b>" * (render.ENTITY_BUDGET + 1))


def test_the_real_week_fits(tmp_path):
    """The real week fits without any cut."""
    cfg, facts = _w49(tmp_path)
    html_text, trace = _render(facts, cfg)
    assert len(_visible(html_text)) <= 14 and render.utf16_len(html_text) <= render.TELEGRAM_MAX_TEXT
    assert trace["cut"] == []


# ---------------------------------------------------------------- the switch


def test_switch_off_is_byte_identical_to_the_rollup(root):
    """The roll-up is pinned by a golden made before the summary existed."""
    golden = (GOLDEN / "rollup.weekly.html").read_text(encoding="utf-8")
    for mode in (None, "off"):
        spool = root / (mode or "absent")
        _hold(spool)
        tg, _ = _send(spool, WEEKLY if mode is None else _with(mode))
        assert [m["rendered"]["text"] for m in tg.sent] == [golden]


def test_switch_pilot_sends_the_rollup_then_the_labelled_summary(root):
    """Pilot: the roll-up, then the summary with the pilot label and the pilot key."""
    _hold(root)
    tg, _ = _send(root, _with("pilot"))
    golden = (GOLDEN / "rollup.weekly.html").read_text(encoding="utf-8")
    assert [m["rendered"]["text"].splitlines()[0] for m in tg.sent] == [golden.splitlines()[0],
                                                                        "🧪 <b>Pilot</b> · new weekly summary"]
    keys = [r["envelope"].get("dedup_key") for r in core.outbox_records(root) if r.get("sent")]
    assert keys == [None, "telefi:pilot:weekly-summary:2026-W49"]


class _FailSecond(MockAdapter):
    def send(self, env, *, buttons):
        if self.sent:
            return {"ok": False, "error": "refused"}
        return super().send(env, buttons=buttons)


def test_pilot_with_an_empty_queue_sends_the_pilot_once_and_spends_the_window(root):
    """Nothing held: the pilot summary still goes out, once, and the window is marked done."""
    _outbox(root, [_rec("2026-11-25T10:00:00+00:00", _env("Backup run done"))])
    tg, rec = _send(root, _with("pilot"))
    again, _ = _send(root, _with("pilot"), now=datetime(2026, 11, 30, 8, 30, tzinfo=UTC))
    assert rec is None and [m["rendered"]["text"].splitlines()[0] for m in tg.sent] == [render.PILOT_LABEL]
    assert core.read_state(root, digest.STATE_FILE) == {"last_window": "2026-11-30T08:00"} and again.sent == []


LONG_WEEK = [_rec(f"2026-11-2{4 + n % 5}T1{n % 10}:00:00+00:00",
                  _env(f"Review {n:02d} " + "of a long pull request title " * 3, kind="review", eid=f"lw-{n}"))
             for n in range(60)]


def test_a_details_cut_is_written_to_the_hub_log(root):
    """A summary too long for Telegram cuts Details, and hub.log keeps every cut line."""
    _outbox(root, LONG_WEEK)
    tg, _ = _send(root, _with("on"))
    logged = [json.loads(line) for line in (root.parent / "hub.log").read_text(encoding="utf-8").splitlines()]
    cut = next(x for x in logged if x["event"] == "summary details cut")
    assert "Review 00 of" not in tg.sent[0]["rendered"]["text"] and "Review 00 of" in " ".join(cut["details"])


def test_a_hand_sent_pilot_writes_its_cut_to_the_hub_log(tmp_path, monkeypatch):
    """`summary pilot --send` keeps the hub-log promise too."""
    home = tmp_path / "hand"
    monkeypatch.setattr(core, "HOME", home)
    monkeypatch.setattr(core, "CONFIG_PATH", home / "hub.json")
    monkeypatch.setenv("TELEFI_SPOOL", str(home / "spool"))
    monkeypatch.setattr(core, "clock", lambda: datetime(2026, 11, 30, 8, 5, tzinfo=UTC))
    home.mkdir()
    (home / "hub.json").write_text(json.dumps({**_with("pilot"), "routes": MOCK_ROUTES}), encoding="utf-8")
    _outbox(home / "spool", LONG_WEEK)
    main(["summary", "pilot", "--week", "2026-W49", "--send"])
    assert "summary details cut" in (home / "hub.log").read_text(encoding="utf-8")


def test_switch_a_failed_pilot_send_changes_no_state(root):
    """The roll-up went out; a refused pilot leaves the window and queue as they were."""
    _hold(root)
    _send(root, _with("pilot"), tg=_FailSecond("telegram"))
    state = core.read_state(root, digest.STATE_FILE)
    assert state == {"last_window": "2026-11-30T08:00"} and list((root / "digest").glob("*.json")) == []


def test_switch_on_sends_only_the_summary(root):
    """One message, the summary; the held items move to sent/."""
    _hold(root)
    tg, _ = _send(root, _with("on"))
    assert len(tg.sent) == 1 and "<b>Decide</b>" in tg.sent[0]["rendered"]["text"]
    assert len(list((root / "digest" / "sent").glob("*/*.json"))) == len(HELD)


def test_switch_on_with_two_sending_days_behaves_as_off(root):
    """A summary needs one sending day and one window; otherwise off, logged once a day."""
    cfg = _with("on", days=["Mon", "Thu"], windows=["08:00", "09:00"])
    _hold(root)
    tg, _ = _send(root, cfg)
    _hold(root, HELD[:2])
    _send(root, cfg, now=datetime(2026, 11, 30, 9, 5, tzinfo=UTC))
    log = (root.parent / "hub.log").read_text(encoding="utf-8")
    assert tg.sent[0]["rendered"]["text"] == (GOLDEN / "rollup.weekly.html").read_text(encoding="utf-8")
    assert log.count("summary needs one sending day and one window") == 1


@pytest.mark.parametrize("mode, ok", [("off", True), ("pilot", True), ("on", True), ("maybe", False)])
def test_switch_value_is_validated(mode, ok):
    """An unknown summary mode fails hub_config.v1."""
    assert (schema.validate(_with(mode), "hub_config.v1") == []) is ok


# ---------------------------------------------------------------- failures


def test_build_and_send_failures(root, monkeypatch):
    """The old roll-up goes out, hub.log says so, the known issue is raised once."""
    def broken(*a, **kw):
        raise RuntimeError("boom")
    monkeypatch.setattr(summary, "build_facts", broken)
    _hold(root)
    tg, _ = _send(root, _with("on"))
    log = (root.parent / "hub.log").read_text(encoding="utf-8")
    issues = [p for p in (root / "out").glob("*.json") if "summary-build-failed" in p.read_text(encoding="utf-8")]
    assert tg.sent[0]["rendered"]["text"] == (GOLDEN / "rollup.weekly.html").read_text(encoding="utf-8")
    assert "summary build failed" in log and len(issues) == 1


def test_a_build_failure_with_nothing_held_still_tells_the_owner(root, monkeypatch):
    """With no roll-up to fall back on, the known issue goes out now, never nothing."""
    monkeypatch.setattr(summary, "build_facts", lambda *a, **kw: 1 / 0)
    _send(root, _with("on"))
    issue = json.loads(next((root / "out").glob("*.json")).read_text(encoding="utf-8"))
    assert issue["dedup_key"].startswith("telefi:summary-build-failed:") and issue["delivery"] == "now"


def test_send_failure_returns_the_items_and_backs_off(root):
    """Telegram raising puts the items back and backs off 5 minutes, as today."""
    class Raising(MockAdapter):
        def send(self, env, *, buttons):
            raise OSError("network down")
    _hold(root)
    with pytest.raises(OSError):
        _send(root, _with("on"), tg=Raising("telegram"))
    state = core.read_state(root, digest.STATE_FILE)
    assert len(list((root / "digest").glob("*.json"))) == len(HELD) and state["next"] == "2026-11-30T08:10:00+00:00"


# ---------------------------------------------------------------- quiet weeks


def test_quiet_weeks_still_send(root):
    """On sends with an empty queue; an empty week says what to check; off stays silent."""
    _outbox(root, [_rec("2026-11-25T10:00:00+00:00", _env("Backup run done"))])
    busy, _ = _send(root, _with("on"))
    empty, _ = _send(root.parent / "empty" / "spool", _with("on"))
    off, _ = _send(root.parent / "off" / "spool", _with("off"))
    assert "Assistant 1 of 1 fine" in busy.sent[0]["rendered"]["text"]
    assert "Nothing reported this week" in empty.sent[0]["rendered"]["text"]
    assert off.sent == []


# ---------------------------------------------------------------- the command line


def test_cli_preview_and_pilot(tmp_path, monkeypatch, capsys):
    """The command line: preview prints and sends nothing; a bad week exits 2."""
    _, root = _fixture(tmp_path)
    monkeypatch.setattr(core, "HOME", root.parent)
    monkeypatch.setattr(core, "CONFIG_PATH", root.parent / "hub.json")
    monkeypatch.setenv("TELEFI_SPOOL", str(root))
    monkeypatch.setattr(core, "clock", lambda: datetime(2026, 12, 5, 12, 0, tzinfo=UTC))
    assert main(["summary", "preview", "--week", "2026-W49"]) == 0
    assert "Decide" in capsys.readouterr().out and "telefi:pilot:" not in core.outbox_path(root).read_text(encoding="utf-8")
    assert main(["summary", "preview", "--week", "2026-49"]) == 2


def _cli_home(tmp_path, monkeypatch, mode: str) -> Path:
    cfg, root = _fixture(tmp_path)
    (root.parent / "hub.json").write_text(json.dumps({**cfg, "mode": mode}), encoding="utf-8")
    monkeypatch.setattr(core, "HOME", root.parent)
    monkeypatch.setattr(core, "CONFIG_PATH", root.parent / "hub.json")
    monkeypatch.setenv("TELEFI_SPOOL", str(root))
    monkeypatch.setattr(core, "clock", lambda: datetime(2026, 12, 5, 12, 0, tzinfo=UTC))
    return root


def test_cli_pilot_sends_once_in_live_mode(tmp_path, monkeypatch, capsys):
    """Live: one labelled pilot reaches Telegram (stubbed at the network edge), telegram=ok, exit 0, and the held
    queue and the window state are left alone."""
    root = _cli_home(tmp_path, monkeypatch, "live")
    stub = MockAdapter("telegram")
    monkeypatch.setattr(digest, "build_adapters", lambda cfg, **kw: {"telegram": stub})
    held = root / "digest" / "x.json"
    held.parent.mkdir(parents=True)
    held.write_text("{}", encoding="utf-8")
    code = main(["summary", "pilot", "--week", "2026-W49", "--send"])
    assert (code, len(stub.sent)) == (0, 1) and "[hub] pilot: telegram=ok" in capsys.readouterr().out
    assert held.exists() and not (root / "state" / digest.STATE_FILE).exists()


def test_cli_pilot_in_mock_mode_says_nothing_was_sent(tmp_path, monkeypatch, capsys):
    """Mock: the report says plainly that nothing reached Telegram, never telegram=ok, and exits 3."""
    _cli_home(tmp_path, monkeypatch, "mock")
    code = main(["summary", "pilot", "--week", "2026-W49", "--send"])
    out = capsys.readouterr().out
    assert code == 3 and "[hub] pilot: MOCK MODE, nothing was sent to Telegram" in out
    assert "telegram=mock" in out and "telegram=ok" not in out
