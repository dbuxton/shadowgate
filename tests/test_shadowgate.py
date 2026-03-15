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


# ═══════════════════════════════════════════════════════════════════════════════
# SUITE DB TESTS
# ═══════════════════════════════════════════════════════════════════════════════

class TestSuiteDb:
    def test_create_suite(self):
        from shadowgate import db
        sid = db.create_suite("my-suite", "A test suite")
        assert isinstance(sid, int)
        suite = db.get_suite_by_name("my-suite")
        assert suite is not None
        assert suite["name"] == "my-suite"
        assert suite["description"] == "A test suite"

    def test_create_suite_without_description(self):
        from shadowgate import db
        db.create_suite("bare-suite")
        suite = db.get_suite_by_name("bare-suite")
        assert suite is not None
        assert suite["description"] is None

    def test_get_suite_missing(self):
        from shadowgate import db
        assert db.get_suite_by_name("nonexistent") is None

    def test_list_suites(self):
        from shadowgate import db
        db.create_suite("alpha")
        db.create_suite("beta")
        suites = db.list_suites()
        names = {s["name"] for s in suites}
        assert {"alpha", "beta"}.issubset(names)

    def test_delete_suite(self):
        from shadowgate import db
        db.create_suite("to-delete")
        found = db.delete_suite("to-delete")
        assert found is True
        assert db.get_suite_by_name("to-delete") is None

    def test_delete_suite_missing(self):
        from shadowgate import db
        found = db.delete_suite("ghost-suite")
        assert found is False

    def test_add_test_case(self):
        from shadowgate import db
        db.create_suite("case-suite")
        messages = [{"role": "user", "content": "Hello, world"}]
        cid = db.add_test_case("case-suite", "greet", messages)
        assert isinstance(cid, int)
        suite = db.get_suite_by_name("case-suite")
        cases = db.get_suite_cases(suite["id"])
        assert len(cases) == 1
        assert cases[0]["name"] == "greet"

    def test_add_test_case_with_assertions(self):
        import json as _json
        from shadowgate import db
        db.create_suite("assert-suite")
        messages = [{"role": "user", "content": "Say hello"}]
        assertions = [
            {"type": "must_contain", "value": "hello"},
            {"type": "must_not_contain", "value": "error"},
        ]
        db.add_test_case("assert-suite", "hello-case", messages, assertions)
        suite = db.get_suite_by_name("assert-suite")
        cases = db.get_suite_cases(suite["id"])
        stored = _json.loads(cases[0]["assertions_json"])
        assert len(stored) == 2
        assert stored[0]["type"] == "must_contain"

    def test_add_case_to_missing_suite(self):
        from shadowgate import db
        import pytest
        with pytest.raises(ValueError):
            db.add_test_case("ghost", "case", [{"role": "user", "content": "hi"}])

    def test_delete_test_case(self):
        from shadowgate import db
        db.create_suite("del-case-suite")
        db.add_test_case("del-case-suite", "remove-me", [{"role": "user", "content": "hi"}])
        found = db.delete_test_case("del-case-suite", "remove-me")
        assert found is True
        suite = db.get_suite_by_name("del-case-suite")
        assert len(db.get_suite_cases(suite["id"])) == 0

    def test_export_suite(self):
        import json as _json
        from shadowgate import db
        db.create_suite("export-suite", "for export")
        db.add_test_case("export-suite", "c1",
                         [{"role": "user", "content": "ping"}],
                         [{"type": "must_contain", "value": "pong"}])
        data = db.export_suite("export-suite")
        assert data is not None
        assert data["name"] == "export-suite"
        assert len(data["cases"]) == 1
        assert data["cases"][0]["name"] == "c1"

    def test_import_suite(self):
        from shadowgate import db
        data = {
            "name": "imported-suite",
            "description": "imported",
            "cases": [
                {"name": "case-a", "messages": [{"role": "user", "content": "hi"}], "assertions": []},
                {"name": "case-b", "messages": [{"role": "user", "content": "bye"}], "assertions": []},
            ]
        }
        name, count = db.import_suite(data)
        assert name == "imported-suite"
        assert count == 2
        suite = db.get_suite_by_name("imported-suite")
        assert suite is not None

    def test_suite_run_lifecycle(self):
        from shadowgate import db
        db.create_suite("run-suite")
        suite = db.get_suite_by_name("run-suite")
        run_id = db.create_suite_run(suite["id"], "gpt-4o", "gpt-4o-mini")
        db.finalize_suite_run(run_id, 3, 2, 1, 0.92, "failed")
        runs = db.get_suite_runs("run-suite")
        assert len(runs) == 1
        r = runs[0]
        assert r["total"] == 3
        assert r["passed"] == 2
        assert r["failed"] == 1
        assert abs(r["similarity_avg"] - 0.92) < 0.001
        assert r["status"] == "failed"

    def test_suite_results_stored(self):
        import json as _json
        from shadowgate import db
        db.create_suite("results-suite")
        suite = db.get_suite_by_name("results-suite")
        cid = db.add_test_case("results-suite", "tc1", [{"role": "user", "content": "hi"}])
        run_id = db.create_suite_run(suite["id"], "gpt-4o")
        db.record_suite_result(
            run_id=run_id, case_id=cid, case_name="tc1",
            passed=1, similarity=0.95, diverged=0,
            cur_response='{"choices":[{"message":{"content":"hi"}}]}',
            shd_response=None,
            assertions_passed=["must_contain: 'hi'"],
            assertions_failed=[],
            error=None,
        )
        results = db.get_run_results(run_id)
        assert len(results) == 1
        assert results[0]["passed"] == 1
        assert _json.loads(results[0]["assertions_passed_json"]) == ["must_contain: 'hi'"]


# ═══════════════════════════════════════════════════════════════════════════════
# ASSERTION ENGINE TESTS
# ═══════════════════════════════════════════════════════════════════════════════

class TestAssertionEngine:
    def _resp(self, content="hello world", tools=None, finish="stop"):
        import json as _json
        msg = {"content": content, "tool_calls": None}
        if tools:
            msg["tool_calls"] = [
                {"function": {"name": t, "arguments": "{}"}} for t in tools
            ]
        return _json.dumps({
            "choices": [{"message": msg, "finish_reason": finish}]
        })

    def test_must_contain_pass(self):
        from shadowgate.suites import run_assertions
        passed, failed = run_assertions(
            [{"type": "must_contain", "value": "hello"}],
            self._resp("hello world")
        )
        assert len(passed) == 1
        assert len(failed) == 0

    def test_must_contain_fail(self):
        from shadowgate.suites import run_assertions
        passed, failed = run_assertions(
            [{"type": "must_contain", "value": "goodbye"}],
            self._resp("hello world")
        )
        assert len(failed) == 1
        assert "must_contain" in failed[0]

    def test_must_not_contain_pass(self):
        from shadowgate.suites import run_assertions
        passed, failed = run_assertions(
            [{"type": "must_not_contain", "value": "error"}],
            self._resp("all good here")
        )
        assert len(passed) == 1
        assert len(failed) == 0

    def test_must_not_contain_fail(self):
        from shadowgate.suites import run_assertions
        passed, failed = run_assertions(
            [{"type": "must_not_contain", "value": "error"}],
            self._resp("there was an error processing your request")
        )
        assert len(failed) == 1

    def test_must_use_tool_pass(self):
        from shadowgate.suites import run_assertions
        passed, failed = run_assertions(
            [{"type": "must_use_tool", "value": "search"}],
            self._resp(tools=["search"])
        )
        assert len(passed) == 1
        assert len(failed) == 0

    def test_must_use_tool_fail(self):
        from shadowgate.suites import run_assertions
        passed, failed = run_assertions(
            [{"type": "must_use_tool", "value": "search"}],
            self._resp()
        )
        assert len(failed) == 1

    def test_must_not_use_tool_pass(self):
        from shadowgate.suites import run_assertions
        passed, failed = run_assertions(
            [{"type": "must_not_use_tool", "value": "delete"}],
            self._resp(tools=["search"])
        )
        assert len(passed) == 1

    def test_must_not_use_tool_fail(self):
        from shadowgate.suites import run_assertions
        passed, failed = run_assertions(
            [{"type": "must_not_use_tool", "value": "delete"}],
            self._resp(tools=["delete"])
        )
        assert len(failed) == 1

    def test_similarity_above_pass(self):
        from shadowgate.suites import run_assertions
        passed, failed = run_assertions(
            [{"type": "similarity_above", "value": 0.8}],
            self._resp(),
            similarity=0.95
        )
        assert len(passed) == 1

    def test_similarity_above_fail(self):
        from shadowgate.suites import run_assertions
        passed, failed = run_assertions(
            [{"type": "similarity_above", "value": 0.9}],
            self._resp(),
            similarity=0.75
        )
        assert len(failed) == 1

    def test_similarity_skipped_without_shadow(self):
        from shadowgate.suites import run_assertions
        # similarity=None means no shadow, should not fail
        passed, failed = run_assertions(
            [{"type": "similarity_above", "value": 0.9}],
            self._resp(),
            similarity=None
        )
        assert len(failed) == 0
        assert "skipped" in passed[0].lower()

    def test_unknown_assertion_type(self):
        from shadowgate.suites import run_assertions
        passed, failed = run_assertions(
            [{"type": "does_not_exist", "value": "x"}],
            self._resp()
        )
        assert len(failed) == 1
        assert "unknown" in failed[0].lower()

    def test_multiple_assertions(self):
        from shadowgate.suites import run_assertions
        assertions = [
            {"type": "must_contain", "value": "hello"},
            {"type": "must_not_contain", "value": "error"},
            {"type": "must_contain", "value": "goodbye"},  # will fail
        ]
        passed, failed = run_assertions(assertions, self._resp("hello world"))
        assert len(passed) == 2
        assert len(failed) == 1


# ═══════════════════════════════════════════════════════════════════════════════
# DRY-RUN SUITE RUNNER TESTS
# ═══════════════════════════════════════════════════════════════════════════════

class TestSuiteRunner:
    def test_dry_run_suite_passes(self):
        from shadowgate import db
        from shadowgate.suites import run_suite
        db.create_suite("dr-suite")
        db.add_test_case("dr-suite", "greet",
                         [{"role": "user", "content": "hello"}])
        result = run_suite("dr-suite", dry_run=True)
        assert result["total"] == 1
        assert result["passed"] == 1
        assert result["status"] == "passed"

    def test_dry_run_with_must_contain_pass(self):
        from shadowgate import db
        from shadowgate.suites import run_suite
        db.create_suite("dr-assert-suite")
        db.add_test_case(
            "dr-assert-suite", "check",
            [{"role": "user", "content": "hello"}],
            [{"type": "must_contain", "value": "dry-run"}]  # dry-run returns "dry-run response"
        )
        result = run_suite("dr-assert-suite", dry_run=True)
        assert result["passed"] == 1

    def test_dry_run_with_must_contain_fail(self):
        from shadowgate import db
        from shadowgate.suites import run_suite
        db.create_suite("dr-fail-suite")
        db.add_test_case(
            "dr-fail-suite", "check",
            [{"role": "user", "content": "hello"}],
            [{"type": "must_contain", "value": "this-will-not-match"}]
        )
        result = run_suite("dr-fail-suite", dry_run=True)
        assert result["failed"] == 1
        assert result["status"] == "failed"

    def test_run_missing_suite(self):
        from shadowgate.suites import run_suite
        import pytest
        with pytest.raises(ValueError, match="not found"):
            run_suite("ghost-suite", dry_run=True)

    def test_run_empty_suite(self):
        from shadowgate import db
        from shadowgate.suites import run_suite
        import pytest
        db.create_suite("empty-suite")
        with pytest.raises(ValueError, match="no test cases"):
            run_suite("empty-suite", dry_run=True)

    def test_run_stores_results(self):
        from shadowgate import db
        from shadowgate.suites import run_suite
        db.create_suite("stored-suite")
        db.add_test_case("stored-suite", "c1", [{"role": "user", "content": "hi"}])
        result = run_suite("stored-suite", dry_run=True)
        runs = db.get_suite_runs("stored-suite")
        assert len(runs) == 1
        results = db.get_run_results(runs[0]["id"])
        assert len(results) == 1
        assert results[0]["case_name"] == "c1"

    def test_multiple_cases_dry_run(self):
        from shadowgate import db
        from shadowgate.suites import run_suite
        db.create_suite("multi-suite")
        for i in range(5):
            db.add_test_case(f"multi-suite", f"case-{i}",
                             [{"role": "user", "content": f"test {i}"}])
        result = run_suite("multi-suite", dry_run=True)
        assert result["total"] == 5
        assert result["passed"] == 5


# ═══════════════════════════════════════════════════════════════════════════════
# SUITE DASHBOARD API TESTS
# ═══════════════════════════════════════════════════════════════════════════════

class TestSuiteDashboardAPI:
    def test_suites_api_empty(self):
        from shadowgate.dashboard import dashboard_app
        client = TestClient(dashboard_app)
        r = client.get("/api/suites")
        assert r.status_code == 200
        assert r.json() == []

    def test_suites_api_with_data(self):
        from shadowgate import db
        from shadowgate.dashboard import dashboard_app
        db.create_suite("api-suite")
        client = TestClient(dashboard_app)
        r = client.get("/api/suites")
        assert r.status_code == 200
        data = r.json()
        assert any(s["name"] == "api-suite" for s in data)

    def test_suite_runs_api(self):
        from shadowgate import db
        from shadowgate.suites import run_suite
        from shadowgate.dashboard import dashboard_app
        db.create_suite("run-api-suite")
        db.add_test_case("run-api-suite", "c1", [{"role": "user", "content": "hi"}])
        run_suite("run-api-suite", dry_run=True)
        client = TestClient(dashboard_app)
        r = client.get("/api/suites/run-api-suite/runs")
        assert r.status_code == 200
        data = r.json()
        assert len(data) == 1
        assert data[0]["status"] == "passed"

    def test_suite_results_api(self):
        from shadowgate import db
        from shadowgate.suites import run_suite
        from shadowgate.dashboard import dashboard_app
        db.create_suite("results-api-suite")
        db.add_test_case("results-api-suite", "c1", [{"role": "user", "content": "hi"}])
        result = run_suite("results-api-suite", dry_run=True)
        run_id = result["run_id"]
        client = TestClient(dashboard_app)
        r = client.get(f"/api/suites/results-api-suite/runs/{run_id}/results")
        assert r.status_code == 200
        data = r.json()
        assert len(data) == 1
        assert data[0]["case_name"] == "c1"

    def test_suite_export_api(self):
        from shadowgate import db
        from shadowgate.dashboard import dashboard_app
        db.create_suite("export-api-suite")
        db.add_test_case("export-api-suite", "c1", [{"role": "user", "content": "hi"}])
        client = TestClient(dashboard_app)
        r = client.get("/api/suites/export-api-suite/export")
        assert r.status_code == 200
        data = r.json()
        assert data["name"] == "export-api-suite"
        assert len(data["cases"]) == 1

    def test_suite_export_missing(self):
        from shadowgate.dashboard import dashboard_app
        client = TestClient(dashboard_app)
        r = client.get("/api/suites/ghost-suite/export")
        assert r.status_code == 404

    def test_suites_page_renders(self):
        from shadowgate.dashboard import dashboard_app
        client = TestClient(dashboard_app)
        r = client.get("/suites")
        assert r.status_code == 200
        assert "shadowgate" in r.text
        assert "suites" in r.text.lower()

    def test_suite_detail_page_renders(self):
        from shadowgate.dashboard import dashboard_app
        client = TestClient(dashboard_app)
        r = client.get("/suites/my-suite")
        assert r.status_code == 200
        assert "shadowgate" in r.text
