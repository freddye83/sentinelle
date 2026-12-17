"""Sources de tentatives : Home Assistant, Jellyfin (API) et fichiers journaux."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
import ipaddress
import logging
import os
import re
from typing import TYPE_CHECKING, Any


from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .const import (
    CONF_ALLOWED_SENDERS,
    CONF_API_KEY,
    CONF_PORT,
    CONF_PATH,
    CONF_REGEX,
    CONF_SCAN_INTERVAL,
    CONF_SOURCE_ID,
    CONF_SOURCE_NAME,
    CONF_SOURCE_TYPE,
    CONF_URL,
    CONF_VERIFY_SSL,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SYSLOG_PORT,
    REASON_2FA,
    REASON_ADMIN,
    REASON_BANNED,
    SOURCE_HOMEASSISTANT,
    SOURCE_JELLYFIN,
    SOURCE_LOGFILE,
    SOURCE_SYSLOG,
    SOURCE_VAULTWARDEN,
)

if TYPE_CHECKING:
    from .manager import SentinelleManager

_LOGGER = logging.getLogger(__name__)

_IP_TOKEN = re.compile(r"[0-9A-Fa-f:.]{3,}")
_LOG_TS = re.compile(r"(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})")
MAX_READ = 2 * 1024 * 1024  # 2 Mo lus au maximum par passage


def find_ip(text: str) -> str | None:
    """Trouve la première adresse IP valide dans un texte."""
    for token in _IP_TOKEN.findall(text or ""):
        token = token.strip(".:")
        # Retire un éventuel port (1.2.3.4:5678)
        if token.count(".") == 3 and token.count(":") == 1:
            token = token.split(":")[0]
        try:
            return str(ipaddress.ip_address(token))
        except ValueError:
            continue
    return None


class Source:
    """Source générique."""

    def __init__(
        self, hass: HomeAssistant, manager: SentinelleManager, conf: dict[str, Any]
    ) -> None:
        self.hass = hass
        self.manager = manager
        self.conf = conf
        self.id: str = conf[CONF_SOURCE_ID]
        self.name: str = conf.get(CONF_SOURCE_NAME) or conf[CONF_SOURCE_TYPE]
        self._unsubs: list[CALLBACK_TYPE] = []

    @property
    def state(self) -> dict[str, Any]:
        return self.manager.source_state.setdefault(self.id, {})

    async def async_start(self) -> None:
        """Démarre l'écoute."""

    def _start_polling(self, func: Callable[[], Any]) -> None:
        interval = timedelta(
            seconds=int(self.conf.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))
        )

        async def _tick(_now: datetime) -> None:
            try:
                await func()
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Erreur dans la source %s", self.name)

        self._unsubs.append(async_track_time_interval(self.hass, _tick, interval))
        self.hass.async_create_background_task(_tick(dt_util.utcnow()), f"sentinelle {self.id}")

    @callback
    def async_stop(self) -> None:
        while self._unsubs:
            self._unsubs.pop()()


# --------------------------------------------------------------------------- HA
class HomeAssistantSource(Source):
    """Échecs de connexion et bannissements de Home Assistant lui-même."""

    async def async_start(self) -> None:
        from homeassistant.components import persistent_notification as pn

        self._unsubs.append(pn.async_register_callback(self.hass, self._on_notification))
        self._start_polling(self._sync_bans)

    @callback
    def _on_notification(self, update_type: Any, notifications: dict[str, Any]) -> None:
        if str(update_type) not in ("added", "updated"):
            return
        for notif_id, notif in notifications.items():
            if notif_id not in ("http-login", "ip-ban"):
                continue
            message = notif.get("message", "")
            # « ... from host (1.2.3.4). » : l'IP est entre parenthèses
            inside = re.search(r"\(([^)]+)\)", message)
            ip = find_ip(inside.group(1)) if inside else None
            ip = ip or find_ip(message)
            if not ip:
                continue
            reason = REASON_BANNED if notif_id == "ip-ban" else "failed"
            self.hass.async_create_task(
                self.manager.async_record(
                    ip, self.name, reason, source_id=self.id, track_ban=False
                )
            )
            if notif_id == "ip-ban":
                self.hass.async_create_task(self._sync_bans())

    async def _sync_bans(self) -> None:
        path = self.hass.config.path("ip_bans.yaml")

        def _read() -> dict[str, str] | None:
            if not os.path.exists(path):
                return {}
            from homeassistant.util.yaml import load_yaml

            data = load_yaml(path) or {}
            return {
                str(ip): str((v or {}).get("banned_at") or "")
                for ip, v in data.items()
            }

        try:
            bans = await self.hass.async_add_executor_job(_read)
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Lecture de ip_bans.yaml impossible : %s", err)
            return
        if bans is not None:
            self.manager.async_set_banned(bans)


# --------------------------------------------------------------------- Jellyfin
class JellyfinSource(Source):
    """Lit le journal serveur de Jellyfin par son API (sans partage réseau).

    Jellyfin n'inscrit pas les mauvais mots de passe dans son journal
    d'activité : seule la ligne « Authentication request for … has been
    denied (IP: …) » de son fichier journal les signale. L'API
    /System/Logs permet de lire ce fichier à distance.
    """

    async def async_start(self) -> None:
        self._start_polling(self._poll)

    async def _poll(self) -> None:
        api = JellyfinApi(self.hass, self.conf[CONF_URL], self.conf[CONF_API_KEY], self.conf.get(CONF_VERIFY_SSL, True))
        files = await api.async_log_files()
        if not files:
            return
        newest = files[0]
        name, offset = self.state.get("log_name"), self.state.get("offset")
        if name is None or offset is None:
            # Premier passage : on ne rejoue pas l'historique existant
            self.state.update(log_name=newest["Name"], offset=int(newest.get("Size") or 0))
            self.manager.async_schedule_save()
            return

        lines: list[str] = []
        names = [f["Name"] for f in files]
        if name != newest["Name"]:
            # Changement de fichier (nouveau jour) : on termine l'ancien
            if name in names:
                old, _ = await self._read(api, name, offset)
                lines += old
            name, offset = newest["Name"], 0
        new_lines, offset = await self._read(api, name, offset)
        lines += new_lines
        self.state.update(log_name=name, offset=offset)
        self.manager.async_schedule_save()

        for line in lines:
            match = JELLYFIN_DENIED.search(line)
            if not match or not (ip := find_ip(match.group("ip"))):
                continue
            await self.manager.async_record(ip, self.name, "failed", when=parse_log_time(line), source_id=self.id)

    @staticmethod
    async def _read(api: JellyfinApi, name: str, offset: int) -> tuple[list[str], int]:
        data = await api.async_log_content(name)
        if len(data) < offset:
            offset = 0  # fichier recréé
        chunk = data[offset:]
        end = chunk.rfind(b"\n") + 1
        return chunk[:end].decode("utf-8", "replace").splitlines(), offset + end


class JellyfinApi:
    """Accès minimal à l'API d'administration de Jellyfin."""

    def __init__(self, hass: HomeAssistant, url: str, api_key: str, verify_ssl: bool = True) -> None:
        self._session = async_get_clientsession(hass, verify_ssl=verify_ssl)
        self._url = url.rstrip("/")
        self._headers = {
            "Authorization": f'MediaBrowser Token="{api_key}"',
            "X-Emby-Token": api_key,
        }

    async def async_log_files(self) -> list[dict[str, Any]]:
        """Fichiers journaux du serveur, le plus récent d'abord."""
        async with asyncio.timeout(15):
            resp = await self._session.get(f"{self._url}/System/Logs", headers=self._headers)
            resp.raise_for_status()
            files = await resp.json()
        files = [f for f in files if str(f.get("Name", "")).lower().startswith("log_")] or files
        return sorted(files, key=lambda f: f.get("DateModified") or "", reverse=True)

    async def async_log_content(self, name: str) -> bytes:
        async with asyncio.timeout(60):
            resp = await self._session.get(
                f"{self._url}/System/Logs/Log", params={"name": name}, headers=self._headers
            )
            resp.raise_for_status()
            return await resp.read()


JELLYFIN_DENIED = re.compile(r"Authentication request (?:for .*? )?has been denied.*?\(IP: (?P<ip>[^)]+)\)")


def parse_log_time(line: str) -> datetime | None:
    """Date en tête de ligne, interprétée dans le fuseau de HA si besoin."""
    if not (ts := _LOG_TS.search(line)):
        return None
    parsed = dt_util.parse_datetime(ts.group(1).replace(" ", "T"))
    if parsed and parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt_util.get_default_time_zone())
    return parsed


# ------------------------------------------------------------------ Journaux
VAULTWARDEN_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"Invalid admin token", re.I), REASON_ADMIN),
    (re.compile(r"TOTP|two.?factor|2FA|email code|Duo|Yubi|WebAuthn", re.I), REASON_2FA),
    (re.compile(r"Username or password is incorrect", re.I), "failed"),
    (re.compile(r"\[ERROR\].*IP: ", re.I), "failed"),
]
JELLYFIN_LOG_REGEX = r"Authentication request for .* has been denied \(IP: (?P<ip>[^)]+)\)"


class LogFileSource(Source):
    """Suit un fichier journal (Vaultwarden ou n'importe quel service)."""

    def __init__(self, hass, manager, conf) -> None:
        super().__init__(hass, manager, conf)
        if conf[CONF_SOURCE_TYPE] == SOURCE_VAULTWARDEN:
            self.rules = VAULTWARDEN_RULES
        else:
            self.rules = [(re.compile(conf[CONF_REGEX]), "failed")]

    async def async_start(self) -> None:
        self._start_polling(self._poll)

    def _read_new_lines(self) -> list[str]:
        path = self.conf[CONF_PATH]
        try:
            st = os.stat(path)
        except OSError as err:
            if not self.state.get("missing"):
                _LOGGER.warning("Journal introuvable pour %s : %s", self.name, err)
                self.state["missing"] = True
            return []
        self.state.pop("missing", None)
        offset = self.state.get("offset")
        if offset is None:
            # Premier passage : on part de la fin du fichier
            self.state.update(offset=st.st_size, inode=st.st_ino)
            return []
        if st.st_ino != self.state.get("inode") or st.st_size < offset:
            offset = 0  # fichier tourné ou tronqué
        if st.st_size - offset > MAX_READ:
            offset = st.st_size - MAX_READ
        with open(path, "rb") as fh:
            fh.seek(offset)
            chunk = fh.read()
        # Ne garde que les lignes complètes
        end = chunk.rfind(b"\n") + 1
        self.state.update(offset=offset + end, inode=st.st_ino)
        return chunk[:end].decode("utf-8", "replace").splitlines()

    async def _poll(self) -> None:
        lines = await self.hass.async_add_executor_job(self._read_new_lines)
        self.manager.async_schedule_save()
        for line in lines:
            reason = None
            ip = None
            for pattern, rule_reason in self.rules:
                match = pattern.search(line)
                if not match:
                    continue
                reason = rule_reason
                if named := match.groupdict().get("ip"):
                    ip = find_ip(named)
                elif "IP:" in line:
                    ip = find_ip(line.rsplit("IP:", 1)[1])
                else:
                    ip = find_ip(line[match.start() :])
                break
            if not reason or not ip:
                continue
            await self.manager.async_record(
                ip, self.name, reason, when=parse_log_time(line), source_id=self.id
            )



# ------------------------------------------------------------------ Syslog
# Messages du Centre des journaux de Synology DSM (connexion et blocage auto)
# DSM 6/7.0 : « failed to log in via [DSM] »
# DSM 7.2   : « failed to sign in to [DSM] via [password] »
DSM_FAILED = re.compile(
    r"User \[[^\]]*\] from \[(?P<ip>[^\]]+)\] failed to "
    r"(?:log in via \[(?P<via>[^\]]+)\]|sign in to \[(?P<svc>[^\]]+)\](?: via \[(?P<method>[^\]]+)\])?)"
)
DSM_BLOCKED = re.compile(r"Host \[(?P<ip>[^\]]+)\] (?:was|has been) blocked(?: via \[(?P<via>[^\]]+)\])?")


def parse_dsm_message(text: str) -> tuple[str, str, str] | None:
    """Renvoie (ip, service DSM visé, motif) pour une ligne DSM utile, sinon None."""
    if m := DSM_FAILED.search(text):
        return m.group("ip"), m.group("via") or m.group("svc") or "DSM", "failed"
    if m := DSM_BLOCKED.search(text):
        return m.group("ip"), m.group("via") or "DSM", REASON_BANNED
    return None


class _SyslogProtocol(asyncio.DatagramProtocol):
    def __init__(self, source: SyslogSource) -> None:
        self.source = source

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.source.handle_datagram(data, addr[0])


class SyslogSource(Source):
    """Reçoit les journaux envoyés en syslog (UDP), par exemple par Synology DSM."""

    _transport: asyncio.DatagramTransport | None = None

    async def async_start(self) -> None:
        from .manager import parse_networks

        self.allowed = parse_networks(self.conf.get(CONF_ALLOWED_SENDERS))
        port = int(self.conf.get(CONF_PORT, DEFAULT_SYSLOG_PORT))
        self._transport, _ = await self.hass.loop.create_datagram_endpoint(
            lambda: _SyslogProtocol(self), local_addr=("0.0.0.0", port)
        )
        self._unsubs.append(self._close)

    @callback
    def _close(self) -> None:
        if self._transport:
            self._transport.close()
            self._transport = None

    @callback
    def handle_datagram(self, data: bytes, sender: str) -> None:
        # Diagnostic : dernier message reçu, visible dans les attributs
        self.state["received"] = self.state.get("received", 0) + 1
        self.state["last_received"] = dt_util.utcnow().isoformat()
        self.state["last_sender"] = sender
        self.state["last_message"] = data[:300].decode("utf-8", "replace")
        if self.allowed:
            try:
                addr = ipaddress.ip_address(sender)
            except ValueError:
                return
            if not any(addr in net for net in self.allowed):
                self.state["rejected_sender"] = sender
                return
        for line in data.decode("utf-8", "replace").splitlines():
            if not (found := parse_dsm_message(line)):
                continue
            ip, via, reason = found
            if not (ip := find_ip(ip)):
                continue
            service = self.name if via.upper() == "DSM" else f"{self.name} · {via}"
            self.hass.async_create_task(
                self.manager.async_record(ip, service, reason, host=via, source_id=self.id)
            )


SOURCE_CLASSES: dict[str, type[Source]] = {
    SOURCE_HOMEASSISTANT: HomeAssistantSource,
    SOURCE_JELLYFIN: JellyfinSource,
    SOURCE_VAULTWARDEN: LogFileSource,
    SOURCE_LOGFILE: LogFileSource,
    SOURCE_SYSLOG: SyslogSource,
}


def build_source(hass: HomeAssistant, manager: SentinelleManager, conf: dict[str, Any]) -> Source:
    return SOURCE_CLASSES[conf[CONF_SOURCE_TYPE]](hass, manager, conf)
