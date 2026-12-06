"""Cost badge of the task cards (ken #1261).

The category page and the dashboard value the LLM usage of the tasks they show with the
model price table (:mod:`dashboard.pricing`): one usage query and one price query per
page, priced in Python.
"""

from collections.abc import Iterable
from typing import Any

from pymysql import Connection

from dashboard.db import Queries
from dashboard.pricing import PriceBook, badge, task_costs


def attach_cost_badges(
    tasks: list[dict[str, Any]],
    queries: Queries,
    conn: Connection,
    usage_rows: Iterable[dict[str, Any]],
) -> None:
    """Set ``cost_badge`` (label + tooltip, or ``None``) on each task (#1261).

    ``usage_rows`` are the usage rows of ``tasks``; the price table is only read when
    there is usage to value.
    """
    rows = list(usage_rows)
    book = PriceBook(queries.price_get_all(conn)) if rows else PriceBook([])
    costs = task_costs(rows, book)
    for t in tasks:
        t["cost_badge"] = badge(costs.get(t["id"]))
