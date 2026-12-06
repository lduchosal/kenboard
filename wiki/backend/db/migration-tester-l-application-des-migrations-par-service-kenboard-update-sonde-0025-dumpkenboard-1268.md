---
id: 1268
title: "MIGRATION / tester l'application des migrations par service kenboard update (sonde 0025 + dumpkenboard)"
status: review
who: "Claude"
due_date: 
updated_at: 2026-12-05T13:22:56
classified_at: 2026-12-05T13:22:58
classified_by: "key:038c1b37-7879-43bc-82aa-b83f61f6da8a:user:049c2571-0e1a-4e95-b0ad-3943f0f80a7e"
section: backend/db
section_title: "Database (SQL + migrations)"
---

# #1268 — MIGRATION / tester l'application des migrations par service kenboard update (sonde 0025 + dumpkenboard)

**TL;DR** — Cause trouvée par le dump de référence : dans `bin/update`, `su -m kenboard -c "… pip show kenboard 2>/dev/null"` tourne sous le csh de root, où `2>/dev/null` = argument `2` + stdout jeté → version « unknown » → le contrôle de version (r569) échoue et le script sort **avant** `kenboard migrate`, à chaque update auto. Corrigé (ansible r1606, déployé task 2746) et **validé en prod** : l'update auto 0.6.1 → 0.6.2 a appliqué la sonde 0025 via `kenboard migrate`.

---

Les mises à jour auto 0.5.9 et 0.6.0 (`service kenboard update`, cron) ont laissé les migrations 0023/0024 non appliquées ; la cause n'a jamais été trouvée car la sortie de `kenboard migrate` partait dans un log écrasé chaque minute. Le correctif ansible r1602 envoie désormais le stage 2 (stop/pip/migrate/start) dans `/var/log/kenboard_update_history.log`.

## À faire
1. Migration sonde `0025.create_schema_probe.sql` (table `schema_probe`, une ligne version + date d'application), idempotente, miroir dans `tests/conftest.py`.
2. Rôle ansible `dumpkenboard` (read-only) : version installée, migrations appliquées vs fichiers du paquet (en attente), fin de `kenboard_update_history.log`.
3. Publier 0.6.2, laisser le cron l'installer, `semacli run dumpkenboard` → vérifier que 0025 est appliquée ; sinon le log d'historique dit pourquoi.

Plus tard : `0026.drop_schema_probe`.

---

## Avancement (2026-12-05)

### Fait
- **Migration sonde** `src/dashboard/migrations/0025.create_schema_probe.sql` + miroir `tests/sql/schema.sql` (commit `741743f`, non poussé). Exécutée 2× sur `dashboard_test` (instructions parsées par le vrai runner) : table créée, 1 seule ligne après 2 passages (idempotente). `kenboard migrate-test` inutilisable pour ça : la base de test est hand-rolled (bute sur 0001, comportement attendu).
- **Rôle `dumpkenboard`** : `ansible/roles/dump/dumpkenboard` + `dumpkenboard.yml` (r1604, rangé sous `roles/dump/` r1605, convention #1255), template Semaphore id 276 (overrides limit/tags/skip-tags/inventory/debug). Ligne ajoutée à la table `dump*` du CLAUDE.md angel (r237).
- **Venv angel reconstruit** : Homebrew avait retiré `python@3.13` → `semacli`/`nagioscli`/`ken` d'angel cassés. Nouveau `.venv` en Python 3.15 (`pip install -e . semacli nachos kenboard`), ancien gardé dans `.venv.py313-broken`.

### Dump de référence (task Semaphore 2745, web2)
- installé : 0.6.1 ; migrations : shipped=24 applied=24, pending none (0023 appliquée 2026-11-27 07:12, 0024 2026-12-04 16:50 UTC — pas par le cron).
- `kenboard_update_history.log`, update 0.6.1 de 12:51 : `WARNING: Package(s) not found: 2` → `current installed version: unknown` → pip install OK → `new installed version: unknown` → `ERROR: install rc=0 but version=? != target=0.6.1` → `service start`, marqueur back-off `0.6.1`, exit 1. **`kenboard migrate` jamais atteint.**

### Cause
`su -m` exécute la chaîne avec le shell de login de **root = csh**. En csh `2>/dev/null` n'est pas une redirection de stderr : `pip show kenboard 2 >/dev/null`. Le contrôle de version ajouté en r569 (2026-05-25) échoue donc à **chaque** update auto depuis, et sort avant `migrate` : les migrations n'ont jamais été appliquées par le cron (0023/0024 l'ont été par `semacli run kenboard`, dont le rôle lance `migrate`).

### Correctifs (ansible r1606, déployés)
- `roles/kenboard/files/kenboard/update` : `pip show` lu en root sous `/bin/sh`, sans `su -m` (lecture seule). Les autres `su -m … -c` n'ont pas de redirection dans la chaîne (le `2>/dev/null` de venvisolate est dans des backticks évalués par sh).
- `dumpkenboard.sh` : état du service via `pgrep -F /var/run/kenboard.pid` — `service kenboard status` répond toujours « not running » (le rc.d ne définit ni `pidfile` ni `command` pour rc.subr ; cosmétique, non corrigé).

## Résolution

### Modifications
- `ansible/roles/kenboard/files/kenboard/update` (r1606) — `pip show kenboard` lu en root sous `/bin/sh`, sans `su -m` (csh) : la version est lue correctement, le contrôle de version passe, le script atteint `kenboard migrate`.
- `ansible/roles/dump/dumpkenboard/` + `dumpkenboard.yml` (r1604–r1606) — dump read-only : version, service (pidfile), migrations appliquées vs livrées / en attente, logs d'update, marqueur back-off. Template Semaphore 276.
- `src/dashboard/migrations/0025.create_schema_probe.sql` + `tests/sql/schema.sql` — sonde (kenboard 0.6.2).
- `CLAUDE.md` angel (r237) — `dumpkenboard` dans la table `dump*`.

### Comportements obtenus
- Déploiement `semacli run kenboard --tags scripts --limit web2` (task 2746) : seul `update` changé, pas de restart.
- kenboard **0.6.2** publié (PyPI, tag `kenboard-0.6.2`, GitHub Release) ; le cron de web2 l'a pris à 13:22:08.
- `dumpkenboard` (task 2747) : installed 0.6.2, service running (pid 32479), shipped=25 applied=25, `0025.create_schema_probe: 2026-12-05 12:22:16` (UTC), pending none, marqueur back-off absent. Log d'historique : `new installed version: 0.6.2` → venvisolate rc=0 → `running database migrations` → `applying 0025.create_schema_probe` → `1 migration(s) applied, 24 already up to date` → `update complete: 0.6.1 -> 0.6.2`. Site : HTTP 200.

### Garde-fous
- Migration exécutée 2× sur `dashboard_test` (idempotente) ; publish.sh 0.6.2 : tous gates verts (1023 unit, 52 E2E, ratchet, Sonar 0 issue). Seul échec : signature AMO de l'extension Firefox (Distribution Agreement à accepter, hors #1268).

### Reste / observations
- `0026.drop_schema_probe` à faire plus tard (la table ne sert plus).
- Bruit cosmétique dans le log : `WARNING: The directory '/.cache/pip' … not writable` (venvisolate via `su -m`, HOME=/) ; `service kenboard status` dit toujours « not running » (rc.d sans `pidfile`/`command` pour rc.subr).
- Non vérifié : `/usr/local/kenboard/bin` dans la baseline mtree HARDENING → si drift demain 05:00, `semacli run dumpmtree --limit web2` puis rebaseline.
---

[← retour à backend/db](index.md) · [voir log](../../log/2026-12-05.md)
