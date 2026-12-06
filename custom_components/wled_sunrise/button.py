from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SunriseConfigEntry
from .entity import SunriseEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: SunriseConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([PreviewButton(entry.runtime_data, "preview")])


class PreviewButton(SunriseEntity, ButtonEntity):
    """Plays the whole sunrise in a minute, holds the end for a few seconds, then restores the light."""

    async def async_press(self) -> None:
        self.controller.async_preview()
