"""Valuing LLM usage with the model price table (ken #1261) — no DB."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

import pytest

from dashboard.pricing import (
    FIRST_VALID_FROM,
    Cost,
    PriceBook,
    badge,
    billed_buckets,
    fmt_tokens,
    fmt_usd,
    row_cost,
    task_costs,
    total_tokens,
    usage_day,
)


def _price(valid_from=FIRST_VALID_FROM, model="claude-opus-5-5", **rates):
    """Opus 5.5 list prices (USD / MTok), overridable."""
    base = {
        "input_per_mtok": Decimal(4),
        "output_per_mtok": Decimal(20),
        "cache_read_per_mtok": Decimal("0.2"),
        "cache_write_per_mtok": Decimal(5),
        "cache_write_1h_per_mtok": Decimal(8),
    }
    return (
        {
            "provider": "anthropic",
            "model": model,
            "valid_from": valid_from,
            "source": "litellm",
        }
        | base
        | rates
    )


def _row(task_id=1, model="claude-opus-5-5", started=datetime(2026, 12, 4), **counters):
    base = {
        "calls": 1,
        "input_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "cache_write_1h_tokens": 0,
    }
    return (
        {
            "task_id": task_id,
            "provider": "anthropic",
            "model": model,
            "started_at": started,
            "updated_at": started,
        }
        | base
        | counters
    )


class TestBuckets:
    def test_subsets_not_counted_twice(self):
        row = _row(
            output_tokens=100,
            reasoning_tokens=40,
            cache_write_tokens=50,
            cache_write_1h_tokens=30,
        )
        assert dict(billed_buckets(row)) == {
            "input_per_mtok": 0,
            "output_per_mtok": 100,
            "cache_read_per_mtok": 0,
            "cache_write_per_mtok": 20,
            "cache_write_1h_per_mtok": 30,
        }
        assert total_tokens(row) == 150

    def test_1h_clamped_and_optional(self):
        row = _row(cache_write_tokens=5, cache_write_1h_tokens=9)
        assert dict(billed_buckets(row))["cache_write_1h_per_mtok"] == 5
        legacy = _row(cache_write_tokens=5)
        del legacy["cache_write_1h_tokens"]
        assert dict(billed_buckets(legacy))["cache_write_per_mtok"] == 5


class TestUsageDay:
    def test_started_then_updated(self):
        assert usage_day({"started_at": datetime(2026, 1, 2, 23)}) == date(2026, 1, 2)
        assert usage_day({"started_at": None, "updated_at": date(2026, 3, 4)}) == date(
            2026, 3, 4
        )

    def test_no_timestamp_is_today(self):
        assert usage_day({}) == date.today()


class TestPriceBook:
    def test_price_in_force_on_the_day(self):
        old = _price(output_per_mtok=Decimal(25))
        new = _price(valid_from=date(2026, 6, 1))
        book = PriceBook([new, old])  # order of the rows does not matter
        assert book.price_for("anthropic", "claude-opus-5-5", date(2026, 5, 31)) is old
        assert book.price_for("anthropic", "claude-opus-5-5", date(2026, 6, 1)) is new

    def test_unknown_model_or_too_early(self):
        book = PriceBook([_price(valid_from=date(2026, 6, 1))])
        assert book.price_for("anthropic", "nope", date(2026, 7, 1)) is None
        assert book.price_for("anthropic", "claude-opus-5-5", date(2026, 1, 1)) is None
        assert book.price_for("openai", "claude-opus-5-5", date(2026, 7, 1)) is None


class TestRowCost:
    def test_every_bucket(self):
        row = _row(
            input_tokens=1_000_000,
            output_tokens=1_000_000,
            cache_read_tokens=1_000_000,
            cache_write_tokens=2_000_000,
            cache_write_1h_tokens=1_000_000,
        )
        assert row_cost(row, _price()) == Decimal("37.2")  # 4 + 20 + 0.2 + 5 + 8

    def test_no_price(self):
        assert row_cost(_row(output_tokens=1), None) is None

    def test_unknown_rate_with_tokens_is_unpriced(self):
        price = _price(cache_write_1h_per_mtok=None)
        assert (
            row_cost(_row(cache_write_tokens=1, cache_write_1h_tokens=1), price) is None
        )

    def test_unknown_rate_without_tokens_is_fine(self):
        price = _price(cache_write_1h_per_mtok=None)
        assert row_cost(_row(output_tokens=1_000_000), price) == Decimal(20)


class TestCost:
    def test_complete(self):
        book = PriceBook([_price()])
        costs = task_costs(
            [
                _row(task_id=1, output_tokens=1_000_000),
                _row(task_id=1, input_tokens=500_000, calls=2),
                _row(task_id=2, cache_read_tokens=10),
            ],
            book,
        )
        assert costs[1].usd == Decimal(22)
        assert (costs[1].tokens, costs[1].calls) == (1_500_000, 3)
        assert costs[1].as_json() == {
            "usd": 22.0,
            "complete": True,
            "unpriced_models": [],
        }

    def test_partial(self):
        cost = Cost()
        book = PriceBook([_price()])
        cost.add(_row(output_tokens=1_000_000), book)
        cost.add(_row(model="mystery", output_tokens=5), book)
        assert not cost.complete
        assert cost.as_json() == {
            "usd": 20.0,
            "complete": False,
            "unpriced_models": ["anthropic/mystery"],
        }

    def test_nothing_priced(self):
        cost = Cost()
        row = _row(model="mystery", output_tokens=5) | {"provider": ""}
        cost.add(row, PriceBook([]))
        assert cost.as_json() == {
            "usd": None,
            "complete": False,
            "unpriced_models": ["mystery"],
        }


class TestDisplay:
    @pytest.mark.parametrize(
        ("n", "label"),
        [
            (0, "0"),
            (999, "999"),
            (1500, "1.5k"),
            (40_458_333, "40.5M"),
            (2 * 10**9, "2.0G"),
        ],
    )
    def test_fmt_tokens(self, n, label):
        assert fmt_tokens(n) == label

    @pytest.mark.parametrize(
        ("usd", "label"),
        [
            ("0.004", "<$0.01"),
            ("0.01", "$0.01"),
            ("18.8", "$18.80"),
            ("99.994", "$99.99"),
            ("1234.5", "$1,234"),
        ],
    )
    def test_fmt_usd(self, usd, label):
        assert fmt_usd(Decimal(usd)) == label

    def test_badge_complete(self):
        cost = Cost()
        cost.add(_row(output_tokens=1_000_000), PriceBook([_price()]))
        b = badge(cost)
        assert b is not None
        assert b["label"] == "≈ $20.00"
        assert "1.0M tokens · 1 appels" in b["title"]
        assert "sans prix" not in b["title"]

    def test_badge_partial_and_unpriced(self):
        book = PriceBook([_price()])
        partial = Cost()
        partial.add(_row(output_tokens=1_000_000), book)
        partial.add(_row(model="mystery", output_tokens=5), book)
        assert partial.as_json()["usd"] == 20.0
        b = badge(partial)
        assert b is not None
        assert b["label"] == "≥ $20.00"
        assert "sans prix : mystery" in b["title"]
        none = Cost()
        none.add(_row(model="mystery", output_tokens=40_500_000), book)
        b = badge(none)
        assert b is not None
        assert b["label"] == "40.5M tok"

    def test_no_badge_without_usage(self):
        assert badge(None) is None
        assert badge(Cost()) is None
