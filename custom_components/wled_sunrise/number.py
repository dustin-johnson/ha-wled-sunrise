"""Duration and peak brightness, the defaults for a sunrise started without its own."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import override

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntityDescription,
    NumberMode,
    RestoreNumber,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import Settings, SunriseConfigEntry
from .entity import SunriseEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class SunriseNumberEntityDescription(NumberEntityDescription):
    """A number backed by one of the coordinator's settings."""

    value_fn: Callable[[Settings], float]
    set_fn: Callable[[Settings, float], Settings]


NUMBERS = (
    SunriseNumberEntityDescription(
        key="duration",
        translation_key="duration",
        device_class=NumberDeviceClass.DURATION,
        entity_category=EntityCategory.CONFIG,
        mode=NumberMode.BOX,
        native_min_value=1,
        native_max_value=60,
        native_step=1,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        value_fn=lambda s: s.duration_min,
        set_fn=lambda s, v: replace(s, duration_min=v),
    ),
    SunriseNumberEntityDescription(
        key="peak",
        translation_key="peak",
        entity_category=EntityCategory.CONFIG,
        mode=NumberMode.BOX,
        native_min_value=1,
        native_max_value=100,
        native_step=1,
        native_unit_of_measurement=PERCENTAGE,
        value_fn=lambda s: s.peak_pct,
        set_fn=lambda s, v: replace(s, peak_pct=v),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SunriseConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the numbers."""
    async_add_entities(SunriseNumber(entry.runtime_data, d) for d in NUMBERS)


class SunriseNumber(SunriseEntity, RestoreNumber):
    """A setting, restored after a restart."""

    entity_description: SunriseNumberEntityDescription

    @override
    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (
            last := await self.async_get_last_number_data()
        ) and last.native_value is not None:
            self._set(last.native_value)

    @property
    @override
    def native_value(self) -> float:
        return self.entity_description.value_fn(self.coordinator.settings)

    @override
    async def async_set_native_value(self, value: float) -> None:
        self._set(value)
        self.async_write_ha_state()

    def _set(self, value: float) -> None:
        coordinator = self.coordinator
        coordinator.settings = self.entity_description.set_fn(
            coordinator.settings, value
        )
