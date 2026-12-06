"""``kenboard prices sync`` — import of LiteLLM's price map (ken #1261)."""

from __future__ import annotations

import io
import json
from datetime import date
from decimal import Decimal

import pytest
from click.testing import CliRunner

from dashboard import prices_sync
from dashboard.cli_prices import show, sync
from dashboard.prices_sync import (
    SyncError,
    litellm_prices,
    plan_sync,
    read_map,
    report,
)
from dashboard.pricing import FIRST_VALID_FROM

OPUS = {
    "litellm_provider": "anthropic",
    "mode": "chat",
    "input_cost_per_token": 4e-06,
    "output_cost_per_token": 2e-05,
    "cache_read_input_token_cost": 2e-07,
    "cache_creation_input_token_cost": 5e-06,
    "cache_creation_input_token_cost_above_1hr": 8e-06,
}
OPUS_MTOK = {
    "input_per_mtok": Decimal(4),
    "output_per_mtok": Decimal(20),
    "cache_read_per_mtok": Decimal("0.2"),
    "cache_write_per_mtok": Decimal(5),
    "cache_write_1h_per_mtok": Decimal(8),
}
KEY = ("anthropic", "claude-opus-5-5")
TODAY = date(2026, 12, 6)


def _stored(valid_from=FIRST_VALID_FROM, source="litellm", **rates):
    return (
        {
            "provider": "anthropic",
            "model": "claude-opus-5-5",
            "valid_from": valid_from,
            "source": source,
        }
        | {k: Decimal(v) for k, v in OPUS_MTOK.items()}
        | rates
    )


class TestLitellmPrices:
    def test_per_token_to_per_mtok(self):
        found = litellm_prices({"claude-opus-5-5": OPUS}, ["anthropic"])
        assert found == {KEY: OPUS_MTOK}

    def test_filters(self):
        data = {
            "claude-opus-5-5": OPUS,
            "gpt-x": OPUS | {"litellm_provider": "openai"},  # provider not wanted
            "claude-embed": OPUS | {"mode": "embedding"},
            "anthropic/sub/path": OPUS,
            "claude-<x>": OPUS,
            "claude-free": {"litellm_provider": "anthropic"},  # no price at all
            "sample_spec": "not a dict",
        }
        assert list(litellm_prices(data, ["anthropic"])) == [KEY]

    def test_prefix_stripped_bare_key_wins(self):
        prefixed = OPUS | {"output_cost_per_token": 9e-06}
        data = {"claude-opus-5-5": OPUS, "anthropic/claude-opus-5-5": prefixed}
        assert litellm_prices(data, ["anthropic"])[KEY]["output_per_mtok"] == 20
        alone = litellm_prices({"anthropic/claude-opus-5-5": prefixed}, ["anthropic"])
        assert alone[KEY]["output_per_mtok"] == 9

    @pytest.mark.parametrize("bad", [None, True, -1, "abc", float("nan"), [1]])
    def test_invalid_rate_is_unknown(self, bad):
        found = litellm_prices(
            {"claude-opus-5-5": OPUS | {"cache_read_input_token_cost": bad}},
            ["anthropic"],
        )
        assert found[KEY]["cache_read_per_mtok"] is None

    def test_not_a_map(self):
        assert litellm_prices(["x"], ["anthropic"]) == {}


class TestPlan:
    def test_first_price_covers_history(self):
        plan = plan_sync({KEY: OPUS_MTOK}, [], [KEY], TODAY)
        assert plan.writes == [(KEY, FIRST_VALID_FROM, OPUS_MTOK)]
        assert plan.added == [KEY]

    def test_unchanged(self):
        plan = plan_sync({KEY: OPUS_MTOK}, [_stored()], [KEY], TODAY)
        assert (plan.writes, plan.unchanged) == ([], 1)

    def test_changed_applies_from_today(self):
        cheaper = OPUS_MTOK | {"output_per_mtok": Decimal(15)}
        old = _stored(valid_from=date(2026, 1, 1), output_per_mtok=Decimal(25))
        plan = plan_sync({KEY: cheaper}, [old, _stored()], [], TODAY)
        assert plan.writes == [(KEY, TODAY, cheaper)]
        assert plan.changed == [KEY]

    def test_manual_wins(self):
        manual = _stored(valid_from=date(2026, 3, 1), source="manual")
        plan = plan_sync(
            {KEY: OPUS_MTOK | {"input_per_mtok": Decimal(1)}},
            [_stored(), manual],
            [],
            TODAY,
        )
        assert (plan.writes, plan.manual) == ([], [KEY])

    def test_unpriced_used_models(self):
        other = ("anthropic", "mystery")
        plan = plan_sync({}, [_stored()], [KEY, other], TODAY)
        assert plan.unpriced == [other]

    def test_report(self):
        plan = plan_sync({KEY: OPUS_MTOK}, [], [("anthropic", "mystery")], TODAY)
        lines = report(plan, dry_run=True)
        assert lines[0] == "would add 1, would change 0, unchanged 0"
        assert "WARNING no price" in lines[-1]
        plan.changed, plan.manual = [KEY], [KEY]
        text = "\n".join(report(plan, dry_run=False))
        assert "price changed: anthropic/claude-opus-5-5" in text
        assert "kept (manual price wins)" in text


class TestReadAndFetch:
    def test_read_map(self, tmp_path):
        path = tmp_path / "m.json"
        path.write_text(json.dumps({"a": 1}))
        assert read_map(path) == {"a": 1}

    def test_read_errors(self, tmp_path, monkeypatch):
        with pytest.raises(SyncError, match="cannot read"):
            read_map(tmp_path / "missing.json")
        path = tmp_path / "m.json"
        path.write_text("{nope")
        with pytest.raises(SyncError, match="not JSON"):
            read_map(path)
        monkeypatch.setattr(prices_sync, "MAX_MAP_BYTES", 3)
        path.write_text("{}    ")
        with pytest.raises(SyncError, match="larger than"):
            read_map(path)

    def test_fetch_refuses_plain_http(self):
        with pytest.raises(SyncError, match="non-https"):
            prices_sync.fetch_map("http://example.invalid/m.json")

    def test_fetch(self, monkeypatch):
        class _Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        seen = {}

        def _urlopen(req, timeout):
            seen["ua"] = req.get_header("User-agent")
            return _Resp(b'{"ok": 1}')

        monkeypatch.setattr(prices_sync.urllib.request, "urlopen", _urlopen)
        assert prices_sync.fetch_map() == {"ok": 1}
        assert seen["ua"] == "kenboard"

    def test_fetch_unreachable(self, monkeypatch):
        def _urlopen(req, timeout):
            raise OSError("down")

        monkeypatch.setattr(prices_sync.urllib.request, "urlopen", _urlopen)
        with pytest.raises(SyncError, match="cannot fetch"):
            prices_sync.fetch_map()


# -- CLI against the test DB -----------------------------------------------------------


@pytest.fixture
def opus_usage(db, queries):
    """One task with Opus usage."""
    queries.cat_create(db, id="cat-p", name="C", color="var(--accent)", position=0)
    queries.proj_create(
        db,
        id="proj-p",
        cat_id="cat-p",
        name="P",
        acronym="PP",
        status="active",
        position=0,
        default_who="",
    )
    cur = db.cursor()
    cur.execute(
        "INSERT INTO tasks (project_id, title, description, status, who, due_date, "
        "position) VALUES ('proj-p', 'T', '', 'doing', '', NULL, 0)"
    )
    task_id = cur.lastrowid
    cur.execute(
        "INSERT INTO task_usage (task_id, harness, session_id, provider, model, "
        "output_tokens) VALUES (%s, 'claude-code', 's1', 'anthropic', "
        "'claude-opus-5-5', 1000000)",
        (task_id,),
    )
    return task_id


@pytest.fixture
def map_file(tmp_path):
    path = tmp_path / "litellm.json"
    path.write_text(json.dumps({"claude-opus-5-5": OPUS}))
    return path


class TestCli:
    @pytest.mark.usefixtures("opus_usage")
    def test_sync_then_show(self, app, db, queries, map_file):
        runner = CliRunner()
        dry = runner.invoke(sync, ["--file", str(map_file), "--dry-run"])
        assert dry.exit_code == 0, dry.output
        assert "would add 1" in dry.output
        assert list(queries.price_get_all(db)) == []

        r = runner.invoke(sync, ["--file", str(map_file)])
        assert r.exit_code == 0, r.output
        assert "providers: anthropic; 1 model(s) in map" in r.output
        assert "added 1, changed 0, unchanged 0" in r.output
        (row,) = queries.price_get_all(db)
        assert (row["source"], row["output_per_mtok"]) == ("litellm", Decimal(20))

        again = runner.invoke(sync, ["--file", str(map_file)])
        assert "added 0, changed 0, unchanged 1" in again.output

        shown = runner.invoke(show)
        assert "anthropic/claude-opus-5-5" in shown.output
        assert "litellm 2000-01-01" in shown.output

    def test_sync_without_usage(self, app, db, map_file):
        r = CliRunner().invoke(sync, ["--file", str(map_file)])
        assert "nothing to price" in r.output

    def test_sync_explicit_provider_and_bad_map(self, app, db, tmp_path):
        bad = tmp_path / "bad.json"
        bad.write_text("nope")
        r = CliRunner().invoke(sync, ["--provider", "anthropic", "--file", str(bad)])
        assert r.exit_code == 1
        assert "ERROR" in r.output

    def test_show_unpriced_and_empty(self, app, db, queries):
        assert "No usage recorded yet." in CliRunner().invoke(show).output

    @pytest.mark.usefixtures("opus_usage")
    def test_show_no_price(self, app, db):
        assert "NO PRICE" in CliRunner().invoke(show).output
