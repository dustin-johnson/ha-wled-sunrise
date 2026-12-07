"""Tests for the integration: flows, entities, the start action, repairs and diagnostics."""

import asyncio
from collections.abc import Iterator
from typing import Any, ClassVar
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.wled_sunrise import async_remove_config_entry_device
from custom_components.wled_sunrise.const import DEFAULT_CALIBRATION, DOMAIN
from custom_components.wled_sunrise.model import Params, Segment
from custom_components.wled_sunrise.player import Outcome, RunSpec
from custom_components.wled_sunrise.wled import (
    Problem,
    WledClient,
    WledError,
    WledNotLive,
)
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.device_registry import format_mac
from homeassistant.setup import async_setup_component

INFO = {
    "name": "Bedroom",
    "mac": "aabbccddeeff",
    "ip": "192.0.2.7",
    "leds": {"lc": 3, "rgbw": True},
}
UNIQUE_ID = "aa:bb:cc:dd:ee:ff"
HOST = "192.0.2.7"
CALIBRATION = {"lux_red": 1, "lux_green": 2, "lux_blue": 3, "lux_white": 4}
SWITCH = "switch.bedroom_sunrise"
PROGRESS = "sensor.bedroom_sunrise_progress"
OUTCOME = "sensor.bedroom_sunrise_last_outcome"
ENTITIES = {  # entity_id: unique_id key, name, initial state
    SWITCH: ("sunrise", "Bedroom Sunrise", "off"),
    "button.bedroom_sunrise_preview": ("preview", "Bedroom Sunrise Preview", "unknown"),
    "number.bedroom_sunrise_duration": ("duration", "Bedroom Sunrise Duration", "15.0"),
    "number.bedroom_sunrise_peak_brightness": (
        "peak",
        "Bedroom Sunrise Peak brightness",
        "100.0",
    ),
    PROGRESS: ("progress", "Bedroom Sunrise Progress", "unknown"),
    OUTCOME: ("last_outcome", "Bedroom Sunrise Last outcome", "unknown"),
}


class FakeRun:
    """Stands in for Playback; the test decides how it ends."""

    runs: ClassVar[list[FakeRun]] = []

    def __init__(
        self, client: WledClient, animate: Any, spec: RunSpec, **kw: Any
    ) -> None:
        """Record what the coordinator asked for."""
        self.client, self.animate, self.spec, self.kw = client, animate, spec, kw
        self.live_confirmed = True
        self.ended: asyncio.Future[Outcome] = asyncio.get_running_loop().create_future()
        FakeRun.runs.append(self)

    @property
    def params(self) -> Params:
        """The sunrise's parameters."""
        params: Params = self.animate([Segment(0, 4)]).prm
        return params

    def progress(self, p: float) -> None:
        """Report progress, as Playback does."""
        self.kw["on_progress"](p)

    def end(self, outcome: Outcome | BaseException) -> None:
        """End the run with an outcome or an exception."""
        if isinstance(outcome, BaseException):
            self.ended.set_exception(outcome)
        else:
            self.ended.set_result(outcome)

    def stop(self) -> None:
        """End as stopped."""
        if not self.ended.done():
            self.end(Outcome.STOPPED)

    async def run(self) -> Outcome:
        """Wait for the test to end the run."""
        return await self.ended


@pytest.fixture(autouse=True)
def runs() -> Iterator[list[FakeRun]]:
    """Every playback the coordinator started."""
    FakeRun.runs = []
    with patch("custom_components.wled_sunrise.coordinator.Playback", FakeRun):
        yield FakeRun.runs


@pytest.fixture(autouse=True)
def probe() -> Iterator[AsyncMock]:
    """The device check, shared by the flow, setup, each start and diagnostics."""
    mock = AsyncMock(return_value=(INFO, {}, set()))
    with (
        patch("custom_components.wled_sunrise.config_flow.probe", mock),
        patch("custom_components.wled_sunrise.coordinator.probe", mock),
        patch("custom_components.wled_sunrise.diagnostics.probe", mock),
    ):
        yield mock


def add_wled(
    hass: HomeAssistant, unique_id: str = "aabbccddeeff", host: str = HOST
) -> MockConfigEntry:
    """A light in the WLED integration, with its device."""
    wled = MockConfigEntry(
        domain="wled", unique_id=unique_id, title="Bedroom", data={"host": host}
    )
    wled.add_to_hass(hass)
    dr.async_get(hass).async_get_or_create(
        config_entry_id=wled.entry_id,
        name="Bedroom",
        manufacturer="WLED",
        identifiers={("wled", unique_id)},
        connections={(dr.CONNECTION_NETWORK_MAC, format_mac(unique_id))},
    )
    return wled


def sunrise_entry(hass: HomeAssistant) -> MockConfigEntry:
    """A WLED Sunrise entry, not yet set up."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        entry_id="01KSUNRISE0000000000000000",
        unique_id=UNIQUE_ID,
        title="Bedroom",
        data={},
        options={"calibration": DEFAULT_CALIBRATION},
    )
    entry.add_to_hass(hass)
    return entry


async def setup_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Set up WLED Sunrise on the WLED light."""
    add_wled(hass)
    entry = sunrise_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return entry


async def call(
    hass: HomeAssistant, domain: str, service: str, entity_id: str, **data: Any
) -> None:
    """Call an action on an entity and wait for it."""
    await hass.services.async_call(
        domain, service, {"entity_id": entity_id, **data}, blocking=True
    )


async def end(
    hass: HomeAssistant, run: FakeRun, outcome: Outcome | BaseException
) -> None:
    """End a run and let the coordinator see it."""
    run.end(outcome)
    await hass.async_block_till_done(wait_background_tasks=True)


def state(hass: HomeAssistant, entity_id: str) -> str:
    """An entity's state."""
    current = hass.states.get(entity_id)
    assert current is not None
    return current.state


async def test_flow(hass: HomeAssistant, probe: AsyncMock) -> None:
    """Picking a WLED light creates an entry keyed by its MAC."""
    wled = add_wled(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"wled_entry": wled.entry_id}
    )
    assert probe.call_args.args[0].host == HOST
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Bedroom"
    assert result["data"] == {}
    assert result["options"] == {"calibration": DEFAULT_CALIBRATION}
    assert result["result"].unique_id == UNIQUE_ID


async def test_flow_form_as_the_frontend_gets_it(
    hass: HomeAssistant, hass_client: ClientSessionGenerator
) -> None:
    """The form lists the WLED lights not yet set up, by device name, in a select."""
    await setup_entry(hass)
    kitchen = add_wled(hass, unique_id="112233445566")
    devices = dr.async_get(hass)
    [device] = dr.async_entries_for_config_entry(devices, kitchen.entry_id)
    devices.async_update_device(device.id, name_by_user="Kitchen cabinet")
    hall = MockConfigEntry(
        domain="wled", unique_id="665544332211", title="Hall", data={"host": HOST}
    )
    hall.add_to_hass(hass)
    assert await async_setup_component(hass, "config", {})
    client = await hass_client()
    response = await client.post(
        "/api/config/config_entries/flow", json={"handler": DOMAIN}
    )
    [field] = (await response.json())["data_schema"]
    assert field["name"] == "wled_entry" and field["required"]
    assert field["selector"]["select"]["options"] == [
        {"value": hall.entry_id, "label": "Hall"},
        {"value": kitchen.entry_id, "label": "Kitchen cabinet"},
    ]


async def test_flow_needs_the_wled_integration(hass: HomeAssistant) -> None:
    """Without a WLED light there's nothing to pick."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "no_wled"


async def test_flow_wled_entry_gone(hass: HomeAssistant) -> None:
    """A WLED entry deleted while the form is open can't be reached."""
    wled = add_wled(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with patch.object(hass.config_entries, "async_get_entry", return_value=None):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"wled_entry": wled.entry_id}
        )
    assert result["errors"] == {"base": "cannot_connect"}


@pytest.mark.parametrize(
    ("outcome", "error"),
    [
        (WledError("x"), "cannot_connect"),
        ((INFO, {}, {Problem.NO_WHITE}), "no_white"),
        ((INFO, {}, {Problem.REALTIME_OFF, Problem.AUTO_WHITE}), "realtime_off"),
    ],
)
async def test_flow_errors(
    hass: HomeAssistant, probe: AsyncMock, outcome: Any, error: str
) -> None:
    """A light that can't show the sunrise is refused until it's fixed; other settings don't block."""
    wled = add_wled(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    if isinstance(outcome, Exception):
        probe.side_effect = outcome
    else:
        probe.return_value = outcome
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"wled_entry": wled.entry_id}
    )
    assert result["errors"] == {"base": error}
    probe.side_effect, probe.return_value = None, (INFO, {}, {Problem.AUTO_WHITE})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"wled_entry": wled.entry_id}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_flow_all_configured(hass: HomeAssistant) -> None:
    """With every light set up, there's nothing to pick."""
    await setup_entry(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert (
        result["type"] is FlowResultType.ABORT and result["reason"] == "all_configured"
    )


async def test_flow_already_configured(hass: HomeAssistant) -> None:
    """A light set up elsewhere while the form is open is set up once."""
    wled = add_wled(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    sunrise_entry(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"wled_entry": wled.entry_id}
    )
    assert (
        result["type"] is FlowResultType.ABORT
        and result["reason"] == "already_configured"
    )


async def test_options_flow_reloads(hass: HomeAssistant) -> None:
    """New calibration takes effect through a reload."""
    entry = await setup_entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"calibration": CALIBRATION}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.runtime_data.weights == (1, 2, 3, 4)


async def test_entities_and_device(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """One device per light, named after it, with its entities."""
    entry = await setup_entry(hass)
    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert device.identifiers == {(DOMAIN, UNIQUE_ID)}
    assert device.name == "Bedroom Sunrise"
    entries = er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    assert {e.entity_id: e.unique_id for e in entries} == {
        entity_id: f"{UNIQUE_ID}_{key}" for entity_id, (key, _, _) in ENTITIES.items()
    }
    assert {e.device_id for e in entries} == {device.id}
    for entity_id, (_, name, value) in ENTITIES.items():
        current = hass.states.get(entity_id)
        assert current is not None
        assert (current.name, current.state) == (name, value)
    categories = {e.entity_id: e.entity_category for e in entries if e.entity_category}
    assert categories == {
        "number.bedroom_sunrise_duration": EntityCategory.CONFIG,
        "number.bedroom_sunrise_peak_brightness": EntityCategory.CONFIG,
        OUTCOME: EntityCategory.DIAGNOSTIC,
    }
    duration = hass.states.get("number.bedroom_sunrise_duration")
    assert duration is not None
    assert duration.attributes["device_class"] == "duration"
    assert duration.attributes["unit_of_measurement"] == "min"
    outcome = hass.states.get(OUTCOME)
    assert outcome is not None
    assert outcome.attributes["device_class"] == "enum"
    assert outcome.attributes["options"] == list(Outcome)


async def test_only_stale_devices_can_be_deleted(hass: HomeAssistant) -> None:
    """The current device stays; any other of the entry's devices can go."""
    entry = await setup_entry(hass)
    devices = dr.async_get(hass)
    [current] = dr.async_entries_for_config_entry(devices, entry.entry_id)
    stale = devices.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "old")}
    )
    assert await async_remove_config_entry_device(hass, entry, stale)
    assert not await async_remove_config_entry_device(hass, entry, current)


async def test_switch_and_settings(hass: HomeAssistant, runs: list[FakeRun]) -> None:
    """The switch plays a sunrise with the device's settings and stops it."""
    await setup_entry(hass)
    await call(hass, "number", "set_value", "number.bedroom_sunrise_duration", value=20)
    await call(hass, "switch", "turn_on", SWITCH)
    [run] = runs
    assert run.client.host == HOST
    assert run.spec == RunSpec(duration_s=20 * 60)
    assert run.params.peak == 1.0 and run.params.weights == tuple(
        DEFAULT_CALIBRATION.values()
    )
    assert state(hass, SWITCH) == "on" and state(hass, PROGRESS) == "0.0"
    run.progress(0.5)
    assert state(hass, PROGRESS) == "50.0"
    await call(hass, "switch", "turn_on", SWITCH)
    assert len(runs) == 1
    with pytest.raises(HomeAssistantError, match="already running"):
        await call(hass, "button", "press", "button.bedroom_sunrise_preview")
    await call(hass, "switch", "turn_off", SWITCH)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert state(hass, SWITCH) == "off" and state(hass, PROGRESS) == "unknown"
    assert state(hass, OUTCOME) == "stopped"


async def test_start_action(hass: HomeAssistant, runs: list[FakeRun]) -> None:
    """wled_sunrise.start takes minutes and percent, defaulting to the device's settings."""
    await setup_entry(hass)
    await call(hass, DOMAIN, "start", SWITCH, duration=5, peak=50)
    assert runs[-1].spec.duration_s == 300 and runs[-1].params.peak == 0.5
    await end(hass, runs[-1], Outcome.COMPLETED)
    assert state(hass, OUTCOME) == "completed"
    await call(hass, DOMAIN, "start", SWITCH)
    assert runs[-1].spec.duration_s == 15 * 60 and runs[-1].params.peak == 1.0


async def test_preview(hass: HomeAssistant, runs: list[FakeRun]) -> None:
    """Preview plays a one-minute sunrise, holds it, then restores the light."""
    await setup_entry(hass)
    await call(hass, "button", "press", "button.bedroom_sunrise_preview")
    assert runs[-1].spec == RunSpec(duration_s=60, hold_s=5)


@pytest.mark.parametrize("failure", [WledError("gone"), RuntimeError("bug")])
async def test_run_fails(
    hass: HomeAssistant, runs: list[FakeRun], failure: Exception
) -> None:
    """A failed run ends as an error and frees the light."""
    entry = await setup_entry(hass)
    await call(hass, DOMAIN, "start", SWITCH)
    await end(hass, runs[-1], failure)
    assert state(hass, OUTCOME) == "error" and state(hass, SWITCH) == "off"
    assert entry.runtime_data.last_error == (
        "gone" if isinstance(failure, WledError) else None
    )


async def test_start_checks_the_light(
    hass: HomeAssistant, probe: AsyncMock, runs: list[FakeRun]
) -> None:
    """Each start checks the light: unreachable or unable fails, and settings become repairs."""
    entry = await setup_entry(hass)
    issues = ir.async_get(hass)
    probe.side_effect = WledError("down")
    with pytest.raises(
        HomeAssistantError, match="Could not reach the WLED device at 192.0.2.7"
    ):
        await call(hass, DOMAIN, "start", SWITCH)
    probe.side_effect, probe.return_value = (
        None,
        (INFO, {}, {Problem.REALTIME_OFF, Problem.GAMMA_APPLIED}),
    )
    with pytest.raises(HomeAssistantError, match="Receive UDP realtime is off"):
        await call(hass, DOMAIN, "start", SWITCH)
    assert runs == []
    realtime = issues.async_get_issue(DOMAIN, f"realtime_off_{entry.entry_id}")
    gamma = issues.async_get_issue(DOMAIN, f"gamma_applied_{entry.entry_id}")
    assert realtime is not None and realtime.severity is ir.IssueSeverity.ERROR
    assert gamma is not None and gamma.severity is ir.IssueSeverity.WARNING
    probe.return_value = (INFO, {}, {Problem.GAMMA_APPLIED})
    await call(hass, DOMAIN, "start", SWITCH)
    assert len(runs) == 1
    assert issues.async_get_issue(DOMAIN, f"realtime_off_{entry.entry_id}") is None
    assert issues.async_get_issue(DOMAIN, f"gamma_applied_{entry.entry_id}") is not None


async def test_setup_checks_the_light(hass: HomeAssistant, probe: AsyncMock) -> None:
    """Setup retries an unreachable light, refuses one without white, and raises repairs."""
    add_wled(hass)
    entry = sunrise_entry(hass)
    probe.side_effect = WledError("down")
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    probe.side_effect, probe.return_value = None, (INFO, {}, {Problem.NO_WHITE})
    await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    probe.return_value = (INFO, {}, {Problem.MAIN_SEGMENT_ONLY})
    await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED
    assert (
        ir.async_get(hass).async_get_issue(
            DOMAIN, f"main_segment_only_{entry.entry_id}"
        )
        is not None
    )


async def test_blocked_stream_raises_a_repair(
    hass: HomeAssistant, runs: list[FakeRun]
) -> None:
    """A stream that never arrives raises a repair, cleared by one that does, and by removing the entry."""
    entry = await setup_entry(hass)
    issues = ir.async_get(hass)
    issue_id = f"stream_blocked_{entry.entry_id}"
    await call(hass, DOMAIN, "start", SWITCH)
    runs[-1].live_confirmed = False
    await end(hass, runs[-1], WledNotLive("blocked"))
    issue = issues.async_get_issue(DOMAIN, issue_id)
    assert issue is not None and issue.translation_placeholders == {
        "name": "Bedroom",
        "host": HOST,
    }
    assert (
        state(hass, OUTCOME) == "error" and entry.runtime_data.last_error == "blocked"
    )

    await call(hass, DOMAIN, "start", SWITCH)
    await end(hass, runs[-1], Outcome.COMPLETED)
    assert issues.async_get_issue(DOMAIN, issue_id) is None

    await call(hass, DOMAIN, "start", SWITCH)
    runs[-1].live_confirmed = False
    await end(hass, runs[-1], WledNotLive("blocked"))
    await hass.config_entries.async_remove(entry.entry_id)
    assert issues.async_get_issue(DOMAIN, issue_id) is None


async def test_unload_cancels_the_run(hass: HomeAssistant, runs: list[FakeRun]) -> None:
    """Unloading cancels the running sunrise, which restores the light."""
    entry = await setup_entry(hass)
    coordinator = entry.runtime_data
    await call(hass, "switch", "turn_on", SWITCH)
    assert coordinator.running
    await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert runs[-1].ended.cancelled() and not coordinator.running


async def test_follows_the_wled_integration(
    hass: HomeAssistant, runs: list[FakeRun]
) -> None:
    """The light is found by MAC in the WLED integration, at whatever address it has now."""
    entry = sunrise_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR

    add_wled(hass, unique_id="AABBCCDDEEFF", host="wled-new.local")
    add_wled(hass, unique_id="001122334455", host="someone-else.local")
    await hass.config_entries.async_reload(entry.entry_id)
    await call(hass, DOMAIN, "start", SWITCH)
    assert runs[-1].client.host == "wled-new.local"


async def test_wled_gone_while_loaded(hass: HomeAssistant, runs: list[FakeRun]) -> None:
    """A light that left the WLED integration can't start."""
    await setup_entry(hass)
    [wled] = hass.config_entries.async_entries("wled")
    hass.config_entries.async_update_entry(wled, unique_id="001122334455")
    with pytest.raises(HomeAssistantError, match="isn't in the WLED integration"):
        await call(hass, DOMAIN, "start", SWITCH)
    assert runs == []


async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    probe: AsyncMock,
) -> None:
    """Diagnostics show the settings, the last run and the light's report, without its address."""
    entry = await setup_entry(hass)
    probe.return_value = (
        INFO,
        {"if": {"live": {"en": True, "mso": True}}},
        {Problem.MAIN_SEGMENT_ONLY},
    )
    assert await get_diagnostics_for_config_entry(hass, hass_client, entry) == {
        "options": {"calibration": DEFAULT_CALIBRATION},
        "settings": {"duration_min": 15.0, "peak_pct": 100.0},
        "state": {"progress": None, "last_outcome": None},
        "running": False,
        "last_error": None,
        "device": {
            "info": {**INFO, "ip": "**REDACTED**", "mac": "**REDACTED**"},
            "realtime": {"en": True, "mso": True},
            "problems": ["main_segment_only"],
        },
    }
    probe.side_effect = WledError("down")
    result = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert result["device"] == {"error": "down"}
    [wled] = hass.config_entries.async_entries("wled")
    hass.config_entries.async_update_entry(wled, unique_id="001122334455")
    result = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert result["device"] == {"error": "not in the WLED integration"}
