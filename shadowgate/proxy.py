"""
shadowgate proxy — FastAPI server that intercepts OpenAI-compatible API calls,
routes to the 'current' slot (always), and optionally shadows to 'shadow' slot.

Usage: The client points their OpenAI SDK at http://localhost:8080/proxy
instead of https://api.openai.com

shadowgate returns current slot's response immediately (< 1ms overhead).
Shadow comparison runs async in the background.
"""

import asyncio
import hashlib
import json
import os
import time
import uuid
from typing import Optional

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from . import db
from .compare import compare as compare_responses

app = FastAPI(title="shadowgate-proxy", docs_url=None, redoc_url=None)

# ── helpers ──────────────────────────────────────────────────────────────────

def _get_api_key(slot: dict) -> str:
    key = os.environ.get(slot["api_key_env"], "")
    if not key:
        raise ValueError(
            f"API key env var '{slot['api_key_env']}' is not set"
        )
    return key


def _apply_slot_overrides(payload: dict, slot: dict) -> dict:
    """Apply slot-level model and system prompt overrides to a request payload."""
    payload = dict(payload)
    payload["model"] = slot["model"]

    if slot.get("system_prompt"):
        messages = payload.get("messages", [])
        # Replace or prepend system message
        if messages and messages[0].get("role") == "system":
            messages = [{"role": "system", "content": slot["system_prompt"]}] + messages[1:]
        else:
            messages = [{"role": "system", "content": slot["system_prompt"]}] + messages
        payload["messages"] = messages

    return payload


async def _call_slot(
    slot: dict, endpoint: str, payload: dict
) -> tuple[int, str, int, int, int, Optional[str]]:
    """
    Call a slot's upstream API.
    Returns: (status_code, response_json, latency_ms, tokens_in, tokens_out, error)
    """
    api_key = _get_api_key(slot)
    overridden = _apply_slot_overrides(payload, slot)

    # Force non-streaming for shadow comparison (streaming is proxied as-is for current)
    overridden_for_compare = dict(overridden)
    overridden_for_compare["stream"] = False

    url = slot["base_url"].rstrip("/") + "/" + endpoint.lstrip("/")
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    t0 = time.time()
    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.post(url, json=overridden_for_compare, headers=headers)
        latency_ms = int((time.time() - t0) * 1000)
        body = resp.text
        tokens_in, tokens_out = 0, 0
        try:
            data = resp.json()
            usage = data.get("usage", {})
            tokens_in = usage.get("prompt_tokens", 0)
            tokens_out = usage.get("completion_tokens", 0)
        except Exception:
            pass
        return resp.status_code, body, latency_ms, tokens_in, tokens_out, None
    except Exception as exc:
        latency_ms = int((time.time() - t0) * 1000)
        return 0, "", latency_ms, 0, 0, str(exc)


# ── background shadow task ───────────────────────────────────────────────────

async def _shadow_and_record(
    request_id: str, endpoint: str, payload_hash: str, payload_json: str,
    cur_slot: dict,
    cur_status: int, cur_response: str, cur_latency_ms: int,
    cur_tokens_in: int, cur_tokens_out: int, cur_error: Optional[str],
    shadow_slot: Optional[dict],
):
    shd_status = shd_response = shd_latency_ms = None
    shd_tokens_in = shd_tokens_out = shd_error = None
    similarity = tool_match = None
    diverged = 0

    if shadow_slot:
        payload = json.loads(payload_json)
        (shd_status, shd_response, shd_latency_ms,
         shd_tokens_in, shd_tokens_out, shd_error) = await _call_slot(
            shadow_slot, endpoint, payload
        )

        if shd_response and cur_response:
            result = compare_responses(cur_response, shd_response)
            similarity = result["similarity"]
            tool_match = result["tool_match"]
            diverged = 1 if result["diverged"] else 0

    db.record_request(
        request_id=request_id,
        endpoint=endpoint,
        payload_hash=payload_hash,
        payload_json=payload_json,
        cur_model=cur_slot["model"],
        cur_status=cur_status,
        cur_response=cur_response,
        cur_latency_ms=cur_latency_ms,
        cur_tokens_in=cur_tokens_in,
        cur_tokens_out=cur_tokens_out,
        cur_error=cur_error,
        shd_model=shadow_slot["model"] if shadow_slot else None,
        shd_status=shd_status,
        shd_response=shd_response,
        shd_latency_ms=shd_latency_ms,
        shd_tokens_in=shd_tokens_in,
        shd_tokens_out=shd_tokens_out,
        shd_error=shd_error,
        similarity=similarity,
        tool_match=tool_match,
        diverged=diverged,
    )


# ── proxy endpoint ───────────────────────────────────────────────────────────

PROXIED_PATHS = {
    "/v1/chat/completions",
    "/v1/completions",
    "/v1/messages",         # Anthropic
}


@app.api_route("/proxy/{path:path}", methods=["POST"])
async def proxy(path: str, request: Request):
    endpoint = "/" + path

    # Only intercept known completion endpoints; pass through others
    norm_endpoint = "/" + path.lstrip("/")
    if norm_endpoint not in PROXIED_PATHS:
        raise HTTPException(404, detail=f"shadowgate does not proxy endpoint: {norm_endpoint}")

    # Read and hash payload
    body_bytes = await request.body()
    try:
        payload = json.loads(body_bytes)
    except json.JSONDecodeError as exc:
        raise HTTPException(400, detail=f"Invalid JSON: {exc}")

    payload_json = body_bytes.decode("utf-8", errors="replace")
    payload_hash = hashlib.sha256(body_bytes).hexdigest()
    request_id = str(uuid.uuid4())

    # Get slots
    cur_slot = db.get_slot("current")
    if not cur_slot:
        raise HTTPException(503, detail="No active 'current' slot configured")
    shadow_slot = db.get_slot("shadow")  # may be None

    # Call current slot (non-streaming for simplicity; streaming supported separately)
    is_streaming = payload.get("stream", False)

    if is_streaming:
        # For streaming requests: forward directly to current, skip comparison
        api_key = _get_api_key(cur_slot)
        overridden = _apply_slot_overrides(payload, cur_slot)
        url = cur_slot["base_url"].rstrip("/") + norm_endpoint
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        async def stream_gen():
            async with httpx.AsyncClient(timeout=120.0) as client:
                async with client.stream("POST", url, json=overridden, headers=headers) as r:
                    async for chunk in r.aiter_bytes():
                        yield chunk

        # Record minimal info for streaming (no shadow comparison)
        db.record_request(
            request_id=request_id, endpoint=norm_endpoint,
            payload_hash=payload_hash, payload_json=payload_json,
            cur_model=cur_slot["model"], cur_status=200,
            cur_response="[streaming]", cur_latency_ms=0,
            cur_tokens_in=0, cur_tokens_out=0,
        )
        return StreamingResponse(stream_gen(), media_type="text/event-stream")

    # Non-streaming: call current, background shadow
    (cur_status, cur_response, cur_latency_ms,
     cur_tokens_in, cur_tokens_out, cur_error) = await _call_slot(
        cur_slot, norm_endpoint, payload
    )

    # Kick off shadow + recording as background task (doesn't block response)
    asyncio.create_task(_shadow_and_record(
        request_id=request_id,
        endpoint=norm_endpoint,
        payload_hash=payload_hash,
        payload_json=payload_json,
        cur_slot=cur_slot,
        cur_status=cur_status,
        cur_response=cur_response,
        cur_latency_ms=cur_latency_ms,
        cur_tokens_in=cur_tokens_in,
        cur_tokens_out=cur_tokens_out,
        cur_error=cur_error,
        shadow_slot=shadow_slot,
    ))

    # Return current slot's response immediately
    if cur_error:
        return JSONResponse(
            status_code=502,
            content={"error": {"message": cur_error, "type": "upstream_error"}}
        )

    try:
        parsed = json.loads(cur_response)
        return JSONResponse(status_code=cur_status, content=parsed)
    except Exception:
        return Response(content=cur_response, status_code=cur_status,
                        media_type="application/json")


# ── health & management endpoints ───────────────────────────────────────────

@app.get("/health")
def health():
    cur = db.get_slot("current")
    shd = db.get_slot("shadow")
    return {
        "status": "ok",
        "current": cur["model"] if cur else None,
        "shadow": shd["model"] if shd else None,
    }


@app.get("/api/stats")
def api_stats(window: int = 60):
    return db.get_stats(window)


@app.get("/api/requests")
def api_requests(limit: int = 50):
    return db.get_recent_requests(limit)


@app.get("/api/divergences")
def api_divergences(limit: int = 20):
    return db.get_recent_divergences(limit)


@app.get("/api/slots")
def api_slots():
    return db.get_all_slots()


@app.get("/api/events")
def api_events(limit: int = 30):
    return db.get_recent_events(limit)


@app.post("/api/slots/{name}/activate")
def api_activate(name: str):
    db.activate_slot(name, True)
    return {"ok": True, "slot": name, "active": True}


@app.post("/api/slots/{name}/deactivate")
def api_deactivate(name: str):
    db.activate_slot(name, False)
    return {"ok": True, "slot": name, "active": False}


@app.post("/api/promote")
def api_promote():
    try:
        db.promote_shadow_to_current()
        return {"ok": True, "message": "Shadow promoted to current"}
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc))
