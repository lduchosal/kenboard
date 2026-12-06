# Usage LLM par task — contrat pour les harnais

Les tasks du board sont souvent réalisées par un agent LLM. kenboard
enregistre les **tokens consommés par task** pour en estimer le coût
(#1261). Le serveur est **agnostique du harnais** : il ne connaît ni
Claude Code ni aucun autre outil, il valide un contrat normalisé et
stocke des tokens bruts. Chaque harnais fournit son **collecteur**, qui
lit ses propres compteurs, les normalise et les pousse.

```
collecteur (spécifique harnais) ──► attribution (via ken) ──► PUT /api/v1/tasks/:id/usage
   transcripts, response.usage        tâche en cours              table task_usage
```

## Ce que le serveur stocke

Une ligne par **(task, harnais, session, modèle)** dans `task_usage`
(schéma : [`architecture.md`](architecture.md#task_usage)) :

- Les compteurs sont **cumulés sur la session** : un push remplace la
  ligne, il ne s'y ajoute pas. Re-pousser la même session (rejeu après
  une panne réseau, balayage de rattrapage, push à chaque tour) est donc
  idempotent — c'est ce qui permet de pousser souvent sans risque.
- Les lignes non mentionnées dans un push sont conservées : un push ne
  porte que ses sessions.
- **Aucun prix** n'est stocké avec les tokens. Les tarifs changent ; les
  tokens non. Le serveur valorise l'usage **à la lecture**, avec sa table
  de prix (`model_prices`, § [Coût](#coût)).

## Le payload

`PUT /api/v1/tasks/<task_id>/usage`, scope `write` sur le projet de la
task (une clé API par projet suffit). Schéma machine :
[`openapi.yaml`](openapi.yaml) (`UsagePush`).

```json
{
  "entries": [
    {
      "harness": "claude-code",
      "harness_version": "2.1.336",
      "session_id": "cf72c077-04d4-4e41-8626-73725f7b055f",
      "provider": "anthropic",
      "model": "claude-opus-5-5",
      "calls": 296,
      "input_tokens": 12,
      "output_tokens": 239782,
      "reasoning_tokens": 41000,
      "cache_read_tokens": 87439906,
      "cache_write_tokens": 394946,
      "cache_write_1h_tokens": 394946,
      "started_at": "2026-11-28T17:50:13Z",
      "ended_at": "2026-11-28T19:02:44Z",
      "raw": {"…": "usage d'origine, optionnel"}
    }
  ]
}
```

| Champ | Obligatoire | Règle |
|---|---|---|
| `harness` | oui | Identifiant stable du harnais, ≤ 64 car. (`claude-code`, `agent-sdk`, `codex-cli`…) |
| `harness_version` | non | ≤ 64 car. |
| `session_id` | oui | Identifiant de session du harnais, ≤ 128 car. Stable pendant toute la session |
| `provider` | non | `anthropic`, `openai`, `google`… ≤ 32 car. |
| `model` | oui | Identifiant exact renvoyé par l'API, ≤ 128 car. |
| `calls` | non | Nombre d'appels API (après déduplication) |
| `*_tokens` | non | Entiers ≥ 0, voir § Buckets |
| `started_at`, `ended_at` | non | ISO 8601 ; avec fuseau → converti en UTC. `ended_at ≥ started_at` |
| `raw` | non | Objet ou liste JSON d'origine (≤ 64 Kio sérialisé), stocké pour audit, jamais renvoyé |

1 à 100 entrées par push, pas deux fois le même
`(harness, session_id, model)`. Tout champ inconnu est refusé (422) :
une faute de frappe sur un nom de compteur ne doit pas perdre la valeur
en silence. Les identifiants ne peuvent pas contenir `<` ni `>`.

## Buckets disjoints

La règle centrale : **les compteurs ne se chevauchent pas, leur somme est
tout ce que le modèle a lu et produit.**

| Champ | Contient |
|---|---|
| `input_tokens` | Entrée **non** cachée, facturée plein tarif |
| `cache_read_tokens` | Entrée relue depuis le cache |
| `cache_write_tokens` | Entrée écrite dans le cache (toutes durées confondues) |
| `cache_write_1h_tokens` | Part de `cache_write_tokens` écrite avec un TTL d'**1 heure** (sous-ensemble — le serveur refuse `1h > cache_write`). Optionnel, 0 par défaut. Anthropic facture l'écriture 1 h 2× le prix d'entrée contre 1,25× pour 5 min ; Claude Code écrit tout son cache en 1 h |
| `output_tokens` | Toute la sortie, **réflexion comprise** |
| `reasoning_tokens` | Part de `output_tokens` consacrée à la réflexion (sous-ensemble — le serveur refuse `reasoning > output`) |

Total consommé = `input + cache_read + cache_write + output`.
`reasoning_tokens` est un détail de `output_tokens`, `cache_write_1h_tokens`
un détail de `cache_write_tokens` : jamais à ajouter.

C'est l'adaptateur qui convertit la sémantique de son fournisseur :

| Fournisseur | Conversion |
|---|---|
| Anthropic (`usage`) | Directe : `input_tokens` exclut déjà le cache ; `cache_creation_input_tokens` → `cache_write_tokens`, dont `cache_creation.ephemeral_1h_input_tokens` → `cache_write_1h_tokens` ; `output_tokens_details.thinking_tokens` → `reasoning_tokens` (déjà inclus dans `output_tokens`) |
| OpenAI | `prompt_tokens` **inclut** `prompt_tokens_details.cached_tokens` → `input = prompt − cached`, `cache_read = cached`, `cache_write = 0` ; `completion_tokens` inclut `reasoning_tokens` → copie directe |
| Gemini | `thoughtsTokenCount` est compté **à part** de `candidatesTokenCount` → `output = candidates + thoughts`, `reasoning = thoughts` ; `cachedContentTokenCount` est inclus dans `promptTokenCount` → soustraire |

Les lignes OpenAI et Gemini sont à revérifier sur la documentation du
fournisseur au moment d'écrire l'adaptateur ; `raw` permet de
renormaliser après coup si une conversion s'avère fausse.

## Envoyer l'usage depuis un harnais

`ken` porte le collecteur Claude Code et le point d'entrée générique
(détail : [`ken-cli.md`](ken-cli.md#ken-usage--tokens-llm-par-task-1261)) :

- **Claude Code** : `ken move`, `ken update --status` et `ken done`
  poussent l'usage de la task après chaque changement de statut ;
  `ken usage install-hook` (une fois par repo) ajoute un hook `Stop` /
  `SessionEnd` qui repousse le cumul de la session à chaque tour, pour
  qu'une session interrompue en cours de task ne perde rien, et un hook
  `SessionStart` qui lance au plus une fois par jour `ken usage sweep`
  (rattrapage de toutes les sessions du projet des 30 derniers jours,
  refus retentés) ; `ken usage push` pousse les tasks d'une session à
  la demande.
- **Tout autre harnais** : produire le payload normalisé et le passer à
  `ken usage push --from json --task <id>` (stdin), ou appeler l'API
  directement.

Les échecs récupérables (réseau, 5xx, 429) sont mis en file localement
et rejoués au push suivant ; l'upsert rend ces rejeux sans risque.

## Attribution à une task

Le collecteur doit savoir à quelle task appartient chaque appel. Le
point commun à tous les harnais est qu'ils pilotent le board **via
`ken`** :

- `ken move <id> --to doing` ouvre la fenêtre de la task ;
  `ken move <id> --to review` la ferme. Les appels de la session entre
  les deux sont comptés pour la task.
- Les **sous-agents** sont comptés pour la task en cours au moment où
  ils sont lancés, et leurs tokens sont ceux de leurs propres appels
  (pas un résumé renvoyé au parent).
- Un harnais qui connaît sa task à l'avance (agent lancé par
  automatisation) la déclare explicitement (`--task`, et pour une
  session Claude Code sans `ken move` : `--whole-session`).

## Écrire un adaptateur

1. **Lire** les compteurs à la source la plus fine disponible (réponse
   API, transcript), pas un total affiché à l'utilisateur.
2. **Dédupliquer** par identifiant d'appel : certains harnais écrivent
   une réponse sur plusieurs lignes qui répètent le même `usage`.
3. **Inclure les sous-agents** en sommant leurs propres appels.
4. **Normaliser** vers les buckets disjoints ci-dessus.
5. **Agréger** par (task, session, modèle) et pousser le **cumul** —
   jamais un delta.
6. **Pousser souvent** : l'upsert rend chaque push sans risque. Un échec
   réseau ne doit jamais bloquer le workflow de l'agent : garder le
   payload et le rejouer plus tard.

### Claude Code

- Transcripts : `~/.claude/projects/<cwd encodé>/<session_id>.jsonl`.
  Les lignes `type: "assistant"` portent `message.id`, `message.model`
  et `message.usage` ; dédupliquer par `message.id`.
- Sous-agents : `<session_id>/subagents/agent-<agentId>.jsonl`, rattachés
  à l'appel parent par `agent-<agentId>.meta.json` → `toolUseId`. Ne
  **pas** utiliser `toolUseResult.usage` du parent : il ne reflète que le
  dernier appel du sous-agent.
- `CLAUDE_CODE_SESSION_ID` est exporté dans l'environnement des
  commandes lancées par l'agent : `ken`, appelé par l'agent, retrouve sa
  session sans configuration.
- Les hooks `Stop` / `SessionEnd` reçoivent sur stdin `session_id` et
  `transcript_path` : `ken usage hook` retrouve le transcript par le
  `session_id`, parmi les fichiers de `projects/`, et n'ouvre jamais un
  chemin reçu tel quel. Un hook
  `Stop` ne doit jamais sortir en 2 (cela empêche l'agent de s'arrêter).
- Les transcripts sont purgés après `cleanupPeriodDays` (30 jours par
  défaut) : pousser avant.

## Lire l'usage

`GET /api/v1/tasks/<task_id>/usage` (scope `read`) renvoie les lignes
(`entries`, sans `raw`), les totaux de la task (`totals`) et les totaux
par `(provider, model)` (`by_model`) — la granularité à laquelle
s'applique une table de prix.

Chaque ligne de `by_model` porte aussi son coût (`cost`) et le tarif
appliqué à sa session la plus récente (`rates`, `null` sans prix), et la
réponse un coût total (`cost`) :

```json
"cost": {
  "usd": 18.83,
  "complete": true,
  "unpriced_models": [],
  "pricing_url": "https://platform.claude.com/docs/about-claude/pricing"
}
```

`ken usage show <id>` affiche ces valeurs (colonne `COST`).

## Coût

Le coût est le **tarif public API** (USD) appliqué aux tokens : sous un
abonnement (Claude Pro/Max…), c'est un *coût API équivalent*, pas une
dépense. Il sert à comparer les tasks entre elles.

**Table de prix.** `model_prices` (migration 0027) : par `(provider,
model, valid_from)`, le prix par million de tokens de chaque bucket
(entrée, sortie, cache lu, cache écrit 5 min, cache écrit 1 h). `NULL` =
inconnu.

- **Valorisation au jour de la session** : chaque ligne d'usage prend le
  prix en vigueur à la date de `started_at` (à défaut `updated_at`). Un
  changement de tarif ne réécrit pas le coût des tasks passées.
- **Pas de faux zéro** : un modèle sans prix, ou des tokens dans un
  bucket dont le prix est inconnu, laissent la ligne *non valorisée*. Le
  total s'affiche alors `≥ $X` (minimum connu) et liste les modèles sans
  prix ; sans aucun prix, la carte montre les tokens (`40.5M tok`).
- **Formule** : `input × p_in + output × p_out + cache_read × p_cr +
  (cache_write − cache_write_1h) × p_cw + cache_write_1h × p_cw1h`, par
  million. La réflexion est déjà dans la sortie.
- **Limites** : les tarifs par paliers (contexte > 200k, batch, résidence
  des données) ne sont pas appliqués — c'est le prix de liste.

**Remplir la table.**

```sh
kenboard prices sync --dry-run   # ce qui changerait
kenboard prices sync             # importe la carte de prix LiteLLM
kenboard prices show             # modèles utilisés et prix appliqué aujourd'hui
```

`sync` télécharge `model_prices_and_context_window.json` de
[BerriAI/litellm](https://github.com/BerriAI/litellm) (communautaire,
USD par token) pour les fournisseurs présents dans `task_usage` (ou
`--provider`), et :

- un modèle jamais tarifé reçoit une ligne valable depuis 2000-01-01 :
  tout son historique est valorisé ;
- un prix qui change reçoit une nouvelle ligne valable **à partir
  d'aujourd'hui** ;
- un modèle dont la dernière ligne est **manuelle** est laissé tel quel :
  le prix saisi par un admin l'emporte (le supprimer rend la main à
  `sync`) ;
- les modèles utilisés que ni la carte ni la table ne tarifent sont
  signalés (`WARNING no price`).

Hôte sans accès sortant : `--file <map.json>`. En production, un cron
quotidien du rôle ansible `kenboard` lance `kenboard prices sync` (03:15,
`/var/log/kenboard_prices.log`) ; `raw.githubusercontent.com` est dans les
domaines sortants autorisés (`kenboardupdate.domain`).

**Saisie manuelle.** Page `/admin/prices` (admins) : modèles utilisés
avec le prix appliqué (les non tarifés en rouge, bouton *Saisir*),
formulaire de prix manuel, historique. API : `GET/POST /api/v1/prices`,
`DELETE /api/v1/prices/<id>` (admin uniquement). LiteLLM est tenu par
une communauté et peut être en retard : vérifier sur la
[page de tarifs Anthropic](https://platform.claude.com/docs/about-claude/pricing).

**Affichage.** Badge sur la carte (`≈ $18.83`, infobulle : tokens,
appels, modèles sans prix) et section *Usage LLM* dans la vue plein
écran de la tâche (tokens et coût par modèle).
