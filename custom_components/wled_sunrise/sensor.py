"""Progress and outcome sensors."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .coordinator import SunriseConfigEntry, SunriseState
from .entity import SunriseEntity
from .player import Outcome

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class SunriseSensorEntityDescription(SensorEntityDescription):
    """A sensor that reads the coordinator's state."""

    value_fn: Callable[[SunriseState], StateType]


SENSORS = (
    SunriseSensorEntityDescription(
        key="progress",
        translation_key="progress",
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=0,
        value_fn=lambda s: None if s.progress is None else round(s.progress * 100, 1),
    ),
    SunriseSensorEntityDescription(
        key="last_outcome",
        translation_key="last_outcome",
        device_class=SensorDeviceClass.ENUM,
        options=list(Outcome),
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.last_outcome,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SunriseConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors."""
    async_add_entities(SunriseSensor(entry.runtime_data, d) for d in SENSORS)


class SunriseSensor(SunriseEntity, SensorEntity):
    """A sensor that reads the coordinator's state."""

    entity_description: SunriseSensorEntityDescription

    @property
    @override
    def native_value(self) -> StateType:
        return self.entity_description.value_fn(self.coordinator.data)
