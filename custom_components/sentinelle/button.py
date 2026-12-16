"""Bouton de remise à zéro de l'historique."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import SentinelleConfigEntry
from .entity import SentinelleEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: SentinelleConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities([ResetButton(entry.runtime_data.manager, entry.entry_id, "reset_history")])


class ResetButton(SentinelleEntity, ButtonEntity):
    _attr_icon = "mdi:delete-sweep"
    _attr_entity_category = EntityCategory.CONFIG

    async def async_press(self) -> None:
        await self.manager.async_reset()
