# CLAUDE.md

Guidance for Claude Code when working in this repo.

## Project

**kenboard** — Flask + MySQL kanban / project-management dashboard. Published on
PyPI as `kenboard`. Internal package name is still `dashboard`.

Two console entry points (`pyproject.toml`):

- `kenboard` → `dashboard.cli:cli` — admin commands (`serve`, `build`,
  `migrate`, `migrate-test`, `set-password`, `prices sync|show`)
- `ken` → `dashboard.ken:cli` — task CLI used both interactively and by Claude
  to drive the board over the REST API

## Stack & architecture principles

See `doc/architecture.md` for the full picture. Hard rules from that doc:

- **No ORM.** SQL files in `src/dashboard/queries/*.sql` (loaded by `aiosql`)
  and `src/dashboard/migrations/*.sql` (run by `dashboard.migrate`, an in-house
  forward-only runner — ken #1249) are the source of truth.
- **Pydantic v2** validates inputs/outputs only — it does *not* generate SQL.
- **PyMySQL** is the driver. `db.get_connection()` returns a dict-cursor
  connection with autocommit.
- **Flask blueprints** under `src/dashboard/routes/` (categories, projects,
  tasks, users, keys, pages). App factory is `dashboard.app:create_app`.
- **Jinja2 templates** in `src/dashboard/templates/` are rendered by Flask.
- **Frontend** is vanilla JS + SortableJS, organised as ES modules under
  `src/dashboard/static/js/`, bundled by Vite to `src/dashboard/static/dist/app.js`
  (the file Flask serves). No framework. Biome handles lint + format; Vitest
  covers unit tests for non-DOM logic; `tsc --noEmit` runs JSDoc-based type
  checks on files that opt in via `// @ts-check`. The build step is allowed
  only as long as it stays this lean: one bundler, one test runner, one
  linter, no plugin sprawl.

## Layout

```
src/dashboard/
  app.py          # Flask factory
  cli.py          # `kenboard` admin CLI (click)
  ken/            # `ken` task CLI package (click, talks to REST API via stdlib)
  config.py       # Env / .env config
  db.py           # PyMySQL connection + aiosql loader
  auth.py         # API key middleware
  auth_user.py    # Flask-Login session auth
  ratelimit.py    # per-IP rate limits, counters in MySQL (#1250)
  logging.py      # structlog setup
  models/         # Pydantic v2 models (category, project, task, user, api_key)
  queries/        # *.sql consumed by aiosql
  migrate.py      # forward-only migration runner (`kenboard migrate`, #1249)
  migrations/     # *.sql applied by migrate.py (numbered, forward only)
  routes/         # Flask blueprints
  templates/      # Jinja2
  static/
    js/           # ES module sources (api.js, tasks.js, keyboard.js, ...)
    dist/         # Vite-bundled output (committed; served at /app.js)
    style.css
    sortable.min.js, marked.min.js, dompurify.min.js (vendored)
tests/
  unit/           # fast, no DB
  integration/    # hits dashboard_test DB
  e2e/            # Playwright browser tests
```

## Databases

Four MySQL users with least privilege (see `INSTALL.md` for the full setup):

| User | DB | Privileges |
|---|---|---|
| `dashboard` | `dashboard` | CRUD only |
| `dashboard_admin` | `dashboard` | DDL (used by `kenboard migrate`) |
| `dashboard_test` | `dashboard_test` | CRUD only |
| `dashboard_test_admin` | `dashboard_test` | DDL (used by `kenboard migrate-test`) |

Tests must never touch the production DB. Connection params come from `.env`
(see `.env.example`).

## Common commands

All managed via PDM scripts (`pyproject.toml [tool.pdm.scripts]`):

```sh
pdm run serve              # not defined — use: kenboard serve --debug
pdm run test               # pytest, excluding e2e
pdm run test-quick         # -x, fail fast
pdm run test-ci            # excludes integration + e2e
pdm run test-unit          # tests/unit only
pdm run test-integration   # tests/integration only (needs dashboard_test DB)
pdm run test-e2e           # tests/e2e (Playwright, needs running server + DB)
pdm run test-cov           # with coverage report

pdm run format             # black
pdm run isort
pdm run docformatter
pdm run lint               # ruff --fix
pdm run flake8
pdm run typecheck          # mypy (strict: disallow_untyped_defs)
pdm run interrogate        # docstring coverage (fail-under 95)
pdm run vulture
pdm run refurb
pdm run deptry             # declared vs imported deps of src/ ([tool.deptry])
pdm run py-audit           # pip-audit: known vulns in the venv (network)
pdm run py-malware         # GuardDog on kenboard[prod,oidc] closure, blocking (network)
pdm run dep-scorecard      # OpenSSF Scorecard → doc/dep-scorecard.{csv,md} (network)

pdm run check              # composite: isort, format, docformatter, typecheck,
                           # flake8, interrogate, refurb, lint, vulture,
                           # deptry, test-quick
```

`sh publish.sh --quality` runs the full quality gate. `sh publish.sh
[--patch|--minor|--major]` bumps the version (via `pdm-bump`, version lives in
`src/dashboard/__init__.py:__version__`) and publishes to PyPI.

After **any** `publish.sh` run, read `doc/dep-scorecard.md` and the log of the
*Dependency Scorecard* step: every `⚠` / `warning:` there is a supply-chain
divergence (ken #1242) to report to the operator verbatim in your summary —
never silence it or hand-edit `doc/dep-scorecard.{csv,md}`. A *Malicious Package
Scan* (GuardDog, #1241) failure is either a compromised release (stop, alert) or
a false positive to allowlist in `[tool.kenboard.guarddog]` only after reading
the flagged code.

## Code-quality gates

- mypy is strict: `disallow_untyped_defs`, `disallow_incomplete_defs`,
  `strict_equality`. Tests are exempted.
- Coverage `fail_under = 75`.
- interrogate `fail-under = 95` — every public function/class needs a
  docstring. Init methods/modules are exempted.
- Line length **88** (black, isort) but **125** for ruff `E501`
  (`[tool.ruff.lint.pycodestyle]`, héritage flake8).
- Docstring convention: **google** — style vérifié par ruff (`D`,
  `[tool.ruff.lint.pydocstyle]`) ; complétude (args/returns/raises) par
  flake8, scopé aux seules règles `DCO` de flake8-docstrings-complete
  (ken #993 — à re-migrer quand la famille `DOC` de ruff sortira de preview).
- ruff porte aussi les 413 règles par défaut 0.16 + les familles étendues
  (`extend-select`) ; refurb reste au composite : 57 de ses 93 checks n'ont
  pas d'équivalent ruff (audit ken #993).
- vulture min_confidence 80; whitelist lives in `vulture_whitelist.py`.

## `ken` CLI workflow

Project metadata is in `KENBOARD.md` (gitignored). Bootstrap once per repo
with `ken init "<onboarding-url>"` — the link behind the board's *copy
onboard link* button
(`https://<board>/onboard/cat/<cat-id>/project/<project-id>?token=<token>`),
or `ken init -` to read it from stdin and keep the token out of the shell
history. The URL carries `base_url`, `project_id` and the token, so `init`
works before any config exists — it cannot use the resolution chain, whose
fallback is `http://localhost:9090` (#1013, #1021). It writes `ken.ini`
(versioned, shared — `project_id`, `base_url`, `description` and the
wiki/sync paths) and, when a token is resolved, `.ken` (mode 0600,
gitignored, `api_token` + the `base_url` it is pinned to — #1267). Resolution chain for every other command:
flag > env > `.ken` > `ken.ini` > default. See `doc/ken-cli.md` for the
split (#778).
Then:

```sh
ken list --who Claude --status doing   # always use native filters
ken show <id>                          # human-readable by default
ken add "Title" --desc "..." --who Claude --status todo --json
ken update <id> --status review
ken move <id> --to doing
ken done <id>
```

Statuses: `todo` | `doing` | `review` | `done`. Prefer the human-readable
output (no `--json`) for `list` and `show` — the text format is compact and
directly readable. Only add `--json` when you need to capture a value as
input to another command (e.g. `ken add --json` to get the new task ID).
The `ken` binary uses only the stdlib for HTTP — do not add
`requests`/`httpx` as a runtime dep just for it.

### Working a task off the board

When the user asks Claude to pick up a kenboard task, follow this loop:

1. `ken list --who Claude --status todo` to see the queue. Pick one,
   announce the choice and why.
2. `ken move <id> --to doing` *before* starting the implementation, so the
   board reflects WIP and other agents/humans don't grab the same card.
3. Implement. Run the relevant quality gates (`pdm run lint`, the matching
   `pdm run test-*`). If pre-existing failures show up in unrelated areas
   (e.g. WIP from another in-flight task in the working tree), confirm they
   are not caused by your changes — `git stash && pdm run test-unit && git
   stash pop` is the quick way to prove a clean baseline.
4. **Update the task description BEFORE moving to review.** Write the
   new body to a file and pass it with `ken update <id> --desc-file
   <file>`. Open with a **TL;DR** — one or two sentences, *problème →
   ce qui a été fait* — so the card and the wiki page rendered from the
   same description are readable at a glance. Below it, preserve the
   original description verbatim, then append a `## Résolution` block
   with sections for *Modifications* (file paths + one-line summary),
   *Comportements obtenus*, and *Garde-fous* (which gates ran + their
   result). This is how the board accumulates an audit trail — the
   commit message alone is not enough since not every task maps 1:1 to
   a commit.
5. `ken move <id> --to review` once the description is updated.
6. **Classify the task for the wiki (#376).** The CLI prints a reminder
   after every move-to-review. Run `ken wiki groom <id> <section>` with
   the deepest matching path from `ARCHITECTURE.md` (e.g. `backend/api`
   beats `backend`). Run `ken wiki groom` with no args to list the
   available sections. Skipping leaves the task invisible to
   `ken wiki sync`.

Token usage (#1261): inside Claude Code, `ken move` / `ken update --status` /
`ken done` push the task's LLM usage automatically (window `--to doing` → next
status, sub-agents included) — another reason step 2 comes *before* the work.
A push failure is a warning, never an error; `ken usage push --dry-run` /
`ken usage show <id>` to inspect, `KEN_USAGE=off` to disable. `ken usage
install-hook` adds hooks that push after every turn (`Stop`/`SessionEnd`) and
run `ken usage sweep` daily (`SessionStart`, catch-up of the project's sessions);
`--check` to verify. The board values the tokens at read time with the
`model_prices` table (`kenboard prices sync` imports LiteLLM's public map,
`/admin/prices` for manual prices): cost badge on the cards, *Usage LLM*
section in the fullscreen view. Contract, cost rules and other harnesses:
`doc/llm-usage.md`.

Do **not** mark a task `done` yourself; that's the user's call after review.

## When making changes

- Read the relevant `queries/*.sql` and `models/*.py` before touching a route
  — the SQL file is the contract.
- New columns require both a numbered migration (with `-- rollback`) **and**
  updates to the matching query file and Pydantic model.
- Add/refresh docstrings for any new public symbol so `interrogate` stays
  green.
- Run `pdm run check` (or at least `pdm run lint typecheck test-quick`) before
  declaring work done.
- Don't introduce an ORM, don't migrate to a frontend framework, don't
  bypass the Pydantic validation layer. The JS toolchain (Vite + Vitest +
  Biome + tsc-via-JSDoc) is the upper bound on frontend complexity — do
  not add bundler plugins, a CSS pipeline, or a TS rewrite without an
  explicit reason.
- After touching any file under `src/dashboard/static/js/`, run
  `pdm run js-build` to refresh `static/dist/app.js` (the served bundle).
  `pdm run check` runs the full JS gate (lint + typecheck + tests + build).

## Writing migrations (read before adding any `migrations/*.sql`)

We've been burned three times (0008 → 0009 for `session_nonce`, 0010 → 0011
for `api_key.user_id`, 0012 → 0013 for `users.email`): the migration was
recorded as applied while the column was missing. Root cause, found when
yoyo was replaced (ken #1249): yoyo knows no in-file `-- rollback` marker —
its rollback lives in a separate `.rollback.sql` — so the destructive
"rollback" below the marker ran on every *forward* apply. The in-house
runner (`src/dashboard/migrate.py`) stops at that marker, records each file
in `_yoyo_migration` (table name kept for compatibility) only after all its
statements succeeded, and replays a failed file from its first statement.
**All** new migrations must follow these rules:

1. **Idempotent by construction.** Each DDL step must check
   `INFORMATION_SCHEMA.COLUMNS` / `TABLE_CONSTRAINTS` before running, and
   no-op (`DO 0`) if the change already exists. Use the
   `PREPARE`/`EXECUTE` pattern from `0009.readd_user_session_nonce.sql` or
   `0011.readd_api_key_user_id.sql` as a template — copy them, don't
   reinvent.
2. **One concern per `ALTER TABLE`.** Never combine `ADD COLUMN` +
   `ADD CONSTRAINT` + `ADD INDEX` in a single multi-clause ALTER. Split
   each into its own statement so a partial failure can be replayed
   step-by-step. Multi-clause ALTERs are the failure mode that creates
   stuck states.
3. **Let FKs auto-create their index.** Don't add an explicit
   `INDEX idx_xxx (col)` next to a `FOREIGN KEY (col)` — MySQL creates a
   covering index for the FK automatically and the redundancy is the
   kind of thing that bit us.
4. **Never edit a migration file after it has been applied anywhere.**
   The runner keys on the `migration_id` (filename), not the contents, so
   editing an applied migration changes *nothing* on a DB that already
   recorded it. If a previously-applied migration is broken on prod,
   add a recovery migration `00NN.readd_<thing>.sql` that `depends:` on
   the broken one and idempotently re-applies the change.
5. **Forward only.** Migrations are never rolled back. A line that is
   exactly `-- rollback` ends the forward section and nothing below it is
   ever executed — keep it a no-op (`SELECT 1`) anyway, for consistency
   with the history. If you need to undo a change, write a **separate
   forward migration** (`00NN.drop_<thing>.sql`). `-- depends: <id>` must
   name an earlier file; the runner applies files in lexical order.
6. **Mirror schema changes in `tests/conftest.py`.** The test DB is
   hand-rolled, not migrated by the runner. Add the column to the
   `CREATE TABLE` block *and* add a back-fill `ALTER TABLE` (split into
   atomic steps) for legacy carried-over test schemas.

When in doubt, read `0011.readd_api_key_user_id.sql` end-to-end — it is
the canonical example of every rule above applied together.
