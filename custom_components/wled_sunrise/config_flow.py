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
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
)

from .const import (
    CONF_ALARM_ENTITY,
    CONF_CALIBRATION,
    CONF_CLOCK_PACKAGES,
    CONF_LUX,
    CONF_PRESENCE_ENTITY,
    CONF_WLED_ENTRY,
    DEFAULT_CALIBRATION,
    DEFAULT_CLOCK_PACKAGES,
    DOMAIN,
)
from .renderer import WledClient, WledError, WledUnsupported, check_device

ALARM_SELECTOR = EntitySelector(EntitySelectorConfig(domain="sensor", device_class="timestamp"))
PRESENCE_SELECTOR = EntitySelector(
    EntitySelectorConfig(domain=["person", "device_tracker", "zone", "binary_sensor", "input_boolean"])
)
LUX_SELECTOR = NumberSelector(NumberSelectorConfig(min=0.001, max=100000, step="any", mode=NumberSelectorMode.BOX))


def _probe(host: str) -> tuple[dict, list[str]]:
    client = WledClient(host)
    info = client.info()
    try:
        cfg = client.cfg()
    except WledError:
        cfg = {}
    return info, check_device(info, cfg)


class WledSunriseConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._options: dict[str, Any] = {}
        self._title = ""
        self._warnings: list[str] = []

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return WledSunriseOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {}
        if user_input is not None:
            wled_id = user_input.get(CONF_WLED_ENTRY)
            host = (user_input.get(CONF_HOST) or "").strip()
            if wled_id and (wled := self.hass.config_entries.async_get_entry(wled_id)):
                host = wled.data.get(CONF_HOST, host)
            if not host:
                errors["base"] = "no_device"
            else:
                try:
                    info, warnings = await self.hass.async_add_executor_job(_probe, host)
                except WledUnsupported as err:
                    errors["base"] = "unsupported"
                    placeholders["reason"] = str(err)
                except WledError:
                    errors["base"] = "cannot_connect"
                else:
                    await self.async_set_unique_id(format_mac(info["mac"]))
                    self._abort_if_unique_id_configured(updates={CONF_HOST: host})
                    self._title = info.get("name") or host
                    self._data = {CONF_HOST: host, CONF_WLED_ENTRY: wled_id}
                    self._options = {
                        k: user_input[k] for k in (CONF_ALARM_ENTITY, CONF_PRESENCE_ENTITY) if user_input.get(k)
                    }
                    self._options |= {CONF_CLOCK_PACKAGES: DEFAULT_CLOCK_PACKAGES, CONF_CALIBRATION: DEFAULT_CALIBRATION}
                    if warnings:
                        self._warnings = warnings
                        return await self.async_step_warnings()
                    return self._create()

        schema = vol.Schema({
            vol.Optional(CONF_WLED_ENTRY): ConfigEntrySelector(ConfigEntrySelectorConfig(integration="wled")),
            vol.Optional(CONF_HOST): TextSelector(),
            vol.Optional(CONF_ALARM_ENTITY): ALARM_SELECTOR,
            vol.Optional(CONF_PRESENCE_ENTITY): PRESENCE_SELECTOR,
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
        return self.async_create_entry(title=self._title, data=self._data, options=self._options)


class WledSunriseOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        schema = vol.Schema({
            vol.Optional(CONF_ALARM_ENTITY): ALARM_SELECTOR,
            vol.Optional(CONF_PRESENCE_ENTITY): PRESENCE_SELECTOR,
            vol.Required(CONF_CLOCK_PACKAGES, default=DEFAULT_CLOCK_PACKAGES): TextSelector(
                TextSelectorConfig(multiple=True)
            ),
            vol.Required(CONF_CALIBRATION): section(
                vol.Schema({vol.Required(k, default=DEFAULT_CALIBRATION[k]): LUX_SELECTOR for k in CONF_LUX}),
                {"collapsed": True},
            ),
        })
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(schema, self.config_entry.options),
        )
