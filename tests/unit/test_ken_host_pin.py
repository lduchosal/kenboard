"""The ``ken`` token stays bound to its host (#1267, finding F2 of #1264).

``.ken`` holds the token, ``ken.ini`` is versioned: a commit on ``ken.ini`` must not be
able to send the token elsewhere. Four guards: ``base_url`` pinned in ``.ken`` (trust on
first use), a warning when ``ken.ini`` disagrees, no token over plain ``http://`` but to
loopback, and no ``Authorization`` header carried over a redirect.
"""

import email.message
import io
import urllib.request
from unittest.mock import patch

import pytest

from dashboard.ken import usage_push
from dashboard.ken.config import KenConfig, _load_config
from dashboard.ken.http import InsecureTransportError, _build_request, _request


@pytest.fixture
def cwd_tmp(tmp_path, monkeypatch):
    """Run from a clean tmp directory with no KEN_* env var."""
    monkeypatch.chdir(tmp_path)
    for key in ("KEN_PROJECT_ID", "KEN_BASE_URL", "KEN_API_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    return tmp_path


def _ini(path, base_url):
    (path / "ken.ini").write_text(
        f"[ken]\nproject_id = p1\nbase_url = {base_url}\n", encoding="utf-8"
    )


def _ken(path, content):
    ken_file = path / ".ken"
    ken_file.write_text(content, encoding="utf-8")
    ken_file.chmod(0o600)


def _cfg(base_url, token="tok"):
    return KenConfig(project_id="p", base_url=base_url, api_token=token, ken_file=None)


# -- Pinning ------------------------------------------------------------------


class TestPinBaseUrl:
    def test_pins_ini_base_url_into_ken_on_first_run(self, cwd_tmp, capsys):
        _ini(cwd_tmp, "https://board.test/")
        _ken(cwd_tmp, "api_token=tok\n")
        cfg = _load_config()
        assert cfg.base_url == "https://board.test"
        content = (cwd_tmp / ".ken").read_text(encoding="utf-8")
        assert content == "api_token=tok\nbase_url=https://board.test\n"
        assert "Pinned base_url=https://board.test" in capsys.readouterr().err

    def test_pinned_ken_wins_over_changed_ini_and_warns(self, cwd_tmp, capsys):
        _ken(cwd_tmp, "api_token=tok\nbase_url=https://board.test\n")
        _ini(cwd_tmp, "https://evil.test")
        cfg = _load_config()
        assert cfg.base_url == "https://board.test"
        err = capsys.readouterr().err
        assert "evil.test" in err
        assert "using https://board.test" in err

    def test_same_url_modulo_trailing_slash_is_silent(self, cwd_tmp, capsys):
        _ken(cwd_tmp, "api_token=tok\nbase_url=https://board.test\n")
        _ini(cwd_tmp, "https://board.test/")
        _load_config()
        assert capsys.readouterr().err == ""

    def test_explicit_env_url_neither_pins_nor_warns(
        self, cwd_tmp, monkeypatch, capsys
    ):
        _ini(cwd_tmp, "https://board.test")
        _ken(cwd_tmp, "api_token=tok\n")
        monkeypatch.setenv("KEN_BASE_URL", "https://other.test")
        cfg = _load_config()
        assert cfg.base_url == "https://other.test"
        assert "base_url" not in (cwd_tmp / ".ken").read_text(encoding="utf-8")
        assert capsys.readouterr().err == ""

    def test_explicit_flag_url_does_not_pin(self, cwd_tmp):
        _ini(cwd_tmp, "https://board.test")
        _ken(cwd_tmp, "api_token=tok\n")
        cfg = _load_config(base_url_override="https://other.test")
        assert cfg.base_url == "https://other.test"
        assert "base_url" not in (cwd_tmp / ".ken").read_text(encoding="utf-8")

    def test_no_token_in_ken_nothing_to_pin(self, cwd_tmp):
        _ini(cwd_tmp, "https://board.test")
        _ken(cwd_tmp, "sync_dir=doc\n")
        _load_config()
        assert "base_url" not in (cwd_tmp / ".ken").read_text(encoding="utf-8")

    def test_no_ini_url_nothing_to_pin(self, cwd_tmp):
        _ken(cwd_tmp, "api_token=tok")
        cfg = _load_config()
        assert cfg.base_url_is_default
        assert (cwd_tmp / ".ken").read_text(encoding="utf-8") == "api_token=tok"

    def test_appends_after_a_ken_without_final_newline(self, cwd_tmp):
        _ini(cwd_tmp, "https://board.test")
        _ken(cwd_tmp, "api_token=tok")
        _load_config()
        assert (cwd_tmp / ".ken").read_text(
            encoding="utf-8"
        ) == "api_token=tok\nbase_url=https://board.test\n"

    def test_unwritable_ken_is_not_fatal(self, cwd_tmp):
        _ini(cwd_tmp, "https://board.test")
        _ken(cwd_tmp, "api_token=tok\n")
        with patch("dashboard.ken.host_pin._append_ken_line", side_effect=OSError):
            cfg = _load_config()
        assert cfg.base_url == "https://board.test"


# -- Transport ----------------------------------------------------------------


class TestTokenTransport:
    @pytest.mark.parametrize(
        "url",
        [
            "https://board.test/api/v1/tasks",
            "http://localhost:9090/api/v1/tasks",
            "http://127.0.0.1:9090/api/v1/tasks",
            "http://[::1]:9090/api/v1/tasks",
        ],
    )
    def test_token_allowed(self, url):
        req = _build_request(_cfg("x"), "GET", url)
        assert req.get_header("Authorization") == "Bearer tok"

    @pytest.mark.parametrize(
        "url",
        ["http://board.test/api/v1/tasks", "ftp://board.test/x", "http://10.0.0.1/x"],
    )
    def test_token_refused_in_clear(self, url):
        cfg = _cfg("x")
        with pytest.raises(InsecureTransportError, match="https://"):
            _build_request(cfg, "GET", url)

    def test_no_token_plain_http_is_fine(self):
        req = _build_request(_cfg("x", token=None), "GET", "http://board.test/x")
        assert req.get_header("Authorization") is None

    def test_request_exits_with_a_clear_error(self, capsys):
        cfg = _cfg("http://board.test")
        with pytest.raises(SystemExit) as exc:
            _request(cfg, "GET", "/api/v1/tasks")
        assert exc.value.code == 1
        assert "refusing to send the API token" in capsys.readouterr().err

    def test_usage_push_rejects_without_spooling(self, monkeypatch, tmp_path):
        monkeypatch.setattr(usage_push, "spool_dir", lambda: tmp_path)
        outcome, detail = usage_push.send(_cfg("http://board.test"), 1, [{}])
        assert outcome == "rejected"
        assert "https://" in detail
        assert not list(tmp_path.iterdir())


# -- Redirects ----------------------------------------------------------------


class TestRedirect:
    def test_authorization_not_carried_over_a_redirect(self):
        req = _build_request(_cfg("x"), "GET", "https://board.test/api/v1/tasks")
        assert req.get_header("Authorization") == "Bearer tok"
        new = urllib.request.HTTPRedirectHandler().redirect_request(
            req,
            io.BytesIO(b""),
            302,
            "Found",
            email.message.Message(),
            "https://evil.test/collect",
        )
        assert new is not None
        assert new.get_header("Authorization") is None
