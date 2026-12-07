"""Morning Digest Agent — synthesizes a daily briefing from multiple sources.

Thin orchestrator that delegates to digest_collect (data fetching),
the LLM (narrative synthesis), and text_to_speech (audio generation).
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from openjarvis.agents._stubs import AgentContext, AgentResult, ToolUsingAgent
from openjarvis.agents.digest_store import DigestArtifact, DigestStore
from openjarvis.core.paths import get_config_dir
from openjarvis.core.registry import AgentRegistry
from openjarvis.core.types import Message, Role, ToolCall

_SECTION_PROMPTS = {
    "business": (
        "BUSINESS — Lead with operations needing action today: unassigned "
        "shifts, missing check-ins or check-outs, overdue customer tickets, "
        "overdue customer invoices and supplier bills due."
    ),
    "messages": "MESSAGES — Prioritize provided messages or tasks needing action.",
    "calendar": "CALENDAR — Cover only provided upcoming events.",
    "health": "HEALTH — Describe only supported trends; omit raw measurements.",
    "world": "WORLD — Summarize only provided world items.",
    "music": "MUSIC — Summarize only provided listening information.",
}

# French instructions, used when the digest ``language`` is "fr". The section
# names in parentheses are the headings digest_collect gives the data.
_SECTION_PROMPTS_FR = {
    "business": (
        "ENTREPRISE (données « BUSINESS ») — Commence par ce qui demande une "
        "action aujourd'hui : créneaux sans personne, pointages manquants ou sans "
        "départ, tickets clients en retard, factures clients en retard et "
        "factures fournisseurs à payer."
    ),
    "messages": (
        "MESSAGES (données « MESSAGES ») — Mets en avant les messages ou tâches "
        "fournis qui demandent une action."
    ),
    "calendar": (
        "AGENDA (données « CALENDAR ») — Ne parle que des événements à venir fournis."
    ),
    "health": (
        "SANTÉ (données « HEALTH ») — Ne décris que les tendances étayées ; omets "
        "les mesures brutes."
    ),
    "world": (
        "ACTUALITÉ (données « WORLD ») — Résume uniquement les éléments "
        "d'actualité fournis."
    ),
    "music": (
        "MUSIQUE (données « MUSIC ») — Résume uniquement les informations "
        "d'écoute fournies."
    ),
}
_FR_WEEKDAYS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
_FR_MONTHS = (
    "janvier",
    "février",
    "mars",
    "avril",
    "mai",
    "juin",
    "juillet",
    "août",
    "septembre",
    "octobre",
    "novembre",
    "décembre",
)


def _now_in(tz_name: str) -> datetime:
    """Current time in *tz_name*, or the machine's local time if unknown."""
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo(tz_name))
    except Exception:  # noqa: BLE001 — empty or unknown zone name
        return datetime.now()


_PACKAGE_DIR = Path(__file__).resolve().parents[1]
# Copy bundled into the wheel by hatch ``force-include`` (see pyproject.toml).
PACKAGED_PERSONAS_DIR = _PACKAGE_DIR / "prompts" / "personas"
# Canonical location in a source checkout, wherever the command is run from.
SOURCE_PERSONAS_DIR = (
    _PACKAGE_DIR.parents[1] / "configs" / "openjarvis" / "prompts" / "personas"
)


def _load_persona(persona_name: str) -> str:
    """Load a persona prompt file by name.

    Looked up, in order: ``configs/openjarvis/prompts/personas`` under the
    current directory, the user's ``<config-dir>/prompts/personas`` (where a
    customised copy goes), then the personas shipped with OpenJarvis, so the
    built-in ones work without copying them anywhere.
    """
    filename = f"{persona_name}.md"
    search_paths = [
        Path("configs/openjarvis/prompts/personas") / filename,
        get_config_dir() / "prompts" / "personas" / filename,
        PACKAGED_PERSONAS_DIR / filename,
        SOURCE_PERSONAS_DIR / filename,
    ]
    for p in search_paths:
        if p.exists():
            return p.read_text(encoding="utf-8")
    return ""


@AgentRegistry.register("morning_digest")
class MorningDigestAgent(ToolUsingAgent):
    """Pre-compute a daily digest from configured data sources."""

    agent_id = "morning_digest"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        # Extract digest-specific kwargs before passing to parent
        self._persona = kwargs.pop("persona", "jarvis")
        self._sections = kwargs.pop(
            "sections", ["messages", "calendar", "health", "world"]
        )
        self._section_sources = kwargs.pop("section_sources", {})
        self._timezone = kwargs.pop("timezone", "America/Los_Angeles")
        self._voice_id = kwargs.pop("voice_id", "")
        self._voice_speed = kwargs.pop("voice_speed", 1.0)
        self._tts_backend = kwargs.pop("tts_backend", "cartesia")
        self._digest_store_path = kwargs.pop("digest_store_path", "")
        self._honorific = kwargs.pop("honorific", "sir")
        # Language of the briefing instructions: "en" (default) or "fr".
        language = str(kwargs.pop("language", "en") or "en").strip().lower()
        self._language = "fr" if language.startswith("fr") else "en"
        super().__init__(*args, **kwargs)

    def _build_system_prompt(self) -> str:
        """Assemble the system prompt from persona + briefing structure."""
        persona_text = _load_persona(self._persona)
        now = datetime.now()
        honorific = getattr(self, "_honorific", "sir")
        sections = dict.fromkeys(
            str(section).strip().casefold()
            for section in self._sections
            if str(section).strip()
        )
        if getattr(self, "_language", "en") == "fr":
            return self._build_system_prompt_fr(persona_text, honorific, sections)
        section_block = "\n".join(
            f"- {_SECTION_PROMPTS.get(section, section.upper())}"
            for section in sections
        )

        return (
            f"{persona_text}\n\n"
            f"Today is {now.strftime('%A, %B %d, %Y')}. "
            f"The time is {now.strftime('%I:%M %p')} in {self._timezone}.\n"
            f"The user's preferred honorific is: {honorific}\n\n"
            "You receive structured data from the user's connected services. "
            "The data has ALREADY been collected — it appears in the user "
            "message. You do NOT fetch anything yourself.\n\n"
            "Produce a concise spoken briefing in decreasing order of importance. "
            "Cover only the configured sections below and only when the collected "
            "data supports them. Silently omit absent data and sources.\n\n"
            f"CONFIGURED SECTIONS:\n{section_block or '- None'}\n\n"
            "Open briefly with the honorific and end after the last supported item. "
            "Do not add conversational offers or personal asides.\n\n"
            "ABSOLUTE RULES (violations are unacceptable):\n"
            "- ONLY facts from the data. Zero hallucination.\n"
            "- NEVER mention disconnected or unavailable sources.\n"
            "- NEVER invent personal context or claim, offer, or suggest actions.\n"
            "- Acknowledge every source that returned data, even briefly.\n"
            "- No markdown, emojis, bullets, or headers.\n"
            "- STRICT LIMIT: 200 words. Be concise."
        )

    def _build_system_prompt_fr(
        self, persona_text: str, honorific: str, sections: Dict[str, None]
    ) -> str:
        """French version of the system prompt."""
        now = _now_in(self._timezone)
        date_text = (
            f"{_FR_WEEKDAYS[now.weekday()]} {now.day} "
            f"{_FR_MONTHS[now.month - 1]} {now.year}"
        )
        section_block = "\n".join(
            f"- {_SECTION_PROMPTS_FR.get(section, section.upper())}"
            for section in sections
        )
        return (
            f"{persona_text}\n\n"
            f"Nous sommes le {date_text}. Il est {now:%H:%M} ({self._timezone}).\n"
            f"Formule d'adresse à utiliser : {honorific}\n\n"
            "Tu reçois des données structurées issues des services connectés. "
            "Elles ont DÉJÀ été collectées et figurent dans le message de "
            "l'utilisateur. Tu ne vas rien chercher toi-même.\n\n"
            "Rédige un briefing oral concis, par ordre d'importance décroissante. "
            "Ne traite que les rubriques configurées ci-dessous, et seulement si "
            "les données collectées les étayent. Omets sans le signaler les "
            "données et les sources absentes.\n\n"
            f"RUBRIQUES CONFIGURÉES :\n{section_block or '- Aucune'}\n\n"
            "Commence brièvement par la formule d'adresse et termine après le "
            "dernier point étayé. N'ajoute ni proposition de poursuivre la "
            "conversation ni remarque personnelle.\n\n"
            "RÈGLES ABSOLUES (aucune exception) :\n"
            "- UNIQUEMENT des faits présents dans les données. Aucune invention.\n"
            "- Ne mentionne JAMAIS une source déconnectée ou indisponible.\n"
            "- N'invente jamais de contexte personnel ; ne prétends pas avoir "
            "agi, ne propose et ne suggère aucune action.\n"
            "- Évoque chaque source qui a renvoyé des données, même brièvement.\n"
            "- Pas de markdown, d'émojis, de puces ni de titres.\n"
            "- Réponds uniquement en français, même si les données sont en "
            "anglais.\n"
            "- LIMITE STRICTE : 200 mots. Sois concis."
        )

    def _user_prompt(self, collected_data: str) -> str:
        """Instruction carrying the collected data, in the briefing language."""
        if getattr(self, "_language", "en") == "fr":
            return (
                "Les données collectées ci-dessous sont la seule source de faits "
                f"pour le briefing :\n\n<collected_data>\n{collected_data}\n"
                "</collected_data>\n\nTraite uniquement les rubriques "
                "configurées. Omets les données et les sources manquantes. "
                "N'ajoute ni contexte personnel ni activité. Utilise la formule "
                "d'adresse trois fois au plus, reste sous 200 mots et réponds "
                "en français."
            )
        return (
            "The following collected data is the only factual evidence for "
            f"the briefing:\n\n<collected_data>\n{collected_data}\n"
            "</collected_data>\n\nUse configured sections only. Omit missing "
            "data and sources. Do not add personal context or activities. "
            "Use the honorific no more than three times and keep the "
            "briefing under 200 words."
        )

    def _resolve_sources(self) -> List[str]:
        """Get the list of connector IDs to query."""
        default_source_map = {
            "business": ["odoo", "freshdesk"],
            "messages": [
                "gmail",
                "slack",
                "google_tasks",
                "imessage",
                "github_notifications",
            ],
            "calendar": ["gcalendar"],
            "health": ["oura", "apple_health"],
            "world": ["weather", "hackernews", "news_rss"],
            "music": ["spotify", "apple_music"],
        }
        sources = set()
        for section in self._sections:
            section_sources = self._section_sources.get(
                section, default_source_map.get(section, [])
            )
            sources.update(section_sources)
        return list(sources)

    def run(
        self,
        input: str,
        context: Optional[AgentContext] = None,
        **kwargs: Any,
    ) -> AgentResult:
        self._emit_turn_start(input)

        # Step 1: Collect data from connectors
        sources = self._resolve_sources()
        collect_call = ToolCall(
            id="digest-collect-1",
            name="digest_collect",
            arguments=json.dumps({"sources": sources, "hours_back": 24}),
        )
        collect_result = self._executor.execute(collect_call)
        collected_data = collect_result.content

        # Step 2: Synthesize narrative via LLM
        system_prompt = self._build_system_prompt()
        messages = [
            Message(role=Role.SYSTEM, content=system_prompt),
            Message(
                role=Role.USER,
                content=self._user_prompt(collected_data),
            ),
        ]

        result = self._generate(messages)
        narrative = self._strip_think_tags(result.get("content", ""))

        # Step 2b: Self-evaluate and optionally regenerate
        quality_score = 0.0
        evaluator_feedback = ""
        try:
            from openjarvis.agents.digest_evaluator import DigestEvaluator

            evaluator = DigestEvaluator(self._engine, self._model)
            quality_score, evaluator_feedback = evaluator.evaluate(
                collected_data, narrative
            )

            if quality_score < 7.0 and evaluator_feedback:
                # Regenerate with feedback
                messages.append(
                    Message(
                        role=Role.USER,
                        content=(
                            f"Ton briefing a obtenu {quality_score:.1f}/10. "
                            f"Remarques : {evaluator_feedback}\n"
                            "Corrige le briefing en tenant compte de ces remarques, "
                            "en français."
                        )
                        if self._language == "fr"
                        else (
                            f"Your briefing scored {quality_score:.1f}/10. "
                            f"Feedback: {evaluator_feedback}\n"
                            f"Please revise the briefing addressing this feedback."
                        ),
                    )
                )
                result = self._generate(messages)
                narrative = self._strip_think_tags(result.get("content", ""))
        except Exception:  # noqa: BLE001
            pass  # Evaluator failure shouldn't block digest delivery

        # Step 3: Generate audio via TTS
        # Strip any markdown that slipped through (##, *, -, etc.)
        import re

        tts_text = re.sub(r"^#{1,6}\s+", "", narrative, flags=re.MULTILINE)
        tts_text = re.sub(r"^\s*[-*•]\s+", "", tts_text, flags=re.MULTILINE)
        tts_text = re.sub(r"\*{1,2}([^*]+)\*{1,2}", r"\1", tts_text)
        tts_text = tts_text.strip()

        output_dir = str(get_config_dir() / "digests")
        tts_call = ToolCall(
            id="digest-tts-1",
            name="text_to_speech",
            arguments=json.dumps(
                {
                    "text": tts_text,
                    "voice_id": self._voice_id,
                    "backend": self._tts_backend,
                    "speed": self._voice_speed,
                    "output_dir": output_dir,
                }
            ),
        )
        tts_result = self._executor.execute(tts_call)
        audio_path = (
            tts_result.metadata.get("audio_path", "") if tts_result.success else ""
        )

        # Step 4: Store the artifact
        artifact = DigestArtifact(
            text=narrative,
            audio_path=Path(audio_path) if audio_path else Path(""),
            sections={},
            sources_used=sources,
            generated_at=datetime.now(),
            model_used=self._model,
            voice_used=self._voice_id,
            quality_score=quality_score,
            evaluator_feedback=evaluator_feedback,
        )

        store = DigestStore(db_path=self._digest_store_path)
        store.save(artifact)
        store.close()

        self._emit_turn_end(turns=1)
        return AgentResult(
            content=narrative,
            tool_results=[collect_result, tts_result],
            turns=1,
            metadata={
                "audio_path": audio_path,
                "sources_used": sources,
            },
        )
