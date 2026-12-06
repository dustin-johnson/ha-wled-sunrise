"""Smooth RGBW sunrise for WLED, streamed over DDP."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import config_validation as cv, device_registry as dr, issue_registry as ir
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .controller import SunriseController
from .services import async_setup_services

PLATFORMS = [Platform.BUTTON, Platform.NUMBER, Platform.SENSOR, Platform.SWITCH]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type SunriseConfigEntry = ConfigEntry[SunriseController]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: SunriseConfigEntry) -> bool:
    controller = SunriseController(hass, entry)
    if controller.host is None:
        raise ConfigEntryError(translation_domain=DOMAIN, translation_key="wled_missing")
    entry.runtime_data = controller
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    async def _on_stop(event: Event) -> None:
        await controller.async_shutdown()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _on_stop))
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SunriseConfigEntry) -> bool:
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.async_shutdown()
    return unloaded


async def async_remove_config_entry_device(hass: HomeAssistant, entry: SunriseConfigEntry,
                                           device: dr.DeviceEntry) -> bool:
    return (DOMAIN, entry.unique_id) not in device.identifiers


async def async_remove_entry(hass: HomeAssistant, entry: SunriseConfigEntry) -> None:
    ir.async_delete_issue(hass, DOMAIN, SunriseController.stream_blocked_issue(entry))


async def _async_reload(hass: HomeAssistant, entry: SunriseConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
