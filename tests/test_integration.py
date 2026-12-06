from datetime import timedelta
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from custom_components.wled_sunrise.const import DOMAIN
from custom_components.wled_sunrise.renderer import WledError, WledNotLive, WledUnsupported

INFO = {"name": "Bedroom", "mac": "aabbccddeeff", "leds": {"lc": 3, "rgbw": True}}
ALARM_SENSOR = "sensor.phone_next_alarm"
CLOCK = {"Package": "com.google.android.deskclock", "device_class": "timestamp"}
CALENDAR = {"Package": "com.google.android.calendar", "device_class": "timestamp"}

pytestmark = pytest.mark.usefixtures("auto_enable_custom_integrations")


class FakeRun:
    runs: list = []

    def __init__(self, host, params, spec, **kw):
        self.host, self.params, self.spec = host, params, spec
        self.on_progress = self.on_done = None
        self.live_confirmed = True
        FakeRun.runs.append(self)

    def start(self):
        pass

    def stop(self):
        self.on_done("stopped", None)

    def join(self, timeout=None):
        pass


@pytest.fixture(autouse=True)
def runs():
    FakeRun.runs = []
    with patch("custom_components.wled_sunrise.controller.SunriseRun", FakeRun):
        yield FakeRun.runs


async def setup_entry(hass: HomeAssistant, **options) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, unique_id="aa:bb:cc:dd:ee:ff", title="Bedroom",
                            data={"host": "wled.local", "wled_entry": None}, options=options)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def ts(hass, entity_id):
    state = hass.states.get(entity_id).state
    return None if state in ("unknown", "unavailable") else dt_util.parse_datetime(state)


async def fire(hass, freezer, when):
    freezer.move_to(when)
    async_fire_time_changed(hass, when)
    await hass.async_block_till_done()


async def test_flow_with_host(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    with patch("custom_components.wled_sunrise.config_flow._probe", return_value=(INFO, [])):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"host": "wled.local", "alarm_entity": ALARM_SENSOR})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Bedroom"
    assert result["data"] == {"host": "wled.local", "wled_entry": None}
    assert result["options"]["alarm_entity"] == ALARM_SENSOR
    assert result["result"].unique_id == "aa:bb:cc:dd:ee:ff"


async def test_flow_from_wled_entry_with_warnings(hass: HomeAssistant) -> None:
    wled = MockConfigEntry(domain="wled", data={"host": "192.0.2.7"})
    wled.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with patch("custom_components.wled_sunrise.config_flow._probe", return_value=(INFO, ["fix this"])) as probe:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"wled_entry": wled.entry_id})
    probe.assert_called_once_with("192.0.2.7")
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "warnings"
    assert "fix this" in result["description_placeholders"]["warnings"]
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["wled_entry"] == wled.entry_id


@pytest.mark.parametrize(("side_effect", "error"), [
    (WledError("x"), "cannot_connect"), (WledUnsupported("no white"), "unsupported")])
async def test_flow_errors(hass: HomeAssistant, side_effect, error) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["errors"] == {"base": "no_device"}
    with patch("custom_components.wled_sunrise.config_flow._probe", side_effect=side_effect):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"host": "wled.local"})
    assert result["errors"] == {"base": error}


async def test_flow_already_configured(hass: HomeAssistant) -> None:
    await setup_entry(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with patch("custom_components.wled_sunrise.config_flow._probe", return_value=(INFO, [])):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"host": "wled.local"})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"


async def test_options_flow(hass: HomeAssistant) -> None:
    entry = await setup_entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(result["flow_id"], {
        "alarm_entity": ALARM_SENSOR, "clock_packages": ["a.b"],
        "calibration": {"lux_red": 1, "lux_green": 2, "lux_blue": 3, "lux_white": 4}})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    controller = entry.runtime_data
    assert controller.alarm_entity == ALARM_SENSOR
    assert controller.weights == (1, 2, 3, 4)
    assert controller.tracker.packages == ("a.b",)


async def test_entities(hass: HomeAssistant) -> None:
    await setup_entry(hass)
    for entity_id, state in {
        "switch.bedroom_sunrise": "off",
        "switch.bedroom_wake_with_alarm": "on",
        "number.bedroom_sunrise_duration": "15.0",
        "number.bedroom_sunrise_finish_after_alarm": "0.0",
        "number.bedroom_sunrise_peak_brightness": "100.0",
        "sensor.bedroom_next_sunrise": "unknown",
        "sensor.bedroom_clock_alarm": "unknown",
        "sensor.bedroom_sunrise_progress": "unknown",
        "button.bedroom_preview_sunrise": "unknown",
    }.items():
        assert hass.states.get(entity_id).state == state, entity_id


async def test_alarm_schedules_and_runs(hass: HomeAssistant, freezer, runs) -> None:
    alarm = (dt_util.utcnow() + timedelta(hours=8)).replace(microsecond=0)
    hass.states.async_set(ALARM_SENSOR, alarm.isoformat(), CLOCK)
    await setup_entry(hass, alarm_entity=ALARM_SENSOR)
    start = alarm - timedelta(minutes=15)
    assert ts(hass, "sensor.bedroom_clock_alarm") == alarm
    assert ts(hass, "sensor.bedroom_next_sunrise") == start

    hass.states.async_set(ALARM_SENSOR, (alarm - timedelta(hours=2)).isoformat(), CALENDAR)
    await hass.async_block_till_done()
    assert ts(hass, "sensor.bedroom_next_sunrise") == start

    for entity_id, value in (("number.bedroom_sunrise_finish_after_alarm", 5), ("number.bedroom_sunrise_duration", 20)):
        await hass.services.async_call("number", "set_value", {"entity_id": entity_id, "value": value}, blocking=True)
    assert ts(hass, "sensor.bedroom_next_sunrise") == start  # +5 - 20

    await fire(hass, freezer, start)
    [run] = runs
    assert run.spec.duration_s == 20 * 60 and run.host == "wled.local"
    assert hass.states.get("switch.bedroom_sunrise").state == "on"
    assert ts(hass, "sensor.bedroom_next_sunrise") is None

    run.on_progress(0.5)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.bedroom_sunrise_progress").state == "50.0"
    run.on_done("completed", None)
    await hass.async_block_till_done()
    assert hass.states.get("switch.bedroom_sunrise").state == "off"
    assert hass.states.get("sensor.bedroom_sunrise_progress").attributes["last_outcome"] == "completed"

    await fire(hass, freezer, alarm)
    assert ts(hass, "sensor.bedroom_clock_alarm") is None


async def test_later_reminder_cancels(hass: HomeAssistant) -> None:
    alarm = (dt_util.utcnow() + timedelta(hours=8)).replace(microsecond=0)
    hass.states.async_set(ALARM_SENSOR, alarm.isoformat(), CLOCK)
    await setup_entry(hass, alarm_entity=ALARM_SENSOR)
    hass.states.async_set(ALARM_SENSOR, (alarm + timedelta(hours=2)).isoformat(), CALENDAR)
    await hass.async_block_till_done()
    assert ts(hass, "sensor.bedroom_clock_alarm") is None
    assert ts(hass, "sensor.bedroom_next_sunrise") is None


async def test_wake_switch_and_presence(hass: HomeAssistant, freezer, runs) -> None:
    alarm = (dt_util.utcnow() + timedelta(hours=8)).replace(microsecond=0)
    hass.states.async_set(ALARM_SENSOR, alarm.isoformat(), CLOCK)
    hass.states.async_set("person.sleeper", "not_home")
    await setup_entry(hass, alarm_entity=ALARM_SENSOR, presence_entity="person.sleeper")
    await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.bedroom_wake_with_alarm"}, blocking=True)
    assert ts(hass, "sensor.bedroom_next_sunrise") is None
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.bedroom_wake_with_alarm"}, blocking=True)
    await fire(hass, freezer, ts(hass, "sensor.bedroom_next_sunrise"))
    assert runs == []
    assert hass.states.get("sensor.bedroom_sunrise_progress").attributes["last_outcome"] == "skipped_away"


async def test_switch_services_and_preview(hass: HomeAssistant, runs) -> None:
    entry = await setup_entry(hass)
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.bedroom_sunrise"}, blocking=True)
    [run] = runs
    assert run.spec.duration_s == 15 * 60 and run.spec.hold_s is None and run.params.peak == 1.0
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(DOMAIN, "start", {"config_entry_id": entry.entry_id}, blocking=True)
    await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.bedroom_sunrise"}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("switch.bedroom_sunrise").state == "off"

    await hass.services.async_call(DOMAIN, "start", {"config_entry_id": entry.entry_id, "duration": 5, "peak": 50},
                                   blocking=True)
    assert runs[-1].spec.duration_s == 300 and runs[-1].params.peak == 0.5
    await hass.services.async_call(DOMAIN, "stop", {"config_entry_id": entry.entry_id}, blocking=True)
    await hass.async_block_till_done()

    await hass.services.async_call("button", "press", {"entity_id": "button.bedroom_preview_sunrise"}, blocking=True)
    assert runs[-1].spec.duration_s == 60 and runs[-1].spec.hold_s == 5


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
    await hass.services.async_call("button", "press", {"entity_id": "button.bedroom_preview_sunrise"}, blocking=True)
    runs[-1].live_confirmed = False
    runs[-1].on_done("error", WledNotLive("blocked"))
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, issue_id).translation_placeholders == {"name": "Bedroom", "host": "wled.local"}
    attrs = hass.states.get("sensor.bedroom_sunrise_progress").attributes
    assert attrs["last_outcome"] == "error" and attrs["last_error"] == "blocked"

    await hass.services.async_call("button", "press", {"entity_id": "button.bedroom_preview_sunrise"}, blocking=True)
    runs[-1].on_done("completed", None)
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, issue_id) is None
