from __future__ import annotations

from homeassistant.components.number import NumberMode, RestoreNumber
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SunriseConfigEntry
from .entity import SunriseEntity

PARALLEL_UPDATES = 0

# key, controller attribute, min, max, unit
NUMBERS = (
    ("duration", "duration_min", 1, 60, UnitOfTime.MINUTES),
    ("finish_offset", "finish_offset_min", -30, 30, UnitOfTime.MINUTES),
    ("peak", "peak_pct", 1, 100, PERCENTAGE),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: SunriseConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities(SunriseNumber(entry.runtime_data, *n) for n in NUMBERS)


class SunriseNumber(SunriseEntity, RestoreNumber):
    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _attr_native_step = 1

    def __init__(self, controller, key: str, attr: str, lo: float, hi: float, unit: str) -> None:
        super().__init__(controller, key)
        self._setting = attr
        self._attr_native_min_value = lo
        self._attr_native_max_value = hi
        self._attr_native_unit_of_measurement = unit

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (last := await self.async_get_last_number_data()) and last.native_value is not None:
            self.controller.async_set(**{self._setting: last.native_value})

    @property
    def native_value(self) -> float:
        return getattr(self.controller, self._setting)

    async def async_set_native_value(self, value: float) -> None:
        self.controller.async_set(**{self._setting: value})
