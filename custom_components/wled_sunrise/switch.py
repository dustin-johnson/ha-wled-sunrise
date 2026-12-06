"""The sunrise switch: on while a sunrise plays."""

from typing import Any, override

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SunriseConfigEntry
from .entity import SunriseEntity

PARALLEL_UPDATES = 0

SUNRISE = SwitchEntityDescription(key="sunrise", translation_key="sunrise", name=None)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SunriseConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the switch."""
    async_add_entities([SunriseSwitch(entry.runtime_data, SUNRISE)])


class SunriseSwitch(SunriseEntity, SwitchEntity):
    """On while a sunrise plays. Turning it off restores the light as it was before."""

    @property
    @override
    def is_on(self) -> bool:
        return self.coordinator.running

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        if not self.coordinator.running:
            await self.coordinator.async_start(
                self.coordinator.settings.duration_min * 60
            )

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        self.coordinator.async_stop()

    async def async_start(
        self, duration: float | None = None, peak: float | None = None
    ) -> None:
        """Handle the start action: minutes and percent, defaulting to the device's settings."""
        minutes = (
            self.coordinator.settings.duration_min if duration is None else duration
        )
        await self.coordinator.async_start(minutes * 60, peak)
