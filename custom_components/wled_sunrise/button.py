"""The preview button."""

from typing import override

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import PREVIEW_HOLD_S, PREVIEW_S
from .coordinator import SunriseConfigEntry
from .entity import SunriseEntity

PARALLEL_UPDATES = 0

PREVIEW = ButtonEntityDescription(key="preview", translation_key="preview")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SunriseConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the button."""
    async_add_entities([PreviewButton(entry.runtime_data, PREVIEW)])


class PreviewButton(SunriseEntity, ButtonEntity):
    """Plays the whole sunrise in a minute, holds the end for a few seconds, then restores the light."""

    @override
    async def async_press(self) -> None:
        await self.coordinator.async_start(PREVIEW_S, hold_s=PREVIEW_HOLD_S)
