# Assistant DDS (nettoyage, Suisse romande)

Configuration de départ pour David Dougoud Services Sàrl : un assistant de
direction en français qui tourne en local, pour que les données du personnel et
des clients restent sur la machine de l'entreprise (nLPD).

## Installation

```bash
jarvis init --preset dds-assistant --force
ollama pull qwen3.5:9b
jarvis connect odoo
jarvis connect freshdesk
jarvis
```

## Ce que la configuration règle

| Réglage | Valeur | Pourquoi |
|---|---|---|
| Modèle | `qwen3.5:9b` via Ollama, en local | Bon français, aucune donnée envoyée dans le cloud |
| Langue | Français, vouvoiement, CHF, dates JJ.MM.AAAA | Habitudes de l'entreprise |
| Fuseau horaire | `Europe/Zurich` | Heures justes dans les réponses et les tâches programmées |
| Sécurité | Masquage des données sensibles, confirmation avant chaque action | Rien n'est envoyé, modifié ou payé sans accord |
| Briefing du matin | Odoo, Freshdesk, e-mails et agenda, en français, voix locale ; désactivé par défaut | À activer une fois Odoo connecté |

## Connecter Odoo

L'assistant lit dans Odoo, **sans jamais rien y modifier** :

- le **planning** (module Planification) : qui intervient chez quel client et à
  quelle heure, avec les créneaux sans personne assignée ;
- les **pointages** (module Présences) : arrivées, départs, heures, GPS, avec
  les départs non pointés ;
- les **messages** des canaux de discussion (par ex. les canaux
  « Claude IA – Prénom Nom ») ;
- les **factures** (module Facturation) : factures clients impayées et en
  retard, factures fournisseurs à payer, total dû par client. Les avoirs sont
  déduits des totaux.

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
compte qui a accès au planning, aux présences, à la discussion et à la
facturation.

### Factures : passage de WinBIZ à Odoo

Les factures clients sont faites dans WinBIZ jusqu'au 31.12.2026, puis dans
Odoo dès le 01.01.2027. L'assistant ne lit que celles d'Odoo. Pour qu'il voie
aussi les factures clients WinBIZ encore impayées au moment du passage :

1. Début janvier 2027, dans WinBIZ, exporter la **liste des débiteurs
   ouverts** au format CSV et l'enregistrer sur le Mac, par exemple dans
   `~/Documents/Exports WinBIZ/`.
2. Lancer `jarvis memory index ~/Documents/Exports\ WinBIZ/`.

L'assistant pourra alors répondre à partir de cette liste, mais elle ne se met
pas à jour toute seule : refaire l'export si des clients paient entre-temps.

Pour déconnecter : `jarvis connect --disconnect odoo`.

## Connecter Freshdesk

L'assistant lit les tickets clients, **sans jamais y répondre ni les
modifier** :

- la liste des tickets récents (par défaut : ouverts et en attente), avec le
  client, la priorité et la personne qui les suit ; les tickets **en retard**
  et **non assignés** sont signalés ;
- un ticket en entier : la demande du client, les réponses et les notes
  internes.

1. Dans Freshdesk : cliquer sur votre photo de profil en haut à droite →
   **Paramètres du profil** → **Afficher la clé API**. Copier la clé.
2. Sur l'ordinateur : `jarvis connect freshdesk`, puis donner l'adresse du
   compte (`monentreprise.freshdesk.com`) et la clé. La clé est vérifiée
   auprès de Freshdesk, puis enregistrée dans
   `~/.openjarvis/connectors/freshdesk.json`, lisible par vous seul. Elle
   n'est envoyée qu'à l'adresse `….freshdesk.com` du compte.
3. Essayer : « Quels tickets clients sont en retard ? » ou « Résume le
   ticket 1234 et propose une réponse ».

Pour déconnecter : `jarvis connect --disconnect freshdesk`.

## Briefing du matin

Chaque matin du lundi au samedi à 6 h, l'assistant prépare un point de la
journée, en français, lu à voix haute. Il commence par ce qui demande une
action :

- **Odoo** : nombre d'interventions du jour, créneaux sans personne aujourd'hui
  ou demain, départs non pointés et pointages sans GPS d'hier, personnes
  planifiées hier sans aucun pointage, messages des employés des dernières
  24 h, factures clients en retard, factures fournisseurs à payer d'ici 7 jours ;
- **Freshdesk** : tickets ouverts et nouveaux, tickets en retard, non assignés
  ou urgents ;
- puis les e-mails Gmail et l'agenda, s'ils sont connectés.

Une source non connectée est simplement ignorée. Le briefing ne cite ni
salaire, ni adresse privée, ni numéro de téléphone.

### Activer

1. Connecter Odoo et Freshdesk (voir plus haut). Pour les e-mails et
   l'agenda : `jarvis connect gdrive`.
2. Copier la personnalité française à l'endroit où le briefing la cherche :
   `mkdir -p ~/.openjarvis/prompts/personas && cp configs/openjarvis/prompts/personas/dds.md ~/.openjarvis/prompts/personas/`
3. Dans `~/.openjarvis/config.toml`, passer `[digest] enabled = true`.
4. Essayer en texte seulement : `jarvis digest --fresh --text-only`.
5. Pour la voix, installer la synthèse vocale locale : `uv sync --extra voice`,
   puis `jarvis digest --fresh`. La voix française `ff_siwis` de Kokoro tourne
   sur le Mac : le texte du briefing n'est envoyé à aucun service en ligne.
6. Programmer le briefing : `jarvis digest --schedule "0 6 * * 1-6"`.

## Tâches programmées

```bash
jarvis scheduler start
jarvis scheduler create --agent operative --schedule "30 17 * * 1-5" \
  --prompt "Prépare le planning de demain et signale les créneaux sans personne"
```

L'assistant ne voit pas encore la comptabilité WinBIZ.
