"""Value LLM token usage with the model price table (ken #1261).

Tokens are stored raw (``task_usage``); prices live apart (``model_prices``) and are
applied here, at display time. A usage row is valued at the price of its (provider,
model) in force on the day its session started, so a price change never rewrites the
cost of past tasks. A row whose model has no price, or that has tokens in a bucket the
price leaves unknown, stays *unpriced*: the total then reads "at least", never a silent
zero.

The cost is the API list price. Under a subscription (Claude Pro/Max…) it is an API-
equivalent cost, not money spent.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from operator import itemgetter
from typing import Any

MTOK = Decimal(1_000_000)
# ``valid_from`` of a model's first price: it then covers every past session.
FIRST_VALID_FROM = date(2000, 1, 1)
# Price columns of ``model_prices``, USD per million tokens.
PRICE_FIELDS: tuple[str, ...] = (
    "input_per_mtok",
    "output_per_mtok",
    "cache_read_per_mtok",
    "cache_write_per_mtok",
    "cache_write_1h_per_mtok",
)
# Display thresholds of fmt_usd.
_CENT = Decimal("0.01")
_NO_CENTS_FROM = Decimal(100)
# Where to check a price by hand (shown next to every cost).
ANTHROPIC_PRICING_URL = "https://platform.claude.com/docs/about-claude/pricing"


def _int(row: Mapping[str, Any], key: str) -> int:
    """A counter of ``row``, 0 when absent."""
    return int(row.get(key) or 0)


def billed_buckets(row: Mapping[str, Any]) -> list[tuple[str, int]]:
    """``(price column, tokens)`` of a usage row, in disjoint billing buckets.

    ``reasoning_tokens`` is already inside ``output_tokens`` and
    ``cache_write_1h_tokens`` inside ``cache_write_tokens``: neither is counted twice.
    """
    cache_write = _int(row, "cache_write_tokens")
    cache_write_1h = min(_int(row, "cache_write_1h_tokens"), cache_write)
    return [
        ("input_per_mtok", _int(row, "input_tokens")),
        ("output_per_mtok", _int(row, "output_tokens")),
        ("cache_read_per_mtok", _int(row, "cache_read_tokens")),
        ("cache_write_per_mtok", cache_write - cache_write_1h),
        ("cache_write_1h_per_mtok", cache_write_1h),
    ]


def total_tokens(row: Mapping[str, Any]) -> int:
    """Every token a usage row consumed or produced (the disjoint buckets summed)."""
    return sum(tokens for _, tokens in billed_buckets(row))


def usage_day(row: Mapping[str, Any]) -> date:
    """The day whose price applies to a usage row: its session start."""
    for key in ("started_at", "updated_at"):
        value = row.get(key)
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
    return date.today()  # noqa: DTZ011 — no timestamp at all: price of today


class PriceBook:
    """The price history of every model, looked up by (provider, model, day)."""

    def __init__(self, rows: Iterable[Mapping[str, Any]]) -> None:
        """Index the ``model_prices`` rows by (provider, model), oldest first."""
        self._history: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
        for row in rows:
            self._history.setdefault((row["provider"], row["model"]), []).append(row)
        for prices in self._history.values():
            prices.sort(key=itemgetter("valid_from"))

    def price_for(
        self, provider: str, model: str, day: date
    ) -> Mapping[str, Any] | None:
        """The price of ``model`` in force on ``day``, or ``None``."""
        found = None
        for price in self._history.get((provider, model), []):
            if price["valid_from"] > day:
                break
            found = price
        return found


def row_cost(row: Mapping[str, Any], price: Mapping[str, Any] | None) -> Decimal | None:
    """USD cost of a usage row at ``price``; ``None`` when it cannot be valued."""
    if price is None:
        return None
    cost = Decimal(0)
    for column, tokens in billed_buckets(row):
        if not tokens:
            continue
        rate = price.get(column)
        if rate is None:
            return None
        cost += Decimal(tokens) * Decimal(rate) / MTOK
    return cost


@dataclass
class Cost:
    """What a set of usage rows costs, and what could not be valued."""

    usd: Decimal = Decimal(0)
    tokens: int = 0
    calls: int = 0
    priced_rows: int = 0
    unpriced: set[tuple[str, str]] = field(default_factory=set)

    def add(self, row: Mapping[str, Any], book: PriceBook) -> None:
        """Value one usage row and add it."""
        self.tokens += total_tokens(row)
        self.calls += _int(row, "calls")
        price = book.price_for(row["provider"], row["model"], usage_day(row))
        cost = row_cost(row, price)
        if cost is None:
            self.unpriced.add((row["provider"], row["model"]))
        else:
            self.usd += cost
            self.priced_rows += 1

    @property
    def complete(self) -> bool:
        """Every row was valued."""
        return not self.unpriced

    def as_json(self) -> dict[str, Any]:
        """The cost as JSON (``usd`` is ``None`` when nothing could be priced)."""
        return {
            "usd": round(float(self.usd), 6) if self.priced_rows else None,
            "complete": self.complete,
            "unpriced_models": [
                f"{provider}/{model}" if provider else model
                for provider, model in sorted(self.unpriced)
            ],
        }


def task_costs(rows: Iterable[Mapping[str, Any]], book: PriceBook) -> dict[int, Cost]:
    """The cost of every task present in ``rows`` (usage rows carrying ``task_id``)."""
    costs: dict[int, Cost] = {}
    for row in rows:
        costs.setdefault(int(row["task_id"]), Cost()).add(row, book)
    return costs


# -- Display --------------------------------------------------------------------------


def fmt_tokens(n: int) -> str:
    """``40458333`` → ``40.5M``: a token count at a glance."""
    for threshold, suffix in ((10**9, "G"), (10**6, "M"), (10**3, "k")):
        if n >= threshold:
            return f"{n / threshold:.1f}{suffix}"
    return str(n)


def fmt_usd(usd: Decimal) -> str:
    """``18.8`` → ``$18.80``; under a cent → ``<$0.01``; from $100 → no cents."""
    if usd < _CENT:
        return "<$0.01"
    if usd >= _NO_CENTS_FROM:
        return f"${usd:,.0f}"
    return f"${usd:.2f}"


def badge(cost: Cost | None) -> dict[str, str] | None:
    """Label and tooltip of the cost badge of a card; ``None`` without usage.

    ``≈ $18.80`` when every row is priced, ``≥ $12.00`` when some model has no price,
    ``40.5M tok`` when none has.
    """
    if cost is None or not cost.tokens:
        return None
    lines = [
        f"{fmt_tokens(cost.tokens)} tokens · {cost.calls} appels",
        "coût API équivalent (tarif public, hors abonnement)",
    ]
    if cost.unpriced:
        models = ", ".join(sorted(model for _, model in cost.unpriced))
        lines.append(f"sans prix : {models}")
    if not cost.priced_rows:
        label = f"{fmt_tokens(cost.tokens)} tok"
    else:
        label = ("≈ " if cost.complete else "≥ ") + fmt_usd(cost.usd)
    return {"label": label, "title": "\n".join(lines)}
