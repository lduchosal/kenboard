"""``ken usage`` and the Claude Code collector (ken #1261).

Transcripts are synthetic ``.jsonl`` files written under a tmp ``CLAUDE_CONFIG_DIR``
(set by the autouse ``_isolate_usage_collector`` fixture), shaped like the real ones:
one line per content block, the same ``usage`` repeated on each line of a message, sub-
agents in ``<session>/subagents/agent-<id>.jsonl`` + ``.meta.json``.
"""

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
from dashboard.ken import usage_claude, usage_push
from dashboard.ken.usage_claude import session_usage
from dashboard.ken.usage_transitions import ken_transitions

SESSION = "11111111-2222-3333-4444-555555555555"
OPUS = "claude-opus-5-5"
HAIKU = "claude-haiku-5-5"


# -- Synthetic transcripts ------------------------------------------------------------


def _usage(out=100, inp=2, read=1000, write=50, thinking=10):
    return {
        "input_tokens": inp,
        "output_tokens": out,
        "output_tokens_details": {"thinking_tokens": thinking},
        "cache_read_input_tokens": read,
        "cache_creation_input_tokens": write,
    }


def _assistant(msg_id, model=OPUS, usage=None, blocks=None, ts="2026-12-04T10:00:00Z"):
    """One transcript line per content block, each repeating the message usage."""
    blocks = blocks or [{"type": "text", "text": "…"}]
    return [
        {
            "type": "assistant",
            "version": "2.1.336",
            "timestamp": ts,
            "message": {
                "id": msg_id,
                "model": model,
                "usage": usage or _usage(),
                "content": [block],
            },
        }
        for block in blocks
    ]


def _bash(command, tool_id="toolu_b"):
    return {
        "type": "tool_use",
        "id": tool_id,
        "name": "Bash",
        "input": {"command": command},
    }


def _agent(tool_id):
    return {
        "type": "tool_use",
        "id": tool_id,
        "name": "Agent",
        "input": {"prompt": "x"},
    }


def _write(path: Path, lines: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n")
    return path


def _subagent(transcript: Path, agent_id: str, tool_use_id: str, lines: list[dict]):
    sub = transcript.with_suffix("") / "subagents"
    _write(sub / f"agent-{agent_id}.jsonl", lines)
    (sub / f"agent-{agent_id}.meta.json").write_text(
        json.dumps({"toolUseId": tool_use_id})
    )


@pytest.fixture
def transcript() -> Path:
    """A session that works task 7, spawns a sub-agent (which spawns another)."""
    return build_transcript()


def build_transcript() -> Path:
    """Write the ``transcript`` fixture's session (shared with the hook tests)."""
    path = (
        Path(os.environ["CLAUDE_CONFIG_DIR"])
        / "projects"
        / "-proj"
        / f"{SESSION}.jsonl"
    )
    lines = [
        {"type": "user", "message": {"role": "user", "content": "go"}},
        *_assistant("m0", usage=_usage(out=999), blocks=[_bash("ken show 7")]),
        *_assistant(
            "m1", usage=_usage(out=5), blocks=[_bash("cd x && ken move 7 --to doing")]
        ),
        # two content blocks → two lines, same usage: counted once
        *_assistant(
            "m2",
            usage=_usage(out=100),
            blocks=[{"type": "text", "text": "a"}, _agent("toolu_A")],
            ts="2026-12-04T10:05:00Z",
        ),
        *_assistant("synthetic", model="<synthetic>", usage=_usage(out=1)),
        *_assistant(
            "m3",
            usage=_usage(out=40),
            blocks=[_bash("ken update 7 --desc-file d.md --status review")],
            ts="2026-12-04T10:09:00Z",
        ),
        *_assistant("m4", usage=_usage(out=777)),  # after review: not attributed
    ]
    _write(path, lines)
    _subagent(
        path,
        "a1",
        "toolu_A",
        [
            *_assistant(
                "s1", model=HAIKU, usage=_usage(out=30), blocks=[_agent("toolu_B")]
            )
        ],
    )
    _subagent(
        path, "a2", "toolu_B", _assistant("s2", model=HAIKU, usage=_usage(out=20))
    )
    # an orphan whose spawning call is unknown: ignored
    _subagent(path, "a3", "toolu_unknown", _assistant("s3", model=HAIKU))
    return path


# -- Detecting transitions ------------------------------------------------------------


class TestKenTransitions:
    @pytest.mark.parametrize(
        ("command", "expected"),
        [
            ("ken move 12 --to doing", [(12, "doing")]),
            ("ken move --to=review 12", [(12, "review")]),
            (
                ".venv/bin/ken move 3 --to doing && ken done 4",
                [(3, "doing"), (4, "done")],
            ),
            (
                "ken --project p --token t update 5 --who X --status review",
                [(5, "review")],
            ),
            ("ken update 5 --title 'ken move 9 --to doing'", []),
            ("ken update 5 --when 2026-12-01", []),
            ("ken show 5; echo ken move 1 --to doing", []),
            ("ken list --status doing", []),
            ("ken move 7 --to doing | tail -1", [(7, "doing")]),
            ("ken move 'unbalanced", []),
            ("KEN_USAGE=off ken move 2 --to doing", [(2, "doing")]),
            ("(cd sub && ken move 2 --to doing)", [(2, "doing")]),
        ],
    )
    def test_parse(self, command, expected):
        assert ken_transitions(command) == expected


# -- Session usage ------------------------------------------------------------------


class TestSessionUsage:
    def test_window_and_subagents(self, transcript):
        su = session_usage(transcript)
        assert su.task_ids() == [7]
        assert su.harness_version == "2.1.336"
        opus = su.by_task[(7, OPUS)]
        # m2 + m3: the doing call itself (m1) is before the window, m4 after it
        assert opus.calls == 2
        assert opus.output_tokens == 140
        assert opus.cache_read_tokens == 2000
        assert opus.started_at == "2026-12-04T10:05:00Z"
        assert opus.ended_at == "2026-12-04T10:09:00Z"
        haiku = su.by_task[(7, HAIKU)]
        assert (haiku.calls, haiku.output_tokens) == (2, 50)  # nested sub-agent counted

    def test_entries_follow_the_contract(self, transcript):
        entries = session_usage(transcript).entries(7)
        assert [e["model"] for e in entries] == [HAIKU, OPUS]
        e = entries[1]
        assert e["harness"] == "claude-code"
        assert e["provider"] == "anthropic"
        assert e["session_id"] == SESSION
        assert e["reasoning_tokens"] <= e["output_tokens"]
        assert session_usage(transcript).entries(8) == []

    def test_whole_session(self, transcript):
        su = session_usage(transcript, whole_session_task=9)
        assert su.task_ids() == [9]
        assert su.by_task[(9, OPUS)].output_tokens == 999 + 5 + 100 + 40 + 777

    def test_thinking_clamped_to_output(self, tmp_path):
        path = _write(
            tmp_path / "s.jsonl", _assistant("m", usage=_usage(out=3, thinking=9))
        )
        su = session_usage(path, whole_session_task=1)
        assert su.by_task[(1, OPUS)].reasoning_tokens == 3

    def test_cache_write_1h_split(self, tmp_path):
        usage = _usage(write=50) | {
            "cache_creation": {
                "ephemeral_5m_input_tokens": 10,
                "ephemeral_1h_input_tokens": 40,
            }
        }
        path = _write(tmp_path / "s.jsonl", _assistant("m", usage=usage))
        counters = session_usage(path, whole_session_task=1).by_task[(1, OPUS)]
        assert (counters.cache_write_tokens, counters.cache_write_1h_tokens) == (50, 40)

    def test_cache_write_1h_clamped_and_optional(self, tmp_path):
        over = _usage(write=5) | {"cache_creation": {"ephemeral_1h_input_tokens": 9}}
        path = _write(
            tmp_path / "s.jsonl",
            _assistant("m1", usage=over) + _assistant("m2", usage=_usage(write=7)),
        )
        counters = session_usage(path, whole_session_task=1).by_task[(1, OPUS)]
        assert (counters.cache_write_tokens, counters.cache_write_1h_tokens) == (12, 5)

    def test_garbage_lines_skipped(self, tmp_path):
        path = tmp_path / "s.jsonl"
        path.write_text(
            'not json "assistant"\n' + json.dumps(_assistant("m")[0]) + "\n"
        )
        assert session_usage(path, whole_session_task=1).by_task[(1, OPUS)].calls == 1

    def test_find_transcript(self, transcript):
        assert usage_claude.find_transcript(SESSION) == transcript
        assert usage_claude.find_transcript("nope") is None
        assert usage_claude.find_transcript("") is None


# -- CLI ------------------------------------------------------------------------------


class _Resp:
    def __init__(self, body=b"{}"):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def read(self):
        return self._body


def _recorder(fail=None):
    """Urlopen stand-in: records (method, url, body); ``fail`` raises for PUTs."""
    calls = []

    def _impl(req, *_args, **_kwargs):
        body = json.loads(req.data) if req.data else None
        calls.append((req.get_method(), req.full_url, body))
        if req.get_method() == "PUT" and fail is not None:
            raise fail
        if req.get_method() == "PATCH":
            return _Resp(json.dumps({"id": 7, "status": body["status"]}).encode())
        return _Resp()

    return _impl, calls


def _run(args, impl, stdin=None):
    with patch("dashboard.ken.http.urllib_request.urlopen", impl):
        return CliRunner().invoke(
            ken.cli, ["--base-url", "https://board", "--token", "t", *args], input=stdin
        )


def _puts(calls):
    return [c for c in calls if c[0] == "PUT"]


class TestPush:
    def test_dry_run(self, transcript):
        impl, calls = _recorder()
        r = _run(["usage", "push", "--transcript", str(transcript), "--dry-run"], impl)
        assert r.exit_code == 0, r.output
        assert calls == []
        assert [e["model"] for e in json.loads(r.output)["7"]] == [HAIKU, OPUS]

    def test_push_current_session(self, transcript, monkeypatch):
        monkeypatch.setenv(usage_claude.SESSION_ENV, SESSION)
        impl, calls = _recorder()
        r = _run(["usage", "push"], impl)
        assert r.exit_code == 0, r.output
        (put,) = _puts(calls)
        assert put[1] == "https://board/api/v1/tasks/7/usage"
        assert len(put[2]["entries"]) == 2
        assert "Usage: #7" in r.output

    def test_no_session(self):
        impl, _ = _recorder()
        r = _run(["usage", "push"], impl)
        assert r.exit_code != 0
        assert "no session" in r.output

    def test_unknown_session(self):
        impl, _ = _recorder()
        r = _run(["usage", "push", "--session", "nope"], impl)
        assert "no transcript found" in r.output

    def test_whole_session_needs_task(self, transcript):
        impl, _ = _recorder()
        r = _run(
            ["usage", "push", "--transcript", str(transcript), "--whole-session"], impl
        )
        assert "--whole-session needs --task" in r.output

    def test_nothing_to_push(self, transcript):
        impl, calls = _recorder()
        r = _run(
            ["usage", "push", "--transcript", str(transcript), "--task", "8"], impl
        )
        assert r.exit_code == 0
        assert _puts(calls) == []
        assert "No usage to push" in r.output

    def test_from_json(self):
        impl, calls = _recorder()
        body = {"entries": [{"harness": "codex-cli", "session_id": "s", "model": "m"}]}
        r = _run(
            ["usage", "push", "--from", "json", "--task", "3"], impl, json.dumps(body)
        )
        assert r.exit_code == 0, r.output
        assert _puts(calls)[0][2] == body

    @pytest.mark.parametrize(
        ("stdin", "message"),
        [
            ("{", "not valid JSON"),
            ("[]", "non-empty list"),
            ('{"x": 1}', "non-empty list"),
        ],
    )
    def test_from_json_invalid(self, stdin, message):
        impl, _ = _recorder()
        r = _run(["usage", "push", "--from", "json", "--task", "3"], impl, stdin)
        assert message in r.output

    def test_from_json_needs_task(self):
        impl, _ = _recorder()
        r = _run(["usage", "push", "--from", "json"], impl, "[]")
        assert "--from json needs --task" in r.output


class TestSpool:
    def test_network_error_spools_then_replays(self, transcript):
        down, _ = _recorder(fail=urllib_error.URLError("refused"))
        r = _run(["usage", "push", "--transcript", str(transcript)], down)
        assert r.exit_code == 1
        assert "spooled" in r.output
        assert len(list(usage_push.spool_dir().glob("*.json"))) == 1

        up, calls = _recorder()
        r = _run(["usage", "push", "--from", "json", "--task", "3"], up, '[{"a": 1}]')
        assert r.exit_code == 0, r.output
        urls = [c[1] for c in _puts(calls)]
        assert "https://board/api/v1/tasks/7/usage" in urls  # replayed
        assert list(usage_push.spool_dir().glob("*.json")) == []

    def test_server_error_spools(self, transcript):
        err = urllib_error.HTTPError("u", 503, "down", {}, io.BytesIO(b"busy"))
        impl, _ = _recorder(fail=err)
        r = _run(["usage", "push", "--transcript", str(transcript)], impl)
        assert "spooled" in r.output

    def test_rejection_is_not_spooled(self, transcript):
        err = urllib_error.HTTPError("u", 403, "forbidden", {}, io.BytesIO(b"no"))
        impl, _ = _recorder(fail=err)
        r = _run(["usage", "push", "--transcript", str(transcript)], impl)
        assert r.exit_code == 1
        assert "rejected by the board (HTTP 403: no)" in r.output
        assert not usage_push.spool_dir().exists()

    def test_other_board_not_replayed(self, transcript):
        down, _ = _recorder(fail=urllib_error.URLError("refused"))
        _run(["usage", "push", "--transcript", str(transcript)], down)
        impl, calls = _recorder()
        with patch("dashboard.ken.http.urllib_request.urlopen", impl):
            CliRunner().invoke(
                ken.cli,
                [
                    "--base-url",
                    "https://other",
                    "usage",
                    "push",
                    "--from",
                    "json",
                    "--task",
                    "3",
                ],
                input="[{}]",
            )
        assert [c[1] for c in _puts(calls)] == ["https://other/api/v1/tasks/3/usage"]

    def test_corrupt_spool_file_dropped(self):
        usage_push.spool_dir().mkdir(parents=True)
        bad = usage_push.spool_dir() / "bad.json"
        bad.write_text("{")
        impl, _ = _recorder()
        _run(["usage", "push", "--from", "json", "--task", "3"], impl, "[{}]")
        assert not bad.exists()


class TestAutoPush:
    @pytest.mark.parametrize(
        "args",
        [
            ["move", "7", "--to", "review"],
            ["update", "7", "--status", "review"],
            ["done", "7"],
        ],
    )
    def test_status_change_pushes(self, transcript, monkeypatch, args):
        monkeypatch.setenv(usage_claude.SESSION_ENV, SESSION)
        impl, calls = _recorder()
        r = _run(args, impl)
        assert r.exit_code == 0, r.output
        assert [c[0] for c in calls] == ["PATCH", "PUT"]
        assert calls[1][1] == "https://board/api/v1/tasks/7/usage"

    def test_plain_update_does_not_push(self, transcript, monkeypatch):
        monkeypatch.setenv(usage_claude.SESSION_ENV, SESSION)
        impl, calls = _recorder()
        _run(["update", "7", "--who", "X"], impl)
        assert [c[0] for c in calls] == ["PATCH"]

    def test_outside_claude_code_silent(self, transcript):
        impl, calls = _recorder()
        r = _run(["move", "7", "--to", "review"], impl)
        assert [c[0] for c in calls] == ["PATCH"]
        assert "Usage" not in r.output

    def test_opt_out(self, transcript, monkeypatch):
        monkeypatch.setenv(usage_claude.SESSION_ENV, SESSION)
        monkeypatch.setenv(usage_push.USAGE_ENV, "off")
        impl, calls = _recorder()
        _run(["move", "7", "--to", "review"], impl)
        assert [c[0] for c in calls] == ["PATCH"]

    def test_failure_never_fails_the_move(self, transcript, monkeypatch):
        monkeypatch.setenv(usage_claude.SESSION_ENV, SESSION)
        impl, _ = _recorder()
        with patch.object(
            usage_claude, "session_usage", side_effect=RuntimeError("boom")
        ):
            r = _run(["move", "7", "--to", "review"], impl)
        assert r.exit_code == 0
        assert "usage push skipped (RuntimeError: boom)" in r.output

    def test_network_failure_spools_quietly(self, transcript, monkeypatch):
        monkeypatch.setenv(usage_claude.SESSION_ENV, SESSION)
        impl, _ = _recorder(fail=urllib_error.URLError("refused"))
        r = _run(["move", "7", "--to", "review"], impl)
        assert r.exit_code == 0
        assert "spooled" in r.output


class TestShow:
    def _body(self, entries):
        totals = {
            "calls": 3,
            "input_tokens": 1,
            "output_tokens": 2,
            "reasoning_tokens": 0,
            "cache_read_tokens": 4,
            "cache_write_tokens": 5,
        }
        return {
            "task_id": 7,
            "entries": entries,
            "totals": totals,
            "by_model": (
                [{"provider": "anthropic", "model": OPUS, **totals}] if entries else []
            ),
        }

    def _impl(self, body):
        def _get(req, *_a, **_k):
            return _Resp(json.dumps(body).encode())

        return _get

    def test_table(self):
        body = self._body([{"harness": "claude-code", "session_id": "s"}])
        r = _run(["usage", "show", "7"], self._impl(body))
        assert r.exit_code == 0, r.output
        assert OPUS in r.output
        assert "TOTAL" in r.output
        assert "1 session(s)" in r.output

    def test_cost_column(self):
        body = self._body([{"harness": "claude-code", "session_id": "s"}])
        body["by_model"][0]["cost"] = {"usd": 18.8, "complete": True}
        body["cost"] = {
            "usd": 18.8,
            "complete": False,
            "unpriced_models": ["anthropic/x"],
        }
        r = _run(["usage", "show", "7"], self._impl(body))
        assert "≈ $18.80" in r.output
        assert "≥ $18.80" in r.output
        assert "no price: anthropic/x" in r.output

    def test_cost_absent_or_tiny(self):
        body = self._body([{"harness": "claude-code", "session_id": "s"}])
        body["cost"] = {"usd": 0.001, "complete": True, "unpriced_models": []}
        r = _run(["usage", "show", "7"], self._impl(body))
        assert "≈ <$0.01" in r.output  # TOTAL
        model_line = next(line for line in r.output.splitlines() if OPUS in line)
        assert model_line.rstrip().endswith("-")  # no cost for the model

    def test_empty(self):
        r = _run(["usage", "show", "7"], self._impl(self._body([])))
        assert "No usage recorded for #7." in r.output

    def test_json(self):
        body = self._body([])
        r = _run(["usage", "show", "7", "--json"], self._impl(body))
        assert json.loads(r.output) == body
