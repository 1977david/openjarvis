"""Tests for the read-only Odoo connector and its agent tools."""

from __future__ import annotations

import importlib
import json
import stat
from datetime import date, datetime
from typing import Any, List
from unittest.mock import patch

import pytest

from openjarvis.connectors.odoo import (
    OdooConnector,
    _html_to_text,
    _normalize_url,
)
from openjarvis.core.registry import ConnectorRegistry

_SLOTS = [
    {
        "id": 1,
        "start_datetime": "2026-12-08 06:00:00",  # 07:00 in Zurich (CET)
        "end_datetime": "2026-12-08 09:30:00",
        "resource_id": [3, "Marie Dupont"],
        "partner_id": [10, "Gérance du Lac"],
        "name": "<p>Cage d'escalier</p>",
    },
    {
        "id": 2,
        "start_datetime": "2026-12-08 12:00:00",
        "end_datetime": "2026-12-08 14:00:00",
        "resource_id": False,
        "partner_id": [11, "Bureau Martin"],
        "name": False,
    },
]
_ATTENDANCES = [
    {
        "id": 7,
        "employee_id": [3, "Marie Dupont"],
        "check_in": "2026-12-07 06:02:00",
        "check_out": "2026-12-07 09:35:00",
        "worked_hours": 3.55,
        "in_latitude": 46.6,
        "in_longitude": 6.2,
    },
    {
        "id": 8,
        "employee_id": [4, "Ana Silva"],
        "check_in": "2026-12-07 12:00:00",
        "check_out": False,
        "worked_hours": 0,
        "in_latitude": 0,
        "in_longitude": 0,
    },
]
_INVOICES = [
    {
        "id": 21,
        "name": "INV/2027/0001",
        "partner_id": [10, "Gérance du Lac"],
        "move_type": "out_invoice",
        "invoice_date": "2027-01-05",
        "invoice_date_due": "2027-02-04",
        "amount_total": 1250.5,
        "amount_residual": 1250.5,
        "currency_id": [5, "CHF"],
        "payment_state": "not_paid",
        "ref": False,
    },
    {
        "id": 22,
        "name": "INV/2027/0002",
        "partner_id": [11, "Bureau Martin"],
        "move_type": "out_invoice",
        "invoice_date": "2027-02-01",
        "invoice_date_due": "2027-03-03",
        "amount_total": 12000.0,
        "amount_residual": 2000.0,
        "currency_id": [5, "CHF"],
        "payment_state": "partial",
        "ref": "Contrat annuel",
    },
    {
        "id": 23,
        "name": "RINV/2027/0001",
        "partner_id": [10, "Gérance du Lac"],
        "move_type": "out_refund",
        "invoice_date": "2027-01-20",
        "invoice_date_due": "2027-01-20",
        "amount_total": 80.0,
        "amount_residual": 80.0,
        "currency_id": [5, "CHF"],
        "payment_state": "not_paid",
        "ref": False,
    },
]
TODAY = date(2027, 2, 16)

_FIELDS = {
    "planning.slot": [
        "name",
        "start_datetime",
        "end_datetime",
        "resource_id",
        "partner_id",
    ],
    "hr.attendance": [
        "employee_id",
        "check_in",
        "check_out",
        "worked_hours",
        "in_latitude",
        "in_longitude",
    ],
    "mail.message": ["body", "author_id", "date", "res_id", "record_name"],
    "account.move": [
        "name",
        "ref",
        "partner_id",
        "move_type",
        "invoice_date",
        "invoice_date_due",
        "amount_total",
        "amount_residual",
        "currency_id",
        "payment_state",
        "state",
    ],
}


def _odoo_error() -> type:
    """Current ``OdooError`` class.

    Other suites ``importlib.reload`` connector modules, which replaces the
    class; resolve it at call time so ``except OdooError`` keeps matching.
    """
    return importlib.import_module("openjarvis.connectors.odoo").OdooError


class FakeOdoo:
    """Minimal stand-in for Odoo's JSON-RPC endpoint."""

    def __init__(self, *, uid: Any = 2, has_discuss: bool = True) -> None:
        self.uid = uid
        self.has_discuss = has_discuss
        self.calls: List[tuple] = []
        self.invoices: List[dict] = list(_INVOICES)
        self.last_invoice_domain: Any = None

    def __call__(self, url: str, service: str, method: str, args: Any) -> Any:
        self.calls.append((url, service, method, list(args)))
        if service == "common":
            assert method == "authenticate"
            return self.uid
        db, uid, key, model, meth, margs, kwargs = args
        assert meth in {"search_read", "fields_get"}, "connector must only read"
        if meth == "fields_get":
            if model not in _FIELDS:
                raise _odoo_error()(f"Object {model} doesn't exist")
            return {f: {"type": "char"} for f in _FIELDS[model]}
        if model == "planning.slot":
            return _SLOTS
        if model == "hr.attendance":
            return _ATTENDANCES
        if model == "discuss.channel":
            if not self.has_discuss:
                raise _odoo_error()("Object discuss.channel doesn't exist")
            return [{"id": 5, "name": "Claude IA – Marie Dupont"}]
        if model == "mail.channel":
            return [{"id": 6, "name": "Ancien canal"}]
        if model == "account.move":
            self.last_invoice_domain = margs[0]
            return [dict(inv) for inv in self.invoices]
        if model == "mail.message":
            return [
                {
                    "id": 99,
                    "body": "<p>Je serai en retard &amp; désolée</p>",
                    "author_id": [3, "Marie Dupont"],
                    "date": "2026-12-07 05:45:00",
                    "res_id": margs[0][1][2][0],
                }
            ]
        raise AssertionError(f"unexpected model {model}")


@pytest.fixture()
def creds_path(tmp_path):
    path = tmp_path / "odoo.json"
    path.write_text(
        json.dumps(
            {
                "url": "https://dds.example.ch",
                "db": "dds",
                "login": "direction@example.ch",
                "api_key": "k",
            }
        )
    )
    return path


@pytest.fixture()
def fake():
    odoo = FakeOdoo()
    with patch("openjarvis.connectors.odoo._odoo_rpc", odoo):
        yield odoo


def test_registered():
    ConnectorRegistry.register_value("odoo", OdooConnector)
    cls = ConnectorRegistry.get("odoo")
    assert cls.connector_id == "odoo"
    assert [p[0] for p in cls.setup_prompts] == ["url", "db", "login", "api_key"]


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("https://dds.odoo.com/", "https://dds.odoo.com"),
        ("https://dds.odoo.com/odoo", "https://dds.odoo.com"),
        ("https://dds.odoo.com/web", "https://dds.odoo.com"),
        ("http://localhost:8069", "http://localhost:8069"),
    ],
)
def test_normalize_url(raw, expected):
    assert _normalize_url(raw) == expected


@pytest.mark.parametrize("raw", ["http://dds.odoo.com", "dds.odoo.com", ""])
def test_normalize_url_rejects_insecure(raw):
    with pytest.raises(ValueError):
        _normalize_url(raw)


def test_configure_validates_then_stores_privately(tmp_path, fake):
    path = tmp_path / "sub" / "odoo.json"
    conn = OdooConnector(credentials_path=str(path))
    conn.configure(
        url="https://dds.example.ch/odoo/", db="dds", login=" a@b.ch ", api_key="k"
    )
    saved = json.loads(path.read_text())
    assert saved == {
        "url": "https://dds.example.ch",
        "db": "dds",
        "login": "a@b.ch",
        "api_key": "k",
    }
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert conn.is_connected()


def test_configure_rejected_login_writes_nothing(tmp_path):
    path = tmp_path / "odoo.json"
    conn = OdooConnector(credentials_path=str(path))
    with patch("openjarvis.connectors.odoo._odoo_rpc", FakeOdoo(uid=False)):
        with pytest.raises(_odoo_error()):
            conn.configure(url="https://x.ch", db="d", login="l", api_key="k")
    assert not path.exists()
    assert not conn.is_connected()


def test_disconnect(creds_path):
    conn = OdooConnector(credentials_path=str(creds_path))
    assert conn.is_connected()
    conn.disconnect()
    assert not creds_path.exists()
    assert not conn.is_connected()


def test_planning_converts_days_to_utc_bounds(creds_path, fake):
    conn = OdooConnector(credentials_path=str(creds_path))
    conn.planning(date(2026, 12, 8), date(2026, 12, 8), employee="Marie")
    call = next(
        c for c in fake.calls if c[3][3] == "planning.slot" and c[3][4] == "search_read"
    )
    domain = call[3][5][0]
    # Local midnight in Zurich (UTC+1 in December) is 23:00 UTC the day before.
    assert domain == [
        ["start_datetime", "<", "2026-12-08 23:00:00"],
        ["end_datetime", ">", "2026-12-07 23:00:00"],
        ["resource_id.name", "ilike", "Marie"],
    ]
    # Fields this Odoo does not have (e.g. task_id) are not requested.
    assert "task_id" not in call[3][6]["fields"]


def test_format_slot_local_time_and_unassigned(creds_path):
    conn = OdooConnector(credentials_path=str(creds_path))
    assert conn.format_slot(_SLOTS[0]) == (
        "08.12.2026 07:00–10:30 · Marie Dupont · Gérance du Lac · Cage d'escalier"
    )
    assert "SANS PERSONNE ASSIGNÉE" in conn.format_slot(_SLOTS[1])


def test_format_attendance(creds_path):
    conn = OdooConnector(credentials_path=str(creds_path))
    assert conn.format_attendance(_ATTENDANCES[0]) == (
        "Marie Dupont · arrivée 07.12.2026 07:02 · départ 10:35 · 3 h 33 "
        "· GPS arrivée : oui"
    )
    line = conn.format_attendance(_ATTENDANCES[1])
    assert "PAS DE DÉPART POINTÉ" in line
    assert "GPS arrivée : non" in line


def test_messages_fall_back_to_mail_channel(creds_path):
    odoo = FakeOdoo(has_discuss=False)
    with patch("openjarvis.connectors.odoo._odoo_rpc", odoo):
        conn = OdooConnector(credentials_path=str(creds_path))
        msgs = conn.channel_messages(datetime(2026, 12, 1).astimezone())
    assert msgs[0]["channel_name"] == "Ancien canal"


def test_html_to_text():
    assert _html_to_text("<p>a &amp; b</p><p>c</p>") == "a & b\nc"


def test_sync_documents(creds_path, fake):
    conn = OdooConnector(credentials_path=str(creds_path))
    docs = list(conn.sync())
    types = [d.doc_type for d in docs]
    assert types.count("planning") == 1  # both slots are on the same day
    assert types.count("attendance") == 2
    assert types.count("message") == 1
    planning = docs[0]
    assert planning.doc_id == "odoo:planning-2026-12-08"
    assert planning.metadata["slots"] == 2
    message = docs[-1]
    assert message.content == (
        "[07.12.2026 06:45] Claude IA – Marie Dupont — Marie Dupont : "
        "Je serai en retard & désolée"
    )
    assert conn.sync_status().state == "idle"


def test_connector_never_writes(creds_path, fake):
    conn = OdooConnector(credentials_path=str(creds_path))
    list(conn.sync())
    methods = {c[3][4] for c in fake.calls if c[1] == "object"}
    assert methods <= {"search_read", "fields_get"}


# ---------------------------------------------------------------------------
# Agent tools
# ---------------------------------------------------------------------------


def _tool(name: str, creds_path):
    import openjarvis.tools.odoo_tools as mod

    # The suite's autouse fixture clears registries; fresh-process registration
    # is covered in tests/tools/test_tool_registration.py.
    classes = {
        "odoo_planning": mod.OdooPlanningTool,
        "odoo_attendance": mod.OdooAttendanceTool,
        "odoo_messages": mod.OdooMessagesTool,
        "odoo_invoices": mod.OdooInvoicesTool,
    }
    cls = classes[name]
    return cls(), patch.object(
        mod, "_connector", lambda: OdooConnector(credentials_path=str(creds_path))
    )


def test_planning_tool_flags_unassigned(creds_path, fake):
    tool, ctx = _tool("odoo_planning", creds_path)
    with ctx:
        result = tool.execute(start_date="2026-12-08")
    assert result.success
    assert result.content.startswith(
        "2 créneau(x) le 08.12.2026, dont 1 SANS PERSONNE ASSIGNÉE :"
    )
    assert result.metadata == {"count": 2, "unassigned": 1}


def test_attendance_tool_counts_open(creds_path, fake):
    tool, ctx = _tool("odoo_attendance", creds_path)
    with ctx:
        result = tool.execute(start_date="2026-12-07", end_date="2026-12-07")
    assert result.success
    assert "dont 1 sans départ pointé" in result.content


def test_messages_tool(creds_path, fake):
    tool, ctx = _tool("odoo_messages", creds_path)
    with ctx:
        result = tool.execute(channel="Marie", hours_back=48)
    assert result.success
    assert "Je serai en retard" in result.content


def test_tool_rejects_bad_range(creds_path, fake):
    tool, ctx = _tool("odoo_planning", creds_path)
    with ctx:
        result = tool.execute(start_date="2026-12-08", end_date="2026-12-01")
    assert not result.success
    assert "Paramètre invalide" in result.content


def test_tool_when_not_connected(tmp_path):
    tool, ctx = _tool("odoo_planning", tmp_path / "missing.json")
    with ctx:
        result = tool.execute()
    assert not result.success
    assert "jarvis connect odoo" in result.content


def test_cli_connect_prompts_and_configures(tmp_path, fake, monkeypatch):
    from click.testing import CliRunner

    from openjarvis.cli.connect_cmd import _connect_source

    path = tmp_path / "odoo.json"

    class _Registry:
        @staticmethod
        def contains(name):
            return name == "odoo"

        @staticmethod
        def get(name):
            return lambda: OdooConnector(credentials_path=str(path))

    # setup_prompts is read from the class returned by the registry.
    factory = _Registry.get("odoo")
    factory.setup_prompts = OdooConnector.setup_prompts
    monkeypatch.setattr(_Registry, "get", staticmethod(lambda name: factory))

    import click

    @click.command()
    def run():
        _connect_source(_Registry, "odoo")

    result = CliRunner().invoke(
        run, input="https://dds.example.ch\ndds\na@b.ch\nsecret\n"
    )
    assert "connected successfully" in result.output
    assert "secret" not in result.output  # the API key is not echoed
    assert json.loads(path.read_text())["db"] == "dds"


# ---------------------------------------------------------------------------
# Invoices
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "amount, expected",
    [
        (1250.5, "CHF 1'250.50"),
        (0, "CHF 0.00"),
        (1234567.891, "CHF 1'234'567.89"),
        (-80, "CHF -80.00"),
        (None, "CHF 0.00"),
    ],
)
def test_format_chf(amount, expected):
    from openjarvis.connectors.odoo import format_chf

    assert format_chf(amount) == expected


def test_invoices_domain_reads_only_posted_unpaid(creds_path, fake):
    conn = OdooConnector(credentials_path=str(creds_path))
    conn.invoices("fournisseurs", partner="Migros", due_before=date(2027, 2, 23))
    assert fake.last_invoice_domain == [
        ["move_type", "in", ["in_invoice", "in_refund"]],
        ["state", "=", "posted"],
        ["payment_state", "in", ["not_paid", "partial"]],
        ["partner_id.name", "ilike", "Migros"],
        ["invoice_date_due", "<=", "2027-02-23"],
    ]


def test_invoices_all_with_since(creds_path, fake):
    conn = OdooConnector(credentials_path=str(creds_path))
    conn.invoices("clients", unpaid_only=False, since=date(2026, 11, 18))
    assert fake.last_invoice_domain == [
        ["move_type", "in", ["out_invoice", "out_refund"]],
        ["state", "=", "posted"],
        ["invoice_date", ">=", "2026-11-18"],
    ]


def test_invoices_reject_unknown_kind(creds_path, fake):
    conn = OdooConnector(credentials_path=str(creds_path))
    with pytest.raises(ValueError):
        conn.invoices("salaires")


def test_invoices_odoo13_field_names(creds_path, fake):
    legacy = [
        "name",
        "partner_id",
        "type",
        "invoice_payment_state",
        "invoice_date_due",
        "amount_residual",
    ]
    fake.invoices = [
        {
            "id": 1,
            "name": "F1",
            "type": "out_invoice",
            "invoice_payment_state": "not_paid",
        }
    ]
    with patch.dict(_FIELDS, {"account.move": legacy}):
        conn = OdooConnector(credentials_path=str(creds_path))
        rows = conn.invoices("clients")
    assert fake.last_invoice_domain[0] == ["type", "in", ["out_invoice", "out_refund"]]
    assert fake.last_invoice_domain[2] == [
        "invoice_payment_state",
        "in",
        ["not_paid", "partial"],
    ]
    assert rows[0]["move_type"] == "out_invoice"
    assert rows[0]["payment_state"] == "not_paid"


def test_format_invoice(creds_path):
    conn = OdooConnector(credentials_path=str(creds_path))
    assert conn.format_invoice(_INVOICES[0], TODAY) == (
        "Facture INV/2027/0001 · Gérance du Lac · du 05.01.2027 · "
        "échéance 04.02.2027 · total CHF 1'250.50 · reste CHF 1'250.50 · "
        "EN RETARD de 12 jour(s)"
    )
    partial = conn.format_invoice(_INVOICES[1], TODAY)
    assert "reste CHF 2'000.00" in partial and "réf. Contrat annuel" in partial
    assert "EN RETARD" not in partial
    refund = conn.format_invoice(_INVOICES[2], TODAY)
    assert refund.startswith("Avoir RINV/2027/0001")
    assert "EN RETARD" not in refund  # a credit note is owed by DDS, not late
    paid = dict(_INVOICES[0], payment_state="paid", amount_residual=0)
    assert conn.format_invoice(paid, TODAY).endswith("payée")


def test_invoices_tool_totals_and_overdue(creds_path, fake, monkeypatch):
    import openjarvis.tools.odoo_tools as mod

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2027, 2, 16, 9, 0, tzinfo=tz)

    monkeypatch.setattr(mod, "datetime", _FixedDatetime)
    tool, ctx = _tool("odoo_invoices", creds_path)
    with ctx:
        result = tool.execute()
    assert result.success
    # 1'250.50 + 2'000.00 - 80.00 (credit note)
    assert result.content.startswith(
        "3 factures clients impayées, reste dû CHF 3'170.50, "
        "dont 1 EN RETARD pour CHF 1'250.50 :"
    )
    assert result.metadata == {"count": 3, "overdue": 1}


def test_invoices_tool_due_within_days(creds_path, fake, monkeypatch):
    import openjarvis.tools.odoo_tools as mod

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2027, 2, 16, 9, 0, tzinfo=tz)

    monkeypatch.setattr(mod, "datetime", _FixedDatetime)
    tool, ctx = _tool("odoo_invoices", creds_path)
    with ctx:
        tool.execute(kind="fournisseurs", due_within_days=7)
    assert ["invoice_date_due", "<=", "2027-02-23"] in fake.last_invoice_domain


def test_invoices_tool_empty_mentions_winbiz(creds_path, fake):
    fake.invoices = []
    tool, ctx = _tool("odoo_invoices", creds_path)
    with ctx:
        result = tool.execute(kind="clients")
    assert result.success
    assert "WinBIZ" in result.content


def test_invoices_tool_rejects_bad_kind(creds_path, fake):
    tool, ctx = _tool("odoo_invoices", creds_path)
    with ctx:
        result = tool.execute(kind="salaires")
    assert not result.success


# ---------------------------------------------------------------------------
# Morning briefing
# ---------------------------------------------------------------------------


def test_digest_lines(creds_path, fake, monkeypatch):
    import openjarvis.connectors.odoo as odoo_mod

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 8, 6, 0, tzinfo=tz)

    monkeypatch.setattr(odoo_mod, "datetime", _FixedDatetime)
    conn = OdooConnector(credentials_path=str(creds_path))
    # Planned yesterday (07.12): Marie (clocked in) and Luc (no attendance).
    yesterday_slot = {
        "id": 3,
        "start_datetime": "2026-12-07 07:00:00",
        "end_datetime": "2026-12-07 09:00:00",
        "resource_id": [5, "Luc Rey"],
    }
    original = conn.planning

    def planning(start, end, employee=""):
        if start == end == date(2026, 12, 7):
            return [
                yesterday_slot,
                dict(_SLOTS[0], start_datetime="2026-12-07 06:00:00"),
            ]
        return original(start, end, employee)

    monkeypatch.setattr(conn, "planning", planning)
    fake.invoices = [
        dict(_INVOICES[0], invoice_date_due="2026-11-30"),  # 8 days late
    ]
    lines = conn.digest_lines(hours_back=24)
    text = "\n".join(lines)
    assert lines[0] == "Planning aujourd'hui : 2 intervention(s)."
    assert "Créneaux SANS PERSONNE aujourd'hui ou demain : 1." in text
    assert "Départ non pointé hier : Ana Silva." in text
    assert "Pointage sans GPS hier : Ana Silva." in text
    assert "Planifié(e)s hier sans aucun pointage : Luc Rey." in text
    assert "Messages Odoo des dernières 24 h : 1." in text
    assert "Marie Dupont : Je serai en retard & désolée" in text
    assert "Factures clients EN RETARD : 1, pour CHF 1'250.50." in text
    # Same fake list is returned for suppliers: one bill, already due.
    assert (
        "Factures fournisseurs à payer d'ici 7 jours : 1, pour CHF 1'250.50, "
        "dont 1 déjà échue(s)." in text
    )


def test_digest_lines_survive_a_failing_part(creds_path, fake, monkeypatch):
    conn = OdooConnector(credentials_path=str(creds_path))

    def no_rights(*args, **kwargs):
        raise _odoo_error()("Accès refusé à account.move")

    monkeypatch.setattr(conn, "invoices", no_rights)
    lines = conn.digest_lines()
    assert lines[0].startswith("Planning aujourd'hui")
    assert lines[-1] == "(lecture impossible : Accès refusé à account.move)"
