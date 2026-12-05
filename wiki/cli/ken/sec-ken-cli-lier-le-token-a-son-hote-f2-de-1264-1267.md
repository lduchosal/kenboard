---
id: 1267
title: "SEC / ken CLI : lier le token à son hôte (F2 de #1264)"
status: review
who: "Claude"
due_date: 
updated_at: 2026-12-05T12:53:11
classified_at: 2026-12-05T12:26:33
classified_by: "key:038c1b37-7879-43bc-82aa-b83f61f6da8a:user:049c2571-0e1a-4e95-b0ad-3943f0f80a7e"
section: cli/ken
section_title: "ken task CLI"
---

# #1267 — SEC / ken CLI : lier le token à son hôte (F2 de #1264)

**TL;DR** — Un commit sur `ken.ini` (versionné) pouvait envoyer le token de `.ken` vers un hôte arbitraire (F2 de #1264) → le token est désormais lié à son hôte dans `.ken` (TOFU), refusé en `http://` hors loopback et jamais transmis sur une redirection. CLI seulement, aucune migration, aucune action requise sur les repos existants. **Livré dans kenboard 0.6.1** (en ligne).

---

Suite du finding **F2** du pentest/revue sécurité #1264 (Moyenne).

`.ken` porte le token mais `base_url` peut venir de `ken.ini` (versionné) : un commit sur `ken.ini` redirige les tokens de toute l'équipe vers un hôte arbitraire. `http://` accepté, et urllib conserve `Authorization` sur redirection cross-host.

## À faire (CLI seulement, pas de migration)
1. `ken init` écrit `base_url=` dans `.ken` à côté du token.
2. Pinning TOFU : `.ken` avec token mais sans `base_url` → ken y ajoute le `base_url` courant au prochain run. `.ken` gagne ensuite sur `ken.ini` ; warning si `ken.ini` diverge.
3. Refus d'envoyer `Authorization` en `http://` hors `localhost`/`127.0.0.1`.
4. Handler de redirection qui retire `Authorization` si l'hôte change.

Résiduel accepté : fenêtre avant le premier run (TOFU) ; token via `KEN_API_TOKEN` + `base_url` de `ken.ini` → warning seulement.

---

## Résolution

### Modifications
- `src/dashboard/ken/host_pin.py` (nouveau) + `src/dashboard/ken/config.py` — `pin_base_url` (sorti de `config.py` pour le ratchet de taille : 300 lignes / 50 par fonction) : `.ken` avec token sans `base_url` → ajoute le `base_url` de `ken.ini` (stderr `Pinned base_url=…`) ; `.ken` épinglé + `ken.ini` divergent → warning, `.ken` gagne. Ignoré si `--base-url`/`KEN_BASE_URL`. Factorisation `_append_ken_line` (réutilisée par `_persist_sync_dir`).
- `src/dashboard/ken/http.py` — `_check_token_transport` + `InsecureTransportError` (sous-classe `URLError`) : token refusé hors `https://` sauf `localhost`/`127.0.0.1`/`::1`. `Authorization` posé en *unredirected header* : urllib ne le recopie plus sur une redirection (vérifié : `HTTPRedirectHandler.redirect_request` copiait `req.headers` vers n'importe quel hôte). `_request` sort avec un message clair.
- `src/dashboard/ken/usage_push.py` — `send` renvoie `rejected` (pas de spool, ne lève pas) sur transport non sûr.
- `src/dashboard/ken/init_files.py` — `ken init` écrit `api_token` + `base_url` dans `.ken`.
- `src/dashboard/ken/cli.py`, `src/dashboard/onboarding_runbook.py`, `doc/ken-cli.md`, `CLAUDE.md` — doc : `.ken` porte aussi le `base_url` épinglé.
- `tests/unit/test_ken_host_pin.py` (nouveau, 20 tests) — pinning, divergence, URL explicite, `.ken` sans token / sans newline / non inscriptible, transport (https, loopback v4/v6, refus http/ftp), `_request` exit, `usage_push` rejected sans spool, redirection sans `Authorization`.
- Tests existants : URLs `http://x…` → `https://`, faux `urlopen` lit aussi `unredirected_hdrs`, `ken init` attend `base_url=` dans `.ken`.

### Comportements obtenus
- Repo existant (`.ken` = `api_token=` seul) : le 1er `ken` après mise à jour épingle l'hôte de `ken.ini` ; ensuite un `ken.ini` modifié ne déplace plus le token (warning).
- `KEN_BASE_URL=http://www.kenboard.2113.ch ken show 1267` → `Error: refusing to send the API token over http:// to www.kenboard.2113.ch — set an https:// base_url`. `ken show 1267` contre la prod https : OK.

### Résiduel (accepté)
- Fenêtre TOFU : `ken.ini` piégé avant le premier run d'un `ken` à jour.
- Token via `KEN_API_TOKEN` + `base_url` de `ken.ini` : non couvert (rien à épingler).
- Une redirection légitime perd l'auth → 401 (aucune route API ne redirige aujourd'hui).

### Garde-fous
ruff, black, isort, docformatter, flake8 (src/), mypy strict, interrogate 100 %, vulture, refurb : OK. `pytest tests/unit` : 1013 passed. Smoke test réel contre la prod : OK.

## Livraison
- Commits : `367f001` (fix), `9a20ddf` (refactor `ken/host_pin.py`, ratchet), `4eb15ba` (tests, Sonar S5778), release `72625c6`.
- **kenboard 0.6.1** publié sur PyPI (https://pypi.org/project/kenboard/0.6.1/), tag `kenboard-0.6.1`, GitHub Release avec zip extension + `.vsix`. Version en ligne.
- publish.sh : tous les gates verts (1023 unit, 52 E2E, 82 JS, ratchet palier 5, Sonar 0 issue / 0 hotspot, pip-audit et npm audit 0 vuln, GuardDog 0 bloquant, scorecard 0 divergence). Couverture 96,9 %, `host_pin.py` 100 %.
- Hors #1267 : signature AMO de l'extension Firefox refusée (Distribution Agreement à accepter sur addons.mozilla.org) ; `doc/dep-scorecard.md` porte toujours « ⚠ aiosql: Maintained fell to 0 (was 10) » (snapshot du 2026-12-04).
---

[← retour à cli/ken](index.md) · [voir log](../../log/2026-12-05.md)
