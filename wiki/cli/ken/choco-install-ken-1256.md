---
id: 1256
title: "CHOCO INSTALL ken"
status: review
who: "Claude"
due_date: 
updated_at: 2026-11-28T18:51:38
classified_at: 2026-11-28T18:51:39
classified_by: "key:038c1b37-7879-43bc-82aa-b83f61f6da8a:user:049c2571-0e1a-4e95-b0ad-3943f0f80a7e"
section: cli/ken
section_title: "ken task CLI"
---

# #1256 — CHOCO INSTALL ken

**TL;DR** — Distribuer `ken` sur Windows via Chocolatey : faisable, mais le wheel `kenboard` embarque tout le serveur (36 dépendances, dont `cryptography`, `pydantic-core`, `argon2-cffi`) alors que `ken` n'en utilise que 5, et `ken self-update` entrerait en conflit avec choco. Analyse faite, aucun code modifié. Recommandation : un exe autonome gelé en CI Windows, publié en release avec SHA256, et un paquet choco qui le télécharge (option B). Ce choix suppose d'abord de répondre aux questions ouvertes (qui installe, quel feed).

Déployer le ken cli avec choco, analyse

## Résolution

### État des lieux

**Le code `ken` est déjà prêt pour Windows.** Il existe un job CI `windows-unit` (`.github/workflows/python-package.yml`), stdout/stderr sont forcés en UTF-8 (#148), le check `chmod 600` de `.ken` est sauté sous win32 (#146), et `ken polish` utilise `tempfile.gettempdir()` (#550). Aucun blocage runtime n'est connu.

**Les imports de `ken` sont légers.** `dashboard.ken.*` n'importe que la stdlib, `click`, `pyyaml`, `markdown` et `certifi`, plus `dashboard.wiki` (yaml seul), `dashboard.__version__` et la ressource `agent_guide.md` (`importlib.resources`). Rien de Flask, de MySQL ni de pydantic.

**Le packaging est lourd.** `ken` n'est pas une distribution séparée : c'est le second entry point du wheel `kenboard`. Installer `ken` tire donc la closure serveur complète, soit 36 paquets : flask, werkzeug, jinja2, pymysql, cryptography, cffi, pydantic, pydantic-core, argon2-cffi(-bindings), authlib, joserfc, requests, zxcvbn… Ils ont tous des wheels Windows, donc pas de compilateur requis, mais il faut environ 30 paquets inutiles par poste. C'est aussi une surface supply-chain (#1241/#1242) sans rapport avec la CLI.

**`ken self-update` pose problème.** La commande lance `sys.executable -m pip install --upgrade kenboard`. Sous choco, c'est soit une désynchronisation (la version pip ne correspond plus à la version enregistrée par choco), soit une casse : dans un exe gelé, `sys.executable` est `ken.exe` et `-m pip` n'existe pas.

**Côté Chocolatey :**
- Le dépôt communautaire n'a de page ni pour `ken` ni pour `kenboard` (404). Cela ne prouve pas que l'id est réservable.
- Les règles du package-validator imposent de vérifier les fichiers téléchargés par checksum (CPMR0073, CPMR0027). Les binaires embarqués ne déclenchent qu'une note (CPMR0060), mais exigent un fichier de licence et un fichier de vérification (CPMR0005, CPMR0006).
- Aucune règle ne vise explicitement un `pip install` au moment de l'installation. En revanche, un tel install n'est ni vérifiable par checksum ni reproductible.
- Il n'y a aucun hôte Windows ni `win_chocolatey` dans l'inventaire ansible angel. La cible n'est donc pas l'infra serveur mais des postes de travail ou d'agent.

### Options

| | A. Wrapper pip | B. Exe autonome gelé | C. Pas de choco |
|---|---|---|---|
| Principe | `chocolateyInstall.ps1` dépend du paquet choco `python3`, crée un venv sous `$env:ProgramData\ken`, `pip install kenboard==X.Y.Z`, shim `ken.exe` | Build PyInstaller (onedir zippé) dans le job CI Windows existant, zip en release GitHub, le nuspec télécharge l'URL + SHA256 | Doc : `winget install astral-sh.uv` puis `uv tool install kenboard` (ou `pipx`) |
| Effort | faible | moyen (spec PyInstaller, données `agent_guide.md`, job release) | quasi nul |
| Conformité choco | install non vérifiable par checksum (CPMR0073 n'est respecté qu'en apparence) | conforme (download + checksum) | n/a |
| Reproductibilité | résolution pip au moment de l'install, sauf `--require-hashes` + constraints générées depuis `pdm.lock` | figée au build | résolution à l'install |
| Fragilité | un upgrade choco `python3` (3.13 → 3.14) casse le venv (interpréteur de base disparu) | faux positifs antivirus PyInstaller (onefile surtout), signature de code souhaitable | aucune |
| Poids | closure serveur complète | ~15-25 Mo, mais Python embarqué | closure serveur complète |
| `self-update` | à rediriger vers `choco upgrade ken` | à désactiver si `sys.frozen` | fonctionne tel quel |

### Recommandation

1. **Commencer par trancher les questions ouvertes ci-dessous.** Si la cible n'est que quelques postes de devs ou d'agents, l'option C suffit : un paragraphe Windows dans `INSTALL.md`, zéro maintenance.
2. **S'il faut du choco (parc géré, déploiement poussé) : option B.** C'est la seule qui respecte les règles choco et la posture supply-chain (artefact figé, checksum, build tracé en CI). Le gel est simple, puisque `ken` n'importe rien du serveur.
3. **Prérequis communs à A et B, en tâches séparées :**
   - **Garde `self-update`** : détecter une install choco (`sys.frozen`, ou un chemin sous `ProgramData\chocolatey` / `ProgramData\ken`), afficher « utiliser `choco upgrade ken` » et sortir en code ≠ 0.
   - **Alléger la closure** (optionnel pour B, utile pour A et C) : soit une distribution mince `kenboard-cli` (entry point `ken`, deps click/pyyaml/markdown/certifi), soit basculer les deps serveur en extra `kenboard[server]`. La seconde voie est un changement cassant pour les installs `pip install kenboard[prod]` existantes, donc la distribution séparée est préférable.
   - **Feed** : commencer par un feed choco interne (dossier partagé ou NuGet), puis le dépôt communautaire seulement si une diffusion publique est voulue. La modération y est manuelle et lente, et il faut un compte mainteneur.

### Questions ouvertes (opérateur)

- Qui installe : les postes devs/agents de l'équipe, un parc géré (Intune/GPO), ou le public ?
- Quel feed : choco communautaire (public), ou interne ?
- Un certificat de signature de code est-il disponible ? Sans lui, les exes PyInstaller sont souvent flaggés.

### Modifications

Aucune. Analyse seulement.

### Garde-fous

- Imports de `src/dashboard/ken/*.py` relevés par grep : stdlib + click/yaml/markdown/certifi.
- Closure runtime calculée via `importlib.metadata` dans `.venv` : 36 dépendances.
- Règles choco relues sur docs.chocolatey.org (package-validator CPMR0027/0060/0073). Ids `ken` et `kenboard` : 404 sur community.chocolatey.org.
- Aucun gate de code à lancer : aucun fichier source touché.
---

[← retour à cli/ken](index.md) · [voir log](../../log/2026-11-28.md)
