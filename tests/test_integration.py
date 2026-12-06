from typing import ClassVar
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.wled_sunrise import async_remove_config_entry_device
from custom_components.wled_sunrise.const import DEFAULT_CALIBRATION, DOMAIN
from custom_components.wled_sunrise.model import Segment
from custom_components.wled_sunrise.wled import WledError, WledNotLive, WledUnsupported
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er, issue_registry as ir
from homeassistant.helpers.device_registry import format_mac

INFO = {"name": "Bedroom", "mac": "aabbccddeeff", "leds": {"lc": 3, "rgbw": True}}
UNIQUE_ID = "aa:bb:cc:dd:ee:ff"
HOST = "192.0.2.7"
CALIBRATION = {"lux_red": 1, "lux_green": 2, "lux_blue": 3, "lux_white": 4}
ENTITIES = {
    "switch.bedroom_sunrise": "off",
    "number.bedroom_sunrise_duration": "15.0",
    "number.bedroom_sunrise_peak_brightness": "100.0",
    "sensor.bedroom_sunrise_progress": "unknown",
    "button.bedroom_sunrise_preview": "unknown",
}

pytestmark = pytest.mark.usefixtures("auto_enable_custom_integrations")


class FakeRun:
    runs: ClassVar[list["FakeRun"]] = []

    def __init__(self, host, animate, spec, **kw):
        self.host, self.animate, self.spec = host, animate, spec
        self.on_progress = self.on_done = None
        self.live_confirmed = True
        FakeRun.runs.append(self)

    @property
    def params(self):
        return self.animate([Segment(0, 4)]).prm

    def start(self):
        pass

    def stop(self):
        self.on_done("stopped", None)

    def join(self, timeout=None):
        pass


@pytest.fixture(autouse=True)
def runs():
    FakeRun.runs = []
    with patch("custom_components.wled_sunrise.controller.Playback", FakeRun):
        yield FakeRun.runs


def add_wled(hass: HomeAssistant, unique_id: str = "aabbccddeeff", host: str = HOST) -> MockConfigEntry:
    wled = MockConfigEntry(domain="wled", unique_id=unique_id, title="Bedroom", data={"host": host})
    wled.add_to_hass(hass)
    dr.async_get(hass).async_get_or_create(config_entry_id=wled.entry_id, name="Bedroom", manufacturer="WLED",
                                           identifiers={("wled", unique_id)},
                                           connections={(dr.CONNECTION_NETWORK_MAC, format_mac(unique_id))})
    return wled


def sunrise_entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, version=2, unique_id=UNIQUE_ID, title="Bedroom", data={},
                            options={"calibration": DEFAULT_CALIBRATION})
    entry.add_to_hass(hass)
    return entry


async def setup_entry(hass: HomeAssistant) -> MockConfigEntry:
    add_wled(hass)
    entry = sunrise_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def press_preview(hass: HomeAssistant) -> None:
    await hass.services.async_call("button", "press", {"entity_id": "button.bedroom_sunrise_preview"}, blocking=True)


async def test_flow(hass: HomeAssistant) -> None:
    wled = add_wled(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    with patch("custom_components.wled_sunrise.config_flow.probe", return_value=(INFO, {}, [])) as probe:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"wled_entry": wled.entry_id})
    assert probe.call_args.args[0].host == HOST
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Bedroom"
    assert result["data"] == {}
    assert result["options"] == {"calibration": DEFAULT_CALIBRATION}
    assert result["result"].unique_id == UNIQUE_ID


async def test_flow_with_warnings(hass: HomeAssistant) -> None:
    wled = add_wled(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with patch("custom_components.wled_sunrise.config_flow.probe", return_value=(INFO, {}, ["fix this"])):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"wled_entry": wled.entry_id})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "warnings"
    assert "fix this" in result["description_placeholders"]["warnings"]
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_flow_needs_the_wled_integration(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "no_wled"


@pytest.mark.parametrize(("side_effect", "error"), [
    (WledError("x"), "cannot_connect"), (WledUnsupported("no white"), "unsupported")])
async def test_flow_errors(hass: HomeAssistant, side_effect, error) -> None:
    wled = add_wled(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with patch("custom_components.wled_sunrise.config_flow.probe", side_effect=side_effect):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"wled_entry": wled.entry_id})
    assert result["errors"] == {"base": error}
    with patch("custom_components.wled_sunrise.config_flow.probe", return_value=(INFO, {}, [])):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"wled_entry": wled.entry_id})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_flow_already_configured(hass: HomeAssistant) -> None:
    await setup_entry(hass)
    [wled] = hass.config_entries.async_entries("wled")
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with patch("custom_components.wled_sunrise.config_flow.probe", return_value=(INFO, {}, [])):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"wled_entry": wled.entry_id})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"


async def test_options_flow(hass: HomeAssistant) -> None:
    entry = await setup_entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"calibration": CALIBRATION})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.runtime_data.weights == (1, 2, 3, 4)


async def test_entities_and_device(hass: HomeAssistant) -> None:
    entry = await setup_entry(hass)
    for entity_id, state in ENTITIES.items():
        assert hass.states.get(entity_id).state == state, entity_id
    assert hass.states.get("switch.bedroom_sunrise").name == "Bedroom Sunrise"
    assert hass.states.get("number.bedroom_sunrise_duration").name == "Bedroom Sunrise Duration"
    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert len(entities) == len(ENTITIES)
    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert {e.device_id for e in entities} == {device.id}
    assert device.identifiers == {(DOMAIN, UNIQUE_ID)} and device.name == "Bedroom Sunrise"


async def test_only_stale_devices_can_be_deleted(hass: HomeAssistant) -> None:
    entry = await setup_entry(hass)
    devices = dr.async_get(hass)
    [current] = dr.async_entries_for_config_entry(devices, entry.entry_id)
    stale = devices.async_get_or_create(config_entry_id=entry.entry_id, identifiers={(DOMAIN, "old")})
    assert await async_remove_config_entry_device(hass, entry, stale)
    assert not await async_remove_config_entry_device(hass, entry, current)


async def test_switch_services_and_preview(hass: HomeAssistant, runs) -> None:
    entry = await setup_entry(hass)
    await hass.services.async_call("number", "set_value", {"entity_id": "number.bedroom_sunrise_duration", "value": 20},
                                   blocking=True)
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.bedroom_sunrise"}, blocking=True)
    [run] = runs
    assert run.host == HOST
    assert run.spec.duration_s == 20 * 60 and run.spec.hold_s is None and run.params.peak == 1.0
    assert run.params.weights == tuple(DEFAULT_CALIBRATION.values())
    assert hass.states.get("switch.bedroom_sunrise").state == "on"
    run.on_progress(0.5)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.bedroom_sunrise_progress").state == "50.0"
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(DOMAIN, "start", {"config_entry_id": entry.entry_id}, blocking=True)
    await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.bedroom_sunrise"}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("switch.bedroom_sunrise").state == "off"
    assert hass.states.get("sensor.bedroom_sunrise_progress").attributes["last_outcome"] == "stopped"

    await hass.services.async_call(DOMAIN, "start", {"config_entry_id": entry.entry_id, "duration": 5, "peak": 50},
                                   blocking=True)
    assert runs[-1].spec.duration_s == 300 and runs[-1].params.peak == 0.5
    await hass.services.async_call(DOMAIN, "stop", {"config_entry_id": entry.entry_id}, blocking=True)
    await hass.async_block_till_done()

    await press_preview(hass)
    assert runs[-1].spec.duration_s == 60 and runs[-1].spec.hold_s == 5
    runs[-1].on_done("completed", None)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.bedroom_sunrise_progress").attributes["last_outcome"] == "completed"


async def test_services_need_a_loaded_entry(hass: HomeAssistant) -> None:
    entry = await setup_entry(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    for service in ("start", "stop"):
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call(DOMAIN, service, {"config_entry_id": entry.entry_id}, blocking=True)


async def test_unload_stops_the_run(hass: HomeAssistant) -> None:
    entry = await setup_entry(hass)
    controller = entry.runtime_data
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.bedroom_sunrise"}, blocking=True)
    assert controller.running
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert not controller.running


async def test_blocked_stream_raises_a_repair(hass: HomeAssistant, runs) -> None:
    entry = await setup_entry(hass)
    issues = ir.async_get(hass)
    issue_id = f"stream_blocked_{entry.entry_id}"
    await press_preview(hass)
    runs[-1].live_confirmed = False
    runs[-1].on_done("error", WledNotLive("blocked"))
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, issue_id).translation_placeholders == {"name": "Bedroom", "host": HOST}
    attrs = hass.states.get("sensor.bedroom_sunrise_progress").attributes
    assert attrs["last_outcome"] == "error" and attrs["last_error"] == "blocked"

    await press_preview(hass)
    runs[-1].on_done("completed", None)
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, issue_id) is None

    await press_preview(hass)
    runs[-1].live_confirmed = False
    runs[-1].on_done("error", WledNotLive("blocked"))
    await hass.async_block_till_done()
    assert await hass.config_entries.async_remove(entry.entry_id)
    assert issues.async_get_issue(DOMAIN, issue_id) is None


async def test_follows_the_wled_integration(hass: HomeAssistant, runs) -> None:
    entry = sunrise_entry(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR

    add_wled(hass, unique_id="AABBCCDDEEFF", host="wled-new.local")
    add_wled(hass, unique_id="001122334455", host="someone-else.local")
    assert await hass.config_entries.async_reload(entry.entry_id)
    await press_preview(hass)
    assert runs[-1].host == "wled-new.local"


async def test_wled_gone_while_loaded(hass: HomeAssistant, runs) -> None:
    await setup_entry(hass)
    [wled] = hass.config_entries.async_entries("wled")
    hass.config_entries.async_update_entry(wled, unique_id="001122334455")
    with pytest.raises(HomeAssistantError):
        await press_preview(hass)
    assert runs == []
