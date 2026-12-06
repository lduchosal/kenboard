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


# -- Cost (model price table) ---------------------------------------------------------


def _opus_price(db, queries, valid_from="2000-01-01", source="litellm", **rates):
    """Opus 5.5 list prices, USD per million tokens."""
    queries.price_upsert(
        db,
        provider="anthropic",
        model="claude-opus-5-5",
        valid_from=valid_from,
        input_per_mtok=rates.get("input", 4),
        output_per_mtok=rates.get("output", 20),
        cache_read_per_mtok=rates.get("cache_read", "0.2"),
        cache_write_per_mtok=rates.get("cache_write", 5),
        cache_write_1h_per_mtok=rates.get("cache_write_1h", 8),
        source=source,
        created_by="test",
    )


def _million(**overrides):
    """An entry with one million tokens in every bucket, half the writes 1h."""
    return _entry(
        input_tokens=10**6,
        output_tokens=10**6,
        reasoning_tokens=0,
        cache_read_tokens=10**6,
        cache_write_tokens=2 * 10**6,
        cache_write_1h_tokens=10**6,
        **overrides,
    )


class TestCacheWrite1h:
    def test_subset_of_cache_write(self):
        data = _entry(cache_write_tokens=5, cache_write_1h_tokens=6)
        with pytest.raises(ValidationError, match="subset of cache_write_tokens"):
            UsageEntry(**data)

    def test_stored_and_summed(self, client, board):
        task = board["proj-u"]
        _put(client, task, [_entry(cache_write_1h_tokens=79000)])
        body = client.get(f"/api/v1/tasks/{task}/usage").get_json()
        assert body["entries"][0]["cache_write_1h_tokens"] == 79000
        assert body["totals"]["cache_write_1h_tokens"] == 79000


class TestUsageCost:
    def test_priced(self, client, db, queries, board):
        _opus_price(db, queries)
        task = board["proj-u"]
        _put(client, task, [_million()])
        body = client.get(f"/api/v1/tasks/{task}/usage").get_json()
        # 4 + 20 + 0.2 + 5 (5 min) + 8 (1 h)
        assert body["cost"]["usd"] == pytest.approx(37.2)
        assert body["cost"]["complete"] is True
        assert body["cost"]["pricing_url"].startswith("https://")
        (opus,) = body["by_model"]
        assert opus["cost"]["usd"] == pytest.approx(37.2)
        assert opus["rates"]["cache_write_1h_per_mtok"] == 8
        assert opus["rates"]["valid_from"] == "2000-01-01"

    def test_price_of_the_session_day(self, client, db, queries, board):
        _opus_price(db, queries, output=25)
        _opus_price(db, queries, valid_from="2026-12-01", output=20)
        task = board["proj-u"]
        only_output = {
            "input_tokens": 0,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "cache_write_1h_tokens": 0,
        }
        _put(
            client,
            task,
            [
                _million(session_id="old", started_at="2026-11-28T10:00:00Z")
                | only_output,
                _million(
                    session_id="new",
                    started_at="2026-12-02T10:00:00Z",
                    ended_at="2026-12-02T11:00:00Z",
                )
                | only_output,
            ],
        )
        body = client.get(f"/api/v1/tasks/{task}/usage").get_json()
        assert body["cost"]["usd"] == pytest.approx(45)
        assert body["by_model"][0]["rates"]["output_per_mtok"] == 20  # latest session

    def test_unpriced_model(self, client, db, queries, board):
        _opus_price(db, queries)
        task = board["proj-u"]
        _put(client, task, [_million(), _entry(model="mystery")])
        body = client.get(f"/api/v1/tasks/{task}/usage").get_json()
        assert body["cost"]["complete"] is False
        assert body["cost"]["unpriced_models"] == ["anthropic/mystery"]
        mystery = next(m for m in body["by_model"] if m["model"] == "mystery")
        assert (mystery["cost"]["usd"], mystery["rates"]) == (None, None)

    def test_empty_table_no_cost(self, client, board):
        body = client.get(f"/api/v1/tasks/{board['proj-u']}/usage").get_json()
        assert body["cost"]["usd"] is None


class TestCostBadge:
    def test_category_page(self, client, db, queries, board):
        _opus_price(db, queries)
        _put(client, board["proj-u"], [_million()])
        html = client.get("/cat/cat-u.html").get_data(as_text=True)
        assert 'class="task-cost"' in html
        assert "≈ $37.20" in html
        assert "coût API équivalent" in html

    def test_index_doing_and_unpriced(self, client, board):
        _put(client, board["proj-u"], [_entry(model="mystery")])
        html = client.get("/").get_data(as_text=True)
        assert "110.6k tok" in html  # no price: tokens only
        assert "sans prix : mystery" in html

    def test_no_badge_without_usage(self, client, board):
        html = client.get("/cat/cat-u.html").get_data(as_text=True)
        assert 'class="task-cost"' not in html


# -- Price table API and admin page ------------------------------------------------------


def _manual(**overrides):
    body = {
        "provider": "anthropic",
        "model": "claude-opus-5-5",
        "valid_from": "2026-12-01",
        "input_per_mtok": "4",
        "output_per_mtok": "20",
    }
    body.update(overrides)
    return body


class TestPricesApi:
    def test_create_list_delete(self, client, db, board):
        _put(client, board["proj-u"], [_entry()])
        r = client.post("/api/v1/prices", json=_manual())
        assert r.status_code == 201
        listing = client.get("/api/v1/prices").get_json()
        (row,) = listing["prices"]
        assert (row["source"], row["output_per_mtok"]) == ("manual", 20.0)
        assert row["cache_write_1h_per_mtok"] is None
        assert listing["used"][0]["model"] == "claude-opus-5-5"
        assert client.delete(f"/api/v1/prices/{row['id']}").status_code == 200
        assert client.get("/api/v1/prices").get_json()["prices"] == []

    def test_same_day_replaces(self, client):
        client.post("/api/v1/prices", json=_manual())
        client.post("/api/v1/prices", json=_manual(output_per_mtok="15"))
        (row,) = client.get("/api/v1/prices").get_json()["prices"]
        assert row["output_per_mtok"] == 15.0

    @pytest.mark.parametrize(
        "bad",
        [
            {"input_per_mtok": None, "output_per_mtok": None},
            {"output_per_mtok": "-1"},
            {"model": "a/b"},
            {"model": "<x>"},
            {"valid_from": "demain"},
            {"surprise": 1},
        ],
    )
    def test_invalid_422(self, client, bad):
        assert client.post("/api/v1/prices", json=_manual(**bad)).status_code == 422

    def test_delete_unknown_404(self, client):
        assert client.delete("/api/v1/prices/999999").status_code == 404

    def test_admin_only(self, enforced_client, board, make_key):
        headers = make_key("proj-u", "write")
        assert enforced_client.get("/api/v1/prices", headers=headers).status_code == 403
        r = enforced_client.post("/api/v1/prices", json=_manual(), headers=headers)
        assert r.status_code == 403


class TestAdminPricesPage:
    def test_page(self, client, db, queries, board):
        _opus_price(db, queries)
        _put(client, board["proj-u"], [_entry(), _entry(model="mystery")])
        html = client.get("/admin/prices").get_data(as_text=True)
        assert "anthropic/claude-opus-5-5" in html
        assert "litellm depuis 2000-01-01" in html
        assert "aucun prix" in html  # mystery
        assert "prefillPrice('anthropic','mystery')" in html

    def test_empty(self, client):
        html = client.get("/admin/prices").get_data(as_text=True)
        assert "Aucun usage LLM" in html
        assert "kenboard prices sync" in html
