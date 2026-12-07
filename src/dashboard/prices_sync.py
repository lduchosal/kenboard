"""Fill the model price table from LiteLLM's public price map (ken #1261).

``kenboard prices sync`` downloads BerriAI/litellm's
``model_prices_and_context_window.json`` (USD per token, community-maintained, the map
LiteLLM bills with) and records, for every model of the wanted providers, its price per
million tokens in ``model_prices``:

- a model never priced gets a row valid from :data:`~dashboard.pricing.FIRST_VALID_FROM`,
  so its whole history is valued;
- a price that changed gets a new row valid from today: past sessions keep the price of
  their day;
- a model whose latest row was entered by an admin (``source = 'manual'``) is left
  alone — a manual price wins until the admin deletes it.

Rows are only ever added (or the same-day row replaced), never rewritten. Tiered prices
(above 200k tokens of context, batch, regional) are ignored: the list price is applied.
"""

from __future__ import annotations

import json
import urllib.request
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from operator import itemgetter
from pathlib import Path
from typing import Any

from pymysql import Connection

from dashboard.db import Queries
from dashboard.models.usage import MODEL_MAX_LEN, PROVIDER_MAX_LEN
from dashboard.pricing import FIRST_VALID_FROM, MTOK, PRICE_FIELDS

LITELLM_URL = (
    "https://raw.githubusercontent.com/BerriAI/litellm/main/"
    "model_prices_and_context_window.json"
)
FETCH_TIMEOUT_SECONDS = 30
# The map is ~1.5 MB; refuse anything absurd rather than load it whole.
MAX_MAP_BYTES = 32 * 1024 * 1024
SOURCE = "litellm"
SYNC_ACTOR = "kenboard prices sync"
_QUANTUM = Decimal("0.000001")

# model_prices column → LiteLLM key (USD per token).
_LITELLM_KEYS: dict[str, str] = {
    "input_per_mtok": "input_cost_per_token",
    "output_per_mtok": "output_cost_per_token",
    "cache_read_per_mtok": "cache_read_input_token_cost",
    "cache_write_per_mtok": "cache_creation_input_token_cost",
    "cache_write_1h_per_mtok": "cache_creation_input_token_cost_above_1hr",
}
_CHAT_MODES = frozenset({None, "chat", "responses"})

Prices = dict[str, Decimal | None]
ModelKey = tuple[str, str]


class SyncError(Exception):
    """The price map could not be read."""


def fetch_map(url: str = LITELLM_URL, timeout: float = FETCH_TIMEOUT_SECONDS) -> object:
    """Download and parse the LiteLLM price map.

    Raises:
        SyncError: not https, unreachable, too large or not JSON.
    """
    if not url.startswith("https://"):
        msg = f"refusing a non-https price map URL: {url}"
        raise SyncError(msg)
    request = urllib.request.Request(url, headers={"User-Agent": "kenboard"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            raw = resp.read(MAX_MAP_BYTES + 1)
    except OSError as e:
        msg = f"cannot fetch {url}: {e}"
        raise SyncError(msg) from e
    return _parse(raw, url)


def read_map(path: Path) -> object:
    """Read a price map saved on disk (offline hosts, tests).

    Raises:
        SyncError: unreadable, too large or not JSON.
    """
    try:
        raw = path.read_bytes()
    except OSError as e:
        msg = f"cannot read {path}: {e}"
        raise SyncError(msg) from e
    return _parse(raw, str(path))


def _parse(raw: bytes, origin: str) -> object:
    """Decode the map, refusing an oversized one.

    Raises:
        SyncError: too large or not JSON.
    """
    if len(raw) > MAX_MAP_BYTES:
        msg = f"{origin}: price map larger than {MAX_MAP_BYTES} bytes"
        raise SyncError(msg)
    try:
        return json.loads(raw)
    except ValueError as e:
        msg = f"{origin}: not JSON ({e})"
        raise SyncError(msg) from e


def _per_mtok(value: object) -> Decimal | None:
    """USD per token → USD per million tokens; ``None`` if absent or invalid."""
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        per_token = Decimal(str(value))
    except InvalidOperation:
        return None
    if not per_token.is_finite() or per_token < 0:
        return None
    return (per_token * MTOK).quantize(_QUANTUM)


def _valid_model(model: str) -> bool:
    """A model name ``task_usage`` could hold (no path, no angle brackets)."""
    return (
        0 < len(model) <= MODEL_MAX_LEN
        and "/" not in model
        and not any(c in model for c in "<>")
    )


def litellm_prices(data: object, providers: Iterable[str]) -> dict[ModelKey, Prices]:
    """Prices per million tokens of the chat models of ``providers`` in the map.

    The key of an entry is its model name, sometimes prefixed by ``<provider>/``; the
    bare key wins when both exist.
    """
    wanted = {p for p in providers if p and len(p) <= PROVIDER_MAX_LEN}
    found: dict[ModelKey, Prices] = {}
    if not isinstance(data, dict):
        return found
    for key, entry in data.items():
        priced = _litellm_entry(key, entry, wanted)
        if priced is None:
            continue
        model_key, prices = priced
        if model_key in found and key != model_key[1]:
            continue  # a prefixed duplicate never replaces the bare key
        found[model_key] = prices
    return found


def _litellm_entry(
    key: object, entry: object, wanted: set[str]
) -> tuple[ModelKey, Prices] | None:
    """The (provider, model) and prices of one map entry; ``None`` if not kept."""
    if not isinstance(entry, dict) or not isinstance(key, str):
        return None
    provider = entry.get("litellm_provider")
    if provider not in wanted or entry.get("mode") not in _CHAT_MODES:
        return None
    model = key.removeprefix(f"{provider}/")
    if not _valid_model(model):
        return None
    prices = {col: _per_mtok(entry.get(src)) for col, src in _LITELLM_KEYS.items()}
    if prices["input_per_mtok"] is None is prices["output_per_mtok"]:
        return None
    return (provider, model), prices


def _stored(row: Mapping[str, Any]) -> Prices:
    """The prices of a ``model_prices`` row, as comparable Decimals."""
    return {
        col: None if row.get(col) is None else Decimal(row[col]).quantize(_QUANTUM)
        for col in PRICE_FIELDS
    }


@dataclass
class SyncPlan:
    """What a sync would write, and what it leaves alone."""

    writes: list[tuple[ModelKey, date, Prices]] = field(default_factory=list)
    added: list[ModelKey] = field(default_factory=list)
    changed: list[ModelKey] = field(default_factory=list)
    unchanged: int = 0
    manual: list[ModelKey] = field(default_factory=list)
    unpriced: list[ModelKey] = field(default_factory=list)


def plan_sync(
    found: Mapping[ModelKey, Prices],
    current: Iterable[Mapping[str, Any]],
    used: Iterable[ModelKey],
    today: date,
) -> SyncPlan:
    """Compare the map with the stored rows; list the rows to write.

    ``current`` are the ``model_prices`` rows, ``used`` the (provider, model) pairs that
    have usage (reported when neither the map nor the table prices them).
    """
    latest: dict[ModelKey, Mapping[str, Any]] = {}
    for row in sorted(current, key=itemgetter("valid_from")):
        latest[(row["provider"], row["model"])] = row
    plan = SyncPlan()
    for key, prices in sorted(found.items()):
        stored = latest.get(key)
        if stored is None:
            plan.writes.append((key, FIRST_VALID_FROM, prices))
            plan.added.append(key)
        elif _stored(stored) == prices:
            plan.unchanged += 1
        elif stored["source"] != SOURCE:
            plan.manual.append(key)
        else:
            plan.writes.append((key, max(today, stored["valid_from"]), prices))
            plan.changed.append(key)
    plan.unpriced = sorted(k for k in set(used) if k not in found and k not in latest)
    return plan


def apply_plan(conn: Connection, queries: Queries, plan: SyncPlan) -> None:
    """Write the rows of ``plan`` (insert, or replace the same-day row)."""
    for (provider, model), valid_from, prices in plan.writes:
        queries.price_upsert(
            conn,
            provider=provider,
            model=model,
            valid_from=valid_from,
            **prices,
            source=SOURCE,
            created_by=SYNC_ACTOR,
        )


def _names(keys: Iterable[ModelKey]) -> str:
    """``anthropic/claude-x, …`` for a report line."""
    return ", ".join(f"{p}/{m}" for p, m in keys)


def report(plan: SyncPlan, *, dry_run: bool) -> list[str]:
    """Human summary of a sync."""
    verb = "would add" if dry_run else "added"
    changed = "would change" if dry_run else "changed"
    summary = f"{verb} {len(plan.added)}, {changed} {len(plan.changed)}"
    lines = [f"{summary}, unchanged {plan.unchanged}"]
    if plan.changed:
        lines.append(f"  price changed: {_names(plan.changed)}")
    if plan.manual:
        lines.append(f"  kept (manual price wins): {_names(plan.manual)}")
    if plan.unpriced:
        lines.append(
            f"  WARNING no price (set one in /admin/prices): {_names(plan.unpriced)}"
        )
    return lines
