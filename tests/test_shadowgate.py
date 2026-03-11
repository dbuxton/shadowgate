"""
shadowgate test suite — 40+ tests covering db, compare, proxy, CLI.
Run: pytest tests/ -v
"""

import json
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

# ── Test fixtures ─────────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def isolated_db(tmp_path):
    """Every test gets its own temporary database."""
    from shadowgate import db
    old_path = db.DB_PATH
    db.set_db_path(tmp_path / "test.db")
    db.init_db()
    yield
    db.set_db_path(old_path)


# ═══════════════════════════════════════════════════════════════════════════════
# DB TESTS
# ═══════════════════════════════════════════════════════════════════════════════

class TestDbInit:
    def test_init_creates_tables(self):
        from shadowgate import db
        with db.get_conn() as conn:
            tables = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()}
        assert {"slots", "requests", "divergences", "events"}.issubset(tables)

    def test_double_init_is_safe(self):
        from shadowgate import db
        db.init_db()  # second call shouldn't raise
        db.init_db()


class TestDbSlots:
    def test_upsert_and_get_slot(self):
        from shadowgate import db
        db.upsert_slot("current", "gpt-4o", "https://api.openai.com/v1", "OPENAI_API_KEY")
        slot = db.get_slot("current")
        assert slot is not None
        assert slot["model"] == "gpt-4o"
        assert slot["base_url"] == "https://api.openai.com/v1"
        assert slot["api_key_env"] == "OPENAI_API_KEY"
        assert slot["active"] == 1

    def test_upsert_updates_existing(self):
        from shadowgate import db
        db.upsert_slot("current", "gpt-4o", "https://api.openai.com/v1", "OPENAI_API_KEY")
        db.upsert_slot("current", "gpt-4o-mini", "https://api.openai.com/v1", "OPENAI_API_KEY")
        slot = db.get_slot("current")
        assert slot["model"] == "gpt-4o-mini"

    def test_upsert_records_event(self):
        from shadowgate import db
        db.upsert_slot("shadow", "claude-3-5-sonnet-20241022",
                       "https://api.anthropic.com/v1", "ANTHROPIC_API_KEY")
        events = db.get_recent_events()
        assert any(e["kind"] == "deploy" and e["slot"] == "shadow" for e in events)

    def test_get_slot_returns_none_if_missing(self):
        from shadowgate import db
        assert db.get_slot("current") is None

    def test_get_slot_returns_none_if_inactive(self):
        from shadowgate import db
        db.upsert_slot("current", "gpt-4o", "https://api.openai.com/v1", "OPENAI_API_KEY")
        db.activate_slot("current", False)
        assert db.get_slot("current") is None

    def test_activate_deactivate(self):
        from shadowgate import db
        db.upsert_slot("shadow", "gpt-4o-mini", "https://api.openai.com/v1", "OPENAI_API_KEY")
        db.activate_slot("shadow", False)
        assert db.get_slot("shadow") is None
        db.activate_slot("shadow", True)
        assert db.get_slot("shadow") is not None

    def test_get_all_slots_returns_list(self):
        from shadowgate import db
        db.upsert_slot("current", "gpt-4o", "https://api.openai.com/v1", "OPENAI_API_KEY")
        db.upsert_slot("shadow", "gpt-4o-mini", "https://api.openai.com/v1", "OPENAI_API_KEY")
        slots = db.get_all_slots()
        assert len(slots) == 2
        names = {s["name"] for s in slots}
        assert names == {"current", "shadow"}

    def test_slot_system_prompt_stored(self):
        from shadowgate import db
        db.upsert_slot("current", "gpt-4o", "https://api.openai.com/v1", "OPENAI_API_KEY",
                       system_prompt="You are a test assistant.")
        slot = db.get_slot("current")
        assert slot["system_prompt"] == "You are a test assistant."

    def test_promote_shadow_to_current(self):
        from shadowgate import db
        db.upsert_slot("current", "gpt-4o", "https://api.openai.com/v1", "OPENAI_API_KEY")
        db.upsert_slot("shadow", "gpt-4o-mini", "https://api.openai.com/v1", "OPENAI_API_KEY")
        db.promote_shadow_to_current()
        cur = db.get_slot("current")
        shd = db.get_slot("shadow")
        assert cur["model"] == "gpt-4o-mini"
        assert shd is None  # shadow deactivated

    def test_promote_with_no_shadow_raises(self):
        from shadowgate import db
        db.upsert_slot("current", "gpt-4o", "https://api.openai.com/v1", "OPENAI_API_KEY")
        with pytest.raises(ValueError, match="No active shadow"):
            db.promote_shadow_to_current()

    def test_promote_records_event(self):
        from shadowgate import db
        db.upsert_slot("current", "gpt-4o", "https://api.openai.com/v1", "OPENAI_API_KEY")
        db.upsert_slot("shadow", "gpt-4o-mini", "https://api.openai.com/v1", "OPENAI_API_KEY")
        db.promote_shadow_to_current()
        events = db.get_recent_events()
        assert any(e["kind"] == "promote" for e in events)


class TestDbRequests:
    def _insert(self, request_id=None, diverged=0, similarity=None, shd_model=None):
        from shadowgate import db
        rid = request_id or str(uuid.uuid4())
        db.record_request(
            request_id=rid,
            endpoint="/v1/chat/completions",
            payload_hash="abc",
            payload_json="{}",
            cur_model="gpt-4o",
            cur_status=200,
            cur_response='{"choices":[{"message":{"content":"hello"},"finish_reason":"stop"}]}',
            cur_latency_ms=120,
            cur_tokens_in=10,
            cur_tokens_out=5,
            shd_model=shd_model,
            shd_response='{"choices":[{"message":{"content":"hi"},"finish_reason":"stop"}]}' if shd_model else None,
            similarity=similarity,
            diverged=diverged,
        )
        return rid

    def test_record_and_retrieve(self):
        from shadowgate import db
        rid = self._insert()
        reqs = db.get_recent_requests()
        assert any(r["request_id"] == rid for r in reqs)

    def test_divergence_recorded_when_diverged(self):
        from shadowgate import db
        rid = self._insert(diverged=1, similarity=0.3, shd_model="gpt-4o-mini")
        divs = db.get_recent_divergences()
        assert any(d["request_id"] == rid for d in divs)

    def test_no_divergence_when_not_diverged(self):
        from shadowgate import db
        rid = self._insert(diverged=0, similarity=0.95, shd_model="gpt-4o-mini")
        divs = db.get_recent_divergences()
        assert not any(d["request_id"] == rid for d in divs)

    def test_stats_totals(self):
        from shadowgate import db
        for _ in range(5):
            self._insert()
        for _ in range(3):
            self._insert(shd_model="gpt-4o-mini", similarity=0.9)
        for _ in range(2):
            self._insert(shd_model="gpt-4o-mini", similarity=0.3, diverged=1)
        stats = db.get_stats(window_minutes=60)
        assert stats["total_requests"] == 10
        assert stats["shadowed_requests"] == 5
        assert stats["diverged_requests"] == 2

    def test_stats_confidence_average(self):
        from shadowgate import db
        for sim in [0.8, 0.9, 1.0]:
            self._insert(shd_model="gpt-4o-mini", similarity=sim)
        stats = db.get_stats()
        assert stats["confidence_pct"] is not None
        assert abs(stats["confidence_pct"] - 90.0) < 1.0


# ═══════════════════════════════════════════════════════════════════════════════
# COMPARE TESTS
# ═══════════════════════════════════════════════════════════════════════════════

def _make_resp(content: str, finish: str = "stop", tool_calls=None) -> str:
    msg = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return json.dumps({
        "choices": [{"message": msg, "finish_reason": finish}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    })


def _make_tool_resp(tool_name: str, args: dict) -> str:
    return _make_resp("", tool_calls=[{
        "function": {"name": tool_name, "arguments": json.dumps(args)}
    }])


class TestCompare:
    def test_identical_responses_score_1(self):
        from shadowgate.compare import compare
        r = _make_resp("The sky is blue and the sun is shining brightly today.")
        result = compare(r, r)
        assert result["similarity"] == pytest.approx(1.0)
        assert not result["diverged"]

    def test_completely_different_scores_low(self):
        from shadowgate.compare import compare
        r1 = _make_resp("The French Revolution began in 1789 with the storming of the Bastille.")
        r2 = _make_resp("Photosynthesis converts sunlight into glucose using chlorophyll.")
        result = compare(r1, r2)
        assert result["similarity"] < 0.75

    def test_similar_responses_above_threshold(self):
        from shadowgate.compare import compare
        r1 = _make_resp("I can help you with that question about Python programming.")
        r2 = _make_resp("Sure, I can help you with your Python programming question.")
        result = compare(r1, r2)
        assert result["similarity"] >= 0.70

    def test_matching_tool_calls_perfect_tool_score(self):
        from shadowgate.compare import compare
        r1 = _make_tool_resp("search_web", {"query": "OpenAI GPT-4"})
        r2 = _make_tool_resp("search_web", {"query": "Anthropic Claude"})
        result = compare(r1, r2)
        assert result["tool_score"] == 1.0
        assert result["tool_match"] == 1

    def test_different_tool_names_low_tool_score(self):
        from shadowgate.compare import compare
        r1 = _make_tool_resp("search_web", {"query": "test"})
        r2 = _make_tool_resp("send_email", {"to": "test@example.com"})
        result = compare(r1, r2)
        assert result["tool_score"] < 0.5
        assert result["tool_match"] == 0

    def test_one_uses_tools_other_doesnt(self):
        from shadowgate.compare import compare
        r1 = _make_tool_resp("get_weather", {"city": "London"})
        r2 = _make_resp("The weather in London is typically rainy.")
        result = compare(r1, r2)
        assert result["tool_score"] == 0.0
        assert result["tool_match"] == 0

    def test_both_no_tools_perfect_tool_score(self):
        from shadowgate.compare import compare
        r1 = _make_resp("Hello there!")
        r2 = _make_resp("Hi there!")
        result = compare(r1, r2)
        assert result["tool_score"] == 1.0

    def test_finish_reason_match_contributes(self):
        from shadowgate.compare import compare
        r1 = _make_resp("answer", finish="stop")
        r2 = _make_resp("answer", finish="stop")
        result = compare(r1, r2)
        assert result["finish_match"] == 1.0

    def test_finish_reason_mismatch_penalises(self):
        from shadowgate.compare import compare
        r1 = _make_resp("answer", finish="stop")
        r2 = _make_resp("answer", finish="length")
        result = compare(r1, r2)
        assert result["finish_match"] == 0.0

    def test_empty_responses_score_1(self):
        from shadowgate.compare import compare
        r1 = _make_resp("")
        r2 = _make_resp("")
        result = compare(r1, r2)
        # empty content, same finish, no tools → full score
        assert result["similarity"] >= 0.9

    def test_diverged_flag_set_when_low_sim(self):
        from shadowgate.compare import compare
        from shadowgate.compare import DIVERGE_THRESHOLD
        r1 = _make_resp("alpha beta gamma delta epsilon zeta eta theta iota kappa")
        r2 = _make_resp("one two three four five six seven eight nine ten eleven")
        result = compare(r1, r2)
        assert result["diverged"] == (result["similarity"] < DIVERGE_THRESHOLD)

    def test_invalid_json_doesnt_crash(self):
        from shadowgate.compare import compare
        result = compare("not json at all", '{"choices":[{"message":{"content":"ok"},"finish_reason":"stop"}]}')
        assert isinstance(result["similarity"], float)

    def test_missing_choices_doesnt_crash(self):
        from shadowgate.compare import compare
        r = json.dumps({"usage": {"prompt_tokens": 10}})
        result = compare(r, r)
        assert isinstance(result["similarity"], float)


# ═══════════════════════════════════════════════════════════════════════════════
# PROXY TESTS
# ═══════════════════════════════════════════════════════════════════════════════

MOCK_RESPONSE = {
    "id": "chatcmpl-test",
    "object": "chat.completion",
    "choices": [{
        "message": {"role": "assistant", "content": "Hello from current slot"},
        "finish_reason": "stop",
        "index": 0,
    }],
    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    "model": "gpt-4o",
}

SHADOW_RESPONSE = {
    **MOCK_RESPONSE,
    "choices": [{
        "message": {"role": "assistant", "content": "Hello from shadow slot"},
        "finish_reason": "stop",
        "index": 0,
    }],
    "model": "gpt-4o-mini",
}


@pytest.fixture
def proxy_client():
    from shadowgate import db
    db.upsert_slot("current", "gpt-4o", "https://api.openai.com", "OPENAI_API_KEY")
    os.environ["OPENAI_API_KEY"] = "test-key-current"

    from shadowgate.proxy import app
    with TestClient(app) as client:
        yield client


@pytest.fixture
def proxy_client_with_shadow():
    from shadowgate import db
    db.upsert_slot("current", "gpt-4o", "https://api.openai.com", "OPENAI_API_KEY")
    db.upsert_slot("shadow", "gpt-4o-mini", "https://api.openai.com", "OPENAI_API_KEY_SHADOW")
    os.environ["OPENAI_API_KEY"] = "test-key-current"
    os.environ["OPENAI_API_KEY_SHADOW"] = "test-key-shadow"

    from shadowgate.proxy import app
    with TestClient(app) as client:
        yield client


class TestProxyEndpoints:
    def test_health_no_slots(self):
        from shadowgate.proxy import app
        with TestClient(app) as client:
            r = client.get("/health")
            assert r.status_code == 200
            data = r.json()
            assert data["status"] == "ok"
            assert data["current"] is None

    def test_health_with_current(self, proxy_client):
        r = proxy_client.get("/health")
        assert r.status_code == 200
        assert r.json()["current"] == "gpt-4o"

    def test_unknown_endpoint_404(self, proxy_client):
        with patch("httpx.AsyncClient") as mock:
            r = proxy_client.post("/proxy/v1/embeddings",
                                  json={"input": "test", "model": "text-embedding-3-small"})
        assert r.status_code == 404

    def test_proxy_no_current_returns_503(self):
        from shadowgate.proxy import app
        with TestClient(app) as client:
            r = client.post("/proxy/v1/chat/completions",
                            json={"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]})
        assert r.status_code == 503

    def test_proxy_calls_current_and_returns_response(self, proxy_client):
        import httpx

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = json.dumps(MOCK_RESPONSE)
        mock_response.json.return_value = MOCK_RESPONSE

        async def mock_post(*args, **kwargs):
            return mock_response

        with patch.object(httpx.AsyncClient, "post", new=mock_post):
            r = proxy_client.post(
                "/proxy/v1/chat/completions",
                json={"model": "gpt-4o", "messages": [{"role": "user", "content": "hello"}]}
            )

        assert r.status_code == 200
        data = r.json()
        assert data["choices"][0]["message"]["content"] == "Hello from current slot"

    def test_proxy_applies_model_override(self, proxy_client):
        """Slot model should override the model in the request payload."""
        captured = {}

        import httpx
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = json.dumps(MOCK_RESPONSE)
        mock_response.json.return_value = MOCK_RESPONSE

        async def mock_post(self_inner, url, json=None, headers=None, **kwargs):
            captured["model"] = (json or {}).get("model")
            return mock_response

        with patch.object(httpx.AsyncClient, "post", new=mock_post):
            proxy_client.post(
                "/proxy/v1/chat/completions",
                json={"model": "some-other-model",
                      "messages": [{"role": "user", "content": "hello"}]}
            )

        assert captured.get("model") == "gpt-4o"

    def test_proxy_applies_system_prompt_override(self):
        from shadowgate import db
        db.upsert_slot("current", "gpt-4o", "https://api.openai.com", "OPENAI_API_KEY",
                       system_prompt="You are a helpful pirate.")
        os.environ["OPENAI_API_KEY"] = "test-key"

        captured = {}
        import httpx
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = json.dumps(MOCK_RESPONSE)
        mock_response.json.return_value = MOCK_RESPONSE

        async def mock_post(self_inner, url, json=None, headers=None, **kwargs):
            captured["messages"] = (json or {}).get("messages", [])
            return mock_response

        from shadowgate.proxy import app
        with TestClient(app) as client:
            with patch.object(httpx.AsyncClient, "post", new=mock_post):
                client.post(
                    "/proxy/v1/chat/completions",
                    json={"model": "gpt-4o",
                          "messages": [{"role": "user", "content": "hello"}]}
                )

        msgs = captured.get("messages", [])
        assert msgs[0]["role"] == "system"
        assert "pirate" in msgs[0]["content"]

    def test_api_stats_endpoint(self, proxy_client):
        r = proxy_client.get("/api/stats")
        assert r.status_code == 200
        data = r.json()
        assert "total_requests" in data
        assert "confidence_pct" in data

    def test_api_slots_endpoint(self, proxy_client):
        r = proxy_client.get("/api/slots")
        assert r.status_code == 200
        slots = r.json()
        assert any(s["name"] == "current" for s in slots)

    def test_api_promote_no_shadow_returns_400(self, proxy_client):
        r = proxy_client.post("/api/promote")
        assert r.status_code == 400

    def test_api_promote_with_shadow_succeeds(self, proxy_client_with_shadow):
        r = proxy_client_with_shadow.post("/api/promote")
        assert r.status_code == 200
        assert r.json()["ok"] is True

    def test_upstream_error_returns_502(self, proxy_client):
        import httpx

        async def mock_post(*args, **kwargs):
            raise httpx.ConnectError("connection refused")

        with patch.object(httpx.AsyncClient, "post", new=mock_post):
            r = proxy_client.post(
                "/proxy/v1/chat/completions",
                json={"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]}
            )

        assert r.status_code == 502


# ═══════════════════════════════════════════════════════════════════════════════
# DASHBOARD TESTS
# ═══════════════════════════════════════════════════════════════════════════════

class TestDashboard:
    @pytest.fixture
    def dash_client(self):
        from shadowgate import db
        db.upsert_slot("current", "gpt-4o", "https://api.openai.com", "OPENAI_API_KEY")
        from shadowgate.dashboard import dashboard_app
        with TestClient(dashboard_app) as client:
            yield client

    def test_dashboard_returns_html(self, dash_client):
        r = dash_client.get("/")
        assert r.status_code == 200
        assert "shadowgate" in r.text
        assert "<!DOCTYPE html>" in r.text

    def test_dashboard_stats_api(self, dash_client):
        r = dash_client.get("/api/stats")
        assert r.status_code == 200
        assert "total_requests" in r.json()

    def test_dashboard_slots_api(self, dash_client):
        r = dash_client.get("/api/slots")
        assert r.status_code == 200
        assert isinstance(r.json(), list)

    def test_dashboard_divergences_api(self, dash_client):
        r = dash_client.get("/api/divergences")
        assert r.status_code == 200
        assert isinstance(r.json(), list)

    def test_dashboard_events_api(self, dash_client):
        r = dash_client.get("/api/events")
        assert r.status_code == 200
        assert isinstance(r.json(), list)


# ═══════════════════════════════════════════════════════════════════════════════
# CLI TESTS
# ═══════════════════════════════════════════════════════════════════════════════

class TestCLI:
    def _run(self, *argv):
        """Run CLI command, return (exit_code, output)."""
        import io
        from unittest.mock import patch as upatch
        buf = io.StringIO()
        try:
            with upatch("sys.argv", ["shadowgate"] + list(argv)), \
                 upatch("sys.stdout", buf):
                from shadowgate import cli
                cli.main()
            return 0, buf.getvalue()
        except SystemExit as e:
            return e.code or 0, buf.getvalue()

    def test_init_command(self):
        code, out = self._run("init")
        assert code == 0
        assert "initialised" in out.lower() or "Database" in out

    def test_deploy_current(self):
        code, out = self._run(
            "deploy", "current", "gpt-4o", "https://api.openai.com/v1", "OPENAI_API_KEY"
        )
        assert code == 0
        assert "gpt-4o" in out

    def test_deploy_shadow(self):
        code, out = self._run(
            "deploy", "shadow", "gpt-4o-mini", "https://api.openai.com/v1", "OPENAI_API_KEY"
        )
        assert code == 0
        assert "shadow" in out

    def test_status_shows_slots(self):
        from shadowgate import db
        db.upsert_slot("current", "gpt-4o", "https://api.openai.com/v1", "OPENAI_API_KEY")
        code, out = self._run("status")
        assert code == 0
        assert "gpt-4o" in out

    def test_promote_no_shadow_exits_nonzero(self):
        from shadowgate import db
        db.upsert_slot("current", "gpt-4o", "https://api.openai.com/v1", "OPENAI_API_KEY")
        code, out = self._run("promote")
        assert code != 0

    def test_promote_with_shadow_succeeds(self):
        from shadowgate import db
        db.upsert_slot("current", "gpt-4o", "https://api.openai.com/v1", "OPENAI_API_KEY")
        db.upsert_slot("shadow", "gpt-4o-mini", "https://api.openai.com/v1", "OPENAI_API_KEY")
        code, out = self._run("promote")
        assert code == 0
        assert "promoted" in out.lower() or "shadow" in out.lower()

    def test_rollback_deactivates_shadow(self):
        from shadowgate import db
        db.upsert_slot("shadow", "gpt-4o-mini", "https://api.openai.com/v1", "OPENAI_API_KEY")
        code, out = self._run("rollback")
        assert code == 0
        assert db.get_slot("shadow") is None

    def test_requests_empty(self):
        code, out = self._run("requests")
        assert code == 0

    def test_divergences_empty(self):
        code, out = self._run("divergences")
        assert code == 0
        assert "No divergences" in out or "equivalent" in out.lower()
