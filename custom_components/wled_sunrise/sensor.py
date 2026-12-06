from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.const import PERCENTAGE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SunriseConfigEntry
from .entity import SunriseEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: SunriseConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([ProgressSensor(entry.runtime_data, "progress")])


class ProgressSensor(SunriseEntity, SensorEntity):
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_suggested_display_precision = 0

    @property
    def native_value(self) -> float | None:
        p = self.controller.progress
        return None if p is None else round(p * 100, 1)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"last_outcome": self.controller.last_outcome, "last_error": self.controller.last_error}
