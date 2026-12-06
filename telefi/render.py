"""The message format standard: glance first, details collapsed, links and actions as buttons.

    🟠 Ci · Build #43 gate failed                        <- headline: status dot, source, what happened (bold)
    No API key in the fresh checkout                      <- insight: the plain context (italic)
    What to do: add the key, then tap Retry               <- next_step: the one thing to do now
    > details: sections, body, ref, log path, collapsed   <- expandable quote; tap to open
    [ Card ] [ PR #716 ]                                   <- evidence links: buttons that open the URL
    [ Ack ] [ Retry ] [ Retry with note ]                 <- actions: only while inbound is enabled

At a glance the reader gets two lines; everything else is one tap away. Status is colour, not a word:
🔴 critical · 🟠 error · 🟡 needs you (warn, review, blocker) · 🟢 done (result) · 🔵 FYI (info, digest).
Green and blue arrive silently; the rest make a sound.

A message made from a template (envelope `template` + `facts`) follows the same grammar, but its wording, dot,
links and buttons come from telefi/messages.py; docs/MESSAGE_CATALOG.md is the canonical catalog. A template's
action buttons appear only when the configured inbound sinks cover the action's namespace (the envelope's source).

A batch window with several items renders as ONE message (batch_html): a headline, one bullet per item, then
one collapsed expandable quote per section (errors, research, reviews, receipts). The hub carries that
pre-rendered text in the envelope's private `_html` key (not part of envelope.v1; it never leaves the hub).
"""
from __future__ import annotations

import html
import re
import unicodedata
from datetime import datetime

from telefi import messages

CALLBACK_MAX, CALLBACK_PREFIX, CALLBACK_SEP = messages.CALLBACK_MAX, messages.CALLBACK_PREFIX, messages.CALLBACK_SEP
TELEGRAM_MAX_TEXT = 3900
HUB_SOURCE = "telefi"          # messages the hub itself makes (the digest) carry no source prefix
DISPLAY_NAME = {HUB_SOURCE: "TeleFi"}   # how a source reads in a message prefix (default: capitalised)
ELLIPSIS = "…"
NEXT_STEP_LABEL = "What to do:"
WORD_JOINER = "\u2060"
# Telegram turns web addresses, commands and @names into live links by itself, whatever the parse mode, so text from
# outside could carry one. A list of domain endings can never be complete, so an invisible character goes after each
# trigger instead: it ends a link in Telegram's own detector, and the words still read the same. A real link belongs
# in evidence, as a button.
LINK_TRIGGER = re.compile(r"\.(?=[^\W\d]|\d+\.\d)|(?<![\w/])/(?=\w)|(?<!\w)@(?=\w)|:(?=//)")
BATCH_SECTIONS = (("errors", "🔴", "Errors"), ("research", "🔬", "Research"),
                  ("reviews", "🟡", "Reviews"), ("receipts", "✅", "Receipts"))   # the fixed order
ROLLUP_SECTIONS = (("reviews", "🙋", "Needs you"), ("errors", "⛔", "Stalls"),
                   ("research", "🔬", "Research"), ("receipts", "✅", "Done"))
BULLET_MAX = 70                # characters of a bullet's title
DETAIL_LINES = 3               # per item in its section, the title line included
DETAIL_MAX = 100               # characters per detail line
INSIGHT_MAX = 300              # an item with a next step keeps its whole context, the envelope's limit
ENTITY_BUDGET = 90             # Telegram allows 100 entities (b, i, a, code, blockquote ...) in one message
_ENTITY = re.compile(r"<(?:b|i|a|code|blockquote)[ >]")
PRIVATE_HTML = "_html"
BUTTONS_PER_ROW = 3
SEVERITY_DOT = {"critical": "🔴", "error": "🟠", "warn": "🟡"}
KIND_DOT = {"review": "🟡", "blocker": "🟡", "failure": "🟠", "result": "🟢"}
INFO_DOT = "🔵"
SILENT_DOTS = {"🟢", "🔵"}
_TAG = re.compile(r"<[^>]+>")
_OPEN_OR_CLOSE = re.compile(r"<(/?)(b|i|code|blockquote)(?=[\s>])[^>]*>")
_PARTIAL_ENTITY = re.compile(r"&#?\w{0,8}$")


def stop_links(text: str) -> str:
    return LINK_TRIGGER.sub(lambda m: m.group(0) + WORD_JOINER, text)


def safe(text: str) -> str:
    """Outside text, ready for the message HTML."""
    return html.escape(stop_links(text))


def shorten(text: str, limit: int) -> str:
    """Cut at a word boundary, marking the cut with an ellipsis."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[:limit - 1].rsplit(" ", 1)[0] or text[:limit - 1]
    return cut.rstrip(" ,;:-") + ELLIPSIS


def callback_data(namespace: str, action_id: str, envelope_id: str) -> str:
    return CALLBACK_SEP.join((CALLBACK_PREFIX, namespace, action_id, envelope_id))[:CALLBACK_MAX]


def parse_callback(data: str) -> tuple[str, str, str] | None:
    parts = (data or "").split(CALLBACK_SEP)
    if len(parts) != 4 or parts[0] != CALLBACK_PREFIX:
        return None
    return parts[1], parts[2], parts[3]


def status_dot(env: dict) -> str:
    """Severity decides when it is above info; otherwise the kind does (a review needs you, a result is done)."""
    view = messages.view_of(env)
    if view:
        return view["dot"]
    return SEVERITY_DOT.get(env["severity"]) or KIND_DOT.get(env["kind"], INFO_DOT)


def is_silent(env: dict) -> bool:
    """No notification sound for done/FYI messages unless the producer says otherwise."""
    return env.get("silent", status_dot(env) in SILENT_DOTS)


def _is_problem(env: dict) -> bool:
    return env["kind"] in ("failure", "blocker") or env["severity"] in SEVERITY_DOT


_BULLET = re.compile(r"^[•·▪▫◦‣∙*+-]\s+")      # a list marker only counts when followed by whitespace ("-5%" keeps its sign)
_EMOJI_JOINERS = "\ufe0f\u200d"


def _split_marker(text: str) -> tuple[str, str]:
    """(status emoji, rest): the emoji prefix after an optional bullet, and the casefolded remaining text."""
    text = _BULLET.sub("", " ".join(text.split()))
    end = 0
    while end < len(text) and (unicodedata.category(text[end]) == "So" or text[end] in _EMOJI_JOINERS):
        end += 1
    return text[:end], text[end:].strip().casefold()


def _same_line(a: tuple[str, str], b: tuple[str, str]) -> bool:
    """Same text; a status emoji on only one side is decoration, but two different emoji are different lines."""
    return a[1] == b[1] and (a[0] == b[0] or not a[0] or not b[0])


def fresh_lines(lines: list[str], seen: list[str]) -> list[str]:
    """`lines` minus any whose text equals one in `seen` (title, insight) or an earlier kept line. Blank lines pass."""
    known = [k for k in map(_split_marker, seen) if k[1]]
    kept = []
    for line in lines:
        key = _split_marker(line)
        if key[1] and any(_same_line(key, k) for k in known):
            continue
        known.append(key)
        kept.append(line)
    return kept


def _details(env: dict) -> str:
    e = html.escape
    lines = []
    known = [env["title"], env.get("insight", "")]
    for sec in env.get("sections", []):
        mine = fresh_lines(sec["lines"], known)
        known += mine
        if not mine:
            continue
        lines.append(f"<b>{safe(sec['heading'])}</b>")
        lines += [f"• {safe(line)}" for line in mine]
        lines.append("")
    body = fresh_lines(env.get("body", "").splitlines(), known)
    if body:
        lines.append(safe("\n".join(body)))
    ev = env.get("evidence") or {}
    if ev.get("ref") and _is_problem(env):            # an id helps debug a failure; elsewhere it is noise
        lines.append(f"ref: <code>{e(ev['ref'])}</code>")
    if ev.get("log_path"):
        lines.append(f"log: <code>{e(ev['log_path'])}</code>")
    return "\n".join(lines).strip()


def source_label(source: str) -> str:
    return DISPLAY_NAME.get(source) or source.capitalize()


def buttons_on(buttons: "bool | frozenset[str] | None") -> bool:
    """`buttons` is False/None (inbound off), True (every namespace), or the set of sink namespaces ('*' = all)."""
    return isinstance(buttons, frozenset) or bool(buttons)


def namespace_allowed(buttons: "bool | frozenset[str] | None", namespace: str) -> bool:
    if isinstance(buttons, frozenset):
        return "*" in buttons or namespace in buttons
    return bool(buttons)


def _rows(buttons: list[dict]) -> list[list[dict]]:
    return [buttons[i:i + BUTTONS_PER_ROW] for i in range(0, len(buttons), BUTTONS_PER_ROW)]


def _closers(html_text: str) -> str:
    """Closing tags for whatever is still open at the end of `html_text`."""
    open_tags: list[str] = []
    for m in _OPEN_OR_CLOSE.finditer(html_text):
        if not m.group(1):
            open_tags.append(m.group(2))
        elif m.group(2) in open_tags:
            open_tags.remove(m.group(2))
    return "".join(f"</{t}>" for t in reversed(open_tags))


def truncate_html(text: str, limit: int) -> str:
    """Cut to `limit` characters without splitting a tag or an entity, then close what is open."""
    if len(text) <= limit:
        return text
    cut_at = limit - len(ELLIPSIS)
    for _ in range(2):                                  # the closers need room; pass two uses their real size
        head = text[:cut_at]
        if head.rfind("<") > head.rfind(">"):
            head = head[:head.rfind("<")]
        head = _PARTIAL_ENTITY.sub("", head)
        cut_at = limit - len(ELLIPSIS) - len(_closers(head))
    return head + ELLIPSIS + _closers(head)


def utf16_len(text: str) -> int:
    """Telegram counts message length in UTF-16 code units (an emoji is 2)."""
    return len(text.encode("utf-16-le")) // 2


def batch_item(env: dict, count: int, section: str) -> dict:
    """One envelope as a batch entry: its bullet, and its detail block (at most DETAIL_LINES lines + a link)."""
    e = html.escape
    suffix = f" ×{count}" if count > 1 else ""
    emoji = next(em for key, em, _ in BATCH_SECTIONS if key == section)
    view = messages.view_of(env)
    if view:                                                                  # a template: its own bullet and details
        title, bullet, insight, step = view["headline"], view["bullet"], view["insight"], view["next_step"]
        extra = [insight] + view["details"]
        ev = {"links": view["links"]}
    else:
        title = bullet = env["title"]
        insight, step = env.get("insight", ""), env.get("next_step", "")
        extra = [insight] + env.get("body", "").splitlines()
        extra += [line for sec in env.get("sections", []) for line in sec["lines"]]
        ev = env.get("evidence") or {}
    step_line = f"{NEXT_STEP_LABEL} {shorten(step, INSIGHT_MAX)}" if step else ""
    lines = [shorten(title, DETAIL_MAX - len(suffix)) + suffix]
    if step:                                                                  # it asks for something: say all of it
        lines += [shorten(insight, INSIGHT_MAX), step_line]
    else:
        lines += [shorten(t, DETAIL_MAX) for t in fresh_lines(extra, [title]) if t.strip()][:DETAIL_LINES - 1]
    link = (ev.get("links") or [None])[0]
    if link:
        tail = f'<a href="{e(link["url"], quote=True)}">{e(link["label"])}</a>'
    else:
        tail = f"log: <code>{e(ev['log_path'])}</code>" if ev.get("log_path") else ""
    return {"section": section, "count": count, "step": safe(step_line),
            "bullet": f"• {emoji} {safe(shorten(bullet, BULLET_MAX - len(suffix)) + suffix)}",
            "block": "\n".join([safe(t) for t in lines] + ([tail] if tail else []))}


def batch_html(items: list[dict], label: str, sections: tuple = BATCH_SECTIONS, counts: list[str] | None = None) -> str:
    """The batched message for a window. Over budget, section details are dropped first (last section first),
    then bullets from the end; the message then ends with "+N more in bell.jsonl". `counts` are lines under the head."""
    ordered = [i for key, _, _ in sections for i in items if i["section"] == key]
    head = f"{INFO_DOT} <b>{sum(i['count'] for i in ordered)} updates · {html.escape(label)}</b>"
    if counts:
        head += "\n" + "\n".join(html.escape(line) for line in counts)
    groups = []
    for key, emoji, name in sections:
        mine = [i for i in ordered if i["section"] == key]
        if mine:
            quote = f"<b>▸ {emoji} {name} ({sum(i['count'] for i in mine)})</b>\n" + "\n\n".join(i["block"] for i in mine)
            groups.append((key, len(mine), f"<blockquote expandable>{quote}</blockquote>"))

    def compose(n_bullets: int, n_groups: int) -> str:
        unseen = len(ordered) - n_bullets                                   # no bullet at all
        stripped = n_bullets - sum(n for _, n, _ in groups[:n_groups])       # a bullet, but its details are dropped
        kept = {key for key, _, _ in groups[:n_groups]}
        note = (f"+{unseen} more, details for {stripped} in bell.jsonl" if unseen
                else f"+{stripped} more in bell.jsonl" if stripped else "")
        bullets = [i["bullet"] + (f"\n{i['step']}" if i.get("step") and i["section"] not in kept else "") for i in ordered[:n_bullets]]
        parts = [head] + bullets + [q for _, _, q in groups[:n_groups]]
        return "\n".join(parts + ([note] if note else []))

    attempts = [(len(ordered), k) for k in range(len(groups), -1, -1)] + [(n, 0) for n in range(len(ordered) - 1, 0, -1)]
    for n_bullets, n_groups in attempts:
        text = compose(n_bullets, n_groups)
        if fits(text):
            return text
    return truncate_html(text, TELEGRAM_MAX_TEXT)


def telegram_text(env: dict) -> str:
    """The message HTML before Telegram's size limit is applied."""
    if PRIVATE_HTML in env:                                                   # a hub-made batch, already rendered
        return env[PRIVATE_HTML]
    e = html.escape
    hub_digest = env["kind"] == "digest" and env["source"] == HUB_SOURCE      # the hub's own digest needs no prefix
    prefix = "" if hub_digest else f"{e(source_label(env['source']))} · "
    view = messages.view_of(env)
    if view:
        parts = [f"{view['dot']} {prefix}<b>{safe(view['headline'])}</b>"]
        if view["insight"]:
            parts.append(f"<i>{safe(view['insight'])}</i>")
        if view["next_step"]:
            parts.append(f"<b>{NEXT_STEP_LABEL}</b> {safe(view['next_step'])}")
        details = fresh_lines(view["details"], [view["headline"], view["insight"]])
        if details:
            parts.append("<blockquote expandable>" + "\n".join(safe(line) for line in details) + "</blockquote>")
        return "\n".join(parts)
    parts = [f"{status_dot(env)} {prefix}<b>{safe(env['title'])}</b>"]
    if env.get("insight"):
        parts.append(f"<i>{safe(env['insight'])}</i>")
    if env.get("next_step"):
        parts.append(f"<b>{NEXT_STEP_LABEL}</b> {safe(env['next_step'])}")
    details = _details(env)
    if details:
        parts.append(f"<blockquote expandable>{details}</blockquote>")
    return "\n".join(parts)


def render_telegram(env: dict, *, buttons: "bool | frozenset[str] | None") -> dict:
    """The exact text + keyboard the owner sees (HTML parse mode, every field escaped)."""
    text = truncate_html(telegram_text(env), TELEGRAM_MAX_TEXT)
    view = messages.view_of(env)
    links = view["links"] if view else (env.get("evidence") or {}).get("links", [])
    rows = _rows([{"text": link["label"], "url": link["url"]} for link in links])
    if view:
        actions = [a for a in messages.actions_for(env) if namespace_allowed(buttons, a["namespace"])]
    else:
        actions = env.get("actions", []) if buttons_on(buttons) else []
    if actions:
        rows += _rows([{"text": a["label"], "callback_data": callback_data(a["namespace"], a["id"], env["id"])}
                       for a in actions])
    return {"text": text, "reply_markup": {"inline_keyboard": rows} if rows else None}


def render_plain(env: dict, *, buttons: "bool | frozenset[str] | None") -> str:
    """Terminal preview: what the owner sees collapsed, then what expanding reveals."""
    r = render_telegram(env, buttons=buttons)
    quotes = list(re.finditer(r"<blockquote expandable>(.*?)</blockquote>", r["text"], re.S))
    glance = r["text"][:quotes[0].start()] if quotes else r["text"]
    out = [html.unescape(_TAG.sub("", glance)).rstrip()]
    for quote in quotes:
        body = html.unescape(_TAG.sub("", quote.group(1)))
        out.append("  ▸ details (tap to expand):\n" + "\n".join(f"    | {l}" for l in body.splitlines()))
    if r["reply_markup"]:
        for row in r["reply_markup"]["inline_keyboard"]:
            out.append("  " + "  ".join(f"[ {b['text']}{' ↗' if 'url' in b else ''} ]" for b in row))
    return "\n".join(out)



def entity_count(text: str) -> int:
    """Telegram entities (b, i, a, code, blockquote) in a message's HTML."""
    return len(_ENTITY.findall(text))


def fits(text: str, limit: int = TELEGRAM_MAX_TEXT) -> bool:
    """Whether Telegram takes the message as it is: within `limit` UTF-16 units and the entity budget."""
    return utf16_len(text) <= limit and entity_count(text) <= ENTITY_BUDGET


# ---------------------------------------------------------------- the weekly summary (facts from telefi/summary.py)
# One silent message: a verdict line, Decide, Broken, Healthy, then folded Details. No line is ever cut with an
# ellipsis: a long line ends at its longest complete clause (top_line), stories of one area and subject fold into
# one counted line, and the full text of anything changed is in Details. Every visible line has its own length
# limit, so only Details is ever cut, in a fixed order (SUMMARY_CUTS) until the message fits.

PILOT_LABEL = "🧪 <b>Pilot</b> · new weekly summary"
DECIDE_LINES = 5
BROKEN_LINES = 3
DECIDE_LINE_MAX = 80
BROKEN_LINE_MAX = 120
MINUTES_PER_DECISION = 2
SUMMARY_CUTS = ("details_links", "also_open", "taken_off", "causes", "needs_you", "details")
DOT_RED, DOT_YELLOW, DOT_GREEN, DOT_EMPTY = "🔴", "🟡", "🟢", "⚪"
RED_FROM_BROKEN = 3             # areas broken before the verdict dot turns red
SEVERITY_ORDER = {"info": 0, "warn": 1, "error": 2, "critical": 3}
MORE_WHERE = "in Details or the hub log"      # Details may be cut to fit; every cut is written to the hub log
SENDER_CUTS = (ELLIPSIS, "...")               # where a sender cut its own text
TOP_BOUNDARIES = (". ", "; ", ": ", " — ", " (")   # a top-level line may end just before one; ", " is not one
TOP_TRIM = " ,;:-—–("
MIN_TOP = 12                    # a shorter clause says too little to stand for the whole text
SUBJECT_MIN, SUBJECT_MAX = 3, 40
CUT_BY_SENDER = " (cut by sender)"
DECIDE_SEE_DETAILS = "1 item, " + MORE_WHERE
BROKEN_SEE_DETAILS = "a fault, " + MORE_WHERE
LINK_HREF_MAX = 200             # characters of an href after escaping; a longer link is not linked, never shortened
_SUMMARY_TAG = re.compile(r"(?:^|(?<=: ))\[[^\[\]\n]{1,40}\] *")     # "[nightly-sweep] " leading a clause
_LINK = re.compile(r'https?://[^\s"<>\\\x00-\x1f\x7f]+')


def valid_link(url: object) -> bool:
    """An http(s) URL safe to put in an href: no space, quote, angle bracket or control character, short enough."""
    return isinstance(url, str) and bool(_LINK.fullmatch(url)) and len(html.escape(url, quote=True)) <= LINK_HREF_MAX


def _untagged(text: str) -> str:
    t = " ".join(text.split())
    return _SUMMARY_TAG.sub("", t).strip() or t           # a text that is only a tag keeps it


def _sender_cut(text: str) -> int:
    return min((i for i in (text.find(c) for c in SENDER_CUTS) if i >= 0), default=-1)


def top_line(text: str, budget: int) -> str | None:
    """The text as one complete top-level line of at most `budget` characters: whitespace collapsed, clause-leading
    tags dropped; when it does not fit, or its sender cut it, its longest clause (of at least MIN_TOP) that does.
    None when no clause fits. Never adds an ellipsis."""
    t = _untagged(text)
    cut = _sender_cut(t)
    if cut < 0 and len(t) <= budget:
        return t
    if cut >= 0:
        t = t[:cut].rstrip()
    ends = {t[:m.start()].rstrip(TOP_TRIM) for b in TOP_BOUNDARIES for m in re.finditer(re.escape(b), t)}
    return max((e for e in ends if MIN_TOP <= len(e) <= budget), key=len, default=None)


def subject(text: str) -> str | None:
    """What a text is about, for folding: the part before its first ': ', when 3 to 40 characters and not cut."""
    head, sep, _ = _untagged(text).partition(": ")
    return head if sep and SUBJECT_MIN <= len(head) <= SUBJECT_MAX and _sender_cut(head) < 0 else None


def details_text(text: str) -> str:
    """A text as Details show it: in full, tags kept; a sender's trailing cut reads (cut by sender)."""
    t = " ".join(text.split())
    for cut in SENDER_CUTS:
        if t.endswith(cut):
            return t[:-len(cut)].rstrip() + CUT_BY_SENDER
    return t


def _anchor(text_html: str, url: str) -> str:
    """Anchor already-escaped text; the href is escaped, never passed through safe (its word joiners break URLs)."""
    return f'<a href="{html.escape(url, quote=True)}">{text_html}</a>' if url else text_html


def _label(labels: dict, area: str) -> str:
    return labels.get(area) or source_label(area)


def _local_day(win: dict, end: str) -> str:
    """A window end as a local date like "Nov 23" (the facts carry the local time beside the UTC one)."""
    t = datetime.fromisoformat(win.get(f"{end}_local") or win[end])
    return f"{t:%b} {t.day}"


def _plural(n: int, one: str, many: str) -> str:
    return one if n == 1 else many


def _units(stories: list[dict]) -> list[list[dict]]:
    """Decide stories of one area and one subject fold into one unit; every other story is a unit of one."""
    units, by_subject = [], {}
    for s in stories:
        about = subject(s["line"])
        if about is None:
            units.append([s])
            continue
        if (s["source"], about) not in by_subject:
            by_subject[(s["source"], about)] = []
            units.append(by_subject[(s["source"], about)])
        by_subject[(s["source"], about)].append(s)
    return units


def _unit_line(unit: list[dict], labels: dict) -> tuple[str, list[dict], str, str]:
    if len(unit) > 1:
        return f"{subject(unit[0]['line'])} ×{len(unit)}", unit, "fold", ""
    s = unit[0]
    text = top_line(s["line"], DECIDE_LINE_MAX) or f"{_label(labels, s['source'])}: {DECIDE_SEE_DETAILS}"
    return text, unit, "single", s.get("link", "")


def _decide_lines(stories: list[dict], labels: dict) -> tuple[list[tuple[str, list[dict], str, str]], list[dict]]:
    """[(text, stories, kind, link)], also_open. kind: single, fold (one area and subject), group (an area's k
    pinned) or more (the counted rest)."""
    units = _units([s for s in stories if s["class"] == "decide"])
    pinned = sorted((u for u in units if any(s["pinned"] for s in u)), key=lambda u: min(s["since"] for s in u))
    plain = sorted((u for u in units if not any(s["pinned"] for s in u)), key=lambda u: max(s["last_at"] for s in u),
                   reverse=True)
    if len(pinned) <= DECIDE_LINES:
        lines = [_unit_line(u, labels) for u in pinned]
    else:
        areas: dict[str, list[list[dict]]] = {}
        for u in pinned:                                # already by since, so areas come by their earliest
            areas.setdefault(u[0]["source"], []).append(u)
        lines = []
        for area, mine in areas.items():
            carried = [s for u in mine for s in u]
            lines.append(_unit_line(mine[0], labels) if len(mine) == 1 else
                         (f"{_label(labels, area)}: {len(carried)} need you", carried, "group", ""))
        if len(lines) > DECIDE_LINES:
            rest = lines[DECIDE_LINES - 1:]
            carried = [s for _, mine, _, _ in rest for s in mine]
            lines = lines[:DECIDE_LINES - 1] + [(f"+{len(carried)} more need you, from {len(rest)} areas, {MORE_WHERE}",
                                                 carried, "more", "")]
    room = DECIDE_LINES - len(lines)
    lines += [_unit_line(u, labels) for u in plain[:room]]
    return lines, [s for u in plain[room:] for s in u]


def _broken_key(s: dict) -> tuple:
    return (-SEVERITY_ORDER.get(s["severity"], 0), -len(s["days"]), -s["count"], s["title"])


def _broken_areas(stories: list[dict]) -> dict[str, list[dict]]:
    """Area -> its broken stories, most severe first; areas ordered by their most severe story."""
    areas: dict[str, list[dict]] = {}
    for s in sorted((s for s in stories if s["class"] == "broken"), key=_broken_key):
        areas.setdefault(s["source"], []).append(s)
    return areas


def _broken_line(label: str, lead: dict) -> str:
    """The lead story's title as a complete clause, anchored to its link; the label and day count are never cut."""
    days = len(lead["days"])
    suffix = f" ({days} days)" if days > 1 else ""
    head = f"{label}: "
    title = lead["title"].rstrip()
    title = title[:-1] if title.endswith(".") and not title.endswith(SENDER_CUTS[1]) else title   # a full stop, not a cut
    effect = top_line(title, BROKEN_LINE_MAX - len(head) - len(suffix)) or BROKEN_SEE_DETAILS
    return safe(head) + _anchor(safe(effect), lead.get("link", "")) + safe(suffix)


# A Details line is a list of (text, link) segments, so it renders as HTML with or without its anchors, and as
# plain text for the hub log.
Segments = list[tuple[str, str]]


def _seg_html(line: Segments, links: bool) -> str:
    return "".join(_anchor(safe(t), link if links else "") for t, link in line)


def _seg_plain(line: Segments) -> str:
    return "".join(t for t, _ in line)


def _entries(head: str, entries: list[Segments], tail: str) -> Segments:
    out: Segments = [(head, "")]
    for n, e in enumerate(entries):
        out += ([("; ", "")] if n else []) + e
    return out + [(tail, "")]


def _cause(s: dict) -> Segments:
    rest = f" ({s['count']} reports)" if s["count"] > 1 else ""
    rest += f": {details_text(s['insight'])}" if s["insight"] and s["insight"] != s["title"] else ""
    return [(details_text(s["title"]), s.get("link", "")), (rest, "")]


def summary_html(facts: dict, labels: dict, *, pilot: bool = False, limit: int = TELEGRAM_MAX_TEXT) -> tuple[str, dict]:
    """The weekly summary message and its trace: which story ids each Decide line carries and its kind, which areas
    each Broken line carries, what went to Also open and Needs you, and which Details parts were cut to fit `limit`."""
    stories, win = facts["stories"], facts["window"]
    trace = {"decide": [], "decide_kind": [], "also_open": [], "broken": [], "needs_you": [], "cut": [], "details": []}
    top = [PILOT_LABEL] if pilot else []
    if not stories:
        top += [f"{DOT_EMPTY} <b>Nothing reported this week</b>",
                safe(f"No service sent anything since {_local_day(win, 'from')}. "
                     "Check that the hub and the scheduled jobs are running.")]
        return "\n".join(top), trace
    decide, also = _decide_lines(stories, labels)
    areas = _broken_areas(stories)
    broken = [(_broken_line(_label(labels, a), mine[0]), [a]) for a, mine in areas.items()]
    if len(broken) > BROKEN_LINES:
        rest = [a for _, carried in broken[BROKEN_LINES - 1:] for a in carried]
        broken = broken[:BROKEN_LINES - 1] + [(safe(f"+{len(rest)} more areas broken, {MORE_WHERE}"), rest)]
    health: dict[str, list[int]] = {}
    for s in stories:
        h = health.setdefault(s["source"], [0, 0])
        h[0] += s["healthy"]
        h[1] += s["healthy"] + s["broken"]
    healthy = " · ".join(f"{_label(labels, a)} {ok} of {n} fine"
                         for a, (ok, n) in sorted(health.items(), key=lambda kv: _split_marker(_label(labels, kv[0]))[1]) if ok)
    n_decide = sum(len(carried) for _, carried, _, _ in decide)
    head = ([f"{len(areas)} broken"] if areas else []) + \
           ([f"{n_decide} {_plural(n_decide, 'decision', 'decisions')}"] if n_decide else [])
    headline = " · ".join(head + (["rest healthy"] if healthy else [])) if head else "All healthy · nothing to decide"
    dot = DOT_RED if len(areas) >= RED_FROM_BROKEN else (
        DOT_YELLOW if areas or any(s["class"] == "decide" for s in stories) else DOT_GREEN)

    sections = []
    if decide:
        sections.append(f"🙋 <b>Decide</b> (about {MINUTES_PER_DECISION * n_decide} min)\n"
                        + "\n".join(f"{i}. {_anchor(safe(text), link)}" for i, (text, _, _, link) in enumerate(decide, 1)))
    if broken:
        sections.append("🔴 <b>Broken</b>\n" + "\n".join(line for line, _ in broken))
    if healthy:
        sections.append("🟢 <b>Healthy</b>\n" + safe(healthy))
    visible = "\n".join(top + [f"{dot} <b>{safe(headline)}</b>"]) + "\n\n" + "\n\n".join(sections)

    causes = [_entries(f"{_label(labels, a)}: ", [_cause(s) for s in mine], "") for a, mine in areas.items()]
    needs = [s for text, carried, kind, _ in decide
             if kind != "single" or text != " ".join(carried[0]["line"].split()) for s in carried]
    alerts = facts["counts"].get("alerts", 0)
    unreadable = facts["counts"].get("unreadable", 0)
    taken = [f"{details_text(h['title'])} ({h['how']})"       # a story still on Decide was not taken off
             for s in stories if s["class"] != "decide" for h in s["handled"]]
    fixed = ([f"{alerts} {_plural(alerts, 'alert went out on its own time.', 'alerts went out on their own time.')}"]
             if alerts else [])
    fixed += [f"{unreadable} {_plural(unreadable, 'report', 'reports')} could not be read."] if unreadable else []
    late = [f"Sent late: this covers {_local_day(win, 'from')} to {_local_day(win, 'to')}."] if win["late"] else []

    def entry(s: dict) -> Segments:
        return [(details_text(s["line"]), s.get("link", ""))]

    def details(n_also: int, with_taken: bool, n_causes: int, n_needs: int) -> list[Segments]:
        lines = causes[:n_causes]
        if needs:
            more = f"; +{len(needs) - n_needs} more" if n_needs < len(needs) else ""
            lines.append(_entries("Needs you: ", [entry(s) for s in needs[:n_needs]], more + "."))
        if also:
            more = [[(f"+{len(also) - n_also} more in the hub log", "")]] if n_also < len(also) else []
            lines.append(_entries("Also open: ", [entry(s) for s in also[:n_also]] + more, "."))
        lines += [[(t, "")] for t in fixed]
        if with_taken and taken:
            lines.append([("Taken off Decide: " + "; ".join(taken) + ".", "")])
        return lines + [[(t, "")] for t in late]

    def compose(lines: list[Segments] | None, links: bool) -> str:
        if lines is None:
            return visible + "\n\n<blockquote expandable><b>▸ Details are in the hub log</b></blockquote>"
        if not lines:
            return visible
        return (visible + "\n\n<blockquote expandable><b>▸ Details</b>\n"
                + "\n".join(_seg_html(line, links) for line in lines) + "</blockquote>")

    full = details(len(also), True, len(causes), len(needs))
    trace.update(decide=[[s["id"] for s in carried] for _, carried, _, _ in decide],
                 decide_kind=[kind for _, _, kind, _ in decide], also_open=[s["id"] for s in also],
                 broken=[carried for _, carried in broken], needs_you=[s["id"] for s in needs],
                 details=[_seg_plain(line) for line in full])
    linked = any(link for line in full for _, link in line)
    steps = ([("details_links", (len(also), True, len(causes), len(needs)))] if linked else []) \
        + [("also_open", (k, True, len(causes), len(needs))) for k in range(len(also) - 1, -1, -1)] \
        + [("taken_off", (0, False, len(causes), len(needs)))] \
        + [("causes", (0, False, k, len(needs))) for k in range(len(causes) - 1, -1, -1)] \
        + [("needs_you", (0, False, 0, k)) for k in range(len(needs) - 1, -1, -1)]
    text = compose(full, links=True)
    for name, args in steps:
        if fits(text, limit):
            break
        if name not in trace["cut"]:
            trace["cut"].append(name)
        text = compose(details(*args), links=False)
    if not fits(text, limit):
        trace["cut"].append("details")
        text = compose(None, links=False)
    return text, trace
