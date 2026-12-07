"""Tests for MorningDigestAgent."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from openjarvis.agents._stubs import AgentResult
from openjarvis.core.registry import AgentRegistry
from openjarvis.core.types import ToolResult


def test_morning_digest_registered():
    from openjarvis.agents.morning_digest import MorningDigestAgent

    AgentRegistry.register_value("morning_digest", MorningDigestAgent)
    assert AgentRegistry.contains("morning_digest")


def test_morning_digest_run(tmp_path):
    from openjarvis.agents.morning_digest import MorningDigestAgent

    mock_engine = MagicMock()
    mock_engine.generate.return_value = {
        "content": "Good morning sir. AtlasDB 1.0 was released.",
        "finish_reason": "stop",
        "usage": {},
    }

    # Mock collect result
    mock_collect_result = ToolResult(
        tool_name="digest_collect",
        content="=== WORLD ===\n[hackernews] AtlasDB 1.0 Released — 241 points\n",
        success=True,
        metadata={"total_items": 2},
    )

    # Mock TTS result
    mock_tts_result = ToolResult(
        tool_name="text_to_speech",
        content=str(tmp_path / "digest.mp3"),
        success=True,
        metadata={"audio_path": str(tmp_path / "digest.mp3")},
    )

    agent = MorningDigestAgent(
        mock_engine,
        "test-model",
        tools=[],
        persona="jarvis",
        sections=["world"],
        section_sources={"world": ["hackernews", "news_rss"]},
        digest_store_path=str(tmp_path / "digest.db"),
    )

    with patch.object(
        agent._executor,
        "execute",
        side_effect=[mock_collect_result, mock_tts_result],
    ):
        result = agent.run("Generate morning digest")

    assert isinstance(result, AgentResult)
    assert "Good morning" in result.content
    assert result.turns == 1
    assert len(result.tool_results) == 2
    assert set(result.metadata["sources_used"]) == {"hackernews", "news_rss"}
    prompt = "\n".join(
        message.text for message in mock_engine.generate.call_args.args[0]
    ).casefold()
    assert "world —" in prompt
    for forbidden in (
        "messages —|calendar —|health —|rebuttal|dinner at|group chat|"
        "slack|next meeting|readiness|hrv|weather"
    ).split("|"):
        assert forbidden not in prompt


def test_load_persona():
    from openjarvis.agents.morning_digest import _load_persona

    # Nonexistent persona returns empty string
    result = _load_persona("nonexistent_persona_xyz")
    assert result == ""


def test_business_section_defaults_to_odoo_and_freshdesk(tmp_path):
    from openjarvis.agents.morning_digest import MorningDigestAgent

    agent = MorningDigestAgent(
        MagicMock(),
        "test-model",
        tools=[],
        persona="dds",
        sections=["business", "calendar"],
        digest_store_path=str(tmp_path / "digest.db"),
    )

    assert set(agent._resolve_sources()) == {"odoo", "freshdesk", "gcalendar"}
    prompt = agent._build_system_prompt()
    assert "BUSINESS — Lead with operations needing action today" in prompt


def test_dds_persona_is_french():
    from openjarvis.agents.morning_digest import _load_persona

    persona = _load_persona("dds")
    assert "français" in persona
    assert "interventions sans personne" in persona


def _fr_agent(tmp_path, engine=None):
    from openjarvis.agents.morning_digest import MorningDigestAgent

    return MorningDigestAgent(
        engine or MagicMock(),
        "test-model",
        tools=[],
        persona="dds",
        sections=["business", "calendar"],
        timezone="Europe/Zurich",
        honorific="Monsieur",
        language="fr",
        digest_store_path=str(tmp_path / "digest.db"),
    )


def test_french_system_prompt(tmp_path):
    from datetime import datetime as real_datetime

    import openjarvis.agents.morning_digest as mod

    class _Fixed(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return real_datetime(2026, 12, 8, 6, 5, tzinfo=tz)

    with patch.object(mod, "datetime", _Fixed):
        prompt = _fr_agent(tmp_path)._build_system_prompt()

    assert "Nous sommes le mardi 8 décembre 2026. Il est 06:05 (Europe/Zurich)." in (
        prompt
    )
    assert "Formule d'adresse à utiliser : Monsieur" in prompt
    assert "- ENTREPRISE (données « BUSINESS »)" in prompt
    assert "- AGENDA (données « CALENDAR »)" in prompt
    assert "Réponds uniquement en français" in prompt
    # No English instruction left once the persona is set aside.
    for english in ("Today is", "CONFIGURED SECTIONS", "ABSOLUTE RULES"):
        assert english not in prompt


def test_french_run_sends_french_instructions(tmp_path):
    engine = MagicMock()
    engine.generate.return_value = {
        "content": "Bonjour Monsieur.",
        "finish_reason": "stop",
        "usage": {},
    }
    agent = _fr_agent(tmp_path, engine)
    collect = ToolResult(
        tool_name="digest_collect",
        content="=== BUSINESS ===\n[odoo] Planning aujourd'hui : 2 intervention(s).",
        success=True,
    )
    tts = ToolResult(tool_name="text_to_speech", content="", success=False)
    with patch.object(agent._executor, "execute", side_effect=[collect, tts]):
        result = agent.run("Briefing")

    assert result.content == "Bonjour Monsieur."
    user = engine.generate.call_args.args[0][1].text
    assert user.startswith("Les données collectées ci-dessous")
    assert "réponds en français" in user


def test_unknown_language_falls_back_to_english(tmp_path):
    from openjarvis.agents.morning_digest import MorningDigestAgent

    agent = MorningDigestAgent(
        MagicMock(),
        "m",
        tools=[],
        language="de",
        digest_store_path=str(tmp_path / "d.db"),
    )
    assert "CONFIGURED SECTIONS" in agent._build_system_prompt()


def test_builtin_persona_found_from_any_directory(tmp_path, monkeypatch):
    """Shipped personas load without copying them to the config dir."""
    from openjarvis.agents.morning_digest import _load_persona

    monkeypatch.chdir(tmp_path)  # no configs/ under the current directory
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path / "home"))
    assert "français" in _load_persona("dds")


def test_user_persona_copy_still_wins_over_builtin(tmp_path, monkeypatch):
    import openjarvis.agents.morning_digest as mod

    monkeypatch.chdir(tmp_path)
    user_dir = tmp_path / "home"
    (user_dir / "prompts" / "personas").mkdir(parents=True)
    (user_dir / "prompts" / "personas" / "dds.md").write_text("Version perso")
    monkeypatch.setattr(mod, "get_config_dir", lambda: user_dir)
    assert mod._load_persona("dds") == "Version perso"


def test_wheel_bundles_personas() -> None:
    """Guard the packaging rule that ships the personas with the wheel."""
    from pathlib import Path

    import tomllib

    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    force_include = data["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    assert force_include.get("configs/openjarvis/prompts") == "openjarvis/prompts"
