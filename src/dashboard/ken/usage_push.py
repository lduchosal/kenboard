"""Push token usage to the board, with a local spool (ken #1261).

``PUT /api/v1/tasks/<id>/usage`` is an idempotent upsert of cumulative counters, so a
push can be retried at will. Pushing must never break the agent's workflow: a failure
the board may recover from (network, 5xx, 429) is spooled under
``$XDG_CACHE_HOME/ken/usage/`` and replayed on the next push to the same board; a
definitive refusal (4xx) is reported once and dropped.

``auto_push`` is what ``ken move`` / ``ken update --status`` / ``ken done`` call after a
successful status change: inside a Claude Code session it pushes the task's usage
without any configuration (``CLAUDE_CODE_SESSION_ID``). ``KEN_USAGE=off`` disables it.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib import error as urllib_error
from urllib import request as urllib_request

import click

from dashboard.ken import usage_claude
from dashboard.ken.config import KenConfig
from dashboard.ken.http import _SSL_CTX, InsecureTransportError, _build_request

# Disables the automatic push of ``ken move|update|done``.
USAGE_ENV = "KEN_USAGE"
_RETRYABLE_STATUSES = frozenset({408, 425, 429})
_HTTP_SERVER_ERROR = 500
_TIMEOUT_SECONDS = 10


def spool_dir() -> Path:
    """Return the spool directory (``$XDG_CACHE_HOME/ken/usage``)."""
    base = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(base) / "ken" / "usage"


def enabled() -> bool:
    """Whether automatic pushes are on (``KEN_USAGE`` is not ``off``/``0``/…)."""
    return os.environ.get(USAGE_ENV, "").lower() not in ("off", "0", "false", "no")


def payload_key(base_url: str, task_id: int, session_id: str) -> str:
    """Stable file name stem of a (board, task, session) payload."""
    digest = hashlib.sha256(f"{base_url}|{task_id}|{session_id}".encode()).hexdigest()
    return digest[:24]


def _spool_path(base_url: str, task_id: int, session_id: str) -> Path:
    """One file per (board, task, session): a newer cumulative push replaces it."""
    return spool_dir() / f"{payload_key(base_url, task_id, session_id)}.json"


def session_of(entries: list[dict[str, Any]]) -> str:
    """Session of a payload (validated by the server, so read defensively)."""
    first = entries[0] if entries and isinstance(entries[0], dict) else {}
    return str(first.get("session_id", ""))


def spool(cfg: KenConfig, task_id: int, entries: list[dict[str, Any]]) -> None:
    """Keep a payload for a later retry (best effort, mode 0600)."""
    path = _spool_path(cfg.base_url, task_id, session_of(entries))
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"base_url": cfg.base_url, "task_id": task_id, "entries": entries}
    path.write_text(json.dumps(record), encoding="utf-8")
    path.chmod(0o600)


def send(
    cfg: KenConfig,
    task_id: int,
    entries: list[dict[str, Any]],
    timeout: float = _TIMEOUT_SECONDS,
) -> tuple[str, str]:
    """PUT ``entries`` for ``task_id``; never raises, never exits.

    Returns ``(outcome, detail)`` with outcome ``ok``, ``spooled`` (retryable failure,
    kept for later) or ``rejected`` (the board refused the payload for good).
    """
    url = f"{cfg.base_url}/api/v1/tasks/{task_id}/usage"
    try:
        req = _build_request(cfg, "PUT", url, {"entries": entries})
    except InsecureTransportError as e:
        return "rejected", str(e.reason)
    try:
        with urllib_request.urlopen(req, context=_SSL_CTX, timeout=timeout) as resp:
            resp.read()
    except urllib_error.HTTPError as e:
        with e:
            detail = f"HTTP {e.code}: {e.read().decode('utf-8', errors='replace')}"
        if e.code >= _HTTP_SERVER_ERROR or e.code in _RETRYABLE_STATUSES:
            spool(cfg, task_id, entries)
            return "spooled", detail
        return "rejected", detail
    except (urllib_error.URLError, OSError) as e:
        spool(cfg, task_id, entries)
        return "spooled", str(getattr(e, "reason", e))
    _spool_path(cfg.base_url, task_id, session_of(entries)).unlink(missing_ok=True)
    return "ok", ""


def replay_spool(cfg: KenConfig, timeout: float = _TIMEOUT_SECONDS) -> int:
    """Re-send the spooled payloads of this board; return how many went through.

    Stops at the first retryable failure: the board is still unreachable, and waiting
    for one timeout per spooled file would only stall the caller.
    """
    sent = 0
    for path in sorted(spool_dir().glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            path.unlink(missing_ok=True)
            continue
        if record.get("base_url") != cfg.base_url:
            continue  # another board: its own token will replay it
        outcome, _ = send(cfg, int(record["task_id"]), record["entries"], timeout)
        if outcome == "spooled":
            break
        if outcome == "rejected":
            path.unlink(missing_ok=True)
        sent += outcome == "ok"
    return sent


def total_tokens(entries: list[dict[str, Any]]) -> int:
    """Total tokens consumed by ``entries`` (disjoint buckets: a plain sum)."""
    keys = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
    return sum(int(e.get(k) or 0) for e in entries if isinstance(e, dict) for k in keys)


def report(
    task_id: int, entries: list[dict[str, Any]], outcome: str, detail: str
) -> None:
    """Print a one-line outcome on stderr (keeps ``--json`` stdout clean)."""
    if outcome == "ok":
        total = f"{total_tokens(entries):,}".replace(",", " ")
        click.echo(
            f"Usage: #{task_id} ← {len(entries)} model(s), {total} tokens", err=True
        )
    elif outcome == "spooled":
        click.echo(
            f"Warning: usage of #{task_id} not pushed ({detail}); spooled, "
            "replayed on the next push",
            err=True,
        )
    else:
        click.echo(
            f"Warning: usage of #{task_id} rejected by the board ({detail})", err=True
        )


def auto_push(cfg: KenConfig, task_id: int) -> None:
    """Push ``task_id``'s usage of the current Claude Code session, if there is one.

    Called after a successful status change. Silent outside Claude Code or when
    ``KEN_USAGE=off``; any unexpected error is downgraded to a warning — the status
    change already happened and must not look failed.
    """
    if not enabled():
        return
    transcript = usage_claude.find_transcript(
        os.environ.get(usage_claude.SESSION_ENV, "")
    )
    if transcript is None:
        return
    try:
        replay_spool(cfg)
        entries = usage_claude.session_usage(transcript).entries(task_id)
        if entries:
            report(task_id, entries, *send(cfg, task_id, entries))
    except Exception as e:  # noqa: BLE001 — never fail the status change
        print(f"Warning: usage push skipped ({type(e).__name__}: {e})", file=sys.stderr)
