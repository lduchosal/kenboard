---
id: 1261
title: "LLM / tokens et coûts modèle par tâche"
status: done
who: "Claude"
due_date: 
updated_at: 2026-12-06T14:01:15
classified_at: 2026-12-06T14:01:05
classified_by: "key:038c1b37-7879-43bc-82aa-b83f61f6da8a:user:049c2571-0e1a-4e95-b0ad-3943f0f80a7e"
section: backend/api
section_title: "REST API"
---

# #1261 — LLM / tokens et coûts modèle par tâche

**TL;DR** — On ne savait pas combien de tokens (ni de $) coûtait une tâche réalisée par un agent LLM. kenboard enregistre désormais les **tokens bruts par tâche** (sous-agents compris) via un contrat agnostique du harnais (`PUT /api/v1/tasks/<id>/usage`), alimenté par le collecteur `ken usage` (push à chaque changement de statut, hook Claude Code à chaque tour, rattrapage quotidien), et les **valorise à l'affichage** avec une table de prix (`model_prices`, import LiteLLM + prix manuels) : badge `≈ $…` sur la carte, section « Usage LLM » dans la vue plein écran, `ken usage show` avec colonne COST. Publié en 0.6.0 → 0.6.3.

---

Les tâches du kenboard sont créées et arbitrées par un modèle LLM. Est-il possible d'avoir des informations sur les coûts / tokens dépensés par le modèle pour réaliser une tâche ? On souhaite avoir une estimation des coûts par tâche.

## Analyse initiale (discussion en cours)

- Source : les transcripts Claude Code (`~/.claude/projects/<cwd>/*.jsonl`, sous-agents dans `<session>/subagents/`). Chaque message assistant porte `message.usage` (input, output, cache_read, cache_creation 5m/1h) et `message.model`. Dédup par `message.id`.
- Attribution : la fenêtre `ken move N --to doing` → `ken move N --to review` dans la même session.
- Prototype (scratchpad) sur les sessions locales `2113-ch*` : 229 $ en équivalent API, dont 106 $ attribués à 30 tâches (#1213 = 25 $, #1195 = 12 $). 54 % ne sont pas attribués (analyse avant doing, clôture après review, sous-agents).
- Questions ouvertes : chiffre affiché en $ équivalent API ou en tokens (abonnement Max), heuristique fenêtre vs tag explicite (env/hook), stockage côté serveur (table task_usage + endpoint) vs calcul local, rétention des transcripts (cleanupPeriodDays = 30 j par défaut).

## Décisions (2026-12-04)

- Stocker des **tokens bruts** par modèle (input, output, cache_read, cache_write 5m/1h, thinking), pas de $.
- **Inclure les sous-agents** : sommer leur `subagents/agent-<agentId>.jsonl` (dédup par `message.id`), rattachés au tour parent par `meta.json.toolUseId`. Ne pas utiliser `toolUseResult.usage` du parent : c'est l'usage du **dernier** appel du sous-agent seulement (vérifié : 2 304 tokens de sortie contre 4 075 sur ses 3 appels).

## Découpage (indépendant du harnais)

Trois couches : **collecteur** (spécifique au harnais) → **attribution** (via `ken`) → **serveur** (agnostique, kenboard ne connaît pas Claude Code).

1. **Serveur** — migration `task_usage`, clé `(task_id, harness, session_id, model)` en **upsert** (chaque push renvoie le cumul de la session → idempotent, re-push sans double comptage). Endpoint `PUT /api/tasks/<id>/usage`, payload normalisé : `harness`, `harness_version`, `session_id`, `provider`, `model`, `calls`, `input_tokens`, `output_tokens`, `reasoning_tokens` (sous-ensemble de output), `cache_read_tokens`, `cache_write_tokens`, `started_at`, `ended_at`, `raw` (JSON d'origine, pour recalcul). Affichage simple sur la carte.
2. **`ken usage push`** — `--from claude-code` (transcripts + sous-agents) et `--from json` (stdin, contrat normalisé, pour tout autre harnais).
3. Autres adaptateurs (Agent SDK, Codex, Gemini…) plus tard, à la demande.

Règle de normalisation : buckets **disjoints** dont la somme = total consommé. L'adaptateur convertit (ex. OpenAI : `prompt_tokens` inclut `cached_tokens` → soustraire ; pas d'écriture de cache → 0). Sémantiques OpenAI/Gemini à vérifier sur leur doc lors de l'écriture des adaptateurs.

Attribution : `ken move N --to doing` mémorise localement la tâche courante (par session) ; tout collecteur la lit. Override explicite `--task N`.

## Envoi régulier — garanties (défense en profondeur)

1. **Intégré aux transitions ken** : `ken move` / `ken update --status` / `ken done` poussent l'usage de la session courante. Claude Code exporte `CLAUDE_CODE_SESSION_ID` dans l'env des commandes Bash → ken retrouve `~/.claude/projects/*/<id>.jsonl` sans configuration. Le workflow impose déjà ces commandes : impossible d'oublier.
2. **Hook `Stop` Claude Code** dans `.claude/settings.json` (versionné) : push à chaque fin de tour → couvre les tâches longues et les sessions qui n'atteignent jamais review.
3. **File d'attente locale** : si le serveur est injoignable, le payload part en spool (`~/.cache/ken/usage/`) et est rejoué au prochain appel ken. Ne bloque jamais le workflow (warning seulement).
4. **Balayage de rattrapage** quotidien (launchd/cron) : `ken usage push --from claude-code --since 30d` → récupère crashs/sessions tuées **avant** la purge des transcripts (`cleanupPeriodDays` = 30 j).
5. **Détection** : `ken usage missing` (tâches passées en review/done sans ligne `task_usage`), badge sur la carte, et warning de `ken move --to review` si rien n'a été poussé pour la tâche. Option infra : check Nagios sur l'API (« tâches review/done des 7 derniers jours sans usage »).

## Documentation à compléter

- `doc/ken-cli.md` — `ken usage push|show|missing`, sources, spool, override `--task`.
- `doc/api.md` + `doc/openapi.yaml` — endpoint `PUT/GET /api/tasks/<id>/usage`, schéma du payload.
- `doc/architecture.md` — table `task_usage`, sémantique upsert.
- **Nouveau `doc/llm-usage.md`** — contrat pour les harnais : schéma normalisé, règle des buckets disjoints, table de correspondance par fournisseur, mécanique d'attribution, comment écrire un adaptateur.
- `CLAUDE.md` (§ ken CLI workflow) + installation du hook `Stop` et du balayage.

## Avancement — étape 1 : serveur (2026-12-04)

### Modifications
- `src/dashboard/migrations/0024.create_task_usage.sql` — table `task_usage`, idempotente (PREPARE/EXECUTE), UNIQUE `(task_id, harness, session_id, model)` qui sert aussi la FK `tasks` ON DELETE CASCADE.
- `src/dashboard/queries/usage.sql` — `usage_upsert!` (ON DUPLICATE KEY UPDATE = remplacement du cumul), `usage_get_for_task`.
- `src/dashboard/models/usage.py` — contrat `UsageEntry` / `UsagePush` / `TaskUsage` : `extra=forbid`, largeurs de colonnes, `reasoning ⊂ output`, `ended ≥ started`, timestamps → UTC naïf, `raw` ≤ 64 Kio, pas de doublon de clé dans un push.
- `src/dashboard/routes/usage.py` — `GET /api/v1/tasks/<id>/usage` (read) et `PUT` (write) ; réponse `{task_id, entries, totals, by_model}`, `raw` jamais renvoyé, `reported_by` = principal.
- `src/dashboard/auth_resolve.py` — résolution du projet pour `/api/v1/tasks/<id>/usage` (GET/PUT) → une clé API par projet peut pousser.
- `app.py`, `routes/__init__.py` — enregistrement du blueprint.
- Tests : `tests/unit/test_usage.py` (37 tests), `tests/sql/schema.sql`, nettoyage `task_usage` dans `tests/conftest.py` et `tests/e2e/conftest.py`.
- Docs : nouveau `doc/llm-usage.md` (contrat harnais : payload, buckets disjoints, correspondance fournisseurs, attribution, adaptateur Claude Code), `doc/api.md`, `doc/openapi.yaml` (path + 4 schémas), `doc/architecture.md` (table + arborescence), `README.md`.
- Hors périmètre, corrigé au passage : `doc/openapi.yaml` n'était pas du YAML valide sur HEAD (`scopes: []` non quoté, section api keys).

### Comportements obtenus
- Re-pousser la même session remplace la ligne (idempotent) ; les autres sessions/modèles de la task sont conservés.
- Clé `write` du projet → PUT 200 ; clé `read` → GET 200 / PUT 403 ; clé d'un autre projet → 403 ; sans token → 401 ; task inconnue → 404 ; payload invalide → 422.
- Suppression de la task → lignes d'usage supprimées (cascade).

### Garde-fous
- `pdm run check` : PASS (isort, black, docformatter, mypy strict 0 erreur, flake8, interrogate 100 %, refurb, ruff, vulture, deptry, 918 tests, gate qualité palier 5).
- `pdm run test-cov` : `models/usage.py` 99 %, `routes/usage.py` 93 %, `auth_resolve.py` 92 %.
- Migration 0024 appliquée deux fois sur `dashboard_test` via `parse_migration` : 2e passage no-op, schéma conforme, pas d'index redondant pour la FK.

### Reste à faire
- Étape 2 : `ken usage push --from claude-code|json` + push automatique dans `ken move/update/done` (via `CLAUDE_CODE_SESSION_ID`), spool local.
- Étape 3 : hook `Stop`, balayage de rattrapage, `ken usage missing`, affichage sur la carte, `doc/ken-cli.md`, CLAUDE.md.

## Avancement — étape 2 : collecteur `ken usage` (2026-12-04)

Étape 1 commitée : `8ad2b62`.

### Modifications
- `src/dashboard/ken/usage_claude.py` — collecteur Claude Code : lit le transcript de session + `subagents/agent-*.jsonl` (imbriqués inclus, rattachés via `meta.json.toolUseId`), déduplique par `message.id`, attribue chaque appel à la task en cours, somme par (task, modèle) dans les buckets du contrat (`thinking` ⊂ `output`, borné). Ignore les messages synthétiques et les sous-agents orphelins.
- `src/dashboard/ken/usage_transitions.py` — détection des `ken move|update --status|done` dans une commande shell (shlex, position de commande uniquement : `echo ken move …` et `--title 'ken move …'` ignorés ; préfixes `VAR=x`, sous-shells, options globales gérés).
- `src/dashboard/ken/usage_push.py` — `send` (PUT, timeout 10 s, ne lève jamais), spool `$XDG_CACHE_HOME/ken/usage/` (0600, un fichier par board×task×session) pour réseau/5xx/408/425/429, rejeu par board, rejet définitif 4xx ; `auto_push` (silencieux hors Claude Code, `KEN_USAGE=off`, toute exception → warning).
- `src/dashboard/ken/usage.py` — `ken usage push [--from claude-code|json] [--task] [--session|--transcript] [--whole-session] [--dry-run]` et `ken usage show ID [--json]`.
- `ken move`, `ken update --status`, `ken done` → `auto_push(cfg, task_id)` après le PATCH réussi (uniquement la task de la commande : pas de push croisé entre boards).
- `tests/conftest.py` — fixture autouse : retire `CLAUDE_CODE_SESSION_ID`/`KEN_USAGE`, `CLAUDE_CONFIG_DIR` et `XDG_CACHE_HOME` en tmp (la suite tourne souvent dans Claude Code).
- `tests/unit/test_ken_usage.py` — 45 tests (transcripts synthétiques, sous-agents imbriqués, orphelins, dédup, CLI, spool/rejeu, auto-push sur les 3 commandes, opt-out, échec non bloquant).
- Docs : `doc/ken-cli.md` (§ `ken usage`), `doc/llm-usage.md` (§ envoyer depuis un harnais), `src/dashboard/agent_guide.md` (`ken help`), `CLAUDE.md`.

### Comportements obtenus
- Session courante (dry-run) : 78 appels Opus attribués à #1261 ; parsing des 43 transcripts locaux en 0,6 s ; chiffres identiques au prototype (#1213 : 239 782 tokens de sortie).
- Tant que le serveur n'est pas déployé (prod en 0.5.9), l'auto-push reçoit un 404 → warning « rejected by the board », le changement de statut n'est pas affecté.

### Garde-fous
- `pdm run check` : PASS (963 tests, mypy strict, ruff, refurb, vulture, interrogate 100 %, gate palier 5 — `usage_claude.py` scindé pour rester < 300 lignes).
- `pdm run test-cov` : `usage.py` 100 %, `usage_transitions.py` 100 %, `usage_push.py` 99 %, `usage_claude.py` 98 %.

## Avancement — étape 3a : hook Claude Code `Stop` / `SessionEnd` (2026-12-04)

Collecteur commité (`6fb7dfe`). Ajout de `ken usage hook` + `ken usage install-hook` : push du cumul de la session **à chaque tour**, pour qu'une session interrompue en cours de task (fermeture, `/clear`, crash) ne perde rien.

- `src/dashboard/ken/usage_hook.py` — lit le JSON stdin du hook (`session_id`, `transcript_path`, `hook_event_name` ; repli `CLAUDE_CODE_SESSION_ID`), recalcule l'usage, ne pousse que les tasks dont l'empreinte a changé (`$XDG_CACHE_HOME/ken/usage-state/`, purge 35 j), timeout 3 s, dès le premier échec réseau le reste part en file sans nouvelle attente ; refus 4xx mémorisé (pas de renvoi tant que rien ne change). Silencieux : log `$XDG_CACHE_HOME/ken/usage-hook.log` (≤ 256 Kio). Toujours exit 0 (un `Stop` en exit 2 empêcherait l'agent de s'arrêter). Inerte sans `ken.ini`/`.ken` et avec `KEN_USAGE=off`.
- `src/dashboard/ken/usage_install.py` — écrit `Stop` (`async: true`, l'utilisateur n'attend jamais) + `SessionEnd` (synchrone, timeout 10 s) dans `.claude/settings.json` (`project`, commande `"$CLAUDE_PROJECT_DIR"/.venv/bin/ken usage hook`), `settings.local.json` (`local`, chemin absolu si ken hors projet) ou `~/.claude/settings.json` (`user`). `auto` = project si ken est dans le projet. Fusion (autres réglages/hooks conservés, ancienne entrée remplacée), diff affiché, idempotent ; `--remove`, `--check` (exit 1 si aucun hook exécutable), `--dry-run` ; refuse un fichier de settings invalide et un chemin machine dans le fichier versionné.
- `usage_push.py` — `send`/`replay_spool` acceptent un timeout ; le rejeu s'arrête au premier échec récupérable ; `enabled()`, `spool()`, `payload_key()`, `total_tokens()` publics.
- Docs : `doc/ken-cli.md` (§ Hook Claude Code), `doc/llm-usage.md`, `agent_guide.md`, `CLAUDE.md`.
- Tests : `tests/unit/test_ken_usage_hook.py` (28 tests). `pdm run check` PASS (991 tests, gate palier 5) ; `pdm run test-cov` : usage_hook 100 %, usage_install 97 %, usage_push 99 %, usage.py 100 %.
- Essai réel (session courante, kenboard) : 0,8 s, exit 0, log `Stop … #1261 rejected … HTTP 403 cannot resolve project for scope check` — la prod (0.5.9) ne connaît pas encore la route ; attendu jusqu'au déploiement.

Reste : installer le hook dans les repos (kenboard versionné ; 2113.ch local car `.claude` est en svn:global-ignores), rattrapage quotidien, `ken usage missing`, affichage carte, release + déploiement.

## Avancement — étape 3b : rattrapage `ken usage sweep` + hook `SessionStart` (2026-12-04)

Commits précédents : `85b55ab` (hook Stop/SessionEnd + install-hook), `2beecf7` (`.claude/settings.json` de kenboard).

- `src/dashboard/ken/usage_sweep.py` — `ken usage sweep [--since 30] [--dry-run]` : relit tous les transcripts **du projet** (`~/.claude/projects/<racine encodée>/` + sessions lancées dans un sous-dossier, vérifiées par leur `cwd`) modifiés dans les N derniers jours, pousse ce que le board n'a pas : payload inchangé depuis un `ok` sauté, refus retenté. S'arrête au premier board injoignable. `--dry-run` liste session / task / tokens / état (`new`, `changed`, `ok`, `rejected`).
- Hook `SessionStart` : la même commande `ken usage hook` lance le sweep au plus une fois par 24 h (marqueur `$XDG_CACHE_HOME/ken/usage-sweep/`, posé seulement si le board a répondu). `install-hook` déclare désormais SessionStart (async) + Stop (async) + SessionEnd (sync, 10 s) ; `.claude/settings.json` de kenboard mis à jour.
- `usage_hook.py` — état mémorisé = empreinte + résultat (`ok` / `rejected`), `payload_state()`, `push_session()` → `PushReport` partagé avec le sweep.
- Tests : `tests/unit/test_ken_usage_sweep.py` (15 tests). `pdm run check` PASS (1003 tests, gate palier 5) ; couverture `usage_sweep.py` 100 %, `usage_hook.py` 100 %.
- Dry-run réel sur kenboard : 17 payloads (9 sessions des 30 derniers jours : #1177–#1196, #1238, #1242, #1249–#1251, #1256, #1261) — à pousser après le déploiement du serveur.

## Avancement — étape 4 : coût (2026-12-06)

Le prix est appliqué **à la lecture**, jamais stocké avec les tokens : chaque session est valorisée au tarif en vigueur le jour où elle a commencé.

- **Migration 0026** `task_usage.cache_write_1h_tokens` (⊂ `cache_write_tokens`) : Claude Code écrit tout son cache en TTL 1 h, facturé 2× l'entrée contre 1,25× pour 5 min (8 $ vs 5 $/MTok sur Opus 5.5). Le collecteur lit `cache_creation.ephemeral_1h_input_tokens`.
- **Migration 0027** `model_prices` (provider, model, valid_from, USD/MTok pour entrée / sortie / cache lu / cache écrit 5 min / 1 h, `NULL` = inconnu, source `litellm|manual`).
- `src/dashboard/pricing.py` — valorisation ; pas de faux zéro (modèle sans prix → `≥ $X` + liste des modèles non tarifés ; aucun prix → `40.5M tok`).
- `src/dashboard/prices_sync.py` + `cli_prices.py` — `kenboard prices sync [--provider] [--file] [--dry-run]` / `prices show` : import de la carte publique LiteLLM ; premier prix valable sur tout l'historique (2000-01-01), changement valable dès aujourd'hui, prix manuel jamais écrasé, modèles utilisés sans prix signalés.
- `routes/usage.py` — `GET /usage` renvoie `cost` (total) et, par modèle, `cost` + `rates` appliqués.
- `routes/prices.py` + `templates/admin_prices.html` — `/api/v1/prices` (admin) et page `/admin/prices` (menu « Prix LLM ») : modèles utilisés avec leur prix, saisie manuelle, historique.
- Badge de coût sur les cartes (`routes/cost_badges.py`, `partials/task_card.html`), section « Usage LLM » dans la vue plein écran (`static/js/usage.js`), colonne `COST` dans `ken usage show`.
- Docs : `doc/llm-usage.md` § Coût, `openapi.yaml`, `architecture.md`, `ken-cli.md`, `CLAUDE.md`.
- Tests : `test_pricing.py`, `test_prices_sync.py`, `usage.test.js`, ajouts dans `test_usage.py` / `test_ken_usage.py`.
- Rôle ansible `kenboard` (non commité, à déployer par l'agent 2113) : cron quotidien `kenboard prices sync` (03:15) + sync immédiat au déploiement (`--tags pf,rc`), `raw.githubusercontent.com` dans `kenboardupdate.domain`, tag `pf` sur 50-pfconf.

## Résolution

### Modifications
- Serveur : `migrations/0024` (task_usage), `0026` (cache 1 h), `0027` (model_prices) ; `queries/usage.sql`, `queries/prices.sql` ; `models/usage.py`, `models/price.py` ; `routes/usage.py`, `routes/prices.py`, `routes/cost_badges.py`, `routes/admin_pages.py` ; `pricing.py`, `prices_sync.py`, `cli_prices.py` ; `auth_resolve.py` (clé par projet sur `/usage`), `auth_api_key.py` (`/api/v1/prices` admin).
- Collecteur `ken` : `ken/usage.py`, `usage_claude.py`, `usage_transitions.py`, `usage_push.py`, `usage_hook.py`, `usage_install.py`, `usage_sweep.py`, `fmt.py` ; `.claude/settings.json` (hooks SessionStart/Stop/SessionEnd).
- Front : `partials/task_card.html`, `modals/task_fullscreen.html`, `static/js/usage.js`, `fullscreen.js`, `style.css`, `admin_prices.html`, lien admin dans `header.html`.
- Docs : nouveau `doc/llm-usage.md`, `ken-cli.md`, `api.md`, `openapi.yaml`, `architecture.md`, `agent_guide.md`, `CLAUDE.md`, `README.md`.
- Commits : `b8e5900` (serveur), `4e8693f` (collecteur), `2a9a757` (hook), `b44793e` (settings), `0b0d5ec` (sweep), `faa5f99` (Sonar), `5868bd1` (coût), `4fadb6b` (doc) ; releases 0.6.0 et 0.6.3.

### Comportements obtenus
- Chaque `ken move` / `ken update --status` / `ken done` et chaque tour Claude Code (hook `Stop`) pousse le cumul de la session ; refus et pannes réseau en file, rejoués ; rattrapage quotidien des 30 derniers jours (`SessionStart`). Upsert idempotent : re-pousser ne double jamais.
- En prod : 18 envois de rattrapage OK sur 10 sessions ; #1261 ≈ 40,5 M tokens.
- Coût vérifié sur la vraie carte LiteLLM (24 modèles Anthropic, Opus 5.5 = 4 / 20 / 0,20 / 5 / 8 $/MTok) : #1261 ≈ $19.08 au tarif de liste une fois la part 1 h remontée (≈ $16.57 avec les données antérieures au compteur 1 h). Coût API équivalent : sous abonnement, ce n'est pas une dépense.
- Clé `write` du projet → push OK ; `read` → lecture seule ; autre projet → 403 ; `/api/v1/prices` admin uniquement.

### Garde-fous
- `pdm run check` PASS (1100 tests, mypy strict, ruff, refurb, vulture, interrogate 100 %, JS lint/types/tests/build, gate palier 5) ; `pdm run test-cov` 1152 tests, 97 %, nouveaux modules 95–100 %.
- Migrations 0024, 0026, 0027 appliquées deux fois sur `dashboard_test` via le parseur du runner : 2e passage sans effet.
- `publish.sh` 0.6.3 : Sonar quality gate PASSED (0 issue, 0 hotspot), 52 tests E2E, aucune vulnérabilité Python/JS, scorecard 0 divergence. Seul échec : signature AMO de l'extension Firefox (accord distributeur à accepter sur addons.mozilla.org).
- Interface (badge, section plein écran, page admin) vérifiée par les tests de rendu, pas visuellement dans un navigateur.

### Non fait (suite possible)
- `ken usage missing` (tâches review/done sans usage) et alerte Nagios associée.
- Hook dans le dépôt 2113.ch (`.claude` est en `svn:global-ignores` : installation locale uniquement).
- Tarifs par paliers (contexte > 200k, batch) non appliqués : prix de liste.
---

[← retour à backend/api](index.md) · [voir log](../../log/2026-12-06.md)
