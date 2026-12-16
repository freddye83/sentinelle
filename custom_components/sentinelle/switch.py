"""Interrupteur des alertes de Sentinelle."""

from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import SentinelleConfigEntry
from .entity import SentinelleEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: SentinelleConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities([AlertsSwitch(entry.runtime_data.manager, entry.entry_id, "alerts")])


class AlertsSwitch(SentinelleEntity, SwitchEntity):
    _attr_icon = "mdi:bell-alert"

    @property
    def is_on(self) -> bool:
        return self.manager.alerts_enabled

    async def async_turn_on(self, **kwargs) -> None:
        await self.manager.async_set_alerts(True)

    async def async_turn_off(self, **kwargs) -> None:
        await self.manager.async_set_alerts(False)
