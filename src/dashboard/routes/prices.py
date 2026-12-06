"""Model price table API (``/api/v1/prices``, admin only — ken #1261).

The table values LLM usage at display time (:mod:`dashboard.pricing`). Rows come from
``kenboard prices sync`` (LiteLLM) or from an admin through these routes (``source =
'manual'``, which sync never overwrites).
"""

from typing import Any

from flask import Blueprint, jsonify, request
from flask.typing import ResponseReturnValue

from dashboard import db
from dashboard.auth_user import api_admin_required
from dashboard.models.price import PriceManual
from dashboard.pricing import PRICE_FIELDS
from dashboard.routes.usage import _principal_name

bp = Blueprint("prices", __name__, url_prefix="/api/v1/prices")


@bp.before_request
def _require_admin() -> None:
    """Refuse non-admin callers on every ``/api/v1/prices`` route."""
    api_admin_required()


def _json_row(row: dict[str, Any]) -> dict[str, Any]:
    """A ``model_prices`` row with JSON-friendly values."""
    out = row.copy()
    for f in PRICE_FIELDS:
        out[f] = None if row[f] is None else float(row[f])
    out["valid_from"] = str(row["valid_from"])
    out["created_at"] = str(row["created_at"])
    return out


@bp.route("", methods=["GET"])
def list_prices() -> ResponseReturnValue:
    """Every price row (history included) and the models that have usage."""
    conn = db.get_connection()
    queries = db.load_queries()
    try:
        prices = [_json_row(r) for r in queries.price_get_all(conn)]
        used = [
            {"provider": r["provider"], "model": r["model"], "tokens": int(r["tokens"])}
            for r in queries.usage_models(conn)
        ]
    finally:
        conn.close()
    return jsonify({"prices": prices, "used": used})


@bp.route("", methods=["POST"])
def set_price() -> ResponseReturnValue:
    """Record a manual price; replaces the row of the same model and day."""
    data = PriceManual(**(request.get_json(silent=True) or {}))
    conn = db.get_connection()
    queries = db.load_queries()
    try:
        queries.price_upsert(
            conn,
            **data.model_dump(),
            source="manual",
            created_by=_principal_name() or "admin",
        )
    finally:
        conn.close()
    return jsonify({"ok": True}), 201


@bp.route("/<int:price_id>", methods=["DELETE"])
def delete_price(price_id: int) -> ResponseReturnValue:
    """Delete a price row (e.g. a manual price, to let sync take over again)."""
    conn = db.get_connection()
    queries = db.load_queries()
    try:
        if not queries.price_get_by_id(conn, id=price_id):
            return jsonify({"error": "Price not found"}), 404
        queries.price_delete(conn, id=price_id)
    finally:
        conn.close()
    return jsonify({"ok": True})
