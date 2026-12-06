"""TeleFi CLI.

    python -m telefi drain                 deliver everything in the spool once (the scheduled task)
    python -m telefi serve [--interval 30] drain forever; also long-polls Telegram if inbound.enabled
    python -m telefi preview [type ...]    print each sample exactly as the owner would see it (no send)
    python -m telefi samples [--send]      route the samples; mock unless --send (then really delivers)
    python -m telefi digest --preview|--send  show / send the held batch (delivery=batch envelopes) now
    python -m telefi simulate <scenario.json>  run a day on a fake clock and print what was sent and when
    python -m telefi validate <file.json>  check an envelope or inbound event against its schema
    python -m telefi schema <name>         print a published schema (envelope.v1 | inbound.v1 | hub_config.v1)
    python -m telefi waiting list|open|close   what is stopped until the owner acts (telefi/waiting.py)
    python -m telefi summary preview [--week 2026-W49]   the weekly summary as it would be sent (no send)
    python -m telefi summary pilot --week 2026-W49 [--send]   print its HTML; --send sends it as a labelled pilot
                                           (exit 0 sent, 1 failed, 3 mock mode: nothing reached Telegram)
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
import traceback
from pathlib import Path

from telefi import core, digest, hub, inbound, schema, simulate, summary, waiting, watch, wording
from telefi.render import render_plain, summary_html
from telefi.samples import samples

SERVE_RETRY_S = 5
SERVE_RETRY_MAX_S = 300
POLL_TRANSIENT_LIMIT = 5      # consecutive failed rounds before a transient poll error is escalated
PRUNE_EVERY_S = 3600
MOCK_MODE = "mock"
EXIT_MOCK = 3                 # a mock-mode pilot: nothing reached Telegram, so a caller reading only the code cannot report it sent


def _preview(names: list[str], buttons: bool) -> int:
    for name, env in samples().items():
        if names and name not in names:
            continue
        print(f"===== {name}  (routes to: {', '.join(core.route(env, core.DEFAULT_CONFIG)) or 'nothing'})")
        print(render_plain(env, buttons=buttons))
        print()
    return 0


def _samples(send: bool) -> int:
    cfg = core.load_config()
    if not send:
        cfg = {**cfg, "mode": "mock"}
    cfg = {**cfg, "digest": {**cfg.get("digest", {}), "quiet": []}}   # samples are asked for now, and their spool is temporary
    with tempfile.TemporaryDirectory() as tmp:
        spool = Path(tmp) / "spool"
        for env in samples().values():
            core.publish(env, spool=spool)
        for rec in core.drain(cfg, spool=spool):
            env = rec["envelope"]
            res = ", ".join(f"{d['channel']}={'ok' if d['ok'] else 'FAILED ' + str(d['error'])}" for d in rec["deliveries"])
            print(f"{env['source']}.{env['kind']} [{env['severity']}] -> {res or 'no route'}")
        held = len(list((spool / "digest").glob("*.json")))
        if held:
            print(f"{held} held for a batch, so not sent: this spool is temporary")
    print("mode:", "LIVE (really sent)" if send else "mock (nothing sent)")
    return 0


def _digest(send: bool) -> int:
    cfg = core.load_config()
    if send:
        rec = digest.send(cfg)
        if rec is None:
            print("[hub] nothing collected for the digest")
        elif not rec["deliveries"]:
            print(f"[hub] {rec['error']}")
        else:
            print(f"[hub] digest of {len(rec['digest_items'])} items: " + ", ".join(
                f"{d['channel']}={'ok' if d['ok'] else 'FAILED ' + str(d['error'])}" for d in rec["deliveries"]))
        return 1 if rec and not rec["sent"] else 0
    env = digest.preview(cfg, core.spool_root(cfg))
    print("nothing collected for the digest" if env is None else render_plain(env, buttons=False))
    return 0


def _serve(interval: float) -> int:
    """Drain + long-poll forever. A failing round is logged to ~/.telefi/hub.log and retried; it
    never ends the process (the scheduled task would only restart it 5 minutes later)."""
    cfg = core.load_config()
    log = core.HOME / "hub.log"
    core.append_jsonl(log, {"at": core.now_iso(), "event": "serve started", "inbound": cfg.get("inbound", {}).get("enabled")})
    if cfg.get("inbound", {}).get("enabled"):
        menu = inbound.register_menu(cfg)
        core.append_jsonl(log, {"at": core.now_iso(), "event": "command menu", "ok": menu["ok"], "error": menu.get("error")})
    digest.recover(core.spool_root(cfg))
    failures, pruned_at = 0, 0.0
    while True:
        try:
            hub.serve_round(cfg, log=log)
            if time.monotonic() - pruned_at > PRUNE_EVERY_S:
                core.prune_done(core.spool_root(cfg))
                pruned_at = time.monotonic()
            if cfg.get("inbound", {}).get("enabled"):
                inbound.poll_once(cfg, timeout_s=int(interval))
            else:
                time.sleep(interval)
            failures = 0
        except Exception:
            failures += 1
            wait = min(SERVE_RETRY_S * 2 ** (failures - 1), SERVE_RETRY_MAX_S)   # an outage never spins
            ex = sys.exc_info()[1]
            try:
                watch.poll_failed(core.spool_root(cfg), streak=failures, transient=isinstance(ex, inbound.PollTransientError),
                                  error=f"{type(ex).__name__}: {ex}")
            except Exception:    # best-effort: reporting a failure must never end the serve loop
                core.append_jsonl(log, {"at": core.now_iso(), "event": "self-watch failed", "error": traceback.format_exc()[-1000:]})
            if isinstance(ex, inbound.PollTransientError) and failures < POLL_TRANSIENT_LIMIT:
                core.append_jsonl(log, {"at": core.now_iso(), "event": "poll transient", "error_class": ex.error_class,
                                        "streak": failures, "retry_in_s": wait})
            else:
                core.append_jsonl(log, {"at": core.now_iso(), "event": "round failed", "retry_in_s": wait,
                                        "streak": failures, "error": traceback.format_exc()[-2000:]})
            time.sleep(wait)


def _waiting(a) -> int:
    root = core.spool_root(core.load_config())
    if a.action == "open":
        try:
            item = waiting.open_item(root, key=a.key or f"{a.source}:{a.title}", source=a.source, title=a.title,
                                     action=a.do, link=a.link, since=a.since)
        except ValueError as ex:
            print(ex)
            return 1
        print(f"waiting since {item['opened_at']}: {item['key']}")
        return 0
    if a.action == "close":
        item = waiting.close_item(root, a.key, reason=a.reason)
        print(f"closed: {a.key}" if item else f"nothing open with key {a.key}")
        return 0 if item else 1
    print(json.dumps(waiting.listing(root), indent=2) if a.json else waiting.render(root))
    return 0


def _summary(a) -> int:
    """Build the weekly summary for a week from the real records. Nothing is claimed and no window is marked."""
    cfg = core.load_config()
    root = core.spool_root(cfg)
    now = core.clock()
    try:
        key, to = digest.summary_window(cfg, root, a.week, now)
    except ValueError as ex:
        print(ex)
        return 2
    pilot = a.action == "pilot"
    facts = summary.build_facts(cfg, root, key=key, to=to)
    html_text, trace = summary_html(facts, digest.summary_labels(cfg), pilot=pilot)
    made = {"env": summary.envelope(html_text, facts["window"]["week"], pilot=pilot),
            "window": {k: facts["window"][k] for k in ("key", "week", "from", "to", "late")}}
    if not pilot:
        print(render_plain(made["env"], buttons=False))
        return 0
    print(html_text)
    if not a.send:
        return 0
    digest.log_cut(root, key, trace)
    rec = digest.send_pilot(cfg, made, root, core.local_now(cfg, now))
    if cfg["mode"] == MOCK_MODE and rec["deliveries"]:     # mock adapters only record: say so, never "ok"
        print("[hub] pilot: MOCK MODE, nothing was sent to Telegram")
        print("[hub] pilot: " + ", ".join(f"{d['channel']}=mock" for d in rec["deliveries"]))
        return EXIT_MOCK
    print("[hub] pilot: " + (", ".join(f"{d['channel']}={'ok' if d['ok'] else 'FAILED ' + str(d['error'])}"
                                       for d in rec["deliveries"]) or "no Telegram channel"))
    return 0 if rec["sent"] else 1


def main(argv=None) -> int:
    if sys.stdout is not None:                    # None under pythonw.exe (no console)
        sys.stdout.reconfigure(encoding="utf-8")   # Windows consoles default to cp1252
    ap = argparse.ArgumentParser(prog="python -m telefi")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("drain")
    s = sub.add_parser("serve")
    s.add_argument("--interval", type=float, default=30.0)
    p = sub.add_parser("preview")
    p.add_argument("types", nargs="*")
    p.add_argument("--no-buttons", action="store_true", help="hide action buttons (as sent while inbound is disabled)")
    sm = sub.add_parser("samples")
    sm.add_argument("--send", action="store_true")
    d = sub.add_parser("digest")
    dg = d.add_mutually_exclusive_group(required=True)
    dg.add_argument("--preview", action="store_true", help="print the digest as it would be sent; send nothing")
    dg.add_argument("--send", action="store_true", help="send the batch now; it counts as the current window")
    sim = sub.add_parser("simulate")
    sim.add_argument("scenario")
    v = sub.add_parser("validate")
    v.add_argument("file")
    w = sub.add_parser("check-wording")
    w.add_argument("--since", default=None)
    w.add_argument("--outbox", type=Path, default=None)
    w.add_argument("--stdin", action="store_true")
    sc = sub.add_parser("schema")
    sc.add_argument("name", choices=schema.SCHEMAS)
    wt = sub.add_parser("waiting").add_subparsers(dest="action", required=True)
    wt.add_parser("list").add_argument("--json", action="store_true", help="print the telefi.waiting.v1 contract")
    wo = wt.add_parser("open")
    wo.add_argument("--source", required=True)
    wo.add_argument("--title", required=True)
    wo.add_argument("--action", dest="do", default="", help="the one thing the owner should do")
    wo.add_argument("--link", default="")
    wo.add_argument("--key", default="", help="default: source:title")
    wo.add_argument("--since", default="", help="ISO time it started waiting; default: now")
    wc = wt.add_parser("close")
    wc.add_argument("key")
    wc.add_argument("--reason", default="closed by hand")
    sy = sub.add_parser("summary").add_subparsers(dest="action", required=True)
    sy.add_parser("preview").add_argument("--week", default=None, help="ISO week like 2026-W49; default: the next window")
    sp = sy.add_parser("pilot")
    sp.add_argument("--week", required=True, help="ISO week like 2026-W49")
    sp.add_argument("--send", action="store_true", help="send it, silent and labelled as a pilot")
    a = ap.parse_args(argv)

    if a.cmd == "drain":
        recs = core.drain(core.load_config())
        failed = [r for r in recs if r.get("rejected") or any(not d["ok"] for d in r["deliveries"])]
        print(f"[hub] delivered {len(recs) - len(failed)}/{len(recs)}", flush=True)
        return 1 if failed else 0
    if a.cmd == "serve":
        return _serve(a.interval)
    if a.cmd == "preview":
        return _preview(a.types, buttons=not a.no_buttons)
    if a.cmd == "samples":
        return _samples(a.send)
    if a.cmd == "digest":
        return _digest(a.send)
    if a.cmd == "simulate":
        return simulate.simulate(a.scenario)
    if a.cmd == "validate":
        obj = json.loads(Path(a.file).read_text(encoding="utf-8"))
        name = "inbound.v1" if str(obj.get("schema", "")).endswith(".inbound.v1") else "envelope.v1"
        bad = schema.validate(obj, name)
        print("\n".join(bad) or f"valid {name}")
        return 1 if bad else 0
    if a.cmd == "check-wording":
        return wording.check_stdin(sys.stdin.read()) if a.stdin else wording.check_outbox(a.outbox, a.since)
    if a.cmd == "waiting":
        return _waiting(a)
    if a.cmd == "summary":
        return _summary(a)
    if a.cmd == "schema":
        print(json.dumps(schema.load(a.name), indent=2))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
