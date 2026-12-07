"""``ken usage hook`` and ``ken usage install-hook`` (ken #1261)."""

from __future__ import annotations

import io
import json
import os
import shlex
import stat
from pathlib import Path
from unittest.mock import patch
from urllib import error as urllib_error

import pytest
from click.testing import CliRunner

from dashboard import ken
from dashboard.ken import usage_claude, usage_hook, usage_install, usage_push
from tests.unit.test_ken_usage import (
    SESSION,
    _assistant,
    _bash,
    _puts,
    _recorder,
    _run,
    _write,
    build_transcript,
)


@pytest.fixture
def transcript() -> Path:
    return build_transcript()


@pytest.fixture(autouse=True)
def _no_ken_env(monkeypatch):
    for name in ("KEN_BASE_URL", "KEN_API_TOKEN", "KEN_PROJECT_ID"):
        monkeypatch.delenv(name, raising=False)


def _stdin(path, event="Stop"):
    return json.dumps(
        {
            "session_id": path.stem,
            "transcript_path": "/etc/passwd",  # ignored: looked up by session id
            "cwd": "/x",
            "hook_event_name": event,
        }
    )


def _log():
    path = usage_hook.log_path()
    return path.read_text() if path.exists() else ""


@pytest.fixture
def two_tasks() -> Path:
    path = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / "-p" / "two.jsonl"
    return _write(
        path,
        [
            *_assistant("a", blocks=[_bash("ken move 1 --to doing")]),
            *_assistant("b", blocks=[_bash("ken move 1 --to review")]),
            *_assistant("c", blocks=[_bash("ken move 2 --to doing")]),
            *_assistant("d"),
        ],
    )


# -- ken usage hook -------------------------------------------------------------------


class TestHook:
    def test_pushes_silently_and_logs(self, transcript):
        impl, calls = _recorder()
        r = _run(["usage", "hook"], impl, _stdin(transcript))
        assert r.exit_code == 0
        assert r.output == ""
        (put,) = _puts(calls)
        assert put[1] == "https://board/api/v1/tasks/7/usage"
        assert f"Stop {SESSION} #7 ok" in _log()

    def test_unchanged_usage_not_resent(self, transcript):
        impl, calls = _recorder()
        _run(["usage", "hook"], impl, _stdin(transcript))
        _run(["usage", "hook"], impl, _stdin(transcript, "SessionEnd"))
        assert len(_puts(calls)) == 1

    def test_changed_usage_resent(self, transcript):
        impl, calls = _recorder()
        _run(["usage", "hook"], impl, _stdin(transcript))
        with transcript.open("a") as fh:
            for line in [
                *_assistant("m9", blocks=[_bash("ken move 7 --to doing")]),
                *_assistant("m10"),
            ]:
                fh.write(json.dumps(line) + "\n")
        _run(["usage", "hook"], impl, _stdin(transcript))
        assert len(_puts(calls)) == 2

    def test_rejection_remembered(self, transcript):
        err = urllib_error.HTTPError("u", 404, "nf", {}, io.BytesIO(b"Not Found"))
        impl, calls = _recorder(fail=err)
        _run(["usage", "hook"], impl, _stdin(transcript))
        _run(["usage", "hook"], impl, _stdin(transcript))
        assert len(_puts(calls)) == 1
        assert "#7 rejected" in _log()
        assert "HTTP 404: Not Found" in _log()

    def test_unreachable_board_spools_without_waiting_again(self, two_tasks):
        down, calls = _recorder(fail=urllib_error.URLError("refused"))
        r = _run(["usage", "hook"], down, _stdin(two_tasks))
        assert r.exit_code == 0
        assert len(_puts(calls)) == 1  # task 2 spooled without a second timeout
        assert len(list(usage_push.spool_dir().glob("*.json"))) == 2
        assert "board unreachable" in _log()

        up, calls = _recorder()
        _run(["usage", "hook"], up, _stdin(two_tasks))
        urls = {c[1] for c in _puts(calls)}
        assert urls == {f"https://board/api/v1/tasks/{t}/usage" for t in (1, 2)}
        assert list(usage_push.spool_dir().glob("*.json")) == []

    def test_spool_replay_stops_at_first_failure(self, two_tasks):
        down, _ = _recorder(fail=urllib_error.URLError("refused"))
        _run(["usage", "hook"], down, _stdin(two_tasks))
        down, calls = _recorder(fail=urllib_error.URLError("refused"))
        _run(["usage", "push", "--from", "json", "--task", "3"], down, "[{}]")
        assert len(_puts(calls)) == 2  # one replay attempt, then the new push

    def test_session_env_fallback(self, transcript, monkeypatch):
        monkeypatch.setenv(usage_claude.SESSION_ENV, SESSION)
        impl, calls = _recorder()
        r = _run(["usage", "hook"], impl, "")
        assert r.exit_code == 0
        assert len(_puts(calls)) == 1
        assert "manual" in _log()

    def test_inert_without_ken_config(self, transcript, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        impl, calls = _recorder()
        with patch("dashboard.ken.http.urllib_request.urlopen", impl):
            r = CliRunner().invoke(ken.cli, ["usage", "hook"], input=_stdin(transcript))
        assert r.exit_code == 0
        assert calls == []
        assert _log() == ""

    def test_disabled(self, transcript, monkeypatch):
        monkeypatch.setenv(usage_push.USAGE_ENV, "off")
        impl, calls = _recorder()
        _run(["usage", "hook"], impl, _stdin(transcript))
        assert calls == []

    def test_never_fails(self, transcript):
        impl, _ = _recorder()
        with patch.object(usage_claude, "session_usage", side_effect=RuntimeError("x")):
            r = _run(["usage", "hook"], impl, _stdin(transcript))
        assert r.exit_code == 0
        assert r.output == ""
        assert "error RuntimeError: x" in _log()

    def test_no_transcript(self):
        impl, calls = _recorder()
        r = _run(["usage", "hook"], impl, '{"session_id": "nope"}')
        assert r.exit_code == 0
        assert calls == []


class TestHookHelpers:
    def test_tty_or_garbage_input(self):
        class _Tty(io.StringIO):
            def isatty(self):
                return True

        assert usage_hook.read_hook_input(_Tty('{"a": 1}')) == {}
        assert usage_hook.read_hook_input(io.StringIO("[1]")) == {}
        assert usage_hook.read_hook_input(io.StringIO("{")) == {}

    def test_log_is_bounded(self, monkeypatch):
        monkeypatch.setattr(usage_hook, "_LOG_MAX_BYTES", 1000)
        for i in range(50):
            usage_hook.write_log([f"line {i} " + "x" * 50])
        text = _log()
        assert len(text) <= 1100
        assert text.splitlines()[-1].endswith("x" * 50)
        assert "line 49" in text
        usage_hook.write_log([])  # no-op

    def test_old_state_pruned(self):
        state = usage_hook.cache_dir() / "usage-state"
        state.mkdir(parents=True)
        old, new = state / "old", state / "new"
        old.write_text("a")
        new.write_text("b")
        os.utime(old, (0, 0))
        usage_hook._prune_state()
        assert not old.exists()
        assert new.exists()


# -- ken usage install-hook -----------------------------------------------------------


@pytest.fixture
def project(tmp_path, monkeypatch) -> Path:
    """A ken project (``.ken`` at its root) whose ``ken`` lives in ``.venv``."""
    root = tmp_path / "proj"
    (root / "sub").mkdir(parents=True)
    dotken = root / ".ken"
    dotken.write_text("base_url=https://board\napi_token=t\n")
    dotken.chmod(0o600)
    exe = root / ".venv" / "bin" / "ken"
    exe.parent.mkdir(parents=True)
    exe.write_text("#!/bin/sh\n")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(usage_install, "ken_executable", lambda: exe)
    monkeypatch.chdir(root / "sub")
    return root.resolve()


def _ken(args):
    return CliRunner().invoke(ken.cli, ["usage", *args])


PROJECT_CMD = '"$CLAUDE_PROJECT_DIR"/.venv/bin/ken usage hook'


class TestInstallHook:
    def test_project_scope(self, project):
        r = _ken(["install-hook"])
        assert r.exit_code == 0, r.output
        settings = json.loads((project / ".claude" / "settings.json").read_text())
        (stop,) = settings["hooks"]["Stop"][0]["hooks"]
        (end,) = settings["hooks"]["SessionEnd"][0]["hooks"]
        assert stop == {"type": "command", "command": PROJECT_CMD, "async": True}
        (start,) = settings["hooks"]["SessionStart"][0]["hooks"]
        assert start == stop
        assert end["command"] == PROJECT_CMD
        assert end["timeout"] == 10
        assert "+" in r.output
        assert "Commit" in r.output

    def test_idempotent(self, project):
        _ken(["install-hook"])
        path = project / ".claude" / "settings.json"
        before = path.read_text()
        r = _ken(["install-hook"])
        assert "already installed" in r.output
        assert path.read_text() == before

    def test_merge_keeps_other_settings_and_replaces_stale_entry(self, project):
        path = project / ".claude" / "settings.json"
        path.parent.mkdir()
        other = {"type": "command", "command": "notify.sh"}
        stale = {"type": "command", "command": "/old/venv/bin/ken usage hook"}
        path.write_text(
            json.dumps(
                {
                    "permissions": {"allow": ["Bash(ls)"]},
                    "hooks": {"Stop": [{"hooks": [other, stale]}]},
                }
            )
        )
        assert _ken(["install-hook"]).exit_code == 0
        settings = json.loads(path.read_text())
        assert settings["permissions"] == {"allow": ["Bash(ls)"]}
        stops = [h for g in settings["hooks"]["Stop"] for h in g["hooks"]]
        assert [h["command"] for h in stops] == ["notify.sh", PROJECT_CMD]

    def test_ken_outside_project_goes_local(self, project, tmp_path, monkeypatch):
        exe = tmp_path / "elsewhere" / "ken"
        monkeypatch.setattr(usage_install, "ken_executable", lambda: exe)
        assert _ken(["install-hook"]).exit_code == 0
        settings = json.loads((project / ".claude" / "settings.local.json").read_text())
        assert settings["hooks"]["Stop"][0]["hooks"][0]["command"] == (
            f"{shlex.quote(exe.as_posix())} usage hook"
        )
        r = _ken(["install-hook", "--scope", "project"])
        assert r.exit_code != 0
        assert "--scope local" in r.output

    def test_user_scope_uses_absolute_path(self, project):
        assert _ken(["install-hook", "--scope", "user"]).exit_code == 0
        path = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "settings.json"
        command = json.loads(path.read_text())["hooks"]["Stop"][0]["hooks"][0]
        exe = (project / ".venv" / "bin" / "ken").as_posix()
        assert command["command"] == f"{shlex.quote(exe)} usage hook"

    def test_remove(self, project):
        path = project / ".claude" / "settings.json"
        path.parent.mkdir()
        path.write_text(json.dumps({"model": "x"}))
        _ken(["install-hook"])
        r = _ken(["install-hook", "--remove"])
        assert "Removed" in r.output
        assert json.loads(path.read_text()) == {"model": "x"}
        assert "not installed" in _ken(["install-hook", "--remove"]).output

    def test_dry_run(self, project):
        r = _ken(["install-hook", "--dry-run"])
        assert PROJECT_CMD.replace('"', '\\"') in r.output
        assert not (project / ".claude").exists()

    @pytest.mark.parametrize("content", ["{", "[]", '{"hooks": []}'])
    def test_broken_settings_untouched(self, project, content):
        path = project / ".claude" / "settings.json"
        path.parent.mkdir()
        path.write_text(content)
        r = _ken(["install-hook"])
        assert r.exit_code != 0
        assert path.read_text() == content

    def test_check(self, project):
        r = _ken(["install-hook", "--check"])
        assert r.exit_code == 1
        assert "not installed" in r.output
        _ken(["install-hook"])
        r = _ken(["install-hook", "--check"])
        assert r.exit_code == 0, r.output
        assert f"Stop → {PROJECT_CMD}" in r.output
        assert "Board: https://board" in r.output

    def test_check_missing_executable_and_broken_file(self, project):
        _ken(["install-hook"])
        (project / ".venv" / "bin" / "ken").unlink()
        (project / ".claude" / "settings.local.json").write_text("{")
        r = _ken(["install-hook", "--check"])
        assert r.exit_code == 1
        assert "(executable not found)" in r.output
        assert "not valid JSON" in r.output

    def test_without_ken_config(self, tmp_path, monkeypatch):
        exe = tmp_path / ".venv" / "bin" / "ken"
        monkeypatch.setattr(usage_install, "ken_executable", lambda: exe)
        monkeypatch.chdir(tmp_path)
        r = _ken(["install-hook"])
        assert r.exit_code == 0
        assert "does nothing until `ken init`" in r.output
        assert "inert" in _ken(["install-hook", "--check"]).output

    def test_ken_executable(self):
        assert usage_install.ken_executable().is_absolute()
