"""The start action, targeting a sunrise switch."""

import probatio

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import service

from .const import DOMAIN

ATTR_DURATION = "duration"
ATTR_PEAK = "peak"


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register wled_sunrise.start."""
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        "start",
        entity_domain=SWITCH_DOMAIN,
        schema={
            probatio.Optional(ATTR_DURATION): probatio.All(
                probatio.Coerce(float), probatio.Range(min=0.5, max=240)
            ),
            probatio.Optional(ATTR_PEAK): probatio.All(
                probatio.Coerce(float), probatio.Range(min=1, max=100)
            ),
        },
        func="async_start",
    )
