"""Smooth RGBW sunrise for WLED, streamed over DDP."""

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    issue_registry as ir,
)
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .coordinator import ISSUES, SunriseConfigEntry, SunriseCoordinator, issue_id
from .services import async_setup_services

PLATFORMS = (Platform.BUTTON, Platform.NUMBER, Platform.SENSOR, Platform.SWITCH)
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: SunriseConfigEntry) -> None:
    """Check the light, then add its sunrise device."""
    coordinator = SunriseCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: SunriseConfigEntry) -> None:
    """Unload; the running sunrise is cancelled with the entry, which restores the light."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: SunriseConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Allow deleting any device but the current one."""
    return (DOMAIN, entry.unique_id) not in device.identifiers


async def async_remove_entry(hass: HomeAssistant, entry: SunriseConfigEntry) -> None:
    """Delete the entry's repair issues."""
    for key in ISSUES:
        ir.async_delete_issue(hass, DOMAIN, issue_id(key, entry))
