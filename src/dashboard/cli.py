"""CLI entry point."""

import sys

import click

# Force UTF-8 on Windows so kenboard CLI output (migration logs, error
# messages) does not crash on non-ASCII characters (#148).
if sys.platform == "win32":  # pragma: no cover
    for _stream_name in ("stdout", "stderr"):
        _stream = getattr(sys, _stream_name)
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8")


@click.group()
@click.version_option(package_name="kenboard")  # type: ignore[call-arg]
def cli() -> None:
    """Dashboard management commands."""


@cli.command()
@click.option("--host", default="127.0.0.1", help="Host to bind to.")
@click.option("--port", default=5000, help="Port to bind to.")
@click.option("--debug", is_flag=True, help="Enable debug mode.")
def serve(host: str, port: int, *, debug: bool) -> None:
    """Start the Flask development server (local dev only).

    Refuses to run without ``--debug`` to make it impossible to accidentally serve
    production traffic from Werkzeug — that's the server that prints "WARNING: This is a
    development server. Do not use it in a production deployment." For prod, use a real
    WSGI server (gunicorn, see INSTALL.md).
    """
    if not debug:
        click.echo(
            "Refusal: `kenboard serve` runs the Werkzeug development "
            "server, which is single-threaded, unhardened, and not "
            "intended for production traffic.\n"
            "  - For local development:  kenboard serve --debug\n"
            "  - For production:         "
            'gunicorn "dashboard.app:create_app()" '
            "--bind 0.0.0.0:8080 --workers 4\n"
            "See INSTALL.md section 7 for the full production setup.",
            err=True,
        )
        sys.exit(2)
    if host != "127.0.0.1":
        click.echo(
            "Refusal: --debug exposes the Werkzeug debug console (RCE risk) "
            "and must stay local. Run without --debug or with --host 127.0.0.1.",
            err=True,
        )
        sys.exit(2)

    from dashboard.app import create_app

    app = create_app()
    app.run(host=host, port=port, debug=debug)


@cli.command()
@click.option(
    "--bind",
    default="0.0.0.0:8080",
    help="Address to bind to (host:port). Default 0.0.0.0:8080.",
)
@click.option(
    "--workers",
    default=4,
    type=int,
    help="Number of gunicorn worker processes. Default 4.",
)
def prod(bind: str, workers: int) -> None:
    """Start kenboard in production mode via gunicorn.

    Wraps gunicorn so the operator does not need to remember the WSGI target string.
    Requires the optional ``prod`` extra: ``pip install "kenboard[prod]"``.
    """
    try:
        from gunicorn.app.wsgiapp import WSGIApplication
    except ImportError:
        click.echo(
            "Refusal: gunicorn is not installed. Install the prod extra:\n"
            '    pip install "kenboard[prod]"\n'
            "Then re-run `kenboard prod`.",
            err=True,
        )
        sys.exit(2)

    # gunicorn's WSGIApplication reads from sys.argv. Rebuild it as if
    # the operator had typed `gunicorn --bind … --workers … dashboard.app:create_app()`
    # so all the standard gunicorn flags remain reachable via env vars
    # / config files for advanced users.
    sys.argv = [
        "gunicorn",
        "--bind",
        bind,
        "--workers",
        str(workers),
        "dashboard.app:create_app()",
    ]
    WSGIApplication().run()


def _run_migrations(user: str, password: str, database: str) -> None:
    """Apply pending migrations with the in-house runner (#1249); exit 1 on error."""
    from dashboard.config import Config
    from dashboard.migrate import MigrationError
    from dashboard.migrate import migrate as run_migrate

    try:
        run_migrate(
            host=Config.DB_HOST,
            port=Config.DB_PORT,
            user=user,
            password=password,
            database=database,
            echo=click.echo,
        )
    except MigrationError as exc:
        click.echo(f"migration failed: {exc}", err=True)
        sys.exit(1)


@cli.command()
def migrate() -> None:
    """Run database migrations on the production database."""
    from dashboard.config import Config

    _run_migrations(Config.DB_MIGRATE_USER, Config.DB_MIGRATE_PASSWORD, Config.DB_NAME)


@cli.command()
@click.argument("name")
def set_password(name: str) -> None:
    """Set or reset a user's password (prompts twice for confirmation)."""
    import getpass

    from argon2 import PasswordHasher

    import dashboard.db as db_module

    pw = getpass.getpass(f"New password for {name}: ")
    pw2 = getpass.getpass("Confirm: ")
    if pw != pw2:
        click.echo("Passwords do not match", err=True)
        sys.exit(1)
    # #198: enforce the same zxcvbn-based strength policy the API uses.
    from dashboard.password_strength import validate_password_strength

    try:
        validate_password_strength(pw)
    except ValueError as e:
        click.echo(str(e), err=True)
        sys.exit(1)
    h = PasswordHasher().hash(pw)
    conn = db_module.get_connection()
    queries = db_module.load_queries()
    try:
        row = queries.usr_get_by_name(conn, name=name)
        if not row:
            click.echo(f"User {name} not found", err=True)
            sys.exit(1)
        queries.usr_update_password(conn, id=row["id"], password_hash=h)
        click.echo(f"Password updated for {name}")
    finally:
        conn.close()


@cli.command()
@click.option(
    "--yes",
    is_flag=True,
    help="Skip interactive confirmation (for scripted use).",
)
def grant_legacy_read(*, yes: bool) -> None:
    """Grant ``read`` on every existing category to every non-admin user (#197).

    Opt-in recovery path for deployments migrating from a pre-permissions
    version: the default-closed policy locks everyone out until an admin
    assigns scopes. Running this once restores the pre-migration "everyone
    sees everything" behaviour, only in read mode. Admins already bypass
    scopes via ``users.is_admin``; this command only touches non-admins.

    Idempotent: existing entries are left untouched (``INSERT IGNORE``).
    """
    import dashboard.db as db_module

    if not yes:
        click.confirm(
            "Grant 'read' on every category to every non-admin user?",
            abort=True,
        )
    conn = db_module.get_connection()
    queries = db_module.load_queries()
    try:
        queries.usr_grant_all_categories_read(conn)
        click.echo("Done. Existing entries were left untouched.")
    finally:
        conn.close()


@cli.command()
def migrate_test() -> None:
    """Run database migrations on the test database."""
    from dashboard.config import Config

    _run_migrations(
        Config.DB_TEST_MIGRATE_USER,
        Config.DB_TEST_MIGRATE_PASSWORD,
        Config.DB_TEST_NAME,
    )


# Import-for-side-effect : attache les commandes burndown au groupe `cli`
# (#808). En fin de module — cli_burndown importe `cli` d'ici, un import en
# tête serait circulaire.
from dashboard import cli_burndown, cli_prices  # noqa: E402, F401  # isort: skip
