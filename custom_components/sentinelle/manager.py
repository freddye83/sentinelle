"""Cœur de Sentinelle : classement, géolocalisation, historique et alertes."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import ipaddress
import logging
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CONF_HISTORY_SIZE,
    CONF_IGNORED_IPS,
    CONF_LOCAL_NETWORKS,
    CONF_NOTIFY_ENTITIES,
    CONF_NOTIFY_SERVICE,
    CONF_NOTIFY_THROTTLE,
    CONF_VPN_NETWORKS,
    DEFAULT_HISTORY_SIZE,
    DEFAULT_LOCAL_NETWORKS,
    DEFAULT_NOTIFY_THROTTLE,
    EVENT_ATTEMPT,
    GEOLOC_CACHE_DAYS,
    GEOLOC_URL,
    ORIGIN_EXTERNAL,
    ORIGIN_LOCAL,
    ORIGIN_VPN,
    REASON_2FA,
    REASON_ADMIN,
    REASON_BANNED,
    SIGNAL_UPDATED,
    STORAGE_KEY,
    STORAGE_VERSION,
)

_LOGGER = logging.getLogger(__name__)

REASON_LABELS = {
    "failed": "Échec de connexion",
    REASON_BANNED: "IP bannie",
    REASON_2FA: "Code de double authentification refusé",
    REASON_ADMIN: "Jeton admin refusé",
}
ORIGIN_LABELS = {ORIGIN_LOCAL: "Réseau local", ORIGIN_VPN: "VPN"}


def parse_networks(values: list[str] | str | None) -> list[ipaddress._BaseNetwork]:
    """Transforme une liste (ou un texte séparé par virgules) en réseaux."""
    if not values:
        return []
    if isinstance(values, str):
        values = [v for v in values.replace("\n", ",").split(",")]
    networks = []
    for value in values:
        value = value.strip()
        if not value:
            continue
        try:
            networks.append(ipaddress.ip_network(value, strict=False))
        except ValueError:
            _LOGGER.warning("Plage réseau ignorée car invalide : %s", value)
    return networks


class SentinelleManager:
    """Reçoit les tentatives des sources et tient l'historique."""

    def __init__(self, hass: HomeAssistant, options: dict[str, Any]) -> None:
        self.hass = hass
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, STORAGE_KEY
        )
        self.attempts: list[dict[str, Any]] = []
        self.ha_bans: dict[str, str] = {}
        self.other_bans: dict[str, str] = {}
        self._geo_cache: dict[str, dict[str, Any]] = {}
        self._last_notified: dict[str, datetime] = {}
        self._lock = asyncio.Lock()
        self.alerts_enabled = True
        self.source_state: dict[str, Any] = {}
        self.apply_options(options)

    # ------------------------------------------------------------------ options
    def apply_options(self, options: dict[str, Any]) -> None:
        """(Re)lit les réglages de l'utilisateur."""
        self.options = options
        self.local_networks = parse_networks(
            options.get(CONF_LOCAL_NETWORKS, DEFAULT_LOCAL_NETWORKS)
        )
        self.vpn_networks = parse_networks(options.get(CONF_VPN_NETWORKS))
        self.ignored = parse_networks(options.get(CONF_IGNORED_IPS))
        self.history_size = int(options.get(CONF_HISTORY_SIZE, DEFAULT_HISTORY_SIZE))
        self.throttle = timedelta(
            minutes=int(options.get(CONF_NOTIFY_THROTTLE, DEFAULT_NOTIFY_THROTTLE))
        )

    # ------------------------------------------------------------------ stockage
    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        self.attempts = data.get("attempts", [])
        self.ha_bans = data.get("banned", {})
        self.other_bans = data.get("other_bans", {})
        self._geo_cache = data.get("geo_cache", {})
        self.alerts_enabled = data.get("alerts_enabled", True)
        self.source_state = data.get("source_state", {})
        self._purge_geo_cache()

    def _data_to_save(self) -> dict[str, Any]:
        return {
            "attempts": self.attempts,
            "banned": self.ha_bans,
            "other_bans": self.other_bans,
            "geo_cache": self._geo_cache,
            "alerts_enabled": self.alerts_enabled,
            "source_state": self.source_state,
        }

    @callback
    def async_schedule_save(self) -> None:
        self._store.async_delay_save(self._data_to_save, 10)

    async def async_save_now(self) -> None:
        await self._store.async_save(self._data_to_save())

    def _purge_geo_cache(self) -> None:
        limit = dt_util.utcnow() - timedelta(days=GEOLOC_CACHE_DAYS)
        self._geo_cache = {
            ip: geo
            for ip, geo in self._geo_cache.items()
            if (ts := dt_util.parse_datetime(geo.get("cached_at", ""))) and ts > limit
        }

    # ------------------------------------------------------------------ logique
    def classify(self, ip: str) -> str | None:
        """Renvoie l'origine d'une adresse, ou None si elle est ignorée."""
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return None
        if any(addr in net for net in self.ignored):
            return None
        if any(addr in net for net in self.vpn_networks):
            return ORIGIN_VPN
        if any(addr in net for net in self.local_networks):
            return ORIGIN_LOCAL
        if addr.is_private or addr.is_loopback or addr.is_link_local:
            return ORIGIN_LOCAL
        return ORIGIN_EXTERNAL

    async def _async_geolocate(self, ip: str) -> dict[str, Any]:
        if ip in self._geo_cache:
            return self._geo_cache[ip]
        session = async_get_clientsession(self.hass)
        geo: dict[str, Any] = {}
        try:
            async with asyncio.timeout(10):
                resp = await session.get(GEOLOC_URL.format(ip=ip))
                data = await resp.json(content_type=None)
            if data.get("success", True):
                geo = {
                    "country": data.get("country"),
                    "country_code": data.get("country_code"),
                    "city": data.get("city"),
                    "region": data.get("region"),
                    "latitude": data.get("latitude"),
                    "longitude": data.get("longitude"),
                    "isp": (data.get("connection") or {}).get("isp")
                    or (data.get("connection") or {}).get("org"),
                    "flag": (data.get("flag") or {}).get("emoji"),
                    "cached_at": dt_util.utcnow().isoformat(),
                }
                self._geo_cache[ip] = geo
            else:
                _LOGGER.debug("Géolocalisation refusée pour %s : %s", ip, data)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            _LOGGER.warning("Géolocalisation impossible pour %s : %s", ip, err)
        return geo

    async def async_record(
        self,
        ip: str,
        service: str,
        reason: str = "failed",
        host: str | None = None,
        when: datetime | None = None,
        source_id: str | None = None,
        track_ban: bool = True,
    ) -> dict[str, Any] | None:
        """Enregistre une tentative. Point d'entrée commun à toutes les sources."""
        ip = ip.strip().strip("[]")
        origin = self.classify(ip)
        if origin is None:
            return None
        when = when or dt_util.utcnow()

        async with self._lock:
            geo = await self._async_geolocate(ip) if origin == ORIGIN_EXTERNAL else {}
            attempt = {
                "time": dt_util.as_utc(when).isoformat(),
                "ip": ip,
                "service": service,
                "reason": reason,
                "origin": origin,
                "host": host,
                "source": source_id,
                **{k: v for k, v in geo.items() if k != "cached_at"},
            }
            self.attempts.insert(0, attempt)
            del self.attempts[self.history_size :]
            if reason == REASON_BANNED and track_ban:
                self.other_bans[ip] = attempt["time"]

        self.async_schedule_save()
        self.hass.bus.async_fire(EVENT_ATTEMPT, attempt)
        async_dispatcher_send(self.hass, SIGNAL_UPDATED)
        if origin == ORIGIN_EXTERNAL:
            await self._async_notify(attempt)
        return attempt

    @property
    def banned(self) -> dict[str, str]:
        """IP bannies par HA (ip_bans.yaml) et bloquées par d'autres sources."""
        return {**self.other_bans, **self.ha_bans}

    @callback
    def async_set_banned(self, bans: dict[str, str]) -> None:
        """Synchronise la liste des IP bannies par HA (ip_bans.yaml)."""
        if bans != self.ha_bans:
            self.ha_bans = bans
            self.async_schedule_save()
            async_dispatcher_send(self.hass, SIGNAL_UPDATED)

    async def async_reset(self) -> None:
        """Vide l'historique affiché (ne lève pas les bannissements de HA)."""
        self.attempts = []
        self.other_bans = {}
        self._last_notified = {}
        await self.async_save_now()
        async_dispatcher_send(self.hass, SIGNAL_UPDATED)

    async def async_set_alerts(self, enabled: bool) -> None:
        self.alerts_enabled = enabled
        self.async_schedule_save()
        async_dispatcher_send(self.hass, SIGNAL_UPDATED)

    # ------------------------------------------------------------------ alertes
    async def _async_notify(self, attempt: dict[str, Any]) -> None:
        if not self.alerts_enabled:
            return
        entities = self.options.get(CONF_NOTIFY_ENTITIES) or []
        service = (self.options.get(CONF_NOTIFY_SERVICE) or "").strip()
        if not entities and not service:
            return

        banned = attempt["reason"] == REASON_BANNED
        key = f"{attempt['ip']}|{attempt['service']}"
        now = dt_util.utcnow()
        if not banned:
            last = self._last_notified.get(key)
            if last and now - last < self.throttle:
                return
            self._last_notified[key] = now

        title = "🚫 IP bannie" if banned else "⚠️ Tentative de connexion"
        place = ", ".join(
            p for p in (attempt.get("city"), attempt.get("country")) if p
        ) or "origine inconnue"
        lines = [
            f"{attempt.get('flag') or '🌐'} {attempt['service']} : "
            f"{REASON_LABELS.get(attempt['reason'], attempt['reason'])}",
            f"IP : {attempt['ip']} ({place})",
        ]
        if attempt.get("isp"):
            lines.append(f"Fournisseur : {attempt['isp']}")
        message = "\n".join(lines)

        try:
            if entities:
                await self.hass.services.async_call(
                    "notify",
                    "send_message",
                    {"entity_id": entities, "title": title, "message": message},
                    blocking=False,
                )
            if service:
                domain, _, name = service.partition(".")
                if not name:
                    domain, name = "notify", domain
                await self.hass.services.async_call(
                    domain, name, {"title": title, "message": message}, blocking=False
                )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Envoi de l'alerte impossible : %s", err)

    # ------------------------------------------------------------------ vues
    def stats(self) -> dict[str, int]:
        now = dt_util.utcnow()
        d1, d7 = now - timedelta(days=1), now - timedelta(days=7)
        ext_24 = ext_7 = loc_7 = 0
        countries: set[str] = set()
        for a in self.attempts:
            ts = dt_util.parse_datetime(a["time"])
            if a["origin"] == ORIGIN_EXTERNAL:
                if a.get("country_code"):
                    countries.add(a["country_code"])
                if ts and ts > d7:
                    ext_7 += 1
                    if ts > d1:
                        ext_24 += 1
            elif ts and ts > d7:
                loc_7 += 1
        return {
            "external_24h": ext_24,
            "external_7d": ext_7,
            "countries": len(countries),
            "banned": len(self.banned),
            "local_7d": loc_7,
        }

    def snapshot(self) -> dict[str, Any]:
        """Données envoyées à la carte Lovelace."""
        return {
            "attempts": self.attempts,
            "banned": self.banned,
            "stats": self.stats(),
            "alerts_enabled": self.alerts_enabled,
            "sources": self.source_state,
            "home": {
                "latitude": self.hass.config.latitude,
                "longitude": self.hass.config.longitude,
            },
        }
