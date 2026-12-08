---
id: 1299
title: "github / publish job — Sonarcloud gate + windows-unit rouges"
status: done
who: "Claude"
due_date: 
updated_at: 2026-12-08T07:26:31
classified_at: 2026-12-07T23:55:33
classified_by: "key:038c1b37-7879-43bc-82aa-b83f61f6da8a:user:049c2571-0e1a-4e95-b0ad-3943f0f80a7e"
section: quality
section_title: "Code quality & CI"
---

# #1299 — github / publish job — Sonarcloud gate + windows-unit rouges

**TL;DR** — The publish job (Sonarcloud gate: 2 issues) and windows-unit (2 tests on `install-hook`) were red. Fixes: `litellm_prices` split up (complexity 16 → under 15), optional chain in `usage.js`, and the hook command now writes the absolute `ken` path in POSIX form (`C:/…`, no quotes) for the Git Bash that runs Claude Code hooks on Windows.

Deux jobs GitHub Actions rouges après la release 0.6.3 / #1261 (coût tokens LLM).

## 1. Publish — Sonarcloud Quality Gate (step 31/41)

Run : https://github.com/lduchosal/kenboard/actions/runs/47932249194/job/147023457164 (commit baa8c6d6)

```
[31/41] Sonarcloud Quality Gate
      ✗ Sonarcloud quality gate failed (2s) — full log: logs/publish/31-1.log
        ✗ Sonarcloud quality gate: FAILED
        Open issues: 2 (tolérance zéro, ken #1182)
          [CRITICAL] python:S3776 src/dashboard/prices_sync.py:137 — Refactor this function to reduce its Cognitive Complexity from 16 to the 15 allowed.
          [MINOR] javascript:S6582 src/dashboard/static/js/usage.js:32 — Prefer using an optional chain expression instead, as it's more concise and easier to read.
```

À faire :
- `prices_sync.py:137` — découper la fonction (complexité cognitive 16 → ≤ 15).
- `static/js/usage.js:32` — optional chaining (`a?.b`), puis `pdm run js-build`.

## 2. windows-unit (3.12) — tests unitaires

Run : https://github.com/lduchosal/kenboard/actions/runs/47628020219/job/146013848369 (release 0.6.3, 45081bdc)

```
FAILED tests/unit/test_ken_usage_hook.py::TestInstallHook::test_ken_outside_project_goes_local
FAILED tests/unit/test_ken_usage_hook.py::TestInstallHook::test_user_scope_uses_absolute_path
E   assert "'C:\\Users\\...n' usage hook" == 'C:\\Users\\r...en usage hook'
```

Analyse : `usage_install.hook_command()` passe le chemin absolu de `ken` dans `shlex.quote()`. Sous Windows le chemin contient `\` et `:` → shlex l'entoure de `'…'`, les tests attendent le chemin nu (et `test_user_scope_uses_absolute_path` attend en plus un séparateur `/` + `.venv/bin/ken`, layout POSIX).

À trancher :
- côté code : quel shell exécute la commande du hook Claude Code sous Windows (Git Bash ? cmd ?) → le quoting POSIX `'C:\…'` est-il correct là-bas, ou faut-il `as_posix()` / guillemets doubles ;
- côté tests : construire l'attendu avec la même fonction de quoting / `Path` plutôt qu'une f-string POSIX, ou skip Windows si le hook n'y est pas supporté.

## Résolution

### Modifications
- `src/dashboard/prices_sync.py` — per-entry filtering in `litellm_prices` moved into `_litellm_entry(key, entry, wanted)` → `((provider, model), prices) | None`; `litellm_prices` keeps only the loop and the bare-key vs `provider/` prefix precedence (S3776).
- `src/dashboard/static/js/usage.js` — `fmtCost`: `cost?.usd === null || cost?.usd === undefined` (S6582), same semantics; `dist/app.js` rebuilt.
- `src/dashboard/ken/usage_install.py` — `hook_command`: absolute branch `shlex.quote(ken.as_posix())` instead of `str(ken)`, docstring explains why (Claude Code runs hooks through bash, Git Bash on Windows).
- `tests/unit/test_ken_usage_hook.py` — expected values built from `shlex.quote(path.as_posix())` instead of a POSIX f-string.

### Comportements obtenus
- POSIX: unchanged (`as_posix()` = `str()`).
- Windows: the hook becomes `C:/Users/…/ken.exe usage hook` (no quotes, since `:` and `/` are shlex-safe) instead of `'C:\Users\…\ken' usage hook`. Bash ran both, but the first is consistent with the relative branch and the tests.
- Price sync: same result (prices_sync coverage 100%, tests unchanged).

### Garde-fous
- `pdm run check`: rc=0 (isort, black, docformatter, mypy, flake8, interrogate, refurb, ruff, vulture, deptry, JS gate, 1100 tests), quality gate tier 5 PASS.
- `pdm run test-cov`: 1152 passed, 97.12% total; `prices_sync.py` 100%, `usage_install.py` 97%.
- CI on `43aec23` (run 47940716814): windows-unit 3.12/3.13/3.14/3.15 ✓, build 3.11→3.15 ✓, SonarCloud ✓. Released in 0.6.4 (`29f5507`). The scheduled *Publish Package* job (Monday 09:00 UTC) has not run again since the fix.
---

[← retour à quality](index.md) · [voir log](../log/2026-12-07.md)
