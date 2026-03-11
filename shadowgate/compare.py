"""
shadowgate response comparison — zero external dependencies.

Similarity is computed as a weighted blend of:
  1. Token Jaccard similarity of response text          (60%)
  2. Tool-call structural match (names + arg keys)     (30%)
  3. Finish reason match                               (10%)

Divergence threshold: similarity < 0.75 (configurable via env SHADOWGATE_DIVERGE_THRESHOLD)
"""

import json
import os
import re
from typing import Optional

DIVERGE_THRESHOLD = float(os.getenv("SHADOWGATE_DIVERGE_THRESHOLD", "0.75"))


def _tokenise(text: str) -> set[str]:
    """Lowercase word tokens, stripping punctuation."""
    text = text.lower()
    return set(re.findall(r"\b[a-z0-9_'-]{2,}\b", text))


def _jaccard(a: str, b: str) -> float:
    ta, tb = _tokenise(a), _tokenise(b)
    if not ta and not tb:
        return 1.0
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def _extract_content(response_json: str) -> str:
    """Pull the assistant message text from an OpenAI-compatible response."""
    try:
        data = json.loads(response_json)
        choices = data.get("choices", [])
        if not choices:
            return ""
        msg = choices[0].get("message", {})
        return msg.get("content") or ""
    except Exception:
        return response_json or ""


def _extract_tool_calls(response_json: str) -> list[dict]:
    """Extract tool call signatures (name + sorted arg keys) from a response."""
    try:
        data = json.loads(response_json)
        choices = data.get("choices", [])
        if not choices:
            return []
        msg = choices[0].get("message", {})
        raw_calls = msg.get("tool_calls") or []
        out = []
        for tc in raw_calls:
            fn = tc.get("function", {})
            name = fn.get("name", "")
            try:
                args = json.loads(fn.get("arguments", "{}"))
                arg_keys = tuple(sorted(args.keys()))
            except Exception:
                arg_keys = ()
            out.append({"name": name, "arg_keys": arg_keys})
        return out
    except Exception:
        return []


def _extract_finish_reason(response_json: str) -> Optional[str]:
    try:
        data = json.loads(response_json)
        choices = data.get("choices", [])
        if choices:
            return choices[0].get("finish_reason")
    except Exception:
        pass
    return None


def _tool_call_similarity(cur_json: str, shd_json: str) -> tuple[float, int]:
    """
    Returns (similarity_score, exact_match_flag).
    Compares ordered list of (name, sorted_arg_keys) tuples.
    """
    cur_calls = _extract_tool_calls(cur_json)
    shd_calls = _extract_tool_calls(shd_json)

    if not cur_calls and not shd_calls:
        return 1.0, 1  # neither used tools — equivalent

    if not cur_calls or not shd_calls:
        return 0.0, 0  # one used tools, other didn't

    # compare by set of call signatures (order-insensitive)
    cur_sigs = {(c["name"], c["arg_keys"]) for c in cur_calls}
    shd_sigs = {(c["name"], c["arg_keys"]) for c in shd_calls}
    if cur_sigs == shd_sigs:
        return 1.0, 1
    if not cur_sigs and not shd_sigs:
        return 1.0, 1

    j = len(cur_sigs & shd_sigs) / len(cur_sigs | shd_sigs)
    return j, 0


def compare(cur_response_json: str, shd_response_json: str) -> dict:
    """
    Full comparison between current and shadow responses.

    Returns:
        {
          "similarity": float,       # overall 0.0-1.0
          "diverged": bool,
          "tool_match": int,         # 1/0
          "text_jaccard": float,
          "tool_score": float,
          "finish_match": float,
          "cur_text": str,
          "shd_text": str,
        }
    """
    cur_text = _extract_content(cur_response_json)
    shd_text = _extract_content(shd_response_json)

    text_sim = _jaccard(cur_text, shd_text)
    tool_sim, tool_match = _tool_call_similarity(cur_response_json, shd_response_json)

    cur_finish = _extract_finish_reason(cur_response_json)
    shd_finish = _extract_finish_reason(shd_response_json)
    finish_sim = 1.0 if cur_finish == shd_finish else 0.0

    # weighted blend
    similarity = (text_sim * 0.60) + (tool_sim * 0.30) + (finish_sim * 0.10)

    return {
        "similarity": round(similarity, 4),
        "diverged": similarity < DIVERGE_THRESHOLD,
        "tool_match": tool_match,
        "text_jaccard": round(text_sim, 4),
        "tool_score": round(tool_sim, 4),
        "finish_match": finish_sim,
        "cur_text": cur_text[:500],
        "shd_text": shd_text[:500],
    }
