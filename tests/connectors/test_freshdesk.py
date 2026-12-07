"""Tests for the read-only Freshdesk connector and its agent tools."""

from __future__ import annotations

import importlib
import json
import stat
from datetime import datetime, timezone
from typing import Any, List
from unittest.mock import patch

import pytest

from openjarvis.connectors.freshdesk import (
    FreshdeskConnector,
    _html_to_text,
    _normalize_domain,
)
from openjarvis.core.registry import ConnectorRegistry

BASE = "https://dds.freshdesk.com"
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)

_TICKETS = [
    {
        "id": 101,
        "subject": "Vitres oubliées",
        "status": 2,
        "priority": 3,
        "requester_id": 1,
        "requester": {"name": "Gérance du Lac", "email": "info@lac.example"},
        "responder_id": 9,
        "due_by": "2026-12-06T08:00:00Z",  # past → overdue
        "updated_at": "2026-12-07T07:30:00Z",
        "created_at": "2026-12-05T09:00:00Z",
    },
    {
        "id": 102,
        "subject": "Demande de devis",
        "status": 3,
        "priority": 1,
        "requester_id": 2,
        "requester": {"name": "Bureau Martin", "email": ""},
        "responder_id": None,
        "due_by": "2026-12-20T08:00:00Z",
        "updated_at": "2026-12-06T10:00:00Z",
        "created_at": "2026-12-06T10:00:00Z",
    },
    {
        "id": 103,
        "subject": "Merci",
        "status": 5,
        "priority": 1,
        "requester_id": 3,
        "responder_id": 9,
        "due_by": "2026-12-01T08:00:00Z",  # closed: never overdue
        "updated_at": "2026-12-05T10:00:00Z",
        "created_at": "2026-12-01T10:00:00Z",
    },
]
_DETAIL = dict(
    _TICKETS[0],
    description="<p>Les vitres du 2e n&#39;ont pas été faites.</p>",
    conversations=[
        {
            "body_text": "Nous passons demain.",
            "incoming": False,
            "private": False,
            "created_at": "2026-12-05T10:00:00Z",
        },
        {
            "body": "<div>Client fâché, rappeler</div>",
            "incoming": False,
            "private": True,
            "created_at": "2026-12-05T11:00:00Z",
        },
        {
            "body_text": "Toujours pas fait !",
            "incoming": True,
            "private": False,
            "created_at": "2026-12-07T07:30:00Z",
        },
    ],
)


def _error() -> type:
    """Current ``FreshdeskError`` (other suites reload connector modules)."""
    return importlib.import_module("openjarvis.connectors.freshdesk").FreshdeskError


class FakeFreshdesk:
    """Minimal stand-in for the Freshdesk REST API v2."""

    def __init__(self, *, key_ok: bool = True, agents_forbidden: bool = False):
        self.key_ok = key_ok
        self.agents_forbidden = agents_forbidden
        self.calls: List[tuple] = []

    def __call__(self, base_url: str, api_key: str, path: str, params=None) -> Any:
        self.calls.append((base_url, api_key, path, dict(params or {})))
        if not self.key_ok:
            raise _error()("Clé API Freshdesk refusée")
        if path == "agents/me":
            return {"id": 9}
        if path == "agents":
            if self.agents_forbidden:
                raise _error()("Ce compte Freshdesk n'a pas accès à cette donnée")
            return [{"id": 9, "contact": {"name": "David"}}]
        if path == "tickets":
            return _TICKETS if params.get("page") == 1 else []
        if path == "tickets/101":
            return _DETAIL
        if path.startswith("tickets/"):
            return dict(_TICKETS[1] if path.endswith("102") else _TICKETS[2])
        raise AssertionError(f"unexpected path {path}")


@pytest.fixture()
def creds_path(tmp_path):
    path = tmp_path / "freshdesk.json"
    path.write_text(json.dumps({"base_url": BASE, "api_key": "k"}))
    return path


@pytest.fixture()
def fake():
    api = FakeFreshdesk()
    with patch("openjarvis.connectors.freshdesk._freshdesk_get", api):
        yield api


def test_registered():
    ConnectorRegistry.register_value("freshdesk", FreshdeskConnector)
    cls = ConnectorRegistry.get("freshdesk")
    assert cls.connector_id == "freshdesk"
    assert [p[0] for p in cls.setup_prompts] == ["domain", "api_key"]


@pytest.mark.parametrize(
    "raw",
    [
        "dds",
        "dds.freshdesk.com",
        "https://dds.freshdesk.com/a/tickets/12",
        " HTTPS://DDS.freshdesk.com ",
    ],
)
def test_normalize_domain(raw):
    assert _normalize_domain(raw) == BASE


@pytest.mark.parametrize(
    "raw", ["", "evil.example.com", "dds.freshdesk.com.evil.io", "a_b.freshdesk.com"]
)
def test_normalize_domain_rejects_other_hosts(raw):
    # The API key must never be sent anywhere but <account>.freshdesk.com.
    with pytest.raises(ValueError):
        _normalize_domain(raw)


def test_configure_validates_then_stores_privately(tmp_path, fake):
    path = tmp_path / "sub" / "freshdesk.json"
    conn = FreshdeskConnector(credentials_path=str(path))
    conn.configure(domain="dds", api_key=" k ")
    assert json.loads(path.read_text()) == {"base_url": BASE, "api_key": "k"}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert fake.calls[0][2] == "agents/me"
    assert conn.is_connected()


def test_configure_rejected_key_writes_nothing(tmp_path):
    path = tmp_path / "freshdesk.json"
    conn = FreshdeskConnector(credentials_path=str(path))
    with patch(
        "openjarvis.connectors.freshdesk._freshdesk_get", FakeFreshdesk(key_ok=False)
    ):
        with pytest.raises(_error()):
            conn.configure(domain="dds", api_key="bad")
    assert not path.exists()


def test_disconnect(creds_path):
    conn = FreshdeskConnector(credentials_path=str(creds_path))
    conn.disconnect()
    assert not conn.is_connected()


def test_tickets_filters_status_and_paginates(creds_path, fake):
    conn = FreshdeskConnector(credentials_path=str(creds_path))
    tickets = conn.tickets(NOW, {2, 3})
    assert [t["id"] for t in tickets] == [101, 102]
    params = fake.calls[0][3]
    assert params["updated_since"] == "2026-12-07T12:00:00Z"
    assert params["include"] == "requester"
    # A short first page ends pagination.
    assert sum(1 for c in fake.calls if c[2] == "tickets") == 1


def test_format_ticket_line(creds_path, fake):
    conn = FreshdeskConnector(credentials_path=str(creds_path))
    assert conn.format_ticket_line(_TICKETS[0], NOW) == (
        "#101 · Vitres oubliées · Gérance du Lac <info@lac.example> · Ouvert · "
        "priorité Haute · mis à jour 07.12.2026 08:30 · suivi par David · "
        "EN RETARD (échéance 06.12.2026 09:00)"
    )
    line = conn.format_ticket_line(_TICKETS[1], NOW)
    assert "NON ASSIGNÉ" in line and "EN RETARD" not in line
    assert "EN RETARD" not in conn.format_ticket_line(_TICKETS[2], NOW)


def test_agent_names_degrade_without_rights(creds_path):
    with patch(
        "openjarvis.connectors.freshdesk._freshdesk_get",
        FakeFreshdesk(agents_forbidden=True),
    ):
        conn = FreshdeskConnector(credentials_path=str(creds_path))
        assert "NON ASSIGNÉ" in conn.format_ticket_line(_TICKETS[0], NOW)


def test_format_ticket_detail(creds_path, fake):
    conn = FreshdeskConnector(credentials_path=str(creds_path))
    text = conn.format_ticket_detail(_DETAIL)
    assert "Demande initiale :\nLes vitres du 2e n'ont pas été faites." in text
    assert "[05.12.2026 11:00] Réponse DDS :\nNous passons demain." in text
    assert "Note interne :\nClient fâché, rappeler" in text
    assert "[07.12.2026 08:30] Client :\nToujours pas fait !" in text


def test_html_to_text():
    assert _html_to_text("<p>a &amp; b</p><p>c</p>") == "a & b\nc"


def test_sync_documents(creds_path, fake):
    conn = FreshdeskConnector(credentials_path=str(creds_path))
    docs = list(conn.sync(since=NOW))
    assert [d.doc_id for d in docs] == [
        "freshdesk:ticket-101",
        "freshdesk:ticket-102",
        "freshdesk:ticket-103",
    ]
    assert "Toujours pas fait" in docs[0].content
    assert docs[0].metadata == {"status": "Ouvert", "priority": "Haute"}
    assert conn.sync_status().state == "idle"


def test_connector_only_reads(creds_path, fake):
    conn = FreshdeskConnector(credentials_path=str(creds_path))
    list(conn.sync(since=NOW))
    # Every call went through the GET helper, to the configured account only.
    assert {c[0] for c in fake.calls} == {BASE}


# ---------------------------------------------------------------------------
# Agent tools
# ---------------------------------------------------------------------------


def _tool(name: str, creds_path):
    import openjarvis.tools.freshdesk_tools as mod

    # Registries are cleared between tests; fresh-process registration is
    # covered in tests/tools/test_tool_registration.py.
    cls = {
        "freshdesk_tickets": mod.FreshdeskTicketsTool,
        "freshdesk_ticket": mod.FreshdeskTicketTool,
    }[name]
    return cls(), patch.object(
        mod,
        "_connector",
        lambda: FreshdeskConnector(credentials_path=str(creds_path)),
    )


def test_tickets_tool_open_by_default(creds_path, fake):
    tool, ctx = _tool("freshdesk_tickets", creds_path)
    with ctx:
        result = tool.execute()
    assert result.success
    assert result.content.startswith(
        "2 ticket(s) (ouverts) ces 30 derniers jours, dont 1 EN RETARD "
        "et 1 non assigné(s) :"
    )
    assert result.metadata == {"count": 2, "overdue": 1, "unassigned": 1}


def test_tickets_tool_client_filter(creds_path, fake):
    tool, ctx = _tool("freshdesk_tickets", creds_path)
    with ctx:
        result = tool.execute(status="tous", client="martin")
    assert result.metadata["count"] == 1
    assert "#102" in result.content


def test_tickets_tool_rejects_unknown_status(creds_path, fake):
    tool, ctx = _tool("freshdesk_tickets", creds_path)
    with ctx:
        result = tool.execute(status="supprimés")
    assert not result.success
    assert "Paramètre invalide" in result.content


def test_ticket_tool(creds_path, fake):
    tool, ctx = _tool("freshdesk_ticket", creds_path)
    with ctx:
        result = tool.execute(ticket_id="#101")
    assert result.success
    assert "Toujours pas fait" in result.content


def test_ticket_tool_requires_number(creds_path, fake):
    tool, ctx = _tool("freshdesk_ticket", creds_path)
    with ctx:
        result = tool.execute(ticket_id="abc")
    assert not result.success


def test_tool_when_not_connected(tmp_path):
    tool, ctx = _tool("freshdesk_tickets", tmp_path / "missing.json")
    with ctx:
        result = tool.execute()
    assert not result.success
    assert "jarvis connect freshdesk" in result.content


def test_digest_lines(creds_path, fake, monkeypatch):
    import openjarvis.connectors.freshdesk as fd_mod

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW if tz else NOW.replace(tzinfo=None)

    monkeypatch.setattr(fd_mod, "datetime", _FixedDatetime)
    urgent = dict(_TICKETS[1], id=104, priority=4, created_at="2026-12-07T10:00:00Z")
    fake_tickets = [_TICKETS[0], _TICKETS[1], urgent]
    conn = FreshdeskConnector(credentials_path=str(creds_path))
    monkeypatch.setattr(conn, "tickets", lambda since, statuses=None: fake_tickets)
    lines = conn.digest_lines(hours_back=24)
    assert lines[0] == ("Tickets clients ouverts : 3, dont 1 nouveau(x) depuis 24 h.")
    assert "Tickets EN RETARD : 1." in lines
    assert any(line.startswith("  #101") for line in lines)
    assert "Tickets non assignés : 2." in lines
    assert any(line.startswith("  URGENT #104") for line in lines)
