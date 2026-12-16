"""Sentinelle : surveillance des tentatives d'intrusion pour Home Assistant."""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
from pathlib import Path
from typing import Any

try:
    import probatio as vol
except ImportError:  # Home Assistant antérieur à 2027.1
    import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.components.frontend import add_extra_js_url
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.typing import ConfigType

from .const import (
    CARD_FILENAME,
    CONF_SOURCES,
    DOMAIN,
    FRONTEND_URL,
    PLATFORMS,
    SERVICE_RECORD_ATTEMPT,
    SERVICE_RESET_HISTORY,
    SIGNAL_UPDATED,
    VERSION,
)
from .manager import SentinelleManager
from .sources import Source, build_source

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


@dataclass
class SentinelleData:
    manager: SentinelleManager
    sources: list[Source] = field(default_factory=list)


type SentinelleConfigEntry = ConfigEntry[SentinelleData]


def _get_manager(hass: HomeAssistant) -> SentinelleManager | None:
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            return entry.runtime_data.manager
    return None


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Enregistre la carte Lovelace, l'API websocket et les services."""
    await _async_register_frontend(hass)
    websocket_api.async_register_command(hass, ws_subscribe)

    async def _reset(call: ServiceCall) -> None:
        if manager := _get_manager(hass):
            await manager.async_reset()

    async def _record(call: ServiceCall) -> None:
        if manager := _get_manager(hass):
            await manager.async_record(
                call.data["ip"],
                call.data.get("service", "Manuel"),
                call.data.get("reason", "failed"),
                host=call.data.get("host"),
            )

    hass.services.async_register(DOMAIN, SERVICE_RESET_HISTORY, _reset)
    hass.services.async_register(
        DOMAIN,
        SERVICE_RECORD_ATTEMPT,
        _record,
        schema=vol.Schema(
            {
                vol.Required("ip"): cv.string,
                vol.Optional("service", default="Manuel"): cv.string,
                vol.Optional("reason", default="failed"): vol.In(
                    ["failed", "banned", "2fa", "admin"]
                ),
                vol.Optional("host"): cv.string,
            }
        ),
    )
    return True


async def _async_register_frontend(hass: HomeAssistant) -> None:
    path = Path(__file__).parent / "frontend"
    try:
        from homeassistant.components.http import StaticPathConfig

        await hass.http.async_register_static_paths(
            [StaticPathConfig(FRONTEND_URL, str(path), True)]
        )
    except (ImportError, AttributeError):  # très anciennes versions
        hass.http.register_static_path(FRONTEND_URL, str(path), True)
    add_extra_js_url(hass, f"{FRONTEND_URL}/{CARD_FILENAME}?v={VERSION}")


async def async_setup_entry(hass: HomeAssistant, entry: SentinelleConfigEntry) -> bool:
    manager = SentinelleManager(hass, dict(entry.options))
    await manager.async_load()
    data = SentinelleData(manager)
    entry.runtime_data = data

    for conf in entry.options.get(CONF_SOURCES, []):
        try:
            source = build_source(hass, manager, conf)
            await source.async_start()
            data.sources.append(source)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Impossible de démarrer la source %s", conf)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    hass.loop.call_soon(async_dispatcher_send, hass, SIGNAL_UPDATED)
    return True


async def _async_reload(hass: HomeAssistant, entry: SentinelleConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: SentinelleConfigEntry) -> bool:
    for source in entry.runtime_data.sources:
        source.async_stop()
    await entry.runtime_data.manager.async_save_now()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/subscribe"})
@callback
def ws_subscribe(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Envoie l'historique à la carte, puis à chaque changement."""
    msg_id = msg["id"]

    @callback
    def _send() -> None:
        manager = _get_manager(hass)
        payload = manager.snapshot() if manager else {"error": "not_configured"}
        connection.send_message(websocket_api.event_message(msg_id, payload))

    connection.subscriptions[msg_id] = async_dispatcher_connect(
        hass, SIGNAL_UPDATED, _send
    )
    connection.send_result(msg_id)
    _send()
