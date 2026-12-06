"""``kenboard prices`` — the model price table that values LLM usage (ken #1261).

``sync`` imports LiteLLM's public price map (:mod:`dashboard.prices_sync`); ``show``
lists the models that have usage with the price applied today. Manual prices are entered
in ``/admin/prices``.
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import click

from dashboard.cli import cli

_RATE_HEADERS = ("IN", "OUT", "CACHE_RD", "CACHE_WR", "CACHE_1H")
_SHOW_FORMAT = "{:<40} {:>7} {:>8} {:>8} {:>8} {:>8} {:>8}  {}"


@cli.group()
def prices() -> None:
    """Model price table (USD per million tokens) applied to LLM usage."""


@prices.command()
@click.option(
    "--provider",
    "providers",
    multiple=True,
    help="Provider to import (repeatable). Default: every provider that has usage.",
)
@click.option(
    "--file",
    "map_file",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Read the LiteLLM map from this file instead of downloading it.",
)
@click.option("--dry-run", is_flag=True, help="Show what would change, write nothing.")
def sync(providers: tuple[str, ...], map_file: Path | None, *, dry_run: bool) -> None:
    """Import list prices from LiteLLM's public price map.

    A model never priced is valued over its whole history; a changed price applies from
    today on; a manual price is kept. Exits 1 when the map cannot be read.
    """
    import dashboard.db as db_module
    from dashboard import prices_sync

    conn = db_module.get_connection()
    queries = db_module.load_queries()
    try:
        used = [(r["provider"], r["model"]) for r in queries.usage_models(conn)]
        wanted = set(providers) or {provider for provider, _ in used if provider}
        if not wanted:
            click.echo("No usage recorded yet and no --provider: nothing to price.")
            return
        try:
            data = (
                prices_sync.read_map(map_file) if map_file else prices_sync.fetch_map()
            )
        except prices_sync.SyncError as e:
            click.echo(f"ERROR {e}", err=True)
            sys.exit(1)
        found = prices_sync.litellm_prices(data, wanted)
        plan = prices_sync.plan_sync(
            found, queries.price_get_all(conn), used, date.today()  # noqa: DTZ011
        )
        if not dry_run:
            prices_sync.apply_plan(conn, queries, plan)
    finally:
        conn.close()
    click.echo(f"providers: {', '.join(sorted(wanted))}; {len(found)} model(s) in map")
    for line in prices_sync.report(plan, dry_run=dry_run):
        click.echo(line)


@prices.command()
def show() -> None:
    """List the models that have usage, with the price in force today."""
    import dashboard.db as db_module
    from dashboard.pricing import PRICE_FIELDS, PriceBook, fmt_tokens

    conn = db_module.get_connection()
    queries = db_module.load_queries()
    try:
        used = list(queries.usage_models(conn))
        book = PriceBook(queries.price_get_all(conn))
    finally:
        conn.close()
    if not used:
        click.echo("No usage recorded yet.")
        return
    today = date.today()  # noqa: DTZ011
    click.echo(_SHOW_FORMAT.format("MODEL", "TOKENS", *_RATE_HEADERS, "SOURCE"))
    for row in used:
        price = book.price_for(row["provider"], row["model"], today)
        name = f"{row['provider']}/{row['model']}"
        tokens = fmt_tokens(int(row["tokens"] or 0))
        if price is None:
            click.echo(_SHOW_FORMAT.format(name, tokens, *["-"] * 5, "NO PRICE"))
            continue
        rates = [
            "-" if price[f] is None else f"{float(price[f]):g}" for f in PRICE_FIELDS
        ]
        source = f"{price['source']} {price['valid_from']}"
        click.echo(_SHOW_FORMAT.format(name, tokens, *rates, source))
    click.echo("(USD per million tokens, price in force today)")
