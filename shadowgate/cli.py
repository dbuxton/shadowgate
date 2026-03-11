"""
shadowgate CLI

Usage:
  shadowgate init                             Set up the database
  shadowgate deploy current <model> <url> <key_env>   Configure current slot
  shadowgate deploy shadow <model> <url> <key_env>    Configure shadow slot
  shadowgate status                           Show current config + live stats
  shadowgate promote                          Promote shadow → current
  shadowgate rollback                         Deactivate shadow slot
  shadowgate activate shadow                  Re-activate shadow slot
  shadowgate requests [--limit N]             Recent requests
  shadowgate divergences [--limit N]          Recent divergences
  shadowgate serve [--port N] [--host H]      Start proxy + dashboard
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

from . import db


def _fmt_time(ts: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def _color(text: str, code: str) -> str:
    if not sys.stdout.isatty():
        return text
    codes = {"green": "32", "red": "31", "yellow": "33", "cyan": "36",
             "bold": "1", "muted": "90"}
    return f"\033[{codes.get(code,'0')}m{text}\033[0m"


def cmd_init(args):
    db.init_db()
    print(_color("✓ Database initialised", "green"))


def cmd_deploy(args):
    db.init_db()
    db.upsert_slot(
        name=args.slot,
        model=args.model,
        base_url=args.base_url,
        api_key_env=args.key_env,
        system_prompt=getattr(args, "system_prompt", None),
    )
    print(_color(f"✓ Slot '{args.slot}' configured: {args.model} → {args.base_url}", "green"))


def cmd_status(args):
    db.init_db()
    slots = db.get_all_slots()
    stats = db.get_stats()

    print(_color("━━ shadowgate status ━━━━━━━━━━━━━━━━━━━━━━━━━", "bold"))
    print()

    for s in slots:
        active_label = _color("ACTIVE", "green") if s["active"] else _color("OFF", "red")
        name_label = _color(s["name"].upper(), "cyan")
        print(f"  {name_label:<20} {active_label}")
        print(f"  {'Model':<20} {s['model']}")
        print(f"  {'Base URL':<20} {s['base_url']}")
        print(f"  {'Key env':<20} {s['api_key_env']}")
        if s.get("system_prompt"):
            preview = s["system_prompt"][:60] + ("..." if len(s["system_prompt"]) > 60 else "")
            print(f"  {'Prompt override':<20} {_color(preview, 'muted')}")
        print()

    print(_color("━━ traffic (last 60 min) ━━━━━━━━━━━━━━━━━━━━━", "bold"))
    print(f"  Total requests:    {stats['total_requests']}")
    print(f"  Shadowed:          {stats['shadowed_requests']}")
    print(f"  Diverged:          {stats['diverged_requests']}")
    if stats["confidence_pct"] is not None:
        conf = stats["confidence_pct"]
        col = "green" if conf >= 85 else "yellow" if conf >= 65 else "red"
        print(f"  Confidence:        {_color(f'{conf:.1f}%', col)}")
    else:
        print(f"  Confidence:        {_color('no shadow traffic', 'muted')}")
    print(f"  Error rate:        {stats['cur_error_rate_pct']:.1f}%")
    print()


def cmd_promote(args):
    db.init_db()
    try:
        db.promote_shadow_to_current()
        print(_color("✓ Shadow slot promoted to current", "green"))
    except ValueError as exc:
        print(_color(f"✗ {exc}", "red"))
        sys.exit(1)


def cmd_rollback(args):
    db.init_db()
    db.activate_slot("shadow", False)
    print(_color("✓ Shadow slot deactivated", "yellow"))


def cmd_activate(args):
    db.init_db()
    db.activate_slot(args.slot, True)
    print(_color(f"✓ Slot '{args.slot}' activated", "green"))


def cmd_requests(args):
    db.init_db()
    limit = getattr(args, "limit", 20)
    reqs = db.get_recent_requests(limit)
    if not reqs:
        print(_color("No requests recorded yet.", "muted"))
        return

    print(_color(f"{'Time':<20} {'Model':<20} {'Status':>6} {'Lat':>6} {'Shadow':<20} {'Sim':>6} {'Div':>5}", "bold"))
    print("─" * 90)
    for r in reqs:
        t = _fmt_time(r["ts"])
        sim = f"{r['similarity']:.2f}" if r["similarity"] is not None else "—"
        div = _color("YES", "red") if r["diverged"] else ("—" if not r["shd_model"] else _color("no", "green"))
        status_col = "green" if (r["cur_status"] or 0) < 400 else "red"
        print(
            f"{t:<20} {(r['cur_model'] or '—'):<20} "
            f"{_color(str(r['cur_status'] or '—'), status_col):>6} "
            f"{str(r['cur_latency_ms'] or '—') + 'ms':>6} "
            f"{(r['shd_model'] or '—'):<20} {sim:>6} {div:>5}"
        )


def cmd_divergences(args):
    db.init_db()
    limit = getattr(args, "limit", 10)
    divs = db.get_recent_divergences(limit)
    if not divs:
        print(_color("✓ No divergences. Shadow is behaving equivalently.", "green"))
        return

    for d in divs:
        print(_color(f"\n[{_fmt_time(d['ts'])}] similarity={d['similarity']:.3f}", "yellow"))
        print(_color("  CURRENT: ", "cyan") + (d["cur_response"] or "")[:300])
        print(_color("  SHADOW:  ", "muted") + (d["shd_response"] or "")[:300])


def cmd_serve(args):
    db.init_db()
    host = getattr(args, "host", "0.0.0.0")
    proxy_port = getattr(args, "proxy_port", 8080)
    dash_port = getattr(args, "dash_port", 8081)

    import threading
    import uvicorn

    from .proxy import app as proxy_app
    from .dashboard import dashboard_app

    def run_proxy():
        uvicorn.run(proxy_app, host=host, port=proxy_port, log_level="warning")

    def run_dash():
        uvicorn.run(dashboard_app, host=host, port=dash_port, log_level="warning")

    print(_color(f"⚔️  shadowgate starting", "cyan"))
    print(f"   Proxy:     http://{host}:{proxy_port}/proxy/")
    print(f"   Dashboard: http://{host}:{dash_port}/")
    print(f"   DB:        {db.DB_PATH.resolve()}")
    print()

    t = threading.Thread(target=run_dash, daemon=True)
    t.start()

    run_proxy()  # runs in main thread


def main():
    parser = argparse.ArgumentParser(
        prog="shadowgate",
        description="Canary testing proxy for AI agent upgrades",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="Initialise the database")

    dp = sub.add_parser("deploy", help="Configure a deployment slot")
    dp.add_argument("slot", choices=["current", "shadow"])
    dp.add_argument("model", help="Model name (e.g. gpt-4o, claude-3-5-sonnet-20241022)")
    dp.add_argument("base_url", help="Base URL (e.g. https://api.openai.com/v1)")
    dp.add_argument("key_env", help="Env var name holding the API key")
    dp.add_argument("--system-prompt", dest="system_prompt", default=None,
                    help="Optional system prompt override for this slot")

    sub.add_parser("status", help="Show configuration and live stats")
    sub.add_parser("promote", help="Promote shadow slot to current")
    sub.add_parser("rollback", help="Deactivate the shadow slot")

    act = sub.add_parser("activate", help="Activate a slot")
    act.add_argument("slot", choices=["current", "shadow"])

    reqp = sub.add_parser("requests", help="Show recent requests")
    reqp.add_argument("--limit", type=int, default=20)

    divp = sub.add_parser("divergences", help="Show recent divergences")
    divp.add_argument("--limit", type=int, default=10)

    sp = sub.add_parser("serve", help="Start proxy + dashboard servers")
    sp.add_argument("--host", default="0.0.0.0")
    sp.add_argument("--proxy-port", type=int, default=8080)
    sp.add_argument("--dash-port", type=int, default=8081)

    args = parser.parse_args()

    cmds = {
        "init": cmd_init,
        "deploy": cmd_deploy,
        "status": cmd_status,
        "promote": cmd_promote,
        "rollback": cmd_rollback,
        "activate": cmd_activate,
        "requests": cmd_requests,
        "divergences": cmd_divergences,
        "serve": cmd_serve,
    }
    cmds[args.cmd](args)


if __name__ == "__main__":
    main()
