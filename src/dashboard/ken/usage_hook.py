"""``ken usage hook`` — Claude Code ``Stop`` / ``SessionEnd`` hook (ken #1261).

Claude Code runs the hook after every turn (``Stop``) and when the session ends
(``SessionEnd``), with a JSON object on stdin that names the session and its
transcript. The hook re-reads the transcript and pushes the cumulative usage of every
task the session worked on, so the board is never more than one turn behind and a
session that dies mid-task still has its usage recorded.

It runs on every turn, so it is built to be invisible:

- **silent**: nothing on stdout/stderr, one line per push in ``usage-hook.log``;
- **never blocking**: always exits 0 (exit 2 on ``Stop`` would make the agent go on);
- **cheap**: a task whose counters did not change since the last push is skipped
  (fingerprint per board/task/session), the network timeout is short and the first
  unreachable-board failure spools the rest without waiting again;
- **inert outside a kenboard project**: no ``ken.ini`` / ``.ken`` → nothing happens.

On ``SessionStart`` the same command runs ``ken usage sweep`` instead (at most once a
day, ``usage_sweep``). Installed by ``ken usage install-hook`` (``usage_install``).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

from dashboard.ken import usage_claude, usage_push
from dashboard.ken.config import KenConfig

HOOK_TIMEOUT_SECONDS = 3
_LOG_MAX_BYTES = 256 * 1024
_STATE_MAX_AGE_SECONDS = 35 * 24 * 3600  # transcripts are purged after 30 days


def cache_dir() -> Path:
    """Return ken's cache dir (``$XDG_CACHE_HOME/ken``), parent of the spool."""
    return usage_push.spool_dir().parent


def log_path() -> Path:
    """Return the hook's log file."""
    return cache_dir() / "usage-hook.log"


def _state_path(base_url: str, task_id: int, session_id: str) -> Path:
    """Fingerprint file of the last push of a (board, task, session)."""
    key = usage_push.payload_key(base_url, task_id, session_id)
    return cache_dir() / "usage-state" / key


def read_hook_input(stream: IO[str]) -> dict[str, Any]:
    """Parse the hook's stdin; ``{}`` when run by hand or on garbage."""
    if stream.isatty():
        return {}
    try:
        payload = json.load(stream)
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _transcript_of(payload: dict[str, Any]) -> Path | None:
    """The session's transcript, looked up by id (stdin, then environment).

    ``transcript_path`` from stdin is deliberately ignored: only transcripts found under
    Claude Code's projects directory are ever opened (``find_transcript``).
    """
    session = payload.get("session_id") or os.environ.get(usage_claude.SESSION_ENV)
    return usage_claude.find_transcript(str(session or ""))


def _fingerprint(entries: list[dict[str, Any]]) -> str:
    """Digest of a payload: equal digests mean nothing changed since the last push."""
    return hashlib.sha256(json.dumps(entries, sort_keys=True).encode()).hexdigest()


def _remember(path: Path, fingerprint: str, outcome: str) -> None:
    """Record the fingerprint (and outcome) of a payload the board answered."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(f"{fingerprint} {outcome}", encoding="utf-8")
    tmp.replace(path)  # atomic: async hooks of two turns may overlap


def payload_state(
    base_url: str, task_id: int, session_id: str, entries: list[dict[str, Any]]
) -> str:
    """``new`` / ``changed`` / the board's last answer (``ok``, ``rejected``)."""
    try:
        recorded = _state_path(base_url, task_id, session_id).read_text(
            encoding="utf-8"
        )
    except OSError:
        return "new"
    fingerprint, _, outcome = recorded.partition(" ")
    if fingerprint != _fingerprint(entries):
        return "changed"
    return outcome if outcome == "ok" else "rejected"


def _prune_state() -> None:
    """Forget fingerprints older than the transcripts they describe."""
    cutoff = time.time() - _STATE_MAX_AGE_SECONDS
    for path in (cache_dir() / "usage-state").glob("*"):
        with contextlib.suppress(OSError):
            if path.stat().st_mtime < cutoff:
                path.unlink()


@dataclass
class PushReport:
    """What a batch of hook pushes did."""

    lines: list[str] = field(default_factory=list)
    reachable: bool = True
    failures: int = 0


def push_session(
    cfg: KenConfig,
    usage: usage_claude.SessionUsage,
    *,
    event: str,
    retry_rejected: bool = False,
) -> PushReport:
    """Push the tasks of one session whose payload changed.

    A payload already answered is skipped: ``ok`` always, a refusal unless
    ``retry_rejected`` (the board may have been upgraded or the key fixed since). Once
    the board looks unreachable, the remaining payloads are spooled without another
    network wait.
    """
    report = PushReport()
    skipped = {"ok"} if retry_rejected else {"ok", "rejected"}
    for task_id in usage.task_ids():
        entries = usage.entries(task_id)
        if payload_state(cfg.base_url, task_id, usage.session_id, entries) in skipped:
            continue
        if report.reachable:
            outcome, detail = usage_push.send(
                cfg, task_id, entries, HOOK_TIMEOUT_SECONDS
            )
            report.reachable = outcome != "spooled"
        else:
            usage_push.spool(cfg, task_id, entries)
            outcome, detail = "spooled", "board unreachable"
        if outcome != "spooled":
            _remember(
                _state_path(cfg.base_url, task_id, usage.session_id),
                _fingerprint(entries),
                outcome,
            )
        report.failures += outcome != "ok"
        report.lines.append(
            f"{event} {usage.session_id} #{task_id} {outcome} "
            f"{usage_push.total_tokens(entries)} tokens {detail}".rstrip()
        )
    return report


def run_hook(cfg: KenConfig, payload: dict[str, Any]) -> list[str]:
    """Push the current session's changed task usage; return the log lines.

    A payload the board answered for good (``ok`` or ``rejected``) is not re-sent until
    its counters change — ``ken usage push`` always sends, ``ken usage sweep`` retries
    refusals.
    """
    if cfg.base_url_is_default:
        return []  # no ken.ini / .ken here: not a kenboard project
    transcript = _transcript_of(payload)
    if transcript is None:
        return []
    usage = usage_claude.session_usage(transcript)
    usage_push.replay_spool(cfg, HOOK_TIMEOUT_SECONDS)
    event = str(payload.get("hook_event_name") or "manual")
    lines = push_session(cfg, usage, event=event).lines
    _prune_state()
    return lines


def write_log(lines: list[str]) -> None:
    """Append timestamped lines to the log, keeping only its recent half when big."""
    if not lines:
        return
    path = log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    with path.open("a", encoding="utf-8") as fh:
        fh.writelines(f"{stamp} {line}\n" for line in lines)
    if path.stat().st_size > _LOG_MAX_BYTES:
        text = path.read_text(encoding="utf-8")
        recent = text[len(text) // 2 :]
        path.write_text(recent[recent.find("\n") + 1 :], encoding="utf-8")
