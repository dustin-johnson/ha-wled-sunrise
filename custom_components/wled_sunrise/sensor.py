from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import PERCENTAGE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SunriseConfigEntry
from .entity import SunriseEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: SunriseConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    controller = entry.runtime_data
    async_add_entities([
        NextSunriseSensor(controller, "next_sunrise"),
        ClockAlarmSensor(controller, "clock_alarm"),
        ProgressSensor(controller, "progress"),
    ])


class NextSunriseSensor(SunriseEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self) -> datetime | None:
        return self.controller.next_start


class ClockAlarmSensor(SunriseEntity, SensorEntity):
    """The phone's next clock alarm, remembered while calendar reminders occupy Android's next-alarm slot."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self) -> datetime | None:
        return self.controller.tracker.alarm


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
