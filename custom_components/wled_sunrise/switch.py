from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SunriseConfigEntry
from .entity import SunriseEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: SunriseConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([SunriseSwitch(entry.runtime_data, "sunrise")])


class SunriseSwitch(SunriseEntity, SwitchEntity):
    """On while a sunrise is running. Turning it off restores the light as it was before the sunrise."""

    _attr_name = None  # the device: "<light> Sunrise"

    @property
    def is_on(self) -> bool:
        return self.controller.running

    async def async_turn_on(self, **kwargs: Any) -> None:
        if not self.controller.running:
            self.controller.async_start_run(self.controller.duration_min * 60)

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.controller.async_stop_run()
