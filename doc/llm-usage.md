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
- **Aucun prix** n'est stocké. Les tarifs changent ; les tokens non. Le
  lecteur applique sa table de prix sur `by_model` au moment d'afficher.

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
| `output_tokens` | Toute la sortie, **réflexion comprise** |
| `reasoning_tokens` | Part de `output_tokens` consacrée à la réflexion (sous-ensemble — le serveur refuse `reasoning > output`) |

Total consommé = `input + cache_read + cache_write + output`.
`reasoning_tokens` est un détail de `output_tokens`, jamais à ajouter.

C'est l'adaptateur qui convertit la sémantique de son fournisseur :

| Fournisseur | Conversion |
|---|---|
| Anthropic (`usage`) | Directe : `input_tokens` exclut déjà le cache ; `cache_creation_input_tokens` → `cache_write_tokens` ; `output_tokens_details.thinking_tokens` → `reasoning_tokens` (déjà inclus dans `output_tokens`) |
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
