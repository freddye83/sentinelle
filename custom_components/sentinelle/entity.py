"""Base commune des entités Sentinelle."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, SIGNAL_UPDATED, VERSION
from .manager import SentinelleManager


class SentinelleEntity(Entity):
    """Entité rattachée à l'appareil Sentinelle, rafraîchie à chaque tentative."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, manager: SentinelleManager, entry_id: str, key: str) -> None:
        self.manager = manager
        self._attr_unique_id = f"{entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name="Sentinelle",
            manufacturer="Sentinelle",
            model="Détection d'intrusions",
            sw_version=VERSION,
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SIGNAL_UPDATED, self.async_write_ha_state)
        )
