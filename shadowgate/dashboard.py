"""
shadowgate dark-mode dashboard — FastAPI + inline HTML/CSS/JS, zero frameworks.
"""

import json
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse

from . import db

dashboard_app = FastAPI(title="shadowgate-dashboard", docs_url=None, redoc_url=None)

_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1.0">
<title>shadowgate</title>
<style>
  :root {
    --bg: #0a0a0b; --surface: #111114; --surface2: #18181d; --border: #252530;
    --text: #e8e8f0; --muted: #6b6b80; --accent: #7c6af7;
    --green: #22c55e; --red: #ef4444; --yellow: #eab308; --blue: #3b82f6;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { background: var(--bg); color: var(--text); font-family: 'Inter', system-ui, sans-serif;
         font-size: 14px; line-height: 1.5; }
  header { border-bottom: 1px solid var(--border); padding: 16px 32px;
           display: flex; align-items: center; gap: 12px; }
  header h1 { font-size: 18px; font-weight: 600; letter-spacing: -0.5px; }
  header .subtitle { color: var(--muted); font-size: 12px; }
  .badge { background: var(--accent); color: #fff; font-size: 10px; padding: 2px 8px;
           border-radius: 999px; font-weight: 600; letter-spacing: 0.5px; }
  .main { padding: 28px 32px; max-width: 1400px; }
  .grid4 { display: grid; grid-template-columns: repeat(4,1fr); gap: 16px; margin-bottom: 28px; }
  .card { background: var(--surface); border: 1px solid var(--border); border-radius: 10px;
          padding: 20px; }
  .card .label { font-size: 11px; color: var(--muted); text-transform: uppercase;
                 letter-spacing: 0.8px; margin-bottom: 8px; }
  .card .value { font-size: 32px; font-weight: 700; letter-spacing: -1px; }
  .card .sub { font-size: 11px; color: var(--muted); margin-top: 4px; }
  .good { color: var(--green); }
  .warn { color: var(--yellow); }
  .bad  { color: var(--red); }
  .neutral { color: var(--text); }
  .section-title { font-size: 13px; font-weight: 600; color: var(--muted);
                   text-transform: uppercase; letter-spacing: 0.8px; margin-bottom: 14px; }
  .row2 { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; margin-bottom: 28px; }
  .slot-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
  .slot-card { background: var(--surface2); border: 1px solid var(--border);
               border-radius: 8px; padding: 16px; }
  .slot-card .sname { font-size: 11px; text-transform: uppercase; letter-spacing: 0.8px;
                      color: var(--muted); margin-bottom: 6px; }
  .slot-card .smodel { font-size: 15px; font-weight: 600; }
  .slot-card .sbase { font-size: 11px; color: var(--muted); margin-top: 4px; word-break: break-all; }
  .pill { display: inline-block; font-size: 10px; padding: 2px 8px; border-radius: 999px;
          font-weight: 600; }
  .pill-on  { background: #14532d; color: var(--green); }
  .pill-off { background: #3f1515; color: var(--red); }
  .pill-shadow { background: #1e1b4b; color: #a5b4fc; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th { text-align: left; color: var(--muted); font-weight: 500; font-size: 11px;
       text-transform: uppercase; letter-spacing: 0.6px; padding: 8px 12px;
       border-bottom: 1px solid var(--border); }
  td { padding: 10px 12px; border-bottom: 1px solid var(--border); vertical-align: top; }
  tr:last-child td { border-bottom: none; }
  .mono { font-family: 'JetBrains Mono', monospace; font-size: 11px; }
  .trunc { max-width: 300px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .conf-bar { height: 6px; border-radius: 3px; background: var(--border); overflow: hidden;
              margin-top: 10px; }
  .conf-fill { height: 100%; border-radius: 3px; transition: width 0.4s; }
  .actions { display: flex; gap: 8px; margin-bottom: 20px; }
  button { background: var(--surface2); border: 1px solid var(--border); color: var(--text);
           padding: 8px 16px; border-radius: 6px; cursor: pointer; font-size: 13px; }
  button:hover { border-color: var(--accent); color: var(--accent); }
  button.promote { background: #1e1b4b; border-color: #4c4ab0; color: #a5b4fc; }
  button.promote:hover { background: #2d2a6e; }
  .refresh { color: var(--muted); font-size: 11px; margin-bottom: 20px; }
  .empty { color: var(--muted); font-style: italic; padding: 20px; text-align: center; }
  @media(max-width:900px) { .grid4 { grid-template-columns: repeat(2,1fr); }
                             .row2 { grid-template-columns: 1fr; } }
</style>
</head>
<body>
<header>
  <div>
    <h1>⚔️ shadowgate</h1>
    <div class="subtitle">Canary testing proxy for AI agent upgrades</div>
  </div>
  <div style="margin-left:auto; display:flex; gap:8px; align-items:center;">
    <span class="badge" id="shadow-badge">SHADOW: —</span>
    <span class="badge" style="background:#18181d; color:var(--muted);" id="cur-badge">CURRENT: —</span>
  </div>
</header>
<div style="display:flex;gap:0;padding:0 32px;border-bottom:1px solid var(--border);background:var(--bg);">
  <a href="/" style="padding:10px 16px;font-size:13px;color:var(--text);border-bottom:2px solid var(--accent);margin-bottom:-1px;text-decoration:none;">Overview</a>
  <a href="/suites" style="padding:10px 16px;font-size:13px;color:var(--muted);border-bottom:2px solid transparent;margin-bottom:-1px;text-decoration:none;">Test Suites</a>
</div>

<div class="main">
  <p class="refresh" id="refresh-time">Loading...</p>

  <div class="grid4" id="stats-grid">
    <div class="card"><div class="label">Total Requests</div><div class="value neutral" id="s-total">—</div><div class="sub" id="s-window">last 60 min</div></div>
    <div class="card"><div class="label">Shadowed</div><div class="value neutral" id="s-shadowed">—</div><div class="sub">compared to shadow slot</div></div>
    <div class="card"><div class="label">Divergences</div><div class="value" id="s-diverged">—</div><div class="sub" id="s-diverge-pct">—</div></div>
    <div class="card">
      <div class="label">Confidence Score</div>
      <div class="value" id="s-conf">—</div>
      <div class="sub" id="s-conf-sub">similarity to shadow</div>
      <div class="conf-bar"><div class="conf-fill" id="conf-fill" style="width:0%;background:var(--green)"></div></div>
    </div>
  </div>

  <div class="row2">
    <div class="card">
      <div class="section-title">Deployment Slots</div>
      <div class="slot-grid" id="slot-grid">
        <div class="empty">Loading...</div>
      </div>
      <div class="actions" style="margin-top:16px; margin-bottom:0;">
        <button class="promote" onclick="promote()">⬆ Promote Shadow → Current</button>
        <button onclick="deactivate('shadow')">Deactivate Shadow</button>
      </div>
    </div>
    <div class="card">
      <div class="section-title">Recent Events</div>
      <div id="events-table"><div class="empty">Loading...</div></div>
    </div>
  </div>

  <div class="card" style="margin-bottom:28px;">
    <div class="section-title">Recent Divergences</div>
    <div id="div-table"><div class="empty">No divergences yet.</div></div>
  </div>

  <div class="card">
    <div class="section-title">Recent Requests</div>
    <div id="req-table"><div class="empty">Loading...</div></div>
  </div>
</div>

<script>
async function api(path) {
  const r = await fetch(path);
  return r.json();
}

function ts(unix) {
  if (!unix) return '—';
  return new Date(unix * 1000).toLocaleTimeString();
}

function simColor(v) {
  if (v === null || v === undefined) return 'neutral';
  if (v >= 0.85) return 'good';
  if (v >= 0.65) return 'warn';
  return 'bad';
}

function pct(v) { return v !== null && v !== undefined ? (v * 100).toFixed(1) + '%' : '—'; }

async function refresh() {
  const [stats, slots, events, divs, reqs] = await Promise.all([
    api('/api/stats?window=60'),
    api('/api/slots'),
    api('/api/events?limit=10'),
    api('/api/divergences?limit=10'),
    api('/api/requests?limit=30'),
  ]);

  // Badges
  const cur = slots.find(s => s.name === 'current' && s.active);
  const shd = slots.find(s => s.name === 'shadow' && s.active);
  document.getElementById('cur-badge').textContent = 'CURRENT: ' + (cur ? cur.model : 'none');
  document.getElementById('shadow-badge').textContent = 'SHADOW: ' + (shd ? shd.model : 'none');
  document.getElementById('shadow-badge').style.background = shd ? '#1e1b4b' : '#18181d';
  document.getElementById('shadow-badge').style.color = shd ? '#a5b4fc' : 'var(--muted)';

  // Stats
  document.getElementById('s-total').textContent = stats.total_requests;
  document.getElementById('s-shadowed').textContent = stats.shadowed_requests;
  const dEl = document.getElementById('s-diverged');
  dEl.textContent = stats.diverged_requests;
  dEl.className = 'value ' + (stats.diverged_requests > 0 ? 'warn' : 'good');
  document.getElementById('s-diverge-pct').textContent = stats.shadowed_requests > 0
    ? ((stats.diverged_requests / stats.shadowed_requests * 100).toFixed(1) + '% divergence rate')
    : 'no shadow traffic yet';

  const confEl = document.getElementById('s-conf');
  const fill = document.getElementById('conf-fill');
  if (stats.confidence_pct !== null) {
    confEl.textContent = stats.confidence_pct.toFixed(1) + '%';
    confEl.className = 'value ' + simColor(stats.confidence_pct / 100);
    fill.style.width = stats.confidence_pct + '%';
    fill.style.background = stats.confidence_pct >= 85 ? 'var(--green)' :
                             stats.confidence_pct >= 65 ? 'var(--yellow)' : 'var(--red)';
  } else {
    confEl.textContent = '—';
    confEl.className = 'value neutral';
  }

  // Slots
  const sg = document.getElementById('slot-grid');
  sg.innerHTML = slots.map(s => `
    <div class="slot-card">
      <div class="sname">${s.name} <span class="pill ${s.active ? (s.name==='shadow'?'pill-shadow':'pill-on') : 'pill-off'}">${s.active ? 'ACTIVE' : 'OFF'}</span></div>
      <div class="smodel">${s.model}</div>
      <div class="sbase">${s.base_url}</div>
      ${s.system_prompt ? `<div class="sbase" style="margin-top:6px;color:var(--muted);">prompt override: "${s.system_prompt.slice(0,60)}..."</div>` : ''}
    </div>
  `).join('') || '<div class="empty">No slots configured yet.</div>';

  // Events
  const evH = document.getElementById('events-table');
  if (!events.length) { evH.innerHTML = '<div class="empty">No events yet.</div>'; }
  else {
    evH.innerHTML = `<table><thead><tr><th>Time</th><th>Event</th><th>Slot</th><th>Detail</th></tr></thead><tbody>
    ${events.map(e => `<tr>
      <td class="mono">${ts(e.ts)}</td>
      <td><span class="pill pill-shadow">${e.kind}</span></td>
      <td>${e.slot || '—'}</td>
      <td class="trunc muted">${e.detail || ''}</td>
    </tr>`).join('')}
    </tbody></table>`;
  }

  // Divergences
  const dH = document.getElementById('div-table');
  if (!divs.length) { dH.innerHTML = '<div class="empty">No divergences recorded. Confidence is high ✓</div>'; }
  else {
    dH.innerHTML = `<table><thead><tr><th>Time</th><th>Similarity</th><th>Current Response</th><th>Shadow Response</th></tr></thead><tbody>
    ${divs.map(d => `<tr>
      <td class="mono">${ts(d.ts)}</td>
      <td class="${simColor(d.similarity)}">${pct(d.similarity)}</td>
      <td class="trunc mono">${esc(d.cur_response).slice(0,200)}</td>
      <td class="trunc mono">${esc(d.shd_response).slice(0,200)}</td>
    </tr>`).join('')}
    </tbody></table>`;
  }

  // Requests
  const rH = document.getElementById('req-table');
  if (!reqs.length) { rH.innerHTML = '<div class="empty">No requests yet. Point your OpenAI client at /proxy/v1/chat/completions</div>'; }
  else {
    rH.innerHTML = `<table><thead><tr><th>Time</th><th>Model</th><th>Status</th><th>Latency</th><th>Tokens</th><th>Shadow</th><th>Similarity</th><th>Diverged</th></tr></thead><tbody>
    ${reqs.map(r => `<tr>
      <td class="mono">${ts(r.ts)}</td>
      <td class="mono">${r.cur_model || '—'}</td>
      <td class="${r.cur_status >= 400 ? 'bad' : 'good'}">${r.cur_status || '—'}</td>
      <td>${r.cur_latency_ms ? r.cur_latency_ms + 'ms' : '—'}</td>
      <td>${r.cur_tokens_in ? r.cur_tokens_in + '↑ ' + r.cur_tokens_out + '↓' : '—'}</td>
      <td class="mono" style="color:var(--muted)">${r.shd_model || '—'}</td>
      <td class="${simColor(r.similarity)}">${r.similarity !== null ? pct(r.similarity) : '—'}</td>
      <td>${r.diverged ? '<span class="pill bad" style="background:#3f1515">DIFF</span>' : (r.shd_model ? '<span class="pill good" style="background:#14532d">OK</span>' : '—')}</td>
    </tr>`).join('')}
    </tbody></table>`;
  }

  document.getElementById('refresh-time').textContent =
    'Last updated: ' + new Date().toLocaleTimeString() + ' · auto-refreshes every 10s';
}

function esc(s) {
  return (s || '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}

async function promote() {
  if (!confirm('Promote shadow → current? This will replace the current slot config.')) return;
  const r = await fetch('/api/promote', {method:'POST'});
  const d = await r.json();
  alert(d.message || d.detail || 'Done');
  refresh();
}

async function deactivate(slot) {
  if (!confirm('Deactivate ' + slot + ' slot?')) return;
  await fetch('/api/slots/' + slot + '/deactivate', {method:'POST'});
  refresh();
}

refresh();
setInterval(refresh, 10000);
</script>
</body>
</html>"""


@dashboard_app.get("/", response_class=HTMLResponse)
async def dashboard():
    return HTMLResponse(_HTML)


# ── Mount stats and slot APIs on dashboard too ───────────────────────────────
from . import db as _db

@dashboard_app.get("/api/stats")
def dash_stats(window: int = 60):
    return _db.get_stats(window)

@dashboard_app.get("/api/requests")
def dash_requests(limit: int = 50):
    return _db.get_recent_requests(limit)

@dashboard_app.get("/api/divergences")
def dash_divergences(limit: int = 20):
    return _db.get_recent_divergences(limit)

@dashboard_app.get("/api/slots")
def dash_slots():
    return _db.get_all_slots()

@dashboard_app.get("/api/events")
def dash_events(limit: int = 30):
    return _db.get_recent_events(limit)

@dashboard_app.post("/api/slots/{name}/activate")
def dash_activate(name: str):
    _db.activate_slot(name, True)
    return {"ok": True}

@dashboard_app.post("/api/slots/{name}/deactivate")
def dash_deactivate(name: str):
    _db.activate_slot(name, False)
    return {"ok": True}

@dashboard_app.post("/api/promote")
def dash_promote():
    try:
        _db.promote_shadow_to_current()
        return {"ok": True, "message": "Shadow promoted to current"}
    except ValueError as exc:
        from fastapi import HTTPException
        raise HTTPException(400, detail=str(exc))


# ── Suite API routes ──────────────────────────────────────────────────────────

@dashboard_app.get("/api/suites")
def dash_suites_list():
    return _db.list_suites()


@dashboard_app.get("/api/suites/{name}/runs")
def dash_suite_runs(name: str, limit: int = 10):
    return _db.get_suite_runs(name, limit)


@dashboard_app.get("/api/suites/{name}/runs/{run_id}/results")
def dash_suite_results(name: str, run_id: int):
    return _db.get_run_results(run_id)


@dashboard_app.get("/api/suites/{name}/export")
def dash_suite_export(name: str):
    data = _db.export_suite(name)
    if not data:
        from fastapi import HTTPException
        raise HTTPException(404, detail=f"Suite '{name}' not found")
    return data


# ── Suite HTML page ───────────────────────────────────────────────────────────

_SUITES_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1.0">
<title>shadowgate · suites</title>
<style>
  :root {
    --bg: #0a0a0b; --surface: #111114; --surface2: #18181d; --border: #252530;
    --text: #e8e8f0; --muted: #6b6b80; --accent: #7c6af7;
    --green: #22c55e; --red: #ef4444; --yellow: #eab308; --blue: #3b82f6;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { background: var(--bg); color: var(--text); font-family: 'Inter', system-ui, sans-serif;
         font-size: 14px; line-height: 1.5; }
  header { border-bottom: 1px solid var(--border); padding: 16px 32px;
           display: flex; align-items: center; gap: 12px; }
  header h1 { font-size: 18px; font-weight: 600; }
  header .subtitle { color: var(--muted); font-size: 12px; }
  .badge { background: var(--accent); color: #fff; font-size: 10px; padding: 2px 8px;
           border-radius: 999px; font-weight: 600; }
  .tabs { display: flex; gap: 4px; padding: 0 32px; border-bottom: 1px solid var(--border); }
  .tab  { padding: 10px 16px; font-size: 13px; color: var(--muted); cursor: pointer;
           border-bottom: 2px solid transparent; margin-bottom: -1px; text-decoration: none; }
  .tab.active { color: var(--text); border-color: var(--accent); }
  .tab:hover { color: var(--text); }
  .main { padding: 28px 32px; max-width: 1200px; }
  table { width: 100%; border-collapse: collapse; }
  th { font-size: 11px; text-transform: uppercase; letter-spacing: 0.7px; color: var(--muted);
       padding: 8px 12px; border-bottom: 1px solid var(--border); text-align: left; }
  td { padding: 12px 12px; border-bottom: 1px solid var(--border); vertical-align: top; }
  tr:hover td { background: var(--surface2); }
  .pill { display: inline-block; font-size: 10px; padding: 2px 8px;
          border-radius: 999px; font-weight: 600; }
  .pill-green { background: rgba(34,197,94,.15); color: var(--green); }
  .pill-red   { background: rgba(239,68,68,.15);  color: var(--red); }
  .pill-gray  { background: rgba(107,107,128,.15); color: var(--muted); }
  .code { font-family: monospace; font-size: 12px; color: var(--muted); }
  .empty { text-align: center; padding: 60px; color: var(--muted); }
  .section-title { font-size: 13px; font-weight: 600; color: var(--muted);
                   text-transform: uppercase; letter-spacing: 0.8px; margin-bottom: 14px; }
  .detail-header { margin-bottom: 24px; }
  .detail-header h2 { font-size: 22px; font-weight: 700; }
  .detail-header p  { color: var(--muted); margin-top: 4px; font-size: 13px; }
  .run-card { background: var(--surface); border: 1px solid var(--border);
              border-radius: 8px; padding: 16px 20px; margin-bottom: 12px; }
  .run-card .run-meta { display: flex; gap: 24px; align-items: center; flex-wrap: wrap; }
  .run-card .run-id  { font-weight: 600; font-size: 15px; }
  .run-card .run-info { font-size: 12px; color: var(--muted); }
  .result-row { padding: 10px 0; border-bottom: 1px solid var(--border); }
  .result-row:last-child { border-bottom: none; }
  .assertion { font-size: 11px; padding: 2px 0; color: var(--muted); }
  .assertion.fail { color: var(--red); }
  a { color: var(--accent); text-decoration: none; }
  a:hover { text-decoration: underline; }
  .breadcrumb { font-size: 12px; color: var(--muted); margin-bottom: 16px; }
  .breadcrumb a { color: var(--muted); }
  .breadcrumb a:hover { color: var(--text); }
</style>
</head>
<body>
<header>
  <span style="font-size:22px">⚔️</span>
  <div>
    <h1>shadowgate</h1>
    <div class="subtitle">canary testing proxy for AI upgrades</div>
  </div>
  <span class="badge">SUITES</span>
</header>
<div style="display:flex;gap:4px;padding:0 32px;border-bottom:1px solid var(--border)">
  <a href="/" class="tab">Overview</a>
  <a href="/suites" class="tab active">Test Suites</a>
</div>
<div class="main" id="main">
  <div class="empty">Loading...</div>
</div>
<script>
const path = window.location.pathname;

async function api(url) {
  const r = await fetch(url);
  return r.json();
}

function pill(status) {
  if (!status || status === '—') return '<span class="pill pill-gray">—</span>';
  if (status === 'passed') return '<span class="pill pill-green">passed</span>';
  if (status === 'failed') return '<span class="pill pill-red">failed</span>';
  return `<span class="pill pill-gray">${status}</span>`;
}

function fmtTime(ts) {
  if (!ts) return '—';
  return new Date(ts * 1000).toLocaleString();
}

function fmtSim(v) {
  if (v == null) return '—';
  return (v * 100).toFixed(1) + '%';
}

async function renderList() {
  const suites = await api('/api/suites');
  const main = document.getElementById('main');
  if (!suites.length) {
    main.innerHTML = '<div class="empty">No test suites yet.<br><br>Create one:<br><code>shadowgate suite create my-suite</code></div>';
    return;
  }
  let html = '<div class="section-title">Test Suites</div>';
  html += '<table><thead><tr><th>Suite</th><th>Cases</th><th>Last Run</th><th>Status</th><th>Sim avg</th><th>Run ID</th></tr></thead><tbody>';
  for (const s of suites) {
    const runs = await api(`/api/suites/${encodeURIComponent(s.name)}/runs?limit=1`);
    const last = runs[0] || null;
    html += `<tr>
      <td><a href="/suites/${encodeURIComponent(s.name)}">${s.name}</a></td>
      <td>${s.case_count}</td>
      <td class="code">${fmtTime(last?.ts)}</td>
      <td>${pill(last?.status)}</td>
      <td>${fmtSim(last?.similarity_avg)}</td>
      <td class="code">${last ? '#' + last.id : '—'}</td>
    </tr>`;
  }
  html += '</tbody></table>';
  main.innerHTML = html;
}

async function renderSuite(name) {
  const runs = await api(`/api/suites/${encodeURIComponent(name)}/runs?limit=20`);
  const main = document.getElementById('main');
  let html = `<div class="breadcrumb"><a href="/suites">← suites</a> / ${name}</div>`;
  html += `<div class="detail-header"><h2>${name}</h2><p>${runs.length} run(s)</p></div>`;
  if (!runs.length) {
    html += '<div class="empty">No runs yet. Run: <code>shadowgate suite run ' + name + '</code></div>';
    main.innerHTML = html;
    return;
  }
  for (const run of runs) {
    const results = await api(`/api/suites/${encodeURIComponent(name)}/runs/${run.id}/results`);
    html += `<div class="run-card">
      <div class="run-meta">
        <span class="run-id">Run #${run.id}</span>
        <span class="run-info">${fmtTime(run.ts)}</span>
        <span class="run-info">${run.cur_model || '—'}</span>
        ${pill(run.status)}
        <span class="run-info">${run.passed}/${run.total} passed</span>
        ${run.similarity_avg != null ? `<span class="run-info">sim avg ${fmtSim(run.similarity_avg)}</span>` : ''}
      </div>
      <div style="margin-top:14px">`;
    for (const r of results) {
      const icon = r.passed ? '✓' : '✗';
      const style = r.passed ? 'color:var(--green)' : 'color:var(--red)';
      const simStr = r.similarity != null ? ` <span class="run-info">sim=${fmtSim(r.similarity)}</span>` : '';
      html += `<div class="result-row">
        <div><span style="${style};font-weight:600">${icon}</span> ${r.case_name}${simStr}</div>`;
      const failed = JSON.parse(r.assertions_failed_json || '[]');
      const passed = JSON.parse(r.assertions_passed_json || '[]');
      for (const f of failed) {
        html += `<div class="assertion fail">  ✗ ${f}</div>`;
      }
      for (const p of passed) {
        html += `<div class="assertion">  ✓ ${p}</div>`;
      }
      if (r.error) {
        html += `<div class="assertion fail">  ERROR: ${r.error}</div>`;
      }
      html += '</div>';
    }
    html += '</div></div>';
  }
  main.innerHTML = html;
}

// Router
const parts = path.split('/').filter(Boolean); // ['suites'] or ['suites', 'name']
if (parts.length >= 2) {
  renderSuite(decodeURIComponent(parts[1]));
} else {
  renderList();
}

// Auto-refresh every 30s
setInterval(() => {
  if (parts.length >= 2) renderSuite(decodeURIComponent(parts[1]));
  else renderList();
}, 30000);
</script>
</body>
</html>"""


@dashboard_app.get("/suites", response_class=HTMLResponse)
async def dash_suites_page():
    return HTMLResponse(_SUITES_HTML)


@dashboard_app.get("/suites/{name}", response_class=HTMLResponse)
async def dash_suite_detail_page(name: str):
    return HTMLResponse(_SUITES_HTML)
