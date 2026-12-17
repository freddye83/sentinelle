"""Assistant de configuration de Sentinelle (interface graphique, sans YAML)."""

from __future__ import annotations

import os
import re
import socket
from typing import Any
import uuid

try:
    import probatio as vol
except ImportError:  # Home Assistant antérieur à 2027.1
    import voluptuous as vol

import aiohttp

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_ALLOWED_SENDERS,
    CONF_API_KEY,
    CONF_HISTORY_SIZE,
    CONF_IGNORED_IPS,
    CONF_LOCAL_NETWORKS,
    CONF_NOTIFY_ENTITIES,
    CONF_NOTIFY_SERVICE,
    CONF_NOTIFY_THROTTLE,
    CONF_PATH,
    CONF_PORT,
    CONF_REGEX,
    CONF_SCAN_INTERVAL,
    CONF_SOURCE_ID,
    CONF_SOURCE_NAME,
    CONF_SOURCE_TYPE,
    CONF_SOURCES,
    CONF_URL,
    CONF_VERIFY_SSL,
    CONF_VPN_NETWORKS,
    DEFAULT_HISTORY_SIZE,
    DEFAULT_LOCAL_NETWORKS,
    DEFAULT_NOTIFY_THROTTLE,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SYSLOG_PORT,
    DOMAIN,
    SOURCE_HOMEASSISTANT,
    SOURCE_JELLYFIN,
    SOURCE_LOGFILE,
    SOURCE_SYSLOG,
    SOURCE_VAULTWARDEN,
)
from .manager import parse_networks
from .sources import JELLYFIN_LOG_REGEX, JellyfinApi

CONF_WATCH_HA = "watch_homeassistant"

_LIST = TextSelector(TextSelectorConfig(multiple=True))
_PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
_URL = TextSelector(TextSelectorConfig(type=TextSelectorType.URL))
_TEXT = TextSelector()
_INTERVAL = NumberSelector(
    NumberSelectorConfig(min=10, max=3600, step=5, unit_of_measurement="s", mode=NumberSelectorMode.BOX)
)


def _general_schema(defaults: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Optional(
                CONF_LOCAL_NETWORKS,
                default=defaults.get(CONF_LOCAL_NETWORKS, DEFAULT_LOCAL_NETWORKS),
            ): _LIST,
            vol.Optional(
                CONF_VPN_NETWORKS, default=defaults.get(CONF_VPN_NETWORKS, [])
            ): _LIST,
            vol.Optional(
                CONF_IGNORED_IPS, default=defaults.get(CONF_IGNORED_IPS, [])
            ): _LIST,
            vol.Optional(
                CONF_NOTIFY_ENTITIES, default=defaults.get(CONF_NOTIFY_ENTITIES, [])
            ): EntitySelector(EntitySelectorConfig(domain="notify", multiple=True)),
            vol.Optional(
                CONF_NOTIFY_SERVICE,
                description={"suggested_value": defaults.get(CONF_NOTIFY_SERVICE)},
            ): _TEXT,
            vol.Optional(
                CONF_NOTIFY_THROTTLE,
                default=defaults.get(CONF_NOTIFY_THROTTLE, DEFAULT_NOTIFY_THROTTLE),
            ): NumberSelector(
                NumberSelectorConfig(min=0, max=1440, unit_of_measurement="min", mode=NumberSelectorMode.BOX)
            ),
            vol.Optional(
                CONF_HISTORY_SIZE,
                default=defaults.get(CONF_HISTORY_SIZE, DEFAULT_HISTORY_SIZE),
            ): NumberSelector(
                NumberSelectorConfig(min=20, max=2000, step=10, mode=NumberSelectorMode.BOX)
            ),
        }
    )


def _validate_general(user_input: dict[str, Any]) -> dict[str, str]:
    errors: dict[str, str] = {}
    for key in (CONF_LOCAL_NETWORKS, CONF_VPN_NETWORKS, CONF_IGNORED_IPS):
        values = [v.strip() for v in user_input.get(key) or [] if v.strip()]
        user_input[key] = values
        if len(parse_networks(values)) != len(values):
            errors[key] = "invalid_network"
    service = (user_input.get(CONF_NOTIFY_SERVICE) or "").strip()
    if service and not re.fullmatch(r"[a-z0-9_]+(\.[a-z0-9_]+)?", service):
        errors[CONF_NOTIFY_SERVICE] = "invalid_service"
    for key in (CONF_HISTORY_SIZE, CONF_NOTIFY_THROTTLE):
        if key in user_input:
            user_input[key] = int(user_input[key])
    return errors


def _udp_port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.bind(("0.0.0.0", port))
        except OSError:
            return False
    return True


def _new_source(source_type: str, data: dict[str, Any]) -> dict[str, Any]:
    return {CONF_SOURCE_ID: uuid.uuid4().hex[:8], CONF_SOURCE_TYPE: source_type, **data}


class SentinelleConfigFlow(ConfigFlow, domain=DOMAIN):
    """Première installation."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _validate_general(user_input)
            if not errors:
                watch_ha = user_input.pop(CONF_WATCH_HA, True)
                sources = (
                    [_new_source(SOURCE_HOMEASSISTANT, {CONF_SOURCE_NAME: "Home Assistant"})]
                    if watch_ha
                    else []
                )
                return self.async_create_entry(
                    title="Sentinelle",
                    data={},
                    options={**user_input, CONF_SOURCES: sources},
                )
        schema = _general_schema(user_input or {}).extend(
            {vol.Optional(CONF_WATCH_HA, default=True): BooleanSelector()}
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return SentinelleOptionsFlow()


class SentinelleOptionsFlow(OptionsFlow):
    """Réglages et gestion des sources après installation."""

    @property
    def _options(self) -> dict[str, Any]:
        return dict(self.config_entry.options)

    @property
    def _sources(self) -> list[dict[str, Any]]:
        return list(self._options.get(CONF_SOURCES, []))

    def _save_sources(self, sources: list[dict[str, Any]]) -> ConfigFlowResult:
        return self.async_create_entry(data={**self._options, CONF_SOURCES: sources})

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        menu = ["general", "add_jellyfin", "add_vaultwarden", "add_syslog", "add_logfile"]
        if not any(s[CONF_SOURCE_TYPE] == SOURCE_HOMEASSISTANT for s in self._sources):
            menu.append("add_homeassistant")
        if self._sources:
            menu.append("remove_source")
        return self.async_show_menu(step_id="init", menu_options=menu)

    # ----------------------------------------------------------- réglages
    async def async_step_general(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _validate_general(user_input)
            if not errors:
                if not user_input.get(CONF_NOTIFY_SERVICE):
                    user_input[CONF_NOTIFY_SERVICE] = ""
                return self.async_create_entry(data={**self._options, **user_input})
        return self.async_show_form(
            step_id="general",
            data_schema=_general_schema(user_input or self._options),
            errors=errors,
        )

    # ----------------------------------------------------------- sources
    async def async_step_add_homeassistant(self, user_input=None) -> ConfigFlowResult:
        return self._save_sources(
            [*self._sources, _new_source(SOURCE_HOMEASSISTANT, {CONF_SOURCE_NAME: "Home Assistant"})]
        )

    async def async_step_add_jellyfin(self, user_input=None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                await JellyfinApi(
                    self.hass, user_input[CONF_URL], user_input[CONF_API_KEY],
                    user_input.get(CONF_VERIFY_SSL, True),
                ).async_log_files()
            except aiohttp.ClientResponseError as err:
                errors["base"] = "invalid_auth" if err.status in (401, 403) else "cannot_connect"
            except (aiohttp.ClientError, TimeoutError, ValueError):
                errors["base"] = "cannot_connect"
            if not errors:
                user_input[CONF_SCAN_INTERVAL] = int(user_input[CONF_SCAN_INTERVAL])
                return self._save_sources([*self._sources, _new_source(SOURCE_JELLYFIN, user_input)])
        defaults = user_input or {}
        schema = vol.Schema(
            {
                vol.Required(CONF_SOURCE_NAME, default=defaults.get(CONF_SOURCE_NAME, "Jellyfin")): _TEXT,
                vol.Required(CONF_URL, default=defaults.get(CONF_URL, "http://192.168.0.10:8096")): _URL,
                vol.Required(CONF_API_KEY, default=defaults.get(CONF_API_KEY, "")): _PASSWORD,
                vol.Optional(CONF_VERIFY_SSL, default=defaults.get(CONF_VERIFY_SSL, True)): BooleanSelector(),
                vol.Optional(CONF_SCAN_INTERVAL, default=defaults.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)): _INTERVAL,
            }
        )
        return self.async_show_form(step_id="add_jellyfin", data_schema=schema, errors=errors)

    async def _async_logfile_step(
        self, step_id: str, source_type: str, user_input, default_name: str, default_path: str, with_regex: bool
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            path = user_input[CONF_PATH].strip()
            user_input[CONF_PATH] = path
            if not await self.hass.async_add_executor_job(os.path.isfile, path):
                errors[CONF_PATH] = "file_not_found"
            elif not await self.hass.async_add_executor_job(os.access, path, os.R_OK):
                errors[CONF_PATH] = "file_not_readable"
            if with_regex:
                try:
                    re.compile(user_input[CONF_REGEX])
                except re.error:
                    errors[CONF_REGEX] = "invalid_regex"
            if not errors:
                user_input[CONF_SCAN_INTERVAL] = int(user_input[CONF_SCAN_INTERVAL])
                return self._save_sources([*self._sources, _new_source(source_type, user_input)])
        defaults = user_input or {}
        fields: dict[Any, Any] = {
            vol.Required(CONF_SOURCE_NAME, default=defaults.get(CONF_SOURCE_NAME, default_name)): _TEXT,
            vol.Required(CONF_PATH, default=defaults.get(CONF_PATH, default_path)): _TEXT,
        }
        if with_regex:
            fields[vol.Required(CONF_REGEX, default=defaults.get(CONF_REGEX, JELLYFIN_LOG_REGEX))] = _TEXT
        fields[vol.Optional(CONF_SCAN_INTERVAL, default=defaults.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))] = _INTERVAL
        return self.async_show_form(step_id=step_id, data_schema=vol.Schema(fields), errors=errors)

    async def async_step_add_vaultwarden(self, user_input=None) -> ConfigFlowResult:
        return await self._async_logfile_step(
            "add_vaultwarden", SOURCE_VAULTWARDEN, user_input,
            "Bitwarden", "/share/logs_nas/vaultwarden/vaultwarden.log", False,
        )

    async def async_step_add_logfile(self, user_input=None) -> ConfigFlowResult:
        return await self._async_logfile_step(
            "add_logfile", SOURCE_LOGFILE, user_input,
            "Mon service", "/share/logs_nas/service.log", True,
        )


    async def async_step_add_syslog(self, user_input=None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            port = int(user_input[CONF_PORT])
            user_input[CONF_PORT] = port
            senders = [v.strip() for v in user_input.get(CONF_ALLOWED_SENDERS) or [] if v.strip()]
            user_input[CONF_ALLOWED_SENDERS] = senders
            if len(parse_networks(senders)) != len(senders):
                errors[CONF_ALLOWED_SENDERS] = "invalid_network"
            elif any(s.get(CONF_PORT) == port for s in self._sources if s[CONF_SOURCE_TYPE] == SOURCE_SYSLOG):
                errors[CONF_PORT] = "port_in_use"
            elif not await self.hass.async_add_executor_job(_udp_port_free, port):
                errors[CONF_PORT] = "port_in_use"
            if not errors:
                return self._save_sources([*self._sources, _new_source(SOURCE_SYSLOG, user_input)])
        defaults = user_input or {}
        schema = vol.Schema(
            {
                vol.Required(CONF_SOURCE_NAME, default=defaults.get(CONF_SOURCE_NAME, "DSM")): _TEXT,
                vol.Required(CONF_PORT, default=defaults.get(CONF_PORT, DEFAULT_SYSLOG_PORT)): NumberSelector(
                    NumberSelectorConfig(min=1024, max=65535, mode=NumberSelectorMode.BOX)
                ),
                vol.Optional(CONF_ALLOWED_SENDERS, default=defaults.get(CONF_ALLOWED_SENDERS, [])): _LIST,
            }
        )
        return self.async_show_form(step_id="add_syslog", data_schema=schema, errors=errors)

    async def async_step_remove_source(self, user_input=None) -> ConfigFlowResult:
        if user_input is not None:
            remove = set(user_input.get("sources", []))
            return self._save_sources([s for s in self._sources if s[CONF_SOURCE_ID] not in remove])
        options = [
            SelectOptionDict(value=s[CONF_SOURCE_ID], label=f"{s.get(CONF_SOURCE_NAME)} ({s[CONF_SOURCE_TYPE]})")
            for s in self._sources
        ]
        schema = vol.Schema(
            {
                vol.Required("sources", default=[]): SelectSelector(
                    SelectSelectorConfig(options=options, multiple=True, mode=SelectSelectorMode.LIST)
                )
            }
        )
        return self.async_show_form(step_id="remove_source", data_schema=schema)
