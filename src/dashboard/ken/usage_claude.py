"""Claude Code collector for ``ken usage`` (ken #1261).

Reads a Claude Code session transcript (``~/.claude/projects/<cwd>/<session>.jsonl``)
and its sub-agent transcripts (``<session>/subagents/agent-<id>.jsonl``), attributes
every API call to the kenboard task that was in progress, and sums the counters per
(task, model) in the disjoint buckets of the server contract (``doc/llm-usage.md``).

Attribution follows the ``ken`` commands the agent ran: ``ken move N --to doing`` (or
``ken update N --status doing``) opens the window of task N, moving N to any other
status closes it (detection: ``usage_transitions``). A sub-agent belongs to the task in
progress when its ``Agent`` tool call was made; its tokens are summed from its own
transcript, never from the summary the parent receives (that one only carries the sub-
agent's last call).

Pure functions over files: no network, no click — the push lives in ``usage_push``.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dashboard.ken.usage_transitions import ken_transitions

HARNESS = "claude-code"
PROVIDER = "anthropic"
SESSION_ENV = "CLAUDE_CODE_SESSION_ID"
# Tool names that spawn a sub-agent (``Task`` before the rename to ``Agent``).
_AGENT_TOOLS = frozenset({"Agent", "Task"})


@dataclass
class Counters:
    """Cumulative counters of one (task, model), in the server's buckets."""

    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cache_write_1h_tokens: int = 0
    started_at: str | None = None
    ended_at: str | None = None

    def add(self, usage: dict[str, Any], timestamp: str | None) -> None:
        """Add one API call's ``usage`` block (already in disjoint buckets)."""
        output = int(usage.get("output_tokens") or 0)
        details = usage.get("output_tokens_details") or {}
        self.calls += 1
        self.input_tokens += int(usage.get("input_tokens") or 0)
        self.output_tokens += output
        # thinking is part of output_tokens: clamp so the subset rule always holds.
        self.reasoning_tokens += min(int(details.get("thinking_tokens") or 0), output)
        self.cache_read_tokens += int(usage.get("cache_read_input_tokens") or 0)
        cache_write = int(usage.get("cache_creation_input_tokens") or 0)
        self.cache_write_tokens += cache_write
        # The 1-hour TTL part (billed 2x input vs 1.25x for 5 min): clamp so the
        # subset rule always holds.
        ttl = usage.get("cache_creation") or {}
        self.cache_write_1h_tokens += min(
            int(ttl.get("ephemeral_1h_input_tokens") or 0), cache_write
        )
        if timestamp:
            if self.started_at is None or timestamp < self.started_at:
                self.started_at = timestamp
            if self.ended_at is None or timestamp > self.ended_at:
                self.ended_at = timestamp


@dataclass
class SessionUsage:
    """What one session consumed, per (task_id, model)."""

    session_id: str
    harness_version: str = ""
    by_task: dict[tuple[int, str], Counters] = field(default_factory=dict)

    def entries(self, task_id: int) -> list[dict[str, Any]]:
        """Build the ``UsagePush`` entries of ``task_id`` (one per model)."""
        return [
            {
                "harness": HARNESS,
                "harness_version": self.harness_version,
                "session_id": self.session_id,
                "provider": PROVIDER,
                "model": model,
                **vars(counters),
            }
            for (tid, model), counters in sorted(self.by_task.items())
            if tid == task_id
        ]

    def task_ids(self) -> list[int]:
        """Return the tasks this session consumed tokens for."""
        return sorted({key[0] for key in self.by_task})


# -- Locating transcripts -----------------------------------------------------------


def claude_config_dir() -> Path:
    """Return Claude Code's config dir (``$CLAUDE_CONFIG_DIR`` or ``~/.claude``)."""
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def find_transcript(session_id: str, config_dir: Path | None = None) -> Path | None:
    """Find ``<session_id>.jsonl`` under ``projects/*/``, or ``None``.

    The session id may come from outside (hook stdin, environment): it is only ever
    compared with the names of the transcripts listed there, never joined into a path —
    nothing outside Claude Code's projects directory can be opened through it.
    """
    projects = (config_dir or claude_config_dir()) / "projects"
    if not session_id or not projects.is_dir():
        return None
    return next((p for p in projects.glob("*/*.jsonl") if p.stem == session_id), None)


# -- Reading a transcript ----------------------------------------------------------


@dataclass
class _Call:
    """One API call (deduplicated by ``message.id``) and the task it belongs to."""

    task_id: int | None
    model: str
    usage: dict[str, Any]
    timestamp: str | None


def _assistant_lines(path: Path) -> list[dict[str, Any]]:
    """Return the parsed ``type: assistant`` lines of a transcript, in order."""
    lines: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as fh:
        for raw in fh:
            if '"assistant"' not in raw:
                continue
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            if entry.get("type") == "assistant" and isinstance(
                entry.get("message"), dict
            ):
                lines.append(entry)
    return lines


def _tool_uses(message: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the ``tool_use`` blocks of an assistant message."""
    content = message.get("content")
    if not isinstance(content, list):
        return []
    return [b for b in content if isinstance(b, dict) and b.get("type") == "tool_use"]


def _next_task(current: int | None, block: dict[str, Any]) -> int | None:
    """Apply the ken transitions of a ``Bash`` tool call to the current task."""
    if block.get("name") != "Bash":
        return current
    for task_id, status in ken_transitions(
        str(block.get("input", {}).get("command", ""))
    ):
        if status == "doing":
            current = task_id
        elif task_id == current:
            current = None
    return current


def read_calls(
    path: Path, start_task: int | None = None
) -> tuple[dict[str, _Call], dict[str, int | None], str]:
    """Walk one transcript, attributing each API call to the task in progress.

    Returns the calls keyed by ``message.id``, the task in progress for each sub-agent
    tool call (keyed by ``tool_use.id``), and the harness version seen.
    """
    calls: dict[str, _Call] = {}
    spawned: dict[str, int | None] = {}
    current, version = start_task, ""
    for entry in _assistant_lines(path):
        message = entry["message"]
        version = str(entry.get("version") or version)
        msg_id, usage = message.get("id"), message.get("usage")
        if msg_id and isinstance(usage, dict):
            first = calls.get(msg_id)
            calls[msg_id] = _Call(
                first.task_id if first else current,
                str(message.get("model") or ""),
                usage,  # identical on every line of a message: keep the last one
                entry.get("timestamp"),
            )
        for block in _tool_uses(message):
            if block.get("name") in _AGENT_TOOLS and block.get("id"):
                spawned[str(block["id"])] = current
            current = _next_task(current, block)
    return calls, spawned, version


def _subagents(transcript: Path) -> list[tuple[Path, str]]:
    """Return ``(transcript, parent tool_use id)`` of every sub-agent of a session."""
    found: list[tuple[Path, str]] = []
    for meta in sorted((transcript.with_suffix("") / "subagents").glob("*.meta.json")):
        try:
            tool_use_id = json.loads(meta.read_text(encoding="utf-8")).get("toolUseId")
        except (OSError, ValueError):
            continue
        jsonl = meta.with_name(meta.name.removesuffix(".meta.json") + ".jsonl")
        if tool_use_id and jsonl.is_file():
            found.append((jsonl, str(tool_use_id)))
    return found


def _all_calls(
    transcript: Path, whole_session_task: int | None
) -> tuple[list[_Call], str]:
    """Collect the calls of a session and of its sub-agents (nested ones included)."""
    calls, spawned, version = read_calls(transcript)
    merged = list(calls.values())
    pending = _subagents(transcript)
    while pending:
        resolved = [(p, tid) for p, tid in pending if tid in spawned]
        if not resolved:
            break  # orphans: their spawning call is not in any transcript read
        for path, tool_use_id in resolved:
            sub_calls, sub_spawned, _ = read_calls(path, spawned[tool_use_id])
            merged.extend(sub_calls.values())
            spawned.update(sub_spawned)
        pending = [item for item in pending if item not in resolved]
    if whole_session_task is not None:
        for call in merged:
            call.task_id = whole_session_task
    return merged, version


def session_usage(
    transcript: Path, *, whole_session_task: int | None = None
) -> SessionUsage:
    """Sum a session's usage per (task, model), sub-agents included.

    ``whole_session_task`` attributes every call to that task, ignoring the ``ken``
    transitions — for a session that worked one task without ever moving it.
    """
    calls, version = _all_calls(transcript, whole_session_task)
    result = SessionUsage(session_id=transcript.stem, harness_version=version)
    for call in calls:
        if call.task_id is None or not call.model or call.model.startswith("<"):
            continue  # outside any task, or a synthetic (non-API) message
        counters = result.by_task.setdefault((call.task_id, call.model), Counters())
        counters.add(call.usage, call.timestamp)
    return result
