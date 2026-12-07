"""Read-only agent tools backed by the Odoo connector."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Callable

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

_NOT_CONNECTED = (
    "Odoo n'est pas connecté. Lancez « jarvis connect odoo » pour le configurer."
)


def _connector() -> Any:
    # Lazy import: connectors import ToolSpec from the tools package.
    from openjarvis.connectors.odoo import OdooConnector

    tz = ""
    try:
        from openjarvis.core.config import load_config

        tz = load_config().system_prompt.timezone
    except Exception:  # noqa: BLE001 — fall back to the connector default
        pass
    return OdooConnector(timezone_name=tz)


def _spec(index: int) -> ToolSpec:
    from openjarvis.connectors.odoo import OdooConnector

    return OdooConnector().mcp_tools()[index]


def _run(tool_name: str, body: Callable[[Any], ToolResult]) -> ToolResult:
    connector = _connector()
    if not connector.is_connected():
        return ToolResult(tool_name=tool_name, content=_NOT_CONNECTED, success=False)
    try:
        return body(connector)
    except ValueError as exc:
        return ToolResult(
            tool_name=tool_name, content=f"Paramètre invalide : {exc}", success=False
        )
    except Exception as exc:  # noqa: BLE001 — report Odoo/network errors to the agent
        return ToolResult(
            tool_name=tool_name, content=f"Erreur Odoo : {exc}", success=False
        )


def _day_range(connector: Any, params: dict[str, Any]) -> tuple[date, date]:
    from openjarvis.connectors.odoo import _parse_day

    today = datetime.now(connector._tz).date()
    start = _parse_day(params.get("start_date"), today)
    end = _parse_day(params.get("end_date"), start)
    if end < start:
        raise ValueError("end_date est avant start_date")
    if (end - start).days > 62:
        raise ValueError("période limitée à 62 jours")
    return start, end


def _period(start: date, end: date) -> str:
    if start == end:
        return f"le {start.strftime('%d.%m.%Y')}"
    return f"du {start.strftime('%d.%m.%Y')} au {end.strftime('%d.%m.%Y')}"


@ToolRegistry.register("odoo_planning")
class OdooPlanningTool(BaseTool):
    """Planning slots from Odoo, unassigned slots flagged."""

    tool_id = "odoo_planning"

    @property
    def spec(self) -> ToolSpec:
        return _spec(0)

    def execute(self, **params: Any) -> ToolResult:
        def body(connector: Any) -> ToolResult:
            start, end = _day_range(connector, params)
            employee = str(params.get("employee") or "").strip()
            slots = connector.planning(start, end, employee)
            unassigned = sum(
                1 for s in slots if not (s.get("resource_id") or s.get("employee_id"))
            )
            if not slots:
                content = f"Aucun créneau dans le planning {_period(start, end)}."
            else:
                header = f"{len(slots)} créneau(x) {_period(start, end)}"
                if unassigned:
                    header += f", dont {unassigned} SANS PERSONNE ASSIGNÉE"
                lines = [connector.format_slot(s) for s in slots]
                content = header + " :\n" + "\n".join(lines)
            return ToolResult(
                tool_name=self.tool_id,
                content=content,
                success=True,
                metadata={"count": len(slots), "unassigned": unassigned},
            )

        return _run(self.tool_id, body)


@ToolRegistry.register("odoo_attendance")
class OdooAttendanceTool(BaseTool):
    """Employee attendances (check-in / check-out) from Odoo."""

    tool_id = "odoo_attendance"

    @property
    def spec(self) -> ToolSpec:
        return _spec(1)

    def execute(self, **params: Any) -> ToolResult:
        def body(connector: Any) -> ToolResult:
            start, end = _day_range(connector, params)
            employee = str(params.get("employee") or "").strip()
            rows = connector.attendances(start, end, employee)
            open_count = sum(1 for r in rows if not r.get("check_out"))
            if not rows:
                content = f"Aucun pointage {_period(start, end)}."
            else:
                header = f"{len(rows)} pointage(s) {_period(start, end)}"
                if open_count:
                    header += f", dont {open_count} sans départ pointé"
                lines = [connector.format_attendance(r) for r in rows]
                content = header + " :\n" + "\n".join(lines)
            return ToolResult(
                tool_name=self.tool_id,
                content=content,
                success=True,
                metadata={"count": len(rows), "open": open_count},
            )

        return _run(self.tool_id, body)


@ToolRegistry.register("odoo_messages")
class OdooMessagesTool(BaseTool):
    """Recent messages from Odoo Discuss channels."""

    tool_id = "odoo_messages"

    @property
    def spec(self) -> ToolSpec:
        return _spec(2)

    def execute(self, **params: Any) -> ToolResult:
        def body(connector: Any) -> ToolResult:
            hours = int(params.get("hours_back") or 24)
            hours = max(1, min(hours, 24 * 31))
            channel = str(params.get("channel") or "").strip()
            since = datetime.now(connector._tz) - timedelta(hours=hours)
            msgs = connector.channel_messages(since, channel)
            if not msgs:
                content = f"Aucun message ces {hours} dernières heures."
            else:
                content = f"{len(msgs)} message(s) ces {hours} dernières heures :\n"
                content += "\n".join(connector.format_message(m) for m in msgs)
            return ToolResult(
                tool_name=self.tool_id,
                content=content,
                success=True,
                metadata={"count": len(msgs)},
            )

        return _run(self.tool_id, body)


@ToolRegistry.register("odoo_invoices")
class OdooInvoicesTool(BaseTool):
    """Customer or supplier invoices from Odoo, overdue ones flagged."""

    tool_id = "odoo_invoices"

    @property
    def spec(self) -> ToolSpec:
        return _spec(3)

    def execute(self, **params: Any) -> ToolResult:
        from openjarvis.connectors.odoo import INVOICE_KINDS, format_chf

        def body(connector: Any) -> ToolResult:
            kind = str(params.get("kind") or "clients").strip().lower()
            if kind not in INVOICE_KINDS:
                raise ValueError("kind doit être « clients » ou « fournisseurs »")
            status = str(params.get("status") or "impayees").strip().lower()
            if status not in {"impayees", "toutes"}:
                raise ValueError("status doit être « impayees » ou « toutes »")
            unpaid_only = status == "impayees"
            today = datetime.now(connector._tz).date()
            since = None
            if not unpaid_only:
                days = max(1, min(int(params.get("days_back") or 90), 3 * 366))
                since = today - timedelta(days=days)
            due_before = None
            if params.get("due_within_days") not in (None, ""):
                due_before = today + timedelta(
                    days=max(0, int(params["due_within_days"]))
                )
            partner = str(params.get("partner") or "").strip()
            rows = connector.invoices(
                kind,
                unpaid_only=unpaid_only,
                partner=partner,
                since=since,
                due_before=due_before,
            )

            who = "clients" if kind == "clients" else "fournisseurs"
            label = f"factures {who} " + ("impayées" if unpaid_only else "")
            if not rows:
                content = f"Aucune {label.strip()} trouvée dans Odoo."
                if kind == "clients":
                    content += (
                        " (Les factures clients antérieures au 01.01.2027 sont "
                        "dans WinBIZ.)"
                    )
                return ToolResult(
                    tool_name=self.tool_id,
                    content=content,
                    success=True,
                    metadata={"count": 0},
                )

            late = [r for r in rows if connector.days_overdue(r, today)]
            header = f"{len(rows)} {label.strip()}"
            if unpaid_only:
                total = sum(connector.signed_residual(r) for r in rows)
                header += f", reste dû {format_chf(total)}"
                if late:
                    late_total = sum(connector.signed_residual(r) for r in late)
                    header += (
                        f", dont {len(late)} EN RETARD pour {format_chf(late_total)}"
                    )
            lines = [connector.format_invoice(r, today) for r in rows]
            return ToolResult(
                tool_name=self.tool_id,
                content=header + " :\n" + "\n".join(lines),
                success=True,
                metadata={"count": len(rows), "overdue": len(late)},
            )

        return _run(self.tool_id, body)
