"""Detect the task status changes a shell command makes through ``ken`` (ken #1261).

The Claude Code collector attributes API calls to a task by replaying the ``ken move`` /
``ken update --status`` / ``ken done`` commands the agent ran (``usage_claude``). This
module only reads a shell command line: no file, no network.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

# Global ``ken`` options that take a value, to skip when looking for the command.
_KEN_GLOBAL_VALUE_OPTS = frozenset({"--project", "--base-url", "--token", "--config"})
# ``ken update`` options that take a value (the id is the only positional).
_UPDATE_VALUE_OPTS = frozenset(
    {"--title", "--desc", "--desc-file", "--who", "--status", "--when"}
    | {"--attachement-file"}
)
_SHELL_SEPARATORS = frozenset({";", "&&", "||", "|", "&", "(", ")"})
_ENV_ASSIGNMENT = re.compile(r"^[A-Za-z_]\w*=", re.ASCII)


def _split_shell(command: str) -> list[str]:
    """Tokenise a shell command, keeping separators as their own tokens."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()")
    lexer.whitespace_split = True
    try:
        return list(lexer)
    except ValueError:  # unbalanced quotes: fall back to a plain split
        return command.split()


def _positional_and_opts(
    args: list[str], value_opts: frozenset[str]
) -> tuple[list[str], dict[str, str]]:
    """Separate positionals from ``--opt value`` / ``--opt=value`` pairs."""
    positionals: list[str] = []
    opts: dict[str, str] = {}
    i = 0
    while i < len(args):
        tok = args[i]
        if tok.startswith("--") and "=" in tok:
            name, _, value = tok.partition("=")
            opts[name] = value
        elif tok in value_opts and i + 1 < len(args):
            opts[tok] = args[i + 1]
            i += 1
        elif not tok.startswith("-"):
            positionals.append(tok)
        i += 1
    return positionals, opts


def _transition(subcommand: str, args: list[str]) -> tuple[int, str] | None:
    """Map one ``ken move|update|done`` invocation to ``(task_id, new_status)``."""
    value_opts = _UPDATE_VALUE_OPTS | {"--to"}
    positionals, opts = _positional_and_opts(args, value_opts)
    if not positionals or not positionals[0].isdigit():
        return None
    status = {"move": opts.get("--to"), "update": opts.get("--status")}.get(
        subcommand, "done"
    )
    return (int(positionals[0]), status) if status else None


def _in_command_position(tokens: list[str], i: int) -> bool:
    """Tell ``ken move …`` from an argument that merely says ``ken`` (``echo ken``)."""
    j = i - 1
    while j >= 0 and _ENV_ASSIGNMENT.match(tokens[j]):
        j -= 1  # ``KEN_USAGE=off ken move …``
    return j < 0 or tokens[j] in _SHELL_SEPARATORS


def ken_transitions(command: str) -> list[tuple[int, str]]:
    """Return every ``(task_id, status)`` change a shell command makes via ``ken``."""
    tokens = _split_shell(command)
    found: list[tuple[int, str]] = []
    for i, tok in enumerate(tokens):
        if Path(tok).name != "ken" or not _in_command_position(tokens, i):
            continue
        j = i + 1
        while j < len(tokens) and tokens[j].startswith("-"):
            j += 2 if tokens[j] in _KEN_GLOBAL_VALUE_OPTS else 1
        if j >= len(tokens) or tokens[j] not in ("move", "update", "done"):
            continue
        end = next(
            (k for k in range(j + 1, len(tokens)) if tokens[k] in _SHELL_SEPARATORS),
            len(tokens),
        )
        change = _transition(tokens[j], tokens[j + 1 : end])
        if change:
            found.append(change)
    return found
