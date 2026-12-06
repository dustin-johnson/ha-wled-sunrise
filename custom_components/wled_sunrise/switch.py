from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import STATE_OFF, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import SunriseConfigEntry
from .entity import SunriseEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: SunriseConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    controller = entry.runtime_data
    async_add_entities([SunriseSwitch(controller, "sunrise"), WakeSwitch(controller, "wake_with_alarm")])


class SunriseSwitch(SunriseEntity, SwitchEntity):
    """On while a sunrise is running. Turning it off restores the light as it was before the sunrise."""

    @property
    def is_on(self) -> bool:
        return self.controller.running

    async def async_turn_on(self, **kwargs: Any) -> None:
        if not self.controller.running:
            self.controller.async_start_run(self.controller.duration_min * 60)

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.controller.async_stop_run()


class WakeSwitch(SunriseEntity, SwitchEntity, RestoreEntity):
    _attr_entity_category = EntityCategory.CONFIG

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (last := await self.async_get_last_state()) is not None:
            self.controller.async_set(wake_enabled=last.state != STATE_OFF)

    @property
    def is_on(self) -> bool:
        return self.controller.wake_enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        self.controller.async_set(wake_enabled=True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.controller.async_set(wake_enabled=False)
