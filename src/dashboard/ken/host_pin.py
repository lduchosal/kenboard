"""Bind the ``ken`` API token to its host (#1267, finding F2 of #1264).

Split out of :mod:`dashboard.ken.config` (size ratchet): ``_load_config`` calls
:func:`pin_base_url` once ``.ken`` and ``ken.ini`` are parsed.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import click

from dashboard.ken.config import KEN_FILE, KEN_INI_FILE, _append_ken_line

if TYPE_CHECKING:
    from pathlib import Path


def pin_base_url(
    ken_path: Path | None,
    file_data: dict[str, str],
    ini_data: dict[str, str],
    *,
    explicit_url: str | None = None,
) -> None:
    """Bind the token of ``.ken`` to the host it is meant for (#1267, F2 of #1264).

    ``.ken`` holds the token but ``base_url`` may come from ``ken.ini``, which is
    versioned: one commit on it would send every teammate's token to another host. So
    the ``base_url`` the token is used with is recorded next to it in ``.ken`` (trust on
    first use) — ``.ken`` beats ``ken.ini`` in the resolution chain, so from then on a
    changed ``ken.ini`` can no longer redirect the token; it only draws a warning.

    Nothing happens when the URL is explicit (``--base-url`` / ``KEN_BASE_URL``), or
    when ``.ken`` carries no token.
    """
    explicit = bool(explicit_url or os.environ.get("KEN_BASE_URL"))
    if explicit or ken_path is None or not file_data.get("api_token"):
        return
    ken_url = (file_data.get("base_url") or "").rstrip("/")
    ini_url = (ini_data.get("base_url") or "").rstrip("/")
    if ken_url:
        if ini_url and ini_url != ken_url:
            click.echo(
                f"Warning: {KEN_INI_FILE} sets base_url={ini_url} but {KEN_FILE} pins "
                f"the token to {ken_url} — using {ken_url}. If the board really moved, "
                f"edit base_url in {ken_path}.",
                err=True,
            )
        return
    if not ini_url:
        return
    try:
        _append_ken_line(ken_path, "base_url", ini_url)
    except OSError:
        return
    file_data["base_url"] = ini_url
    click.echo(f"Pinned base_url={ini_url} in {ken_path} (#1267)", err=True)
