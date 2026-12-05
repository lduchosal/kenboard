"""``ken usage sweep`` and the SessionStart hook (ken #1261)."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
from unittest.mock import patch
from urllib import error as urllib_error

import pytest
from click.testing import CliRunner

from dashboard import ken
from dashboard.ken import usage_hook, usage_sweep
from tests.unit.test_ken_usage import _assistant, _bash, _puts, _recorder, _write

OLD = 40 * 86400


@pytest.fixture
def root(tmp_path, monkeypatch) -> Path:
    """A ken project with three sessions of its own, and some that are not."""
    for name in ("KEN_BASE_URL", "KEN_API_TOKEN", "KEN_PROJECT_ID"):
        monkeypatch.delenv(name, raising=False)
    project = tmp_path / "my.proj"
    (project / "sub").mkdir(parents=True)
    dotken = project / ".ken"
    dotken.write_text("base_url=https://board\napi_token=t\n")
    dotken.chmod(0o600)
    monkeypatch.chdir(project)
    project = project.resolve()
    name = usage_sweep.encode_project_dir(project)
    base = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects"
    _session(base / name / "s1.jsonl", project, task=1)
    _session(base / name / "s2.jsonl", project, task=2)
    _session(base / f"{name}-sub" / "s3.jsonl", project / "sub", task=3)
    _session(base / f"{name}-other" / "s4.jsonl", project.parent / "other", task=4)
    _session(base / "-elsewhere" / "s5.jsonl", tmp_path, task=5)
    old = _session(base / name / "s6.jsonl", project, task=6)
    os.utime(old, (0, 0))
    return project


def _session(path: Path, cwd: Path, task: int) -> Path:
    return _write(
        path,
        [
            {"type": "user", "cwd": str(cwd), "message": {"content": "go"}},
            *_assistant(f"{path.stem}a", blocks=[_bash(f"ken move {task} --to doing")]),
            *_assistant(f"{path.stem}b"),
        ],
    )


def _ken(args, impl, stdin=None):
    with patch("dashboard.ken.http.urllib_request.urlopen", impl):
        return CliRunner().invoke(ken.cli, ["usage", *args], input=stdin)


def _tasks(calls):
    return sorted(int(c[1].split("/")[-2]) for c in _puts(calls))


def _refusing():
    """Board answering 403 to every PUT (a fresh error each time, like urllib)."""
    calls = []

    def _impl(req, *_args, **_kwargs):
        calls.append((req.get_method(), req.full_url, None))
        raise urllib_error.HTTPError("u", 403, "f", {}, io.BytesIO(b"no"))

    return _impl, calls


def _log():
    path = usage_hook.log_path()
    return path.read_text() if path.exists() else ""


class TestSelection:
    def test_encode(self):
        assert (
            usage_sweep.encode_project_dir(Path("/Users/q/Projects/2113.ch/kenboard"))
            == "-Users-q-Projects-2113-ch-kenboard"
        )

    def test_project_sessions_only(self, root):
        found = usage_sweep.project_transcripts(root, 30)
        assert sorted(p.stem for p in found) == ["s1", "s2", "s3"]
        assert len(usage_sweep.project_transcripts(root, 50)) == 3  # epoch is older

    def test_subdir_session_without_cwd_excluded(self, root):
        name = usage_sweep.encode_project_dir(root)
        base = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / f"{name}-x"
        _write(base / "s7.jsonl", [{"cwd": 3}, *_assistant("z")])
        (base / "s8.jsonl").write_text('{"cwd": \n')
        assert "s7" not in {p.stem for p in usage_sweep.project_transcripts(root, 30)}

    def test_no_projects_dir(self, root, tmp_path):
        assert usage_sweep.project_transcripts(root, 30, tmp_path / "none") == []


class TestSweep:
    def test_pushes_then_skips_what_the_board_has(self, root):
        impl, calls = _recorder()
        r = _ken(["sweep"], impl)
        assert r.exit_code == 0, r.output
        assert _tasks(calls) == [1, 2, 3]
        assert "Swept 3 session(s)" in r.output
        impl, calls = _recorder()
        r = _ken(["sweep"], impl)
        assert _puts(calls) == []
        assert "0 push(es)" in r.output

    def test_refusals_are_retried(self, root):
        impl, calls = _refusing()
        r = _ken(["sweep"], impl)
        assert r.exit_code == 1
        assert "3 failure(s)" in r.output
        impl, calls = _recorder()
        assert _ken(["sweep"], impl).exit_code == 0
        assert _tasks(calls) == [1, 2, 3]

    def test_unreachable_board_stops(self, root):
        impl, calls = _recorder(fail=urllib_error.URLError("refused"))
        r = _ken(["sweep"], impl)
        assert r.exit_code == 1
        assert len(_puts(calls)) == 1
        assert "Swept 1 session(s)" in r.output

    def test_dry_run(self, root):
        impl, calls = _recorder()
        r = _ken(["sweep", "--dry-run", "--since", "60"], impl)
        assert calls == []
        assert r.output.count(" new") == 3
        assert "3 payload(s)" in r.output
        _ken(["sweep"], impl)
        assert _ken(["sweep", "--dry-run"], impl).output.count(" ok") == 3

    def test_needs_a_project(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("KEN_BASE_URL", raising=False)
        impl, _ = _recorder()
        r = _ken(["sweep"], impl)
        assert r.exit_code != 0
        assert "no ken.ini / .ken" in r.output


class TestSessionStartHook:
    STDIN = json.dumps({"hook_event_name": "SessionStart", "session_id": "x"})

    def test_sweeps_once_a_day(self, root):
        impl, calls = _recorder()
        r = _ken(["hook"], impl, self.STDIN)
        assert r.exit_code == 0
        assert r.output == ""
        assert _tasks(calls) == [1, 2, 3]
        assert "SessionStart sweep" in _log()
        assert "3 session(s), 3 push(es), 0 failure(s)" in _log()

        impl, calls = _refusing()
        _ken(["hook"], impl, self.STDIN)  # within 24 h: nothing
        assert calls == []

        (stamp,) = (usage_hook.cache_dir() / "usage-sweep").iterdir()
        os.utime(stamp, (0, 0))
        name = usage_sweep.encode_project_dir(root)
        base = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / name
        _session(base / "s9.jsonl", root, task=9)
        impl, calls = _recorder()
        _ken(["hook"], impl, self.STDIN)
        assert _tasks(calls) == [9]

    def test_unreachable_board_retried_next_start(self, root):
        impl, _ = _recorder(fail=urllib_error.URLError("refused"))
        _ken(["hook"], impl, self.STDIN)
        assert not (usage_hook.cache_dir() / "usage-sweep").exists()
        impl, calls = _recorder()
        _ken(["hook"], impl, self.STDIN)
        # the spooled payload is replayed, then pushed again: harmless (upsert)
        assert sorted(set(_tasks(calls))) == [1, 2, 3]

    def test_inert_without_config(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("KEN_BASE_URL", raising=False)
        impl, calls = _recorder()
        r = _ken(["hook"], impl, self.STDIN)
        assert r.exit_code == 0
        assert calls == []
