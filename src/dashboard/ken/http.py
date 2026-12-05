"""HTTP client for the ``ken`` CLI.

Talks to the kenboard REST API via the stdlib (no extra HTTP dependency).
"""

from __future__ import annotations

import json as json_lib
import sys
from typing import TYPE_CHECKING, Any
from urllib import error as urllib_error
from urllib import parse as urllib_parse
from urllib import request as urllib_request

import click

from dashboard.ken.config import KEN_FILE, KEN_INI_FILE, KenConfig, _version

if TYPE_CHECKING:
    import ssl


def _ssl_context() -> ssl.SSLContext | None:
    """Build an SSL context using certifi's CA bundle.

    Python installed via python.org on macOS ships without a CA bundle (the user must
    run ``Install Certificates.command`` manually). Using ``certifi.where()`` as the CA
    file makes ``ken`` work plug-and-play on any Python installation. ``certifi`` is a
    declared runtime dependency (ken #1238) and updates its CA bundle automatically on
    ``pip install --upgrade kenboard``.
    """
    import ssl

    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return None


_SSL_CTX = _ssl_context()


def _default_base_url_hint(cfg: KenConfig) -> str:
    """Explain an unconfigured ``base_url`` when a call fails (#1021).

    ``ken`` searches upward from the cwd for ``.ken``/``ken.ini``. Run it from a
    directory outside the project — a scratch dir holding the ``--desc-file``, say —
    and the search comes up empty, ``base_url`` silently falls back to
    ``http://localhost:9090``, and the write lands on whatever happens to listen
    there. The failure then looks like the board rejecting the request (#1013 was
    filed as a kenboard bug on exactly this basis: an unrelated local service
    answered ``400 Method PATCH not implemented (try POST)``).

    Commands needing a ``project_id`` (``list``, ``add``) fail early on the missing
    config; the ones addressing a task by id (``update``, ``move``, ``done``) have
    nothing to catch them — hence this hint. Empty when a base_url was configured.
    """
    if not cfg.base_url_is_default:
        return ""
    root = cfg.search_root or "the current directory"
    return (
        f"\nHint: no {KEN_FILE} / {KEN_INI_FILE} was found above {root}, so ken used "
        f"its built-in default base_url ({cfg.base_url}) — this request never reached "
        "your board.\n"
        "      Run ken from the project directory (--desc-file accepts an absolute "
        "path), or pass --base-url / set KEN_BASE_URL."
    )


_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class InsecureTransportError(urllib_error.URLError):
    """The API token would travel in clear over plain ``http://`` (#1267)."""

    def __init__(self, scheme: str, host: str | None) -> None:
        """Name the scheme and host the token was about to be sent to."""
        super().__init__(
            f"refusing to send the API token over {scheme}:// to {host} "
            "— set an https:// base_url"
        )


def _check_token_transport(url: str) -> None:
    """Refuse to send the token over ``http://`` to anything but loopback (#1267).

    Raises:
        InsecureTransportError: ``url`` is plain http to a non-loopback host.
    """
    parts = urllib_parse.urlsplit(url)
    if parts.scheme == "https" or (
        parts.scheme == "http" and parts.hostname in _LOOPBACK_HOSTS
    ):
        return
    raise InsecureTransportError(parts.scheme, parts.hostname)


def _build_request(
    cfg: KenConfig,
    method: str,
    url: str,
    body: dict[str, Any] | None = None,
) -> urllib_request.Request:
    """Build the signed JSON request every call goes out with."""
    data = json_lib.dumps(body).encode("utf-8") if body is not None else None
    headers = {
        "Content-Type": "application/json",
        "User-Agent": f"ken/{_version()} Python/{sys.version.split()[0]}",
    }
    req = urllib_request.Request(url, data=data, headers=headers, method=method)
    if cfg.api_token:
        _check_token_transport(url)
        # Unredirected: urllib copies ``req.headers`` onto a redirect, whatever host
        # it points to (#1267) — the token goes to the URL ken was asked to call and
        # nowhere else. A redirect then answers 401 instead of leaking it.
        req.add_unredirected_header("Authorization", f"Bearer {cfg.api_token}")
    return req


def _try_request(cfg: KenConfig, method: str, path: str) -> Any:  # noqa: ANN401
    """Best-effort call: parsed body, or ``None`` when anything goes wrong.

    For the enrichment a command can live without. ``ken init`` reads the project's
    display name off ``/api/v1/projects``, which a token minted by an onboarding link is
    not allowed to call — it is scoped to one project, and the board answers 403
    ("cannot resolve project for scope check") on the cross-project listing. Losing the
    label must not sink the bootstrap.
    """
    try:
        with urllib_request.urlopen(
            _build_request(cfg, method, cfg.base_url + path), context=_SSL_CTX
        ) as resp:
            raw = resp.read()
            return json_lib.loads(raw) if raw else None
    except urllib_error.HTTPError as e:
        # Une HTTPError porte le corps de la réponse (socket / fichier
        # temporaire) : la fermer, sinon ResourceWarning dès Python 3.14.
        e.close()
        return None
    except (urllib_error.URLError, ValueError):
        return None


def _request(
    cfg: KenConfig,
    method: str,
    path: str,
    *,
    body: dict[str, Any] | None = None,
    hints: dict[int, str] | None = None,
    # ANN401 : JSON parsé, forme libre.
) -> Any:  # noqa: ANN401
    """Send a JSON request, return parsed response or None on empty body.

    Errors name the full URL, not just the path: knowing *which host* answered is what
    tells a real board error apart from a call that silently went to the default
    localhost fallback (#1021). Applies to every endpoint — this is the CLI's only HTTP
    entry point.

    ``hints`` maps an HTTP status to an extra line appended to the error — what a caller
    knows about *its own* call that the generic client cannot (``ken init`` reading a
    401 as an expired token in the onboarding link, say).
    """
    url = cfg.base_url + path
    try:
        req = _build_request(cfg, method, url, body)
    except InsecureTransportError as e:
        click.echo(f"Error: {e.reason}", err=True)
        sys.exit(1)
    try:
        with urllib_request.urlopen(req, context=_SSL_CTX) as resp:
            raw = resp.read()
            if not raw:
                return None
            return json_lib.loads(raw)
    except urllib_error.HTTPError as e:
        with e:  # ferme le corps de la réponse (ResourceWarning dès 3.14)
            body_text = e.read().decode("utf-8", errors="replace")
        click.echo(
            f"Error: HTTP {e.code} on {method} {url}: {body_text}"
            f"{(hints or {}).get(e.code, '')}{_default_base_url_hint(cfg)}",
            err=True,
        )
        sys.exit(1)
    except urllib_error.URLError as e:
        click.echo(
            f"Error: cannot reach {url}: {e.reason}{_default_base_url_hint(cfg)}",
            err=True,
        )
        sys.exit(1)


def _require_project(cfg: KenConfig) -> str:
    """Return the resolved project_id or exit with a clear error."""
    if not cfg.project_id:
        click.echo(
            "Error: no project configured. Run `ken init <onboarding-url>` "
            '(the board\'s "copy onboard link" button) or set KEN_PROJECT_ID.',
            err=True,
        )
        sys.exit(1)
    return cfg.project_id
