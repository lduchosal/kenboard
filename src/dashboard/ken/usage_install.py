"""``ken usage install-hook`` — declare the usage hook in Claude Code settings (#1261).

Writes ``ken usage hook`` as a ``SessionStart`` hook (daily sweep) and a ``Stop`` hook,
both ``async`` (the user never waits for them), and a ``SessionEnd`` hook (synchronous,
short timeout: the session is going away) into
one of Claude Code's settings files:

- ``project`` — ``<root>/.claude/settings.json``, versioned: every clone gets it. The
  command is ``"$CLAUDE_PROJECT_DIR"/.venv/bin/ken``-style, so it must point inside the
  project; a machine-specific path never lands in a shared file.
- ``local`` — ``<root>/.claude/settings.local.json``, personal, gitignored.
- ``user`` — ``~/.claude/settings.json``: every project of this machine (the hook is
  inert where there is no ken config).

``auto`` picks ``project`` when the running ``ken`` lives inside the project, ``local``
otherwise. The edit is a merge: other settings and hooks are kept, a previous ``ken
usage hook`` entry is replaced (the venv may have moved), re-running changes nothing.
``<root>`` is the directory of ``ken.ini`` / ``.ken``, else the current one.
"""

from __future__ import annotations

import copy
import difflib
import json
import os
import re
import shlex
import shutil
import sys
from pathlib import Path
from typing import Any

import click

from dashboard.ken import usage_claude
from dashboard.ken.config import KenConfig
from dashboard.ken.usage_hook import log_path

SCOPES = ("auto", "project", "local", "user")
HOOK_EVENTS = ("SessionStart", "Stop", "SessionEnd")
_SESSION_END_TIMEOUT = 10
_OURS = re.compile(r"""\bken["']?\s+usage\s+hook\b""")


def ken_executable() -> Path:
    """Path of the ``ken`` running now (the venv's, else ``$PATH``'s)."""
    candidate = Path(sys.executable).parent / "ken"
    if candidate.is_file():
        return candidate.absolute()
    found = shutil.which("ken")
    return Path(found or sys.argv[0]).absolute()


def project_root(cfg: KenConfig) -> Path:
    """Directory of ``ken.ini`` / ``.ken``, else the current one."""
    anchor = cfg.ini_file or cfg.ken_file
    return (anchor.parent if anchor is not None else Path.cwd()).resolve()


def _inside(ken: Path, root: Path) -> Path | None:
    """``ken`` relative to ``root``, or ``None`` when it lives elsewhere."""
    try:
        return ken.parent.resolve().relative_to(root) / ken.name
    except ValueError:
        return None


def settings_path(scope: str, root: Path) -> Path:
    """Settings file of a (resolved) scope."""
    if scope == "user":
        return usage_claude.claude_config_dir() / "settings.json"
    name = "settings.json" if scope == "project" else "settings.local.json"
    return root / ".claude" / name


def hook_command(ken: Path, root: Path, scope: str) -> str:
    """Shell command of the hook: project-relative when possible, else absolute.

    Claude Code runs hooks through a POSIX shell (Git Bash on Windows): the path is
    written with ``/`` — ``C:/Users/…/ken.exe``, which bash runs as is — rather than
    backslashes that ``shlex.quote`` would have to wrap in quotes.
    """
    relative = _inside(ken, root) if scope != "user" else None
    if relative is not None:
        return f'"$CLAUDE_PROJECT_DIR"/{shlex.quote(relative.as_posix())} usage hook'
    return f"{shlex.quote(ken.as_posix())} usage hook"


def load_settings(path: Path) -> dict[str, Any]:
    """Read a settings file (``{}`` if absent); refuse to touch a broken one.

    Raises:
        UsageError: when the file is not JSON, or not an object with a ``hooks`` object.
    """
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        msg = f"{path} is not valid JSON ({e}): fix it by hand first"
        raise click.UsageError(msg) from e
    if not isinstance(data, dict) or not isinstance(data.get("hooks", {}), dict):
        msg = f"{path}: unexpected layout (object with a 'hooks' object expected)"
        raise click.UsageError(msg)
    return data


def _is_ours(handler: object) -> bool:
    """Whether a hook handler runs ``ken usage hook``."""
    return isinstance(handler, dict) and bool(
        _OURS.search(str(handler.get("command", "")))
    )


def _strip_group(group: object) -> object | None:
    """A matcher group without our handlers; ``None`` when nothing is left."""
    if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
        return group  # not ours to judge: keep it as is
    handlers = [h for h in group["hooks"] if not _is_ours(h)]
    return {**group, "hooks": handlers} if handlers else None


def _strip_event(groups: list[object]) -> list[object]:
    """The groups of one event, without our handlers (empty groups dropped)."""
    stripped = (_strip_group(group) for group in groups)
    return [group for group in stripped if group is not None]


def without_hook(settings: dict[str, Any]) -> dict[str, Any]:
    """Copy of ``settings`` without any ``ken usage hook`` handler."""
    result = copy.deepcopy(settings)
    hooks = result.get("hooks")
    if not isinstance(hooks, dict):
        return result
    for event in HOOK_EVENTS:
        groups = hooks.get(event)
        if isinstance(groups, list):
            hooks[event] = _strip_event(groups)
            if not hooks[event]:
                del hooks[event]
    if not hooks:
        del result["hooks"]
    return result


def with_hook(settings: dict[str, Any], command: str) -> dict[str, Any]:
    """Copy of ``settings`` with the usage hook on its three events."""
    result = without_hook(settings)
    hooks = result.setdefault("hooks", {})
    background = {"type": "command", "command": command, "async": True}
    end = {"type": "command", "command": command, "timeout": _SESSION_END_TIMEOUT}
    hooks.setdefault("SessionStart", []).append({"hooks": [background]})
    hooks.setdefault("Stop", []).append({"hooks": [background.copy()]})
    hooks.setdefault("SessionEnd", []).append({"hooks": [end]})
    return result


def render(settings: dict[str, Any]) -> str:
    """Settings as written to disk."""
    return json.dumps(settings, indent=2, ensure_ascii=False) + "\n"


def install(cfg: KenConfig, scope: str, *, remove: bool, dry_run: bool) -> None:
    """Add (or remove) the hook in the settings file of ``scope``, showing the diff.

    Raises:
        UsageError: when ``--scope project`` would version a path outside the project.
    """
    ken, root = ken_executable(), project_root(cfg)
    if scope == "auto":
        scope = "project" if _inside(ken, root) else "local"
    if scope == "project" and not remove and _inside(ken, root) is None:
        msg = (
            f"{ken} is outside {root}: a versioned settings.json would carry a path "
            "of this machine — use --scope local (or user)"
        )
        raise click.UsageError(msg)
    path = settings_path(scope, root)
    old = load_settings(path)
    new = (
        without_hook(old) if remove else with_hook(old, hook_command(ken, root, scope))
    )
    if new == old:
        state = "not installed" if remove else "already installed"
        click.echo(f"{path}: {state}, nothing to change.")
        return
    old_text = path.read_text(encoding="utf-8") if path.exists() else ""
    diff = difflib.unified_diff(
        old_text.splitlines(keepends=True),
        render(new).splitlines(keepends=True),
        str(path),
        str(path),
    )
    click.echo("".join(diff), nl=False)
    if dry_run:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render(new), encoding="utf-8")
    _after_write(cfg, path, scope, removed=remove)


def _after_write(cfg: KenConfig, path: Path, scope: str, *, removed: bool) -> None:
    """Tell the operator what happens next."""
    if removed:
        click.echo(f"Removed the usage hook from {path}.")
        return
    click.echo(f"Installed the usage hook in {path} ({scope}).")
    click.echo("Claude Code reloads its settings by itself: check with /hooks.")
    if scope == "project":
        click.echo(f"Commit {path} so every clone pushes its usage.")
    if cfg.base_url_is_default:
        click.echo(
            "Warning: no ken.ini / .ken found from here — the hook does nothing "
            "until `ken init`.",
            err=True,
        )


def _installed(settings: dict[str, Any]) -> list[tuple[str, str]]:
    """``(event, command)`` of every ``ken usage hook`` handler."""
    found: list[tuple[str, str]] = []
    for event in HOOK_EVENTS:
        for group in settings.get("hooks", {}).get(event) or []:
            handlers = group.get("hooks") if isinstance(group, dict) else None
            found.extend(
                (event, str(h["command"])) for h in handlers or [] if _is_ours(h)
            )
    return found


def _runnable(command: str, root: Path) -> bool:
    """Whether the executable of a hook command exists and is executable."""
    try:
        argv = shlex.split(command.replace("$CLAUDE_PROJECT_DIR", str(root)))
    except ValueError:
        return False
    return bool(argv) and os.access(argv[0], os.X_OK)


def check(cfg: KenConfig) -> bool:
    """Report where the hook is installed; ``True`` if at least one can run."""
    root, runnable = project_root(cfg), False
    for scope in ("project", "local", "user"):
        path = settings_path(scope, root)
        try:
            found = _installed(load_settings(path))
        except click.UsageError as e:
            click.echo(f"{scope:<8} {e.message}")
            continue
        if not found:
            click.echo(f"{scope:<8} {path}: not installed")
        for event, command in found:
            ok = _runnable(command, root)
            runnable |= ok
            note = "" if ok else "  (executable not found)"
            click.echo(f"{scope:<8} {path}: {event} → {command}{note}")
    if cfg.base_url_is_default:
        click.echo("Board: none (no ken.ini / .ken found) — the hook is inert here")
    else:
        click.echo(f"Board: {cfg.base_url}")
    click.echo(f"Log: {log_path()}")
    return runnable
