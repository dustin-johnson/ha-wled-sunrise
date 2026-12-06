"""Smooth RGBW sunrise for WLED, streamed over DDP."""
from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType

from .const import CONF_CALIBRATION, CONF_WLED_ENTRY, DOMAIN
from .controller import SunriseController
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.BUTTON, Platform.NUMBER, Platform.SENSOR, Platform.SWITCH]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
RETIRED_ENTITIES = ("wake_with_alarm", "finish_offset", "next_sunrise", "clock_alarm")  # alarm timing, gone in v2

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


async def async_migrate_entry(hass: HomeAssistant, entry: SunriseConfigEntry) -> bool:
    if entry.version > 2:
        return False
    if entry.version == 1:
        wled_id = entry.data.get(CONF_WLED_ENTRY)
        if not (wled_id and hass.config_entries.async_get_entry(wled_id)):
            wled_id = next((w.entry_id for w in hass.config_entries.async_entries("wled")
                            if w.unique_id and format_mac(w.unique_id) == entry.unique_id), None)
        if wled_id is None:
            _LOGGER.error("%s has no device in the WLED integration; set that up, then remove and re-add this entry",
                          entry.title)
            return False
        registry = er.async_get(hass)
        for ent in er.async_entries_for_config_entry(registry, entry.entry_id):
            if ent.unique_id.removeprefix(f"{entry.unique_id}_") in RETIRED_ENTITIES:
                registry.async_remove(ent.entity_id)
        await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}").async_remove()
        hass.config_entries.async_update_entry(
            entry,
            data={CONF_WLED_ENTRY: wled_id},
            options={k: v for k, v in entry.options.items() if k == CONF_CALIBRATION},
            version=2,
        )
    return True


async def _async_reload(hass: HomeAssistant, entry: SunriseConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
