"""Config and options flows for WLED Sunrise."""

from typing import Any, override

import probatio

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_HOST
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.selector import (
    ConfigEntrySelector,
    ConfigEntrySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
)

from .const import (
    CONF_CALIBRATION,
    CONF_LUX,
    CONF_WLED_ENTRY,
    DEFAULT_CALIBRATION,
    DOMAIN,
    WLED_DOMAIN,
)
from .wled import BLOCKING, WledClient, WledError, probe

LUX_SELECTOR = NumberSelector(
    NumberSelectorConfig(min=0.001, max=100000, step="any", mode=NumberSelectorMode.BOX)
)


class WledSunriseConfigFlow(ConfigFlow, domain=DOMAIN):
    """Pick a light from the WLED integration."""

    VERSION = 2

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: ConfigEntry) -> WledSunriseOptionsFlow:
        return WledSunriseOptionsFlow()

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick the light and check it can show the sunrise."""
        if not self.hass.config_entries.async_entries(WLED_DOMAIN):
            return self.async_abort(reason="no_wled")
        errors: dict[str, str] = {}
        if user_input is not None:
            wled = self.hass.config_entries.async_get_entry(user_input[CONF_WLED_ENTRY])
            if wled is None or wled.unique_id is None:
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(format_mac(wled.unique_id))
                self._abort_if_unique_id_configured()
                client = WledClient(
                    async_get_clientsession(self.hass), wled.data[CONF_HOST]
                )
                try:
                    info, _, problems = await probe(client)
                except WledError:
                    errors["base"] = "cannot_connect"
                else:
                    if not (blocking := sorted(problems & BLOCKING)):
                        return self.async_create_entry(
                            title=info.get("name") or wled.title,
                            data={},
                            options={CONF_CALIBRATION: DEFAULT_CALIBRATION},
                        )
                    errors["base"] = blocking[0]

        schema = probatio.Schema(
            {
                probatio.Required(CONF_WLED_ENTRY): ConfigEntrySelector(
                    ConfigEntrySelectorConfig(integration=WLED_DOMAIN)
                ),
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
        )


class WledSunriseOptionsFlow(OptionsFlowWithReload):
    """Brightness calibration."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit the lux of each channel."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        schema = probatio.Schema(
            {
                probatio.Required(CONF_CALIBRATION): section(
                    probatio.Schema(
                        {
                            probatio.Required(
                                k, default=DEFAULT_CALIBRATION[k]
                            ): LUX_SELECTOR
                            for k in CONF_LUX
                        }
                    ),
                    {"collapsed": False},
                ),
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                schema, self.config_entry.options
            ),
        )
