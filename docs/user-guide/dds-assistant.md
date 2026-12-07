# Assistant DDS (nettoyage, Suisse romande)

Configuration de départ pour David Dougoud Services Sàrl : un assistant de
direction en français qui tourne en local, pour que les données du personnel et
des clients restent sur la machine de l'entreprise (nLPD).

## Installation

```bash
jarvis init --preset dds-assistant --force
ollama pull qwen3.5:9b
jarvis connect odoo
jarvis
```

## Ce que la configuration règle

| Réglage | Valeur | Pourquoi |
|---|---|---|
| Modèle | `qwen3.5:9b` via Ollama, en local | Bon français, aucune donnée envoyée dans le cloud |
| Langue | Français, vouvoiement, CHF, dates JJ.MM.AAAA | Habitudes de l'entreprise |
| Fuseau horaire | `Europe/Zurich` | Heures justes dans les réponses et les tâches programmées |
| Sécurité | Masquage des données sensibles, confirmation avant chaque action | Rien n'est envoyé, modifié ou payé sans accord |
| Briefing du matin | Personnalité `dds` en français, désactivé par défaut | À activer une fois Gmail connecté |

## Connecter Odoo

L'assistant lit dans Odoo, **sans jamais rien y modifier** :

- le **planning** (module Planification) : qui intervient chez quel client et à
  quelle heure, avec les créneaux sans personne assignée ;
- les **pointages** (module Présences) : arrivées, départs, heures, GPS, avec
  les départs non pointés ;
- les **messages** des canaux de discussion (par ex. les canaux
  « Claude IA – Prénom Nom »).

1. Dans Odoo : cliquer sur votre nom en haut à droite → **Mon profil /
   Préférences** → onglet **Sécurité du compte** → **Nouvelle clé API**.
   Copier la clé (elle ne s'affiche qu'une fois).
2. Sur l'ordinateur : `jarvis connect odoo`, puis répondre aux questions :
   adresse de l'Odoo (`https://…`), nom de la base de données, identifiant de
   connexion et clé API. La clé n'est pas affichée à l'écran ; elle est
   vérifiée auprès d'Odoo puis enregistrée dans
   `~/.openjarvis/connectors/odoo.json`, lisible par vous seul.
3. Essayer : `jarvis` puis « Qui travaille demain et y a-t-il des créneaux
   sans personne ? »

Le nom de la base de données apparaît dans Odoo à l'adresse
`/web/database/selector`, ou peut être demandé à l'hébergeur. L'API externe
d'Odoo doit être ouverte : c'est le cas par défaut, mais certains hébergeurs
la bloquent ; dans ce cas, `jarvis connect odoo` affiche une erreur de
connexion.

Le compte utilisé ne voit que ce que ses droits Odoo permettent : utilisez un
compte qui a accès au planning, aux présences et à la discussion.

Pour déconnecter : `jarvis connect --disconnect odoo`.

## Activer le briefing du matin

1. Connecter Gmail et Google Agenda : `jarvis connect gdrive`
2. Copier la personnalité française à l'endroit où le briefing la cherche :
   `mkdir -p ~/.openjarvis/prompts/personas && cp configs/openjarvis/prompts/personas/dds.md ~/.openjarvis/prompts/personas/`
3. Dans `~/.openjarvis/config.toml`, passer `[digest] enabled = true`
4. Tester : `jarvis digest --text-only`

## Tâches programmées

```bash
jarvis scheduler start
jarvis scheduler create --agent operative --schedule "30 17 * * 1-5" \
  --prompt "Prépare le planning de demain et signale les créneaux sans personne"
```

Le connecteur Freshdesk n'existe pas encore : tant qu'il n'existe pas,
l'assistant ne voit pas les tickets.
