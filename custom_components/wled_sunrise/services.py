from __future__ import annotations

import voluptuous as vol

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN
from .controller import SunriseController

ATTR_CONFIG_ENTRY_ID = "config_entry_id"
ATTR_DURATION = "duration"
ATTR_PEAK = "peak"

STOP_SCHEMA = vol.Schema({vol.Required(ATTR_CONFIG_ENTRY_ID): cv.string})
START_SCHEMA = STOP_SCHEMA.extend({
    vol.Optional(ATTR_DURATION): vol.All(vol.Coerce(float), vol.Range(min=0.5, max=240)),
    vol.Optional(ATTR_PEAK): vol.All(vol.Coerce(float), vol.Range(min=1, max=100)),
})


def _controller(hass: HomeAssistant, call: ServiceCall) -> SunriseController:
    entry = hass.config_entries.async_get_entry(call.data[ATTR_CONFIG_ENTRY_ID])
    if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="not_loaded")
    return entry.runtime_data


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    async def start(call: ServiceCall) -> None:
        controller = _controller(hass, call)
        minutes = call.data.get(ATTR_DURATION, controller.duration_min)
        controller.async_start_run(minutes * 60, peak_pct=call.data.get(ATTR_PEAK))

    async def stop(call: ServiceCall) -> None:
        _controller(hass, call).async_stop_run()

    hass.services.async_register(DOMAIN, "start", start, START_SCHEMA)
    hass.services.async_register(DOMAIN, "stop", stop, STOP_SCHEMA)
