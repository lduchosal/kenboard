"""``ken usage`` — LLM token usage per task (ken #1261).

``push`` sends the usage a harness consumed to ``PUT /api/v1/tasks/<id>/usage``:
``--from claude-code`` reads the Claude Code transcripts itself (``usage_claude``),
``--from json`` takes an already-normalised ``UsagePush`` body on stdin for any other
harness. ``show`` reads it back. Contract: ``doc/llm-usage.md``.

The everyday path needs none of this: ``ken move`` / ``ken update --status`` / ``ken
done`` push automatically inside a Claude Code session (``usage_push.auto_push``), and
``hook`` — installed once by ``install-hook`` — pushes after every turn.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
from pathlib import Path
from typing import Any

import click

from dashboard.ken import usage_claude, usage_hook, usage_install, usage_push
from dashboard.ken.cli import cli
from dashboard.ken.config import KenConfig
from dashboard.ken.fmt import _format_columns
from dashboard.ken.http import _request

_USAGE_COLUMNS = [
    ("MODEL", "model"),
    ("CALLS", "calls"),
    ("INPUT", "input_tokens"),
    ("OUTPUT", "output_tokens"),
    ("REASONING", "reasoning_tokens"),
    ("CACHE_READ", "cache_read_tokens"),
    ("CACHE_WRITE", "cache_write_tokens"),
]


@cli.group()
def usage() -> None:
    """LLM token usage per task: push it to the board, read it back."""


def _locate_transcript(session: str | None, transcript: str | None) -> Path:
    """Resolve the transcript: --transcript > --session > the current session."""
    if transcript:
        return Path(transcript)
    session_id = session or os.environ.get(usage_claude.SESSION_ENV, "")
    if not session_id:
        msg = (
            "no session: pass --session/--transcript or run inside Claude Code "
            f"(${usage_claude.SESSION_ENV})"
        )
        raise click.UsageError(msg)
    path = usage_claude.find_transcript(session_id)
    if path is None:
        msg = f"no transcript found for session {session_id}"
        raise click.UsageError(msg)
    return path


def _claude_code_payloads(
    task_id: int | None,
    session: str | None,
    transcript: str | None,
    *,
    whole_session: bool,
) -> dict[int, list[dict[str, Any]]]:
    """Compute the entries to push per task from a Claude Code session."""
    if whole_session and task_id is None:
        msg = "--whole-session needs --task"
        raise click.UsageError(msg)
    path = _locate_transcript(session, transcript)
    result = usage_claude.session_usage(
        path, whole_session_task=task_id if whole_session else None
    )
    tasks = [task_id] if task_id is not None else result.task_ids()
    return {tid: entries for tid in tasks if (entries := result.entries(tid))}


def _json_payloads(task_id: int | None) -> dict[int, list[dict[str, Any]]]:
    """Read a normalised body (``{"entries": [...]}`` or a bare list) from stdin."""
    if task_id is None:
        msg = "--from json needs --task"
        raise click.UsageError(msg)
    try:
        body = json.load(sys.stdin)
    except ValueError as e:
        msg = f"stdin is not valid JSON: {e}"
        raise click.UsageError(msg) from e
    entries = body.get("entries") if isinstance(body, dict) else body
    if not isinstance(entries, list) or not entries:
        msg = 'stdin must hold {"entries": [...]} or a non-empty list of entries'
        raise click.UsageError(msg)
    return {task_id: entries}


@usage.command()
@click.option(
    "--from",
    "source",
    type=click.Choice(["claude-code", "json"]),
    default="claude-code",
    show_default=True,
    help="Where the counters come from",
)
@click.option("--task", "task_id", type=int, help="Only this task (required for json)")
@click.option(
    "--session", help=f"Claude Code session id (default ${usage_claude.SESSION_ENV})"
)
@click.option(
    "--transcript",
    type=click.Path(dir_okay=False, exists=True),
    help="Claude Code transcript .jsonl (instead of --session)",
)
@click.option(
    "--whole-session",
    is_flag=True,
    help="Attribute the whole session to --task, ignoring ken transitions",
)
@click.option("--dry-run", is_flag=True, help="Print the payloads, push nothing")
# One option per input source, by design.
@click.pass_context
def push(  # noqa: PLR0913
    ctx: click.Context,
    *,
    source: str,
    task_id: int | None,
    session: str | None,
    transcript: str | None,
    whole_session: bool,
    dry_run: bool,
) -> None:
    """Push token usage to the board (idempotent: re-pushing replaces the counters).

    Without --task, pushes every task the session worked on (its ``ken move … --to
    doing`` … ``--to review`` windows). Failures the board may recover from are spooled
    and replayed on the next push.
    """
    cfg: KenConfig = ctx.obj["cfg"]
    if source == "json":
        payloads = _json_payloads(task_id)
    else:
        payloads = _claude_code_payloads(
            task_id, session, transcript, whole_session=whole_session
        )
    if dry_run:
        click.echo(json.dumps(payloads, indent=2))
        return
    if not payloads:
        click.echo("No usage to push (no task window in this session).", err=True)
        return
    usage_push.replay_spool(cfg)
    failed = 0
    for tid, entries in sorted(payloads.items()):
        outcome, detail = usage_push.send(cfg, tid, entries)
        usage_push.report(tid, entries, outcome, detail)
        failed += outcome != "ok"
    if failed:
        sys.exit(1)


@usage.command()
@click.argument("task_id", type=int)
@click.option("--json", "json_mode", is_flag=True, help="Output as JSON")
@click.pass_context
def show(ctx: click.Context, task_id: int, *, json_mode: bool) -> None:
    """Show the token usage recorded for a task, per model."""
    cfg: KenConfig = ctx.obj["cfg"]
    body = _request(cfg, "GET", f"/api/v1/tasks/{task_id}/usage")
    if json_mode:
        click.echo(json.dumps(body, indent=2))
        return
    if not body["entries"]:
        click.echo(f"No usage recorded for #{task_id}.")
        return
    rows = [*body["by_model"], {"model": "TOTAL", **body["totals"]}]
    click.echo(_format_columns(rows, _USAGE_COLUMNS))
    sessions = {(e["harness"], e["session_id"]) for e in body["entries"]}
    click.echo(f"({len(sessions)} session(s); raw tokens — prices are not applied)")


@usage.command()
@click.pass_context
def hook(ctx: click.Context) -> None:
    """Claude Code Stop/SessionEnd hook: push the session's usage, silently.

    Reads the hook's JSON on stdin (session, transcript), pushes every task whose
    counters changed since the last push, logs to ``$XDG_CACHE_HOME/ken/usage-hook.log``
    and always exits 0. Install it with ``ken usage install-hook``.
    """
    if not usage_push.enabled():
        return
    try:
        payload = usage_hook.read_hook_input(sys.stdin)
        lines = usage_hook.run_hook(ctx.obj["cfg"], payload)
    except Exception as e:  # noqa: BLE001 — a hook must never fail the turn
        lines = [f"error {type(e).__name__}: {e}"]
    with contextlib.suppress(OSError):
        usage_hook.write_log(lines)


@usage.command(name="install-hook")
@click.option(
    "--scope",
    type=click.Choice(usage_install.SCOPES),
    default="auto",
    show_default=True,
    help="project = .claude/settings.json (versioned), local = settings.local.json, "
    "user = ~/.claude/settings.json; auto = project if ken lives in the project",
)
@click.option("--remove", is_flag=True, help="Remove the hook instead")
@click.option("--check", "check_only", is_flag=True, help="Show where it is installed")
@click.option("--dry-run", is_flag=True, help="Print the diff, write nothing")
@click.pass_context
def install_hook(
    ctx: click.Context, *, scope: str, remove: bool, check_only: bool, dry_run: bool
) -> None:
    """Declare ``ken usage hook`` as a Claude Code Stop/SessionEnd hook.

    Merges into the settings file (other settings and hooks are kept) and prints the
    diff; re-running changes nothing. --check exits 1 when no installed hook can run.
    """
    cfg: KenConfig = ctx.obj["cfg"]
    if check_only:
        if not usage_install.check(cfg):
            sys.exit(1)
        return
    usage_install.install(cfg, scope, remove=remove, dry_run=dry_run)
