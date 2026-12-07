"""Odoo connector — planning, attendances and Discuss messages (read-only).

Talks to Odoo's external JSON-RPC API (``/jsonrpc``) with a user login and an
API key (Odoo: Preferences → Account Security → New API Key). Every call made
here is a read (``search_read`` / ``fields_get``): the connector never creates,
writes or deletes records.

Three kinds of record are synced into the knowledge store and exposed as live
agent tools (see :mod:`openjarvis.tools.odoo_tools`):

* ``planning.slot`` — the shift planning, including slots nobody is assigned to;
* ``hr.attendance`` — employee check-in / check-out (time tracking);
* ``mail.message`` posted in Discuss channels (``discuss.channel`` on Odoo 17+,
  ``mail.channel`` before).

Odoo stores datetimes in UTC; they are shown in the configured time zone
(``Europe/Zurich`` by default). Fields that a given Odoo version or edition
does not have are skipped, so the connector works across versions.

All network calls go through the module-level :func:`_odoo_rpc` so tests can
mock it.
"""

from __future__ import annotations

import html
import itertools
import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from openjarvis.connectors._stubs import BaseConnector, Document, SyncStatus
from openjarvis.core.config import DEFAULT_CONFIG_DIR
from openjarvis.core.registry import ConnectorRegistry
from openjarvis.tools._stubs import ToolSpec

_DEFAULT_CREDENTIALS_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "odoo.json")
_DEFAULT_TIMEZONE = "Europe/Zurich"
_ODOO_DT_FORMAT = "%Y-%m-%d %H:%M:%S"
_MAX_RECORDS = 500

_PLANNING_FIELDS = (
    "name",
    "start_datetime",
    "end_datetime",
    "allocated_hours",
    "resource_id",
    "employee_id",
    "role_id",
    "project_id",
    "task_id",
    "partner_id",
    "state",
)
_ATTENDANCE_FIELDS = (
    "employee_id",
    "check_in",
    "check_out",
    "worked_hours",
    "in_latitude",
    "in_longitude",
    "out_latitude",
    "out_longitude",
    "in_mode",
    "out_mode",
)
_MESSAGE_FIELDS = ("body", "author_id", "date", "res_id", "record_name")
_CHANNEL_MODELS = ("discuss.channel", "mail.channel")

_rpc_ids = itertools.count(1)


class OdooError(RuntimeError):
    """An error reported by the Odoo server (bad login, access right, ...)."""


def _odoo_rpc(url: str, service: str, method: str, args: Sequence[Any]) -> Any:
    """Call Odoo's JSON-RPC endpoint and return ``result``."""
    resp = httpx.post(
        f"{url}/jsonrpc",
        json={
            "jsonrpc": "2.0",
            "method": "call",
            "params": {"service": service, "method": method, "args": list(args)},
            "id": next(_rpc_ids),
        },
        timeout=30.0,
    )
    resp.raise_for_status()
    payload = resp.json()
    if payload.get("error"):
        err = payload["error"]
        data = err.get("data") or {}
        message = data.get("message") or err.get("message") or "Odoo error"
        raise OdooError(message)
    return payload.get("result")


def _normalize_url(url: str) -> str:
    """Validate an Odoo base URL; HTTPS is required except on localhost."""
    url = url.strip().rstrip("/")
    for suffix in ("/odoo", "/web"):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        raise ValueError(f"Adresse Odoo invalide : {url!r} (ex. https://monodoo.ch)")
    local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if parsed.scheme != "https" and not (parsed.scheme == "http" and local):
        raise ValueError("L'adresse Odoo doit commencer par https://")
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"


def _m2o_name(value: Any) -> str:
    """Display name of a many2one value (``[id, "name"]`` or ``False``)."""
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        return str(value[1])
    return ""


def _html_to_text(body: str) -> str:
    text = re.sub(r"<br\s*/?>|</p>|</div>|</li>", "\n", body or "", flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _parse_day(value: Any, default: date) -> date:
    if value in (None, ""):
        return default
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value).strip())


@ConnectorRegistry.register("odoo")
class OdooConnector(BaseConnector):
    """Read planning, attendances and Discuss messages from Odoo."""

    connector_id = "odoo"
    display_name = "Odoo"
    auth_type = "token"

    # Asked in order by ``jarvis connect odoo``; values go to :meth:`configure`.
    setup_prompts = (
        ("url", "Adresse de votre Odoo (ex. https://monentreprise.odoo.com)", False),
        ("db", "Nom de la base de données Odoo", False),
        ("login", "Identifiant Odoo (e-mail de connexion)", False),
        ("api_key", "Clé API Odoo (Préférences → Sécurité du compte)", True),
    )

    def __init__(
        self,
        *,
        credentials_path: str = _DEFAULT_CREDENTIALS_PATH,
        timezone_name: str = "",
        days_behind: int = 7,
        days_ahead: int = 14,
    ) -> None:
        self._credentials_path = Path(credentials_path)
        self._days_behind = days_behind
        self._days_ahead = days_ahead
        self._status = SyncStatus()
        self._uid: Optional[int] = None
        self._fields_cache: Dict[str, Dict[str, Any]] = {}
        self._tz_name = timezone_name or _DEFAULT_TIMEZONE
        try:
            self._tz = ZoneInfo(self._tz_name)
        except ZoneInfoNotFoundError:
            self._tz_name, self._tz = _DEFAULT_TIMEZONE, ZoneInfo(_DEFAULT_TIMEZONE)

    # ------------------------------------------------------------------
    # Credentials
    # ------------------------------------------------------------------

    def _load_credentials(self) -> Dict[str, str]:
        data = json.loads(self._credentials_path.read_text(encoding="utf-8"))
        return {k: data[k] for k in ("url", "db", "login", "api_key")}

    def configure(self, *, url: str, db: str, login: str, api_key: str) -> None:
        """Validate the credentials against Odoo, then store them (0600)."""
        url = _normalize_url(url)
        db, login, api_key = db.strip(), login.strip(), api_key.strip()
        if not (db and login and api_key):
            raise ValueError("Base de données, identifiant et clé API sont requis")
        uid = _odoo_rpc(url, "common", "authenticate", [db, login, api_key, {}])
        if not uid:
            raise OdooError("Connexion refusée par Odoo : identifiant ou clé API faux")
        from openjarvis.security.file_utils import secure_write_json

        secure_write_json(
            self._credentials_path,
            {"url": url, "db": db, "login": login, "api_key": api_key},
        )
        self._uid = int(uid)
        self._fields_cache.clear()

    def is_connected(self) -> bool:
        try:
            return all(self._load_credentials().values())
        except (OSError, KeyError, json.JSONDecodeError):
            return False

    def disconnect(self) -> None:
        if self._credentials_path.exists():
            self._credentials_path.unlink()
        self._uid = None
        self._fields_cache.clear()

    # ------------------------------------------------------------------
    # Low-level reads
    # ------------------------------------------------------------------

    def _execute(
        self,
        model: str,
        method: str,
        args: Sequence[Any],
        kwargs: Optional[Dict[str, Any]] = None,
    ) -> Any:
        creds = self._load_credentials()
        if self._uid is None:
            uid = _odoo_rpc(
                creds["url"],
                "common",
                "authenticate",
                [creds["db"], creds["login"], creds["api_key"], {}],
            )
            if not uid:
                raise OdooError("Connexion refusée par Odoo : identifiant ou clé API")
            self._uid = int(uid)
        return _odoo_rpc(
            creds["url"],
            "object",
            "execute_kw",
            [
                creds["db"],
                self._uid,
                creds["api_key"],
                model,
                method,
                list(args),
                kwargs or {},
            ],
        )

    def _fields(self, model: str) -> Dict[str, Any]:
        if model not in self._fields_cache:
            self._fields_cache[model] = self._execute(
                model, "fields_get", [], {"attributes": ["type"]}
            )
        return self._fields_cache[model]

    def _search_read(
        self,
        model: str,
        domain: List[Any],
        wanted: Sequence[str],
        *,
        order: str = "",
        limit: int = _MAX_RECORDS,
    ) -> List[Dict[str, Any]]:
        available = self._fields(model)
        fields = [f for f in wanted if f in available]
        kwargs: Dict[str, Any] = {"fields": fields, "limit": limit}
        if order:
            kwargs["order"] = order
        return self._execute(model, "search_read", [domain], kwargs) or []

    # ------------------------------------------------------------------
    # Time zone helpers
    # ------------------------------------------------------------------

    def _utc_bounds(self, start: date, end: date) -> tuple[str, str]:
        """UTC Odoo strings for local midnight of *start* and of *end* + 1."""

        def to_utc(day: date) -> str:
            local = datetime(day.year, day.month, day.day, tzinfo=self._tz)
            return local.astimezone(timezone.utc).strftime(_ODOO_DT_FORMAT)

        return to_utc(start), to_utc(end + timedelta(days=1))

    def _local(self, value: Any) -> Optional[datetime]:
        if not value:
            return None
        utc = datetime.strptime(str(value)[:19], _ODOO_DT_FORMAT)
        return utc.replace(tzinfo=timezone.utc).astimezone(self._tz)

    @staticmethod
    def _fmt(dt: Optional[datetime], with_date: bool = True) -> str:
        if dt is None:
            return "—"
        return dt.strftime("%d.%m.%Y %H:%M" if with_date else "%H:%M")

    # ------------------------------------------------------------------
    # Business reads (used by sync and by the agent tools)
    # ------------------------------------------------------------------

    def planning(
        self, start: date, end: date, employee: str = ""
    ) -> List[Dict[str, Any]]:
        """Planning slots overlapping [start, end] (local days), oldest first."""
        lo, hi = self._utc_bounds(start, end)
        domain: List[Any] = [["start_datetime", "<", hi], ["end_datetime", ">", lo]]
        if employee:
            domain.append(["resource_id.name", "ilike", employee])
        return self._search_read(
            "planning.slot", domain, _PLANNING_FIELDS, order="start_datetime asc"
        )

    def attendances(
        self, start: date, end: date, employee: str = ""
    ) -> List[Dict[str, Any]]:
        """Attendances whose check-in falls in [start, end] (local days)."""
        lo, hi = self._utc_bounds(start, end)
        domain: List[Any] = [["check_in", ">=", lo], ["check_in", "<", hi]]
        if employee:
            domain.append(["employee_id.name", "ilike", employee])
        return self._search_read(
            "hr.attendance", domain, _ATTENDANCE_FIELDS, order="check_in asc"
        )

    def channel_messages(
        self, since: datetime, channel: str = "", limit: int = 100
    ) -> List[Dict[str, Any]]:
        """User-written messages posted in Discuss channels since *since*."""
        since_utc = since.astimezone(timezone.utc).strftime(_ODOO_DT_FORMAT)
        for model in _CHANNEL_MODELS:
            try:
                domain: List[Any] = []
                if channel:
                    domain.append(["name", "ilike", channel])
                channels = self._execute(
                    model, "search_read", [domain], {"fields": ["name"], "limit": 200}
                )
            except OdooError:
                continue  # model does not exist on this Odoo version
            if not channels:
                return []
            names = {c["id"]: c.get("name", "") for c in channels}
            messages = self._search_read(
                "mail.message",
                [
                    ["model", "=", model],
                    ["res_id", "in", list(names)],
                    ["message_type", "=", "comment"],
                    ["date", ">=", since_utc],
                ],
                _MESSAGE_FIELDS,
                order="date asc",
                limit=limit,
            )
            for msg in messages:
                msg["channel_name"] = names.get(msg.get("res_id"), "")
            return messages
        return []

    # ------------------------------------------------------------------
    # Formatting (French, local time)
    # ------------------------------------------------------------------

    def format_slot(self, slot: Dict[str, Any]) -> str:
        start = self._local(slot.get("start_datetime"))
        end = self._local(slot.get("end_datetime"))
        who = _m2o_name(slot.get("resource_id")) or _m2o_name(slot.get("employee_id"))
        parts = [f"{self._fmt(start)}–{self._fmt(end, with_date=False)}"]
        parts.append(who or "SANS PERSONNE ASSIGNÉE")
        for key in ("partner_id", "project_id", "task_id", "role_id"):
            label = _m2o_name(slot.get(key))
            if label:
                parts.append(label)
        if slot.get("name"):
            parts.append(_html_to_text(str(slot["name"])))
        return " · ".join(parts)

    def format_attendance(self, att: Dict[str, Any]) -> str:
        check_in = self._local(att.get("check_in"))
        check_out = self._local(att.get("check_out"))
        who = _m2o_name(att.get("employee_id")) or "?"
        line = f"{who} · arrivée {self._fmt(check_in)}"
        if check_out:
            line += f" · départ {self._fmt(check_out, with_date=False)}"
            hours = att.get("worked_hours")
            if isinstance(hours, (int, float)):
                h, m = divmod(round(hours * 60), 60)
                line += f" · {h} h {m:02d}"
        else:
            line += " · PAS DE DÉPART POINTÉ"
        if "in_latitude" in att:
            has_gps = bool(att.get("in_latitude") or att.get("in_longitude"))
            line += " · GPS arrivée : " + ("oui" if has_gps else "non")
        return line

    def format_message(self, msg: Dict[str, Any]) -> str:
        when = self._fmt(self._local(msg.get("date")))
        author = _m2o_name(msg.get("author_id")) or "?"
        channel = msg.get("channel_name") or msg.get("record_name") or ""
        text = _html_to_text(str(msg.get("body") or ""))
        return f"[{when}] {channel} — {author} : {text}"

    # ------------------------------------------------------------------
    # BaseConnector
    # ------------------------------------------------------------------

    def sync(
        self, *, since: Optional[datetime] = None, cursor: Optional[str] = None
    ) -> Iterator[Document]:
        """Yield one document per planning day, attendance and message."""
        self._status.state = "syncing"
        today = datetime.now(self._tz).date()
        start = today - timedelta(days=self._days_behind)
        end = today + timedelta(days=self._days_ahead)
        try:
            by_day: Dict[date, List[str]] = {}
            for slot in self.planning(start, end):
                local = self._local(slot.get("start_datetime"))
                if local is not None:
                    by_day.setdefault(local.date(), []).append(self.format_slot(slot))
            for day, lines in sorted(by_day.items()):
                yield Document(
                    doc_id=f"odoo:planning-{day.isoformat()}",
                    source="odoo",
                    doc_type="planning",
                    title=f"Planning du {day.strftime('%d.%m.%Y')}",
                    content="\n".join(lines),
                    timestamp=datetime(day.year, day.month, day.day, tzinfo=self._tz),
                    metadata={"day": day.isoformat(), "slots": len(lines)},
                )

            for att in self.attendances(start, today):
                yield Document(
                    doc_id=f"odoo:attendance-{att['id']}",
                    source="odoo",
                    doc_type="attendance",
                    title=f"Pointage {_m2o_name(att.get('employee_id'))}",
                    content=self.format_attendance(att),
                    author=_m2o_name(att.get("employee_id")),
                    timestamp=self._local(att.get("check_in")) or datetime.now(),
                    metadata={"employee": _m2o_name(att.get("employee_id"))},
                )

            msg_since = since or datetime.now(self._tz) - timedelta(
                days=self._days_behind
            )
            for msg in self.channel_messages(msg_since, limit=_MAX_RECORDS):
                yield Document(
                    doc_id=f"odoo:message-{msg['id']}",
                    source="odoo",
                    doc_type="message",
                    title=f"Message Odoo — {msg.get('channel_name', '')}",
                    content=self.format_message(msg),
                    author=_m2o_name(msg.get("author_id")),
                    timestamp=self._local(msg.get("date")) or datetime.now(),
                    channel=msg.get("channel_name") or None,
                    thread_id=f"odoo-channel-{msg.get('res_id')}",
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

    def mcp_tools(self) -> List[ToolSpec]:
        day_props = {
            "start_date": {
                "type": "string",
                "description": "Premier jour, format AAAA-MM-JJ (défaut : aujourd'hui)",
            },
            "end_date": {
                "type": "string",
                "description": "Dernier jour inclus, AAAA-MM-JJ (défaut : start_date)",
            },
            "employee": {
                "type": "string",
                "description": "Filtrer sur une partie du nom de la personne",
            },
        }
        return [
            ToolSpec(
                name="odoo_planning",
                description=(
                    "Lire le planning des interventions dans Odoo (module "
                    "Planification) : qui intervient chez quel client, à quelle "
                    "heure. Signale les créneaux sans personne assignée. "
                    "Lecture seule."
                ),
                parameters={"type": "object", "properties": day_props},
                category="knowledge",
            ),
            ToolSpec(
                name="odoo_attendance",
                description=(
                    "Lire les pointages (arrivée/départ, heures, GPS) des "
                    "employés dans Odoo. Signale les départs non pointés. "
                    "Lecture seule."
                ),
                parameters={"type": "object", "properties": day_props},
                category="knowledge",
            ),
            ToolSpec(
                name="odoo_messages",
                description=(
                    "Lire les messages récents des canaux de discussion Odoo "
                    "(messagerie interne avec les employés). Lecture seule."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "channel": {
                            "type": "string",
                            "description": "Partie du nom du canal (ex. un prénom)",
                        },
                        "hours_back": {
                            "type": "integer",
                            "description": "Remonter combien d'heures (défaut : 24)",
                            "default": 24,
                        },
                    },
                },
                category="knowledge",
            ),
        ]


__all__ = ["OdooConnector", "OdooError"]
