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


def cmd_suite_create(args):
    db.init_db()
    existing = db.get_suite_by_name(args.name)
    if existing:
        print(_color(f"✗ Suite '{args.name}' already exists", "red"))
        sys.exit(1)
    suite_id = db.create_suite(args.name, getattr(args, "description", None))
    print(_color(f"✓ Suite '{args.name}' created (id={suite_id})", "green"))


def cmd_suite_add(args):
    db.init_db()
    try:
        messages = json.loads(args.messages)
    except json.JSONDecodeError as e:
        print(_color(f"✗ Invalid --messages JSON: {e}", "red"))
        sys.exit(1)
    if not isinstance(messages, list):
        print(_color("✗ --messages must be a JSON array", "red"))
        sys.exit(1)

    assertions = []
    for mc in (getattr(args, "must_contain", None) or []):
        assertions.append({"type": "must_contain", "value": mc})
    for mnc in (getattr(args, "must_not_contain", None) or []):
        assertions.append({"type": "must_not_contain", "value": mnc})
    for mut in (getattr(args, "must_use_tool", None) or []):
        assertions.append({"type": "must_use_tool", "value": mut})
    for mnut in (getattr(args, "must_not_use_tool", None) or []):
        assertions.append({"type": "must_not_use_tool", "value": mnut})
    if getattr(args, "similarity_above", None) is not None:
        assertions.append({"type": "similarity_above", "value": args.similarity_above})

    try:
        case_id = db.add_test_case(args.suite, args.case_name, messages, assertions)
        print(_color(f"✓ Case '{args.case_name}' added to suite '{args.suite}' (id={case_id})", "green"))
        if assertions:
            print(f"  Assertions: {len(assertions)}")
            for a in assertions:
                print(f"    • {a['type']}: {a['value']}")
    except ValueError as e:
        print(_color(f"✗ {e}", "red"))
        sys.exit(1)


def cmd_suite_list(args):
    db.init_db()
    suites = db.list_suites()
    if not suites:
        print(_color("No test suites yet. Create one: shadowgate suite create <name>", "muted"))
        return

    print(_color(f"{'Suite':<25} {'Cases':>5} {'Last Run':>20} {'Status':>10}", "bold"))
    print("─" * 65)
    for s in suites:
        last_ts = _fmt_time(s["last_run_ts"]) if s.get("last_run_ts") else "never"
        status = s.get("last_status") or "—"
        if status == "passed":
            status_fmt = _color("passed", "green")
        elif status == "failed":
            status_fmt = _color("failed", "red")
        else:
            status_fmt = _color(status, "muted")
        print(f"  {s['name']:<23} {s['case_count']:>5} {last_ts:>20} {status_fmt:>10}")


def cmd_suite_run(args):
    db.init_db()
    from .suites import run_suite

    dry_run = getattr(args, "dry_run", False)
    if dry_run:
        print(_color(f"⚡ Dry-run mode — no API calls will be made", "yellow"))

    print(_color(f"▶ Running suite '{args.suite}'...", "cyan"))
    try:
        result = run_suite(args.suite, timeout=getattr(args, "timeout", 30), dry_run=dry_run)
    except ValueError as e:
        print(_color(f"✗ {e}", "red"))
        sys.exit(1)

    total = result["total"]
    passed = result["passed"]
    failed = result["failed"]

    print()
    print(_color(f"{'━' * 55}", "bold"))
    passed_col = "green" if failed == 0 else "red"
    print(f"  {_color(result['suite'], 'bold')}  {_color(f'{passed}/{total} passed', passed_col)}")
    if result.get("similarity_avg") is not None:
        sim_col = "green" if result["similarity_avg"] >= 0.85 else "yellow"
        sim_fmt = "{:.3f}".format(result['similarity_avg'])
        print(f"  Shadow similarity avg: {_color(sim_fmt, sim_col)}")
    print(f"  Run ID: {result['run_id']}")
    print(_color(f"{'━' * 55}", "bold"))
    print()

    for r in result["results"]:
        icon = _color("✓", "green") if r["passed"] else _color("✗", "red")
        name = r["case_name"]
        sim_str = f"  sim={r['similarity']:.3f}" if r.get("similarity") is not None else ""
        print(f"  {icon} {name}{sim_str}")
        if r.get("error"):
            print(f"      {_color('ERROR: ' + r['error'], 'red')}")
        for f_msg in r.get("assertions_failed", []):
            print(f"      {_color('FAIL: ' + f_msg, 'red')}")
        if r["passed"] and not r.get("assertions_failed"):
            preview = r.get("cur_response_preview", "")[:80]
            if preview:
                print(f"      {_color(preview, 'muted')}")

    print()
    final_status = _color("✓ PASSED", "green") if result["status"] == "passed" else _color("✗ FAILED", "red")
    print(f"  Result: {final_status}")
    print()

    if result["status"] == "failed":
        sys.exit(1)


def cmd_suite_report(args):
    db.init_db()
    suite = db.get_suite_by_name(args.suite)
    if not suite:
        print(_color(f"✗ Suite '{args.suite}' not found", "red"))
        sys.exit(1)

    if getattr(args, "run_id", None):
        run_id = args.run_id
    else:
        runs = db.get_suite_runs(args.suite, limit=1)
        if not runs:
            print(_color(f"No runs for suite '{args.suite}' yet.", "muted"))
            return
        run_id = runs[0]["id"]

    results = db.get_run_results(run_id)
    if not results:
        print(_color(f"No results for run {run_id}.", "muted"))
        return

    runs = db.get_suite_runs(args.suite, limit=20)
    run_meta = next((r for r in runs if r["id"] == run_id), None)

    print(_color(f"━━ Suite: {args.suite}  Run #{run_id} ━━━━━━━━━━━━━━━━━━━", "bold"))
    if run_meta:
        print(f"  Time:      {_fmt_time(run_meta['ts'])}")
        print(f"  Model:     {run_meta.get('cur_model', '—')}")
        if run_meta.get("shd_model"):
            print(f"  Shadow:    {run_meta['shd_model']}")
        total_col = "green" if run_meta["failed"] == 0 else "red"
        pass_fmt = "{}/{}  passed".format(run_meta['passed'], run_meta['total'])
        print(f"  Result:    {_color(pass_fmt, total_col)}")
        if run_meta.get("similarity_avg") is not None:
            print(f"  Sim avg:   {run_meta['similarity_avg']:.3f}")
    print()

    for r in results:
        icon = _color("✓", "green") if r["passed"] else _color("✗", "red")
        sim_str = f"  sim={r['similarity']:.3f}" if r.get("similarity") is not None else ""
        print(f"  {icon} {r['case_name']}{sim_str}")
        if r.get("error"):
            print(f"      {_color('ERROR: ' + r['error'], 'red')}")
        for fmsg in json.loads(r.get("assertions_failed_json") or "[]"):
            print(f"      {_color('FAIL: ' + fmsg, 'red')}")
        for pmsg in json.loads(r.get("assertions_passed_json") or "[]"):
            print(f"      {_color('pass: ' + pmsg, 'muted')}")
        if r.get("cur_response"):
            preview = r["cur_response"][:150].replace("\n", " ")
            print(f"      {_color(preview, 'muted')}")
        print()


def cmd_suite_delete(args):
    db.init_db()
    found = db.delete_suite(args.suite)
    if found:
        print(_color(f"✓ Suite '{args.suite}' deleted", "green"))
    else:
        print(_color(f"✗ Suite '{args.suite}' not found", "red"))
        sys.exit(1)


def cmd_suite_cases(args):
    """List cases in a suite."""
    db.init_db()
    suite = db.get_suite_by_name(args.suite)
    if not suite:
        print(_color(f"✗ Suite '{args.suite}' not found", "red"))
        sys.exit(1)
    cases = db.get_suite_cases(suite["id"])
    if not cases:
        print(_color(f"No cases in '{args.suite}' yet.", "muted"))
        return
    print(_color(f"Suite: {args.suite}  ({len(cases)} cases)", "bold"))
    for c in cases:
        assertions = json.loads(c.get("assertions_json") or "[]")
        msg_count = len(json.loads(c["messages_json"]))
        print(f"  • {c['name']}  ({msg_count} msgs, {len(assertions)} assertions)")


def cmd_suite_export(args):
    db.init_db()
    data = db.export_suite(args.suite)
    if not data:
        print(_color(f"✗ Suite '{args.suite}' not found", "red"))
        sys.exit(1)
    output = json.dumps(data, indent=2)
    if getattr(args, "output", None):
        Path(args.output).write_text(output)
        print(_color(f"✓ Exported to {args.output}", "green"))
    else:
        print(output)


def cmd_suite_import(args):
    db.init_db()
    try:
        data = json.loads(Path(args.file).read_text())
    except Exception as e:
        print(_color(f"✗ Could not read file: {e}", "red"))
        sys.exit(1)
    name, count = db.import_suite(data, overwrite=getattr(args, "overwrite", False))
    print(_color(f"✓ Imported suite '{name}' with {count} cases", "green"))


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

    # ── suite subcommands ────────────────────────────────────────────────────
    suite_p = sub.add_parser("suite", help="Manage and run synthetic test suites")
    suite_sub = suite_p.add_subparsers(dest="suite_cmd", required=True)

    sc = suite_sub.add_parser("create", help="Create a new test suite")
    sc.add_argument("name", help="Suite name")
    sc.add_argument("--description", default=None)

    sa = suite_sub.add_parser("add", help="Add a test case to a suite")
    sa.add_argument("suite", help="Suite name")
    sa.add_argument("case_name", metavar="case-name", help="Test case name")
    sa.add_argument("--messages", required=True,
                    help='JSON array of messages, e.g. \'[{"role":"user","content":"Hi"}]\'')
    sa.add_argument("--must-contain", action="append", metavar="TEXT",
                    help="Response must contain this text (can repeat)")
    sa.add_argument("--must-not-contain", action="append", metavar="TEXT",
                    help="Response must NOT contain this text (can repeat)")
    sa.add_argument("--must-use-tool", action="append", metavar="TOOL",
                    help="Response must call this tool (can repeat)")
    sa.add_argument("--must-not-use-tool", action="append", metavar="TOOL",
                    help="Response must NOT call this tool (can repeat)")
    sa.add_argument("--similarity-above", type=float, default=None, metavar="FLOAT",
                    help="Shadow similarity must be >= this value (0.0-1.0)")

    sl = suite_sub.add_parser("list", help="List all test suites")

    srun = suite_sub.add_parser("run", help="Run all cases in a suite")
    srun.add_argument("suite", help="Suite name")
    srun.add_argument("--timeout", type=int, default=30, help="Per-case timeout (seconds)")
    srun.add_argument("--dry-run", action="store_true", help="Skip API calls, test flow only")

    srep = suite_sub.add_parser("report", help="Show detailed results for a suite run")
    srep.add_argument("suite", help="Suite name")
    srep.add_argument("--run-id", type=int, default=None, help="Run ID (default: latest)")

    sdel = suite_sub.add_parser("delete", help="Delete a suite and all its data")
    sdel.add_argument("suite", help="Suite name")

    scas = suite_sub.add_parser("cases", help="List cases in a suite")
    scas.add_argument("suite", help="Suite name")

    sexp = suite_sub.add_parser("export", help="Export a suite to JSON")
    sexp.add_argument("suite", help="Suite name")
    sexp.add_argument("--output", "-o", default=None, metavar="FILE",
                      help="Write to file (default: stdout)")

    simp = suite_sub.add_parser("import", help="Import a suite from JSON file")
    simp.add_argument("file", help="JSON file to import")
    simp.add_argument("--overwrite", action="store_true",
                      help="Delete existing suite with same name before importing")

    srm = suite_sub.add_parser("remove-case", help="Remove a test case from a suite")
    srm.add_argument("suite", help="Suite name")
    srm.add_argument("case_name", metavar="case-name", help="Case name to remove")

    args = parser.parse_args()

    # Route suite subcommands
    if args.cmd == "suite":
        suite_cmds = {
            "create":      cmd_suite_create,
            "add":         cmd_suite_add,
            "list":        cmd_suite_list,
            "run":         cmd_suite_run,
            "report":      cmd_suite_report,
            "delete":      cmd_suite_delete,
            "cases":       cmd_suite_cases,
            "export":      cmd_suite_export,
            "import":      cmd_suite_import,
            "remove-case": lambda a: (
                db.init_db() or
                (print(_color(f"✓ Removed case '{a.case_name}'", "green"))
                 if db.delete_test_case(a.suite, a.case_name)
                 else (print(_color(f"✗ Case '{a.case_name}' not found", "red")), sys.exit(1)))
            ),
        }
        suite_cmds[args.suite_cmd](args)
        return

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
