"""LLM token usage API routes (ken #1261).

``PUT /api/v1/tasks/<id>/usage`` receives the cumulative counters a harness collector
computed for one or more sessions; ``GET`` returns the stored rows plus totals. The
server is harness-agnostic: it validates the normalised contract
(:mod:`dashboard.models.usage`) and stores raw tokens, never prices.
"""

from contextlib import suppress
from typing import Any

from flask import Blueprint, g, jsonify, request
from flask.typing import ResponseReturnValue
from flask_login import current_user
from pymysql import Connection

from dashboard import db
from dashboard.auth_scopes import current_user_can_project
from dashboard.db import Queries
from dashboard.models.usage import COUNTER_FIELDS, TaskUsage, UsagePush, raw_json

bp = Blueprint("usage", __name__, url_prefix="/api/v1/tasks")

_TASK_NOT_FOUND = "Task not found"


def _principal_name() -> str:
    """Best-effort actor name for the ``reported_by`` column."""
    with suppress(RuntimeError, AttributeError):
        if current_user.is_authenticated:
            return getattr(current_user, "name", "") or ""
    with suppress(RuntimeError):
        return str(g.get("api_auth_principal") or "")
    return ""


def _sum(rows: list[dict[str, Any]]) -> dict[str, int]:
    """Sum the counters of ``rows``."""
    return {field: sum(int(r[field]) for r in rows) for field in COUNTER_FIELDS}


def _by_model(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group the counters per (provider, model): what a price table applies to."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault((row["provider"], row["model"]), []).append(row)
    return [
        {"provider": provider, "model": model} | _sum(group)
        for (provider, model), group in sorted(groups.items())
    ]


def _usage_body(conn: Connection, queries: Queries, task_id: int) -> dict[str, Any]:
    """Build the GET/PUT response: stored rows, totals and per-model totals."""
    rows = [
        TaskUsage(**row).model_dump(mode="json")
        for row in queries.usage_get_for_task(conn, task_id=task_id)
    ]
    return {
        "task_id": task_id,
        "entries": rows,
        "totals": _sum(rows),
        "by_model": _by_model(rows),
    }


@bp.route("/<int:task_id>/usage", methods=["GET"])
def get_usage(task_id: int) -> ResponseReturnValue:
    """Return the token usage recorded for a task (read scope required)."""
    conn = db.get_connection()
    queries = db.load_queries()
    try:
        task = queries.task_get_by_id(conn, id=task_id)
        if not task:
            return jsonify({"error": _TASK_NOT_FOUND}), 404
        if not current_user_can_project(task["project_id"], "read"):
            return jsonify({"error": "forbidden"}), 403
        return jsonify(_usage_body(conn, queries, task_id))
    finally:
        conn.close()


@bp.route("/<int:task_id>/usage", methods=["PUT"])
def put_usage(task_id: int) -> ResponseReturnValue:
    """Upsert the cumulative usage of one or more sessions (write scope required).

    Body: ``{"entries": [UsageEntry, ...]}``. Each entry replaces the row of its
    (harness, session_id, model) for this task; rows not mentioned are kept. Pushing
    the same session twice is therefore idempotent.
    """
    data = UsagePush(**(request.get_json(silent=True) or {}))
    conn = db.get_connection()
    queries = db.load_queries()
    try:
        task = queries.task_get_by_id(conn, id=task_id)
        if not task:
            return jsonify({"error": _TASK_NOT_FOUND}), 404
        if not current_user_can_project(task["project_id"], "write"):
            return jsonify({"error": "forbidden"}), 403
        reported_by = _principal_name()
        for entry in data.entries:
            queries.usage_upsert(
                conn,
                task_id=task_id,
                **entry.model_dump(exclude={"raw"}),
                raw=None if entry.raw is None else raw_json(entry.raw),
                reported_by=reported_by,
            )
        return jsonify(_usage_body(conn, queries, task_id))
    finally:
        conn.close()
