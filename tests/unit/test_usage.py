"""LLM token usage per task (ken #1261).

Covers the normalised contract (:mod:`dashboard.models.usage`), the ``GET/PUT
/api/v1/tasks/<id>/usage`` routes, and the per-project api_key resolution that lets a
harness collector push with the board's key.
"""

from __future__ import annotations

import secrets
import uuid
from datetime import datetime

import pytest
from pydantic import ValidationError

from dashboard.auth_api_key import _hash_key
from dashboard.auth_resolve import _resolve_project_id
from dashboard.models.usage import RAW_MAX_BYTES, UsageEntry, UsagePush


def _entry(**overrides):
    """A valid entry for a Claude Code session on Opus."""
    body = {
        "harness": "claude-code",
        "harness_version": "2.1.336",
        "session_id": "cf72c077-04d4-4e41-8626-73725f7b055f",
        "provider": "anthropic",
        "model": "claude-opus-5-5",
        "calls": 3,
        "input_tokens": 6,
        "output_tokens": 4075,
        "reasoning_tokens": 961,
        "cache_read_tokens": 27163,
        "cache_write_tokens": 79395,
        "started_at": "2026-11-28T17:50:13Z",
        "ended_at": "2026-11-28T17:50:44Z",
    }
    body.update(overrides)
    return body


# -- Contract (no DB) ----------------------------------------------------------


class TestUsageEntry:
    def test_valid_entry(self):
        e = UsageEntry(**_entry())
        assert e.key() == (
            "claude-code",
            "cf72c077-04d4-4e41-8626-73725f7b055f",
            "claude-opus-5-5",
        )

    def test_aware_timestamps_stored_as_naive_utc(self):
        e = UsageEntry(**_entry(started_at="2026-11-28T18:50:13+01:00"))
        assert e.started_at == datetime(2026, 11, 28, 17, 50, 13)

    def test_reasoning_must_be_subset_of_output(self):
        data = _entry(output_tokens=10, reasoning_tokens=11)
        with pytest.raises(ValidationError, match="subset of output_tokens"):
            UsageEntry(**data)

    def test_negative_tokens_rejected(self):
        data = _entry(input_tokens=-1)
        with pytest.raises(ValidationError):
            UsageEntry(**data)

    def test_ended_before_started_rejected(self):
        data = _entry(
            started_at="2026-11-28T18:00:00Z", ended_at="2026-11-28T17:00:00Z"
        )
        with pytest.raises(ValidationError, match="precedes"):
            UsageEntry(**data)

    @pytest.mark.parametrize("field", ["harness", "session_id", "model"])
    def test_identifier_required(self, field):
        data = _entry(**{field: ""})
        with pytest.raises(ValidationError):
            UsageEntry(**data)

    @pytest.mark.parametrize(
        "field", ["harness", "session_id", "model", "provider", "harness_version"]
    )
    def test_angle_brackets_rejected(self, field):
        data = _entry(**{field: "<script>"})
        with pytest.raises(ValidationError):
            UsageEntry(**data)

    def test_column_width_enforced(self):
        data = _entry(model="m" * 129)
        with pytest.raises(ValidationError):
            UsageEntry(**data)

    def test_unknown_field_rejected(self):
        # A typo in a counter name must not silently drop the value.
        data = _entry(cache_creation_tokens=5)
        with pytest.raises(ValidationError):
            UsageEntry(**data)

    def test_raw_too_large_rejected(self):
        data = _entry(raw={"blob": "x" * RAW_MAX_BYTES})
        with pytest.raises(ValidationError, match="raw exceeds"):
            UsageEntry(**data)


class TestUsagePush:
    def test_duplicate_rows_rejected(self):
        entries = [_entry(), _entry()]
        with pytest.raises(ValidationError, match="duplicate"):
            UsagePush(entries=entries)

    def test_empty_rejected(self):
        with pytest.raises(ValidationError):
            UsagePush(entries=[])

    def test_same_session_two_models_ok(self):
        push = UsagePush(entries=[_entry(), _entry(model="claude-haiku-5-5")])
        assert len(push.entries) == 2


# -- Routes ------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _ensure_login_disabled(app):
    """Run the route tests with the auth middleware off (restored afterwards)."""
    prev = app.config.get("LOGIN_DISABLED")
    app.config["LOGIN_DISABLED"] = True
    yield
    app.config["LOGIN_DISABLED"] = prev


@pytest.fixture
def board(db, queries):
    """Seed two projects with one task each; return their ids."""
    queries.cat_create(db, id="cat-u", name="Cat", color="var(--accent)", position=0)
    cur = db.cursor()
    tasks = {}
    for i, proj in enumerate(["proj-u", "proj-other"]):
        queries.proj_create(
            db,
            id=proj,
            cat_id="cat-u",
            name=proj,
            acronym=f"P{i}",
            status="active",
            position=i,
            default_who="",
        )
        cur.execute(
            "INSERT INTO tasks (project_id, title, description, status, who, "
            "due_date, position) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (proj, "T", "", "doing", "Claude", None, 0),
        )
        tasks[proj] = cur.lastrowid
    return tasks


def _put(client, task_id, entries, headers=None):
    return client.put(
        f"/api/v1/tasks/{task_id}/usage", json={"entries": entries}, headers=headers
    )


class TestUsageRoutes:
    def test_get_empty(self, client, board):
        r = client.get(f"/api/v1/tasks/{board['proj-u']}/usage")
        assert r.status_code == 200
        body = r.get_json()
        assert body["entries"] == []
        assert body["totals"]["output_tokens"] == 0
        assert body["by_model"] == []

    def test_put_then_get(self, client, board):
        task = board["proj-u"]
        r = _put(client, task, [_entry(raw={"iterations": 3})])
        assert r.status_code == 200
        body = client.get(f"/api/v1/tasks/{task}/usage").get_json()
        assert len(body["entries"]) == 1
        row = body["entries"][0]
        assert row["output_tokens"] == 4075
        assert row["reported_by"] == "test"
        assert "raw" not in row
        assert body["totals"]["cache_write_tokens"] == 79395

    def test_repush_is_idempotent(self, client, board):
        # A collector re-sends the cumulative session: replace, never add.
        task = board["proj-u"]
        _put(client, task, [_entry(output_tokens=100, reasoning_tokens=0)])
        _put(client, task, [_entry(output_tokens=250, reasoning_tokens=0)])
        body = client.get(f"/api/v1/tasks/{task}/usage").get_json()
        assert len(body["entries"]) == 1
        assert body["totals"]["output_tokens"] == 250

    def test_other_rows_kept(self, client, board):
        task = board["proj-u"]
        _put(client, task, [_entry(session_id="s1")])
        _put(client, task, [_entry(session_id="s2")])
        body = client.get(f"/api/v1/tasks/{task}/usage").get_json()
        assert {e["session_id"] for e in body["entries"]} == {"s1", "s2"}
        assert body["totals"]["calls"] == 6

    def test_by_model_groups_sessions(self, client, board):
        task = board["proj-u"]
        _put(
            client,
            task,
            [
                _entry(session_id="s1"),
                _entry(session_id="s2"),
                _entry(
                    session_id="s1",
                    model="claude-haiku-5-5",
                    output_tokens=10,
                    reasoning_tokens=0,
                ),
            ],
        )
        by_model = client.get(f"/api/v1/tasks/{task}/usage").get_json()["by_model"]
        assert [m["model"] for m in by_model] == ["claude-haiku-5-5", "claude-opus-5-5"]
        assert by_model[1]["output_tokens"] == 2 * 4075

    def test_put_unknown_task_404(self, client, board):
        assert _put(client, 999_999, [_entry()]).status_code == 404

    def test_get_unknown_task_404(self, client, board):
        assert client.get("/api/v1/tasks/999999/usage").status_code == 404

    def test_put_invalid_body_422(self, client, board):
        r = _put(client, board["proj-u"], [_entry(reasoning_tokens=10**6)])
        assert r.status_code == 422

    def test_put_without_body_422(self, client, board):
        r = client.put(f"/api/v1/tasks/{board['proj-u']}/usage")
        assert r.status_code == 422

    def test_rows_deleted_with_task(self, client, db, board):
        task = board["proj-u"]
        _put(client, task, [_entry()])
        db.cursor().execute("DELETE FROM tasks WHERE id = %s", (task,))
        cur = db.cursor()
        cur.execute("SELECT COUNT(*) AS n FROM task_usage WHERE task_id = %s", (task,))
        assert cur.fetchone()["n"] == 0


# -- Per-project api_key ------------------------------------------------------------


class TestResolveUsagePath:
    def test_put_usage_resolves_task_project(self, app, board):
        path = f"/api/v1/tasks/{board['proj-u']}/usage"
        with app.test_request_context(path, method="PUT"):
            assert _resolve_project_id("PUT", path) == "proj-u"

    def test_get_usage_resolves_task_project(self, app, board):
        path = f"/api/v1/tasks/{board['proj-u']}/usage"
        with app.test_request_context(path):
            assert _resolve_project_id("GET", path) == "proj-u"

    def test_other_methods_unscoped(self, app, board):
        path = f"/api/v1/tasks/{board['proj-u']}/usage"
        with app.test_request_context(path, method="DELETE"):
            assert _resolve_project_id("DELETE", path) is None

    def test_unknown_task_unscoped(self, app, db):
        path = "/api/v1/tasks/424242/usage"
        with app.test_request_context(path, method="PUT"):
            assert _resolve_project_id("PUT", path) is None


@pytest.fixture
def enforced_client(app):
    """Test client with the auth middleware on."""
    app.config["LOGIN_DISABLED"] = False
    return app.test_client()


@pytest.fixture
def make_key(db, queries):
    """Create a per-project api_key and return its bearer header."""

    def _make(project_id: str, scope: str) -> dict[str, str]:
        plain = "kb_" + secrets.token_urlsafe(32)
        key_id = str(uuid.uuid4())
        queries.key_create(
            db,
            id=key_id,
            user_id=None,
            key_type=None,
            key_hash=_hash_key(plain),
            label="test",
            expires_at=None,
        )
        queries.key_scopes_add(
            db, api_key_id=key_id, project_id=project_id, scope=scope
        )
        return {"Authorization": f"Bearer {plain}"}

    return _make


class TestUsageWithApiKey:
    def test_write_key_pushes(self, enforced_client, board, make_key):
        headers = make_key("proj-u", "write")
        r = _put(enforced_client, board["proj-u"], [_entry()], headers=headers)
        assert r.status_code == 200
        assert r.get_json()["entries"][0]["reported_by"].startswith("key:")

    def test_read_key_reads_but_cannot_push(self, enforced_client, board, make_key):
        headers = make_key("proj-u", "read")
        task = board["proj-u"]
        assert (
            enforced_client.get(
                f"/api/v1/tasks/{task}/usage", headers=headers
            ).status_code
            == 200
        )
        assert (
            _put(enforced_client, task, [_entry()], headers=headers).status_code == 403
        )

    def test_key_of_other_project_denied(self, enforced_client, board, make_key):
        headers = make_key("proj-u", "write")
        r = _put(enforced_client, board["proj-other"], [_entry()], headers=headers)
        assert r.status_code == 403

    def test_no_token_401(self, enforced_client, board):
        assert _put(enforced_client, board["proj-u"], [_entry()]).status_code == 401
