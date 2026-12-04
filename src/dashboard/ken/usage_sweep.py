"""``ken usage sweep`` — catch up on the usage of the project's sessions (ken #1261).

The automatic pushes (status change, ``Stop`` hook) leave gaps: a session killed before
its last hook ran, a spooled payload never replayed because the project was not worked
on again, payloads refused before the board knew the route, sessions older than the
hook. Claude Code purges transcripts after 30 days, so ``sweep`` re-reads every
transcript of the project modified within ``--since`` days and pushes what the board
does not have yet: a payload unchanged since an ``ok`` is skipped, a refusal is retried.
The server's upsert makes all of it idempotent.

Only this project's sessions: under per-project API keys, a task seen in another
project's session belongs to a project this key cannot write.

On ``SessionStart`` the hook runs it at most once a day; an unreachable board leaves the
next session start to try again.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path

from dashboard.ken import usage_claude, usage_push
from dashboard.ken.config import KenConfig
from dashboard.ken.usage_hook import (
    HOOK_TIMEOUT_SECONDS,
    PushReport,
    cache_dir,
    payload_state,
    push_session,
)
from dashboard.ken.usage_install import project_root

DEFAULT_SINCE_DAYS = 30
SWEEP_INTERVAL_SECONDS = 24 * 3600
_CWD_SCAN_LINES = 50


def encode_project_dir(root: Path) -> str:
    """Claude Code's directory name for a project path (non-alphanumerics → ``-``)."""
    return re.sub(r"[^A-Za-z0-9-]", "-", str(root))


def _session_cwd(transcript: Path) -> str | None:
    """The ``cwd`` a session was started in, from its first lines."""
    with transcript.open(encoding="utf-8") as fh:
        for _, raw in zip(range(_CWD_SCAN_LINES), fh, strict=False):
            if '"cwd"' not in raw:
                continue
            try:
                cwd = json.loads(raw).get("cwd")
            except (ValueError, AttributeError):
                continue
            if isinstance(cwd, str):
                return cwd
    return None


def _belongs(transcript: Path, root: Path) -> bool:
    """Whether a session ran inside ``root`` (sessions started in a subdirectory)."""
    cwd = _session_cwd(transcript)
    return cwd is not None and Path(cwd).resolve().is_relative_to(root)


def project_transcripts(
    root: Path, since_days: int, config_dir: Path | None = None
) -> list[Path]:
    """Transcripts of the sessions run in ``root`` (or below), modified recently."""
    projects = (config_dir or usage_claude.claude_config_dir()) / "projects"
    if not projects.is_dir():
        return []
    name = encode_project_dir(root)
    cutoff = time.time() - since_days * 86400
    found = []
    for directory in sorted(projects.iterdir()):
        exact = directory.name == name
        if not exact and not directory.name.startswith(f"{name}-"):
            continue
        for transcript in sorted(directory.glob("*.jsonl")):
            if transcript.stat().st_mtime < cutoff:
                continue
            if exact or _belongs(transcript, root):
                found.append(transcript)
    return found


@dataclass
class SweepReport(PushReport):
    """What a sweep did."""

    sessions: int = 0


def sweep(cfg: KenConfig, root: Path, *, since_days: int, event: str) -> SweepReport:
    """Push every changed or refused payload of the project's recent sessions.

    Stops at the first sign of an unreachable board (the transcripts stay, the next
    sweep resumes).
    """
    usage_push.replay_spool(cfg, HOOK_TIMEOUT_SECONDS)
    report = SweepReport()
    for transcript in project_transcripts(root, since_days):
        usage = usage_claude.session_usage(transcript)
        report.sessions += 1
        pushed = push_session(cfg, usage, event=event, retry_rejected=True)
        report.lines.extend(pushed.lines)
        report.failures += pushed.failures
        if not pushed.reachable:
            report.reachable = False
            break
    return report


def plan(
    cfg: KenConfig, root: Path, since_days: int
) -> list[tuple[str, int, int, str]]:
    """``(session, task, tokens, state)`` of every payload a sweep would consider."""
    rows = []
    for transcript in project_transcripts(root, since_days):
        usage = usage_claude.session_usage(transcript)
        for task_id in usage.task_ids():
            entries = usage.entries(task_id)
            state = payload_state(cfg.base_url, task_id, usage.session_id, entries)
            total = usage_push.total_tokens(entries)
            rows.append((usage.session_id, task_id, total, state))
    return rows


def _stamp_path(cfg: KenConfig, root: Path) -> Path:
    """Marker whose mtime is the last complete sweep of (board, project)."""
    digest = hashlib.sha256(f"{cfg.base_url}|{root}".encode()).hexdigest()[:24]
    return cache_dir() / "usage-sweep" / digest


def run_session_start(cfg: KenConfig) -> list[str]:
    """``SessionStart`` hook: sweep the project at most once a day; log lines."""
    if cfg.base_url_is_default:
        return []  # not a kenboard project
    root = project_root(cfg)
    stamp = _stamp_path(cfg, root)
    with contextlib.suppress(OSError):  # no stamp: never swept
        if time.time() - stamp.stat().st_mtime < SWEEP_INTERVAL_SECONDS:
            return []
    report = sweep(cfg, root, since_days=DEFAULT_SINCE_DAYS, event="SessionStart")
    if report.reachable:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.touch()
    summary = (
        f"SessionStart sweep {root}: {report.sessions} session(s), "
        f"{len(report.lines)} push(es), {report.failures} failure(s)"
    )
    return [*report.lines, summary]
