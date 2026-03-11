# ⚔️ shadowgate

> **Canary testing proxy for AI agent upgrades.**
> Route real production traffic through old + new model versions in parallel — get a confidence score before you commit.

---

## The problem

When you swap a model version or change a system prompt, you have three options:

1. **Test in staging** — fake traffic, never catches real edge cases
2. **Deploy and hope** — risky, silent regressions happen
3. **A/B test** — requires custom routing logic every time

None of them tell you: *"on my actual production traffic, does the new version behave equivalently?"*

## How shadowgate works

```
Your Agent ──► shadowgate proxy ──► current slot (gpt-4o)   ──► client gets this response
                      │
                      └──────────────► shadow slot (gpt-4o-mini)   ──► compared async
                                            ↓
                               similarity score stored in SQLite
                               divergences flagged + stored
                               dashboard shows confidence %
```

- **Zero latency overhead** — your client gets current's response immediately; shadow runs in background
- **Streaming supported** — SSE streams are forwarded directly (no shadow comparison, just recorded)
- **Slot promotion** — when confidence ≥ 85%, promote shadow to current with one command
- **Instant rollback** — deactivate shadow; returns to current-only routing

## Quick start

```bash
pip install fastapi httpx uvicorn

# Initialise DB
shadowgate init

# Configure current slot (your live model)
shadowgate deploy current gpt-4o https://api.openai.com/v1 OPENAI_API_KEY

# Configure shadow slot (your new model candidate)
shadowgate deploy shadow gpt-4o-mini https://api.openai.com/v1 OPENAI_API_KEY

# Start proxy (port 8080) + dashboard (port 8081)
shadowgate serve
```

Then point your OpenAI client at the proxy:

```python
from openai import OpenAI

client = OpenAI(
    api_key="your-key",
    base_url="http://localhost:8080/proxy/v1"
)

# This routes to current + shadows to shadow automatically
response = client.chat.completions.create(
    model="gpt-4o",          # overridden by slot config
    messages=[{"role": "user", "content": "Hello!"}]
)
```

## CLI

```bash
shadowgate init                              # create / migrate DB
shadowgate deploy current gpt-4o <url> KEY_ENV  # set current slot
shadowgate deploy shadow gpt-4o-mini <url> KEY_ENV --system-prompt "You are..."
shadowgate status                            # config + live stats
shadowgate requests --limit 50              # recent traffic log
shadowgate divergences --limit 10           # where old ≠ new
shadowgate promote                           # shadow → current (one-way)
shadowgate rollback                          # deactivate shadow slot
shadowgate serve --proxy-port 8080 --dash-port 8081
```

## Dashboard

Open `http://localhost:8081/` for the dark-mode live dashboard:

- **Confidence score** — rolling average similarity over the last 60 minutes
- **Divergence log** — side-by-side current vs shadow responses
- **Slot management** — promote / deactivate from the browser
- **Request log** — per-request model, latency, tokens, similarity, diverge flag

## Similarity scoring

Each comparison is a weighted blend:

| Signal | Weight | Method |
|---|---|---|
| Text similarity | 60% | Token Jaccard on response content |
| Tool call match | 30% | Set similarity of (function name, arg keys) tuples |
| Finish reason | 10% | Exact match (`stop`, `length`, `tool_calls`) |

**Divergence threshold:** similarity < 0.75 (override with `SHADOWGATE_DIVERGE_THRESHOLD`)

**Confidence score:** rolling average similarity × 100 — aim for ≥ 85% before promoting.

## Supported endpoints

| Endpoint | Notes |
|---|---|
| `/proxy/v1/chat/completions` | OpenAI chat, shadowed + compared |
| `/proxy/v1/completions` | Legacy completions |
| `/proxy/v1/messages` | Anthropic messages API |

Streaming requests are forwarded directly — no shadow comparison (recorded as `[streaming]`).

## Slot config

```bash
# Override system prompt for shadow only (A/B test a prompt change)
shadowgate deploy shadow gpt-4o https://api.openai.com/v1 OPENAI_API_KEY \
  --system-prompt "You are a concise assistant. Keep answers under 100 words."

# Use a different provider for shadow
shadowgate deploy shadow claude-3-5-sonnet-20241022 \
  https://api.anthropic.com/v1 ANTHROPIC_API_KEY
```

## Management API

The proxy exposes management endpoints too:

```
GET  /health                    → {"status":"ok","current":"gpt-4o","shadow":"gpt-4o-mini"}
GET  /api/stats?window=60       → traffic stats for last N minutes
GET  /api/slots                 → all slot configs
GET  /api/requests?limit=50     → recent requests with comparison results
GET  /api/divergences?limit=20  → diverged requests side-by-side
POST /api/promote               → promote shadow → current
POST /api/slots/{name}/deactivate
POST /api/slots/{name}/activate
```

## The bitter lesson

Shadowgate is **pure infrastructure**. A 10× smarter model still can't tell you whether your production traffic is handled equivalently by the new version — that requires routing real requests to both, comparing outputs, and making the decision. The routing, comparison, and rollback logic is valuable forever, regardless of what models exist.

## Architecture

```
shadowgate/
├── db.py          # SQLite: slots, requests, divergences, events
├── compare.py     # Similarity scoring — zero external deps
├── proxy.py       # FastAPI proxy — current + background shadow
├── dashboard.py   # Dark-mode live dashboard
└── cli.py         # Full CLI: init / deploy / status / serve / promote
```

Zero-dependency comparison engine (no OpenAI embeddings, no ML models required).
SQLite — no external database. Works on a Raspberry Pi.

## Tests

```bash
pytest tests/ -v   # 57 tests
```

---

Built in one night. Part of the AI governance stack alongside [agentgate](https://github.com/dbuxton/agentgate), [driftwatch](https://github.com/dbuxton/driftwatch), [mcp-sentinel](https://github.com/dbuxton/mcp-sentinel), and [decision-trail](https://github.com/dbuxton/decision-trail).
