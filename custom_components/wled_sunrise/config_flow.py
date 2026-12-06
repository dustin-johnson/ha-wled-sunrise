from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_HOST
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.selector import (
    ConfigEntrySelector,
    ConfigEntrySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
)

from .const import CONF_CALIBRATION, CONF_LUX, CONF_WLED_ENTRY, DEFAULT_CALIBRATION, DOMAIN
from .wled import WledClient, WledError, WledUnsupported, probe

LUX_SELECTOR = NumberSelector(NumberSelectorConfig(min=0.001, max=100000, step="any", mode=NumberSelectorMode.BOX))


class WledSunriseConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 2

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._title = ""
        self._warnings: list[str] = []

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return WledSunriseOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if not self.hass.config_entries.async_entries("wled"):
            return self.async_abort(reason="no_wled")
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {}
        if user_input is not None:
            wled_id = user_input[CONF_WLED_ENTRY]
            wled = self.hass.config_entries.async_get_entry(wled_id)
            try:
                if wled is None or not wled.data.get(CONF_HOST):
                    raise WledError("no address for that WLED entry")
                info, _, warnings = await self.hass.async_add_executor_job(probe, WledClient(wled.data[CONF_HOST]))
            except WledUnsupported as err:
                errors["base"] = "unsupported"
                placeholders["reason"] = str(err)
            except WledError:
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(format_mac(info["mac"]))
                self._abort_if_unique_id_configured(updates={CONF_WLED_ENTRY: wled_id})
                self._title = info.get("name") or wled.title
                self._data = {CONF_WLED_ENTRY: wled_id}
                if warnings:
                    self._warnings = warnings
                    return await self.async_step_warnings()
                return self._create()

        schema = vol.Schema({
            vol.Required(CONF_WLED_ENTRY): ConfigEntrySelector(ConfigEntrySelectorConfig(integration="wled")),
        })
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, user_input or {}),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_warnings(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self._create()
        return self.async_show_form(
            step_id="warnings",
            description_placeholders={"warnings": "\n".join(f"- {w}" for w in self._warnings)},
        )

    def _create(self) -> ConfigFlowResult:
        return self.async_create_entry(title=self._title, data=self._data,
                                       options={CONF_CALIBRATION: DEFAULT_CALIBRATION})


class WledSunriseOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        schema = vol.Schema({
            vol.Required(CONF_CALIBRATION): section(
                vol.Schema({vol.Required(k, default=DEFAULT_CALIBRATION[k]): LUX_SELECTOR for k in CONF_LUX}),
                {"collapsed": False},
            ),
        })
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(schema, self.config_entry.options),
        )
