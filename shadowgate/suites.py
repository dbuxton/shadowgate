"""
shadowgate synthetic test suite runner.

Defines test cases (message arrays + assertions) and runs them against
both model slots on demand — no live traffic required.

Assertions supported:
  {"type": "must_contain",     "value": "some text"}
  {"type": "must_not_contain", "value": "some text"}
  {"type": "must_use_tool",    "value": "tool_name"}
  {"type": "must_not_use_tool","value": "tool_name"}
  {"type": "similarity_above", "value": 0.85}   # only valid when shadow active
"""

import json
import os
import time
import urllib.error
import urllib.request
from typing import Optional

from . import db
from .compare import compare


# ── Assertion engine ──────────────────────────────────────────────────────────

def _get_content(response_json: str) -> str:
    try:
        data = json.loads(response_json)
        choices = data.get("choices", [])
        if choices:
            return choices[0].get("message", {}).get("content") or ""
    except Exception:
        pass
    return response_json or ""


def _get_tool_names(response_json: str) -> set[str]:
    try:
        data = json.loads(response_json)
        choices = data.get("choices", [])
        if choices:
            calls = choices[0].get("message", {}).get("tool_calls") or []
            return {c.get("function", {}).get("name", "") for c in calls}
    except Exception:
        pass
    return set()


def run_assertions(
    assertions: list[dict],
    cur_response: str,
    similarity: Optional[float] = None,
) -> tuple[list[str], list[str]]:
    """
    Returns (passed_descriptions, failed_descriptions).
    """
    passed = []
    failed = []

    content = _get_content(cur_response).lower()
    tool_names = _get_tool_names(cur_response)

    for a in assertions:
        kind = a.get("type", "")
        value = a.get("value", "")

        if kind == "must_contain":
            if str(value).lower() in content:
                passed.append(f"must_contain: '{value}'")
            else:
                failed.append(f"must_contain: '{value}' — not found in response")

        elif kind == "must_not_contain":
            if str(value).lower() not in content:
                passed.append(f"must_not_contain: '{value}'")
            else:
                failed.append(f"must_not_contain: '{value}' — found in response")

        elif kind == "must_use_tool":
            if str(value) in tool_names:
                passed.append(f"must_use_tool: '{value}'")
            else:
                failed.append(f"must_use_tool: '{value}' — not called (tools: {tool_names or 'none'})")

        elif kind == "must_not_use_tool":
            if str(value) not in tool_names:
                passed.append(f"must_not_use_tool: '{value}'")
            else:
                failed.append(f"must_not_use_tool: '{value}' — was called")

        elif kind == "similarity_above":
            threshold = float(value)
            if similarity is not None:
                if similarity >= threshold:
                    passed.append(f"similarity_above: {threshold} (got {similarity:.3f})")
                else:
                    failed.append(f"similarity_above: {threshold} — got {similarity:.3f}")
            else:
                # no shadow → skip similarity assertions
                passed.append(f"similarity_above: {threshold} (skipped — no shadow)")

        else:
            failed.append(f"unknown assertion type: '{kind}'")

    return passed, failed


# ── HTTP caller ───────────────────────────────────────────────────────────────

def _call_slot(slot: dict, messages: list[dict], timeout: int = 30) -> tuple[str, int, int]:
    """
    Call a model slot with the given messages.
    Returns (response_json, status_code, latency_ms).
    """
    api_key = os.environ.get(slot["api_key_env"], "")
    url = slot["base_url"].rstrip("/") + "/chat/completions"

    payload = {
        "model": slot["model"],
        "messages": messages,
    }

    # Apply system prompt override if set
    if slot.get("system_prompt"):
        # Prepend as system message if not already present
        has_system = any(m.get("role") == "system" for m in messages)
        if not has_system:
            payload["messages"] = [
                {"role": "system", "content": slot["system_prompt"]}
            ] + messages

    body = json.dumps(payload).encode()
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }

    req = urllib.request.Request(url, data=body, headers=headers, method="POST")

    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            latency_ms = int((time.time() - t0) * 1000)
            return resp.read().decode(), resp.status, latency_ms
    except urllib.error.HTTPError as e:
        latency_ms = int((time.time() - t0) * 1000)
        body_text = e.read().decode() if e.fp else str(e)
        return body_text, e.code, latency_ms
    except Exception as exc:
        latency_ms = int((time.time() - t0) * 1000)
        error_payload = json.dumps({"error": {"message": str(exc)}})
        return error_payload, 0, latency_ms


# ── Runner ────────────────────────────────────────────────────────────────────

def run_suite(
    suite_name: str,
    timeout: int = 30,
    dry_run: bool = False,
) -> dict:
    """
    Execute all test cases in a suite against current (and shadow) slots.

    Returns a summary dict:
        {
          "suite": str,
          "run_id": int,
          "total": int,
          "passed": int,
          "failed": int,
          "status": "passed"|"failed"|"error",
          "similarity_avg": float|None,
          "results": [...]
        }
    """
    db.init_db()

    suite = db.get_suite_by_name(suite_name)
    if not suite:
        raise ValueError(f"Suite '{suite_name}' not found")

    cases = db.get_suite_cases(suite["id"])
    if not cases:
        raise ValueError(f"Suite '{suite_name}' has no test cases")

    cur_slot = db.get_slot("current")
    shd_slot = db.get_slot("shadow")

    if not cur_slot and not dry_run:
        raise ValueError("No active 'current' slot configured. Run: shadowgate deploy current ...")

    cur_model = cur_slot["model"] if cur_slot else "dry-run"
    shd_model = shd_slot["model"] if shd_slot else None

    # Create the run record
    run_id = db.create_suite_run(suite["id"], cur_model, shd_model)

    results = []
    sim_scores = []
    total_passed = 0
    total_failed = 0

    for case in cases:
        messages = json.loads(case["messages_json"])
        assertions = json.loads(case.get("assertions_json") or "[]")

        cur_response = ""
        shd_response = None
        similarity = None
        diverged = False
        error = None

        if dry_run:
            # Fake response for testing flow without real API calls
            cur_response = json.dumps({
                "choices": [{"message": {"content": "dry-run response", "tool_calls": None},
                             "finish_reason": "stop"}],
                "model": cur_model,
                "usage": {"prompt_tokens": 10, "completion_tokens": 5}
            })
        else:
            if not cur_slot:
                error = "No current slot configured"
            else:
                resp_json, status, latency = _call_slot(cur_slot, messages, timeout)
                if status == 0 or status >= 500:
                    error = f"HTTP {status}: {resp_json[:200]}"
                    cur_response = resp_json
                else:
                    cur_response = resp_json

                if shd_slot and not error:
                    shd_json, shd_status, shd_latency = _call_slot(shd_slot, messages, timeout)
                    if shd_status > 0 and shd_status < 500:
                        shd_response = shd_json
                        cmp = compare(cur_response, shd_response)
                        similarity = cmp["similarity"]
                        diverged = cmp["diverged"]
                        sim_scores.append(similarity)

        # Run assertions (on current response)
        a_passed, a_failed = [], []
        if cur_response and not error:
            a_passed, a_failed = run_assertions(assertions, cur_response, similarity)

        case_passed = (not error) and (not a_failed)
        if case_passed:
            total_passed += 1
        else:
            total_failed += 1

        result = {
            "case_name": case["name"],
            "passed": case_passed,
            "similarity": similarity,
            "diverged": diverged,
            "assertions_passed": a_passed,
            "assertions_failed": a_failed,
            "error": error,
            "cur_response_preview": _get_content(cur_response)[:200] if cur_response else "",
            "shd_response_preview": _get_content(shd_response)[:200] if shd_response else None,
        }
        results.append(result)

        db.record_suite_result(
            run_id=run_id,
            case_id=case["id"],
            case_name=case["name"],
            passed=1 if case_passed else 0,
            similarity=similarity,
            diverged=1 if diverged else 0,
            cur_response=cur_response[:2000] if cur_response else "",
            shd_response=shd_response[:2000] if shd_response else None,
            assertions_passed=a_passed,
            assertions_failed=a_failed,
            error=error,
        )

    sim_avg = sum(sim_scores) / len(sim_scores) if sim_scores else None
    status = "passed" if total_failed == 0 else "failed"

    db.finalize_suite_run(run_id, total_passed + total_failed, total_passed, total_failed,
                          sim_avg, status)

    return {
        "suite": suite_name,
        "run_id": run_id,
        "cur_model": cur_model,
        "shd_model": shd_model,
        "total": total_passed + total_failed,
        "passed": total_passed,
        "failed": total_failed,
        "status": status,
        "similarity_avg": sim_avg,
        "results": results,
    }
