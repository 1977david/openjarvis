# Assistant DDS (nettoyage, Suisse romande)

Configuration de départ pour David Dougoud Services Sàrl : un assistant de
direction en français qui tourne en local, pour que les données du personnel et
des clients restent sur la machine de l'entreprise (nLPD).

## Installation

```bash
jarvis init --preset dds-assistant --force
ollama pull qwen3.5:9b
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
| Slack | Désactivé par défaut | À activer une fois les jetons renseignés |

## Activer le briefing du matin

1. Connecter Gmail et Google Agenda : `jarvis connect gdrive`
2. Copier la personnalité française à l'endroit où le briefing la cherche :
   `mkdir -p ~/.openjarvis/prompts/personas && cp configs/openjarvis/prompts/personas/dds.md ~/.openjarvis/prompts/personas/`
3. Dans `~/.openjarvis/config.toml`, passer `[digest] enabled = true`
4. Tester : `jarvis digest --text-only`

## Activer Slack

1. Définir `SLACK_BOT_TOKEN` et `SLACK_APP_TOKEN` dans l'environnement
2. Dans `~/.openjarvis/config.toml`, passer `[channel] enabled = true`

## Tâches programmées

```bash
jarvis scheduler start
jarvis scheduler create --agent operative --schedule "30 17 * * 1-5" \
  --prompt "Prépare le planning de demain et signale les créneaux sans personne"
```

Les connecteurs directs vers Jobber, Odoo et Freshdesk ne sont pas encore
disponibles : tant qu'ils n'existent pas, l'assistant ne voit pas ces données.
