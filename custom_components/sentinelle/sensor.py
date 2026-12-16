"""Capteurs de Sentinelle."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from . import SentinelleConfigEntry
from .const import ORIGIN_EXTERNAL
from .entity import SentinelleEntity

STAT_SENSORS = {
    "external_24h": ("mdi:shield-alert", "tentatives"),
    "external_7d": ("mdi:shield-alert-outline", "tentatives"),
    "countries": ("mdi:earth", "pays"),
    "banned": ("mdi:cancel", "IP"),
    "local_7d": ("mdi:home-account", "tentatives"),
}


async def async_setup_entry(
    hass: HomeAssistant, entry: SentinelleConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    manager = entry.runtime_data.manager
    entities: list[SensorEntity] = [
        StatSensor(manager, entry.entry_id, key, icon, unit)
        for key, (icon, unit) in STAT_SENSORS.items()
    ]
    entities.append(LastAttemptSensor(manager, entry.entry_id, "last_attempt"))
    async_add_entities(entities)


class StatSensor(SentinelleEntity, SensorEntity):
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, manager, entry_id, key, icon, unit) -> None:
        super().__init__(manager, entry_id, key)
        self._key = key
        self._attr_icon = icon
        self._attr_native_unit_of_measurement = unit

    @property
    def native_value(self) -> int:
        return self.manager.stats()[self._key]


class LastAttemptSensor(SentinelleEntity, SensorEntity):
    """Date de la dernière tentative extérieure, détails en attributs."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:account-alert"

    def _last(self) -> dict[str, Any] | None:
        return next(
            (a for a in self.manager.attempts if a["origin"] == ORIGIN_EXTERNAL), None
        )

    @property
    def native_value(self):
        last = self._last()
        return dt_util.parse_datetime(last["time"]) if last else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        last = self._last()
        if not last:
            return None
        keys = ("ip", "service", "reason", "country", "country_code", "city", "isp", "flag")
        return {k: last.get(k) for k in keys}
