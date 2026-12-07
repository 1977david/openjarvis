"""Read-only agent tools backed by the Freshdesk connector."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

_NOT_CONNECTED = (
    "Freshdesk n'est pas connecté. Lancez « jarvis connect freshdesk » pour le "
    "configurer."
)


def _connector() -> Any:
    # Lazy import: connectors import ToolSpec from the tools package.
    from openjarvis.connectors.freshdesk import FreshdeskConnector

    tz = ""
    try:
        from openjarvis.core.config import load_config

        tz = load_config().system_prompt.timezone
    except Exception:  # noqa: BLE001 — fall back to the connector default
        pass
    return FreshdeskConnector(timezone_name=tz)


def _spec(index: int) -> ToolSpec:
    from openjarvis.connectors.freshdesk import FreshdeskConnector

    return FreshdeskConnector().mcp_tools()[index]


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
    except Exception as exc:  # noqa: BLE001 — report API/network errors to the agent
        return ToolResult(
            tool_name=tool_name, content=f"Erreur Freshdesk : {exc}", success=False
        )


@ToolRegistry.register("freshdesk_tickets")
class FreshdeskTicketsTool(BaseTool):
    """Recent Freshdesk tickets, overdue and unassigned ones flagged."""

    tool_id = "freshdesk_tickets"

    @property
    def spec(self) -> ToolSpec:
        return _spec(0)

    def execute(self, **params: Any) -> ToolResult:
        from openjarvis.connectors.freshdesk import STATUS_FILTERS

        def body(connector: Any) -> ToolResult:
            status = str(params.get("status") or "ouverts").strip().lower()
            if status not in STATUS_FILTERS:
                raise ValueError(
                    f"statut {status!r} inconnu ({', '.join(sorted(STATUS_FILTERS))})"
                )
            days = max(1, min(int(params.get("days_back") or 30), 365))
            client = str(params.get("client") or "").strip().lower()
            now = datetime.now(timezone.utc)
            tickets = connector.tickets(
                now - timedelta(days=days), STATUS_FILTERS[status]
            )
            if client:
                tickets = [
                    t for t in tickets if client in connector._requester(t).lower()
                ]
            overdue = sum(1 for t in tickets if connector.is_overdue(t, now))
            unassigned = sum(1 for t in tickets if not t.get("responder_id"))
            label = status.replace("_", " ")
            if not tickets:
                content = f"Aucun ticket ({label}) ces {days} derniers jours."
            else:
                header = f"{len(tickets)} ticket(s) ({label}) ces {days} derniers jours"
                notes = []
                if overdue:
                    notes.append(f"{overdue} EN RETARD")
                if unassigned:
                    notes.append(f"{unassigned} non assigné(s)")
                if notes:
                    header += ", dont " + " et ".join(notes)
                lines = [connector.format_ticket_line(t, now) for t in tickets]
                content = header + " :\n" + "\n".join(lines)
            return ToolResult(
                tool_name=self.tool_id,
                content=content,
                success=True,
                metadata={
                    "count": len(tickets),
                    "overdue": overdue,
                    "unassigned": unassigned,
                },
            )

        return _run(self.tool_id, body)


@ToolRegistry.register("freshdesk_ticket")
class FreshdeskTicketTool(BaseTool):
    """One Freshdesk ticket with its full conversation."""

    tool_id = "freshdesk_ticket"

    @property
    def spec(self) -> ToolSpec:
        return _spec(1)

    def execute(self, **params: Any) -> ToolResult:
        def body(connector: Any) -> ToolResult:
            raw = str(params.get("ticket_id") or "").strip().lstrip("#")
            if not raw.isdigit():
                raise ValueError("numéro de ticket requis (ex. 1234)")
            ticket = connector.ticket(int(raw))
            return ToolResult(
                tool_name=self.tool_id,
                content=connector.format_ticket_detail(ticket),
                success=True,
                metadata={"ticket_id": int(raw)},
            )

        return _run(self.tool_id, body)
