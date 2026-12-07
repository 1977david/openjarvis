"""Freshdesk connector — support tickets and their conversations (read-only).

Uses the Freshdesk REST API v2 with an agent API key (Freshdesk: profile
picture → Profile settings → "View API key"). The key is sent as the Basic
auth user name, as Freshdesk requires. Only ``GET`` requests are made: the
connector never replies to, updates or closes a ticket.

Requests only go to ``https://<account>.freshdesk.com``: the API key is never
sent to any other host.

All network calls go through the module-level :func:`_freshdesk_get` so tests
can mock it.
"""

from __future__ import annotations

import html
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from openjarvis.connectors._stubs import BaseConnector, Document, SyncStatus
from openjarvis.core.config import DEFAULT_CONFIG_DIR
from openjarvis.core.registry import ConnectorRegistry
from openjarvis.tools._stubs import ToolSpec

_DEFAULT_CREDENTIALS_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "freshdesk.json")
_DEFAULT_TIMEZONE = "Europe/Zurich"
_PER_PAGE = 100
_MAX_PAGES = 5  # list endpoints: at most 500 tickets per call
_MAX_SYNC_DETAILS = 200  # tickets whose conversations are fetched during sync

STATUS_LABELS = {2: "Ouvert", 3: "En attente", 4: "Résolu", 5: "Fermé"}
PRIORITY_LABELS = {1: "Basse", 2: "Moyenne", 3: "Haute", 4: "Urgente"}
_OPEN_STATUSES = {2, 3}
STATUS_FILTERS = {
    "ouverts": {2, 3},  # open + pending: everything not yet resolved
    "ouvert": {2},
    "en_attente": {3},
    "resolus": {4, 5},
    "tous": None,
}


class FreshdeskError(RuntimeError):
    """An error reported by Freshdesk (bad key, rate limit, missing ticket)."""


def _freshdesk_get(
    base_url: str, api_key: str, path: str, params: Optional[Dict[str, Any]] = None
) -> Any:
    """GET ``{base_url}/api/v2/{path}`` and return the decoded JSON."""
    resp = httpx.get(
        f"{base_url}/api/v2/{path}",
        params=params or {},
        auth=(api_key, "X"),
        headers={"Accept": "application/json"},
        timeout=30.0,
    )
    if resp.status_code == 401:
        raise FreshdeskError("Clé API Freshdesk refusée")
    if resp.status_code == 403:
        raise FreshdeskError("Ce compte Freshdesk n'a pas accès à cette donnée")
    if resp.status_code == 404:
        raise FreshdeskError("Introuvable dans Freshdesk")
    if resp.status_code == 429:
        wait = resp.headers.get("Retry-After", "?")
        raise FreshdeskError(
            f"Limite d'appels Freshdesk atteinte, réessayer dans {wait} s"
        )
    resp.raise_for_status()
    return resp.json()


def _normalize_domain(domain: str) -> str:
    """Return ``https://<account>.freshdesk.com`` for a name, host or URL."""
    raw = domain.strip()
    if not raw:
        raise ValueError("Le domaine Freshdesk est requis (ex. monentreprise)")
    host = urlparse(raw if "://" in raw else f"https://{raw}").hostname or ""
    if "." not in host:
        host = f"{host}.freshdesk.com"
    account = host[: -len(".freshdesk.com")] if host.endswith(".freshdesk.com") else ""
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", account):
        raise ValueError(
            "Utilisez l'adresse Freshdesk du compte, du type "
            "monentreprise.freshdesk.com"
        )
    return f"https://{account}.freshdesk.com"


def _html_to_text(body: str) -> str:
    text = re.sub(r"<br\s*/?>|</p>|</div>|</li>", "\n", body or "", flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _parse_ts(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


@ConnectorRegistry.register("freshdesk")
class FreshdeskConnector(BaseConnector):
    """Read support tickets and their conversations from Freshdesk."""

    connector_id = "freshdesk"
    display_name = "Freshdesk"
    auth_type = "token"

    # Asked in order by ``jarvis connect freshdesk``; values go to configure().
    setup_prompts = (
        ("domain", "Adresse Freshdesk (ex. monentreprise.freshdesk.com)", False),
        ("api_key", "Clé API Freshdesk (Paramètres du profil)", True),
    )

    def __init__(
        self,
        *,
        credentials_path: str = _DEFAULT_CREDENTIALS_PATH,
        timezone_name: str = "",
        days_behind: int = 30,
    ) -> None:
        self._credentials_path = Path(credentials_path)
        self._days_behind = days_behind
        self._status = SyncStatus()
        self._agents: Optional[Dict[int, str]] = None
        try:
            self._tz = ZoneInfo(timezone_name or _DEFAULT_TIMEZONE)
        except ZoneInfoNotFoundError:
            self._tz = ZoneInfo(_DEFAULT_TIMEZONE)

    # ------------------------------------------------------------------
    # Credentials
    # ------------------------------------------------------------------

    def _load_credentials(self) -> Dict[str, str]:
        data = json.loads(self._credentials_path.read_text(encoding="utf-8"))
        return {"base_url": data["base_url"], "api_key": data["api_key"]}

    def configure(self, *, domain: str, api_key: str) -> None:
        """Check the key against Freshdesk, then store it (0600)."""
        base_url = _normalize_domain(domain)
        api_key = api_key.strip()
        if not api_key:
            raise ValueError("La clé API Freshdesk est requise")
        _freshdesk_get(base_url, api_key, "agents/me")
        from openjarvis.security.file_utils import secure_write_json

        secure_write_json(
            self._credentials_path, {"base_url": base_url, "api_key": api_key}
        )
        self._agents = None

    def is_connected(self) -> bool:
        try:
            return all(self._load_credentials().values())
        except (OSError, KeyError, json.JSONDecodeError):
            return False

    def disconnect(self) -> None:
        if self._credentials_path.exists():
            self._credentials_path.unlink()
        self._agents = None

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        creds = self._load_credentials()
        return _freshdesk_get(creds["base_url"], creds["api_key"], path, params)

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    def agent_names(self) -> Dict[int, str]:
        """Agent id → name, to show who a ticket is assigned to."""
        if self._agents is None:
            try:
                agents = self._get("agents", {"per_page": _PER_PAGE})
            except FreshdeskError:
                agents = []  # listing agents may need admin rights
            self._agents = {
                a["id"]: (a.get("contact") or {}).get("name", "")
                for a in agents
                if isinstance(a, dict) and "id" in a
            }
        return self._agents

    def tickets(
        self, since: datetime, statuses: Optional[set[int]] = None
    ) -> List[Dict[str, Any]]:
        """Tickets updated since *since*, most recently updated first."""
        since_utc = since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        out: List[Dict[str, Any]] = []
        for page in range(1, _MAX_PAGES + 1):
            batch = self._get(
                "tickets",
                {
                    "updated_since": since_utc,
                    "include": "requester",
                    "order_by": "updated_at",
                    "order_type": "desc",
                    "per_page": _PER_PAGE,
                    "page": page,
                },
            )
            out.extend(
                t for t in batch if statuses is None or t.get("status") in statuses
            )
            if len(batch) < _PER_PAGE:
                break
        return out

    def ticket(self, ticket_id: int) -> Dict[str, Any]:
        """One ticket with its description, requester and conversations."""
        return self._get(
            f"tickets/{int(ticket_id)}", {"include": "conversations,requester"}
        )

    # ------------------------------------------------------------------
    # Formatting (French, local time)
    # ------------------------------------------------------------------

    def _fmt(self, value: Any) -> str:
        ts = _parse_ts(value)
        return ts.astimezone(self._tz).strftime("%d.%m.%Y %H:%M") if ts else "—"

    @staticmethod
    def _requester(ticket: Dict[str, Any]) -> str:
        req = ticket.get("requester") or {}
        name, email = req.get("name") or "", req.get("email") or ""
        if name and email:
            return f"{name} <{email}>"
        return name or email or f"demandeur n° {ticket.get('requester_id', '?')}"

    def is_overdue(
        self, ticket: Dict[str, Any], now: Optional[datetime] = None
    ) -> bool:
        due = _parse_ts(ticket.get("due_by"))
        now = now or datetime.now(timezone.utc)
        return ticket.get("status") in _OPEN_STATUSES and due is not None and due < now

    def format_ticket_line(
        self, ticket: Dict[str, Any], now: Optional[datetime] = None
    ) -> str:
        status = ticket.get("status")
        priority = ticket.get("priority")
        parts = [
            f"#{ticket.get('id')}",
            str(ticket.get("subject") or "(sans objet)"),
            self._requester(ticket),
            STATUS_LABELS.get(status, f"statut {status}"),
            f"priorité {PRIORITY_LABELS.get(priority, priority)}",
            f"mis à jour {self._fmt(ticket.get('updated_at'))}",
        ]
        assignee = self.agent_names().get(ticket.get("responder_id") or 0)
        parts.append(f"suivi par {assignee}" if assignee else "NON ASSIGNÉ")
        if self.is_overdue(ticket, now):
            parts.append(f"EN RETARD (échéance {self._fmt(ticket.get('due_by'))})")
        return " · ".join(parts)

    def format_ticket_detail(self, ticket: Dict[str, Any]) -> str:
        lines = [
            self.format_ticket_line(ticket),
            f"Créé le {self._fmt(ticket.get('created_at'))}",
        ]
        description = ticket.get("description_text") or _html_to_text(
            str(ticket.get("description") or "")
        )
        if description:
            lines += ["", "Demande initiale :", description.strip()]
        for conv in ticket.get("conversations") or []:
            if conv.get("private"):
                who = "Note interne"
            elif conv.get("incoming"):
                who = "Client"
            else:
                who = "Réponse DDS"
            text = conv.get("body_text") or _html_to_text(str(conv.get("body") or ""))
            lines += [
                "",
                f"[{self._fmt(conv.get('created_at'))}] {who} :",
                text.strip(),
            ]
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # BaseConnector
    # ------------------------------------------------------------------

    def sync(
        self, *, since: Optional[datetime] = None, cursor: Optional[str] = None
    ) -> Iterator[Document]:
        """Yield one document per recently updated ticket, with conversations."""
        self._status.state = "syncing"
        start = since or datetime.now(timezone.utc) - timedelta(days=self._days_behind)
        try:
            for n, summary in enumerate(self.tickets(start)):
                detail = (
                    self.ticket(summary["id"]) if n < _MAX_SYNC_DETAILS else summary
                )
                detail.setdefault("requester", summary.get("requester"))
                yield Document(
                    doc_id=f"freshdesk:ticket-{summary['id']}",
                    source="freshdesk",
                    doc_type="ticket",
                    title=f"Ticket #{summary['id']} — {summary.get('subject', '')}",
                    content=self.format_ticket_detail(detail),
                    author=self._requester(summary),
                    timestamp=_parse_ts(summary.get("updated_at")) or datetime.now(),
                    thread_id=f"freshdesk-ticket-{summary['id']}",
                    metadata={
                        "status": STATUS_LABELS.get(summary.get("status"), ""),
                        "priority": PRIORITY_LABELS.get(summary.get("priority"), ""),
                    },
                )
        except Exception as exc:
            self._status.state = "error"
            self._status.error = str(exc)
            raise
        self._status.state = "idle"
        self._status.error = None
        self._status.last_sync = datetime.now()

    def sync_status(self) -> SyncStatus:
        return self._status

    def digest_lines(self, *, hours_back: float = 24, **_: Any) -> List[str]:
        """Short French lines on open tickets, for the morning briefing."""
        now = datetime.now(timezone.utc)
        tickets = self.tickets(now - timedelta(days=self._days_behind), _OPEN_STATUSES)
        new = [
            t
            for t in tickets
            if (_parse_ts(t.get("created_at")) or now)
            >= now - timedelta(hours=hours_back)
        ]
        late = [t for t in tickets if self.is_overdue(t, now)]
        unassigned = [t for t in tickets if not t.get("responder_id")]
        lines = [
            f"Tickets clients ouverts : {len(tickets)}, dont {len(new)} nouveau(x) "
            f"depuis {int(hours_back)} h."
        ]
        if late:
            lines.append(f"Tickets EN RETARD : {len(late)}.")
            lines.extend("  " + self.format_ticket_line(t, now) for t in late[:5])
        if unassigned:
            lines.append(f"Tickets non assignés : {len(unassigned)}.")
        urgent = [t for t in tickets if t.get("priority") == 4 and t not in late]
        lines.extend("  URGENT " + self.format_ticket_line(t, now) for t in urgent[:3])
        return lines

    def mcp_tools(self) -> List[ToolSpec]:
        return [
            ToolSpec(
                name="freshdesk_tickets",
                description=(
                    "Lister les tickets clients Freshdesk récents : objet, client, "
                    "statut, priorité, qui le suit. Signale les tickets en retard "
                    "et non assignés. Lecture seule."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "status": {
                            "type": "string",
                            "enum": sorted(STATUS_FILTERS),
                            "description": (
                                "ouverts (défaut : ouverts + en attente), ouvert, "
                                "en_attente, resolus ou tous"
                            ),
                            "default": "ouverts",
                        },
                        "days_back": {
                            "type": "integer",
                            "description": "Modifiés ces N derniers jours (défaut 30)",
                            "default": 30,
                        },
                        "client": {
                            "type": "string",
                            "description": "Filtrer sur le nom ou l'e-mail du client",
                        },
                    },
                },
                category="knowledge",
            ),
            ToolSpec(
                name="freshdesk_ticket",
                description=(
                    "Lire un ticket Freshdesk en entier : demande du client et tout "
                    "l'historique des échanges. Lecture seule."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "ticket_id": {
                            "type": "integer",
                            "description": "Numéro du ticket (ex. 1234)",
                        },
                    },
                    "required": ["ticket_id"],
                },
                category="knowledge",
            ),
        ]


__all__ = ["FreshdeskConnector", "FreshdeskError"]
