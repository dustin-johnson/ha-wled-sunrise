"""One light's sunrise: its settings, the running playback, and the state its entities show."""

import asyncio
from dataclasses import dataclass, replace
from functools import partial
import logging
from typing import override

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError, HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import (
    DeviceEntryType,
    DeviceInfo,
    format_mac,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_CALIBRATION,
    CONF_LUX,
    DEFAULT_CALIBRATION,
    DEFAULT_DURATION_MIN,
    DEFAULT_PEAK_PCT,
    DOMAIN,
    ISSUE_STREAM_BLOCKED,
    WLED_DOMAIN,
)
from .model import Params, Renderer
from .player import Outcome, Playback, RunSpec
from .wled import (
    BLOCKING,
    Problem,
    WledClient,
    WledError,
    WledNotLive,
    gamma_table,
    probe,
)

_LOGGER = logging.getLogger(__name__)

type SunriseConfigEntry = ConfigEntry[SunriseCoordinator]

SETTING_ISSUES = tuple(
    p for p in Problem if p is not Problem.NO_WHITE
)  # NO_WHITE fails setup instead
ISSUES = (ISSUE_STREAM_BLOCKED, *SETTING_ISSUES)


def issue_id(key: str, entry: ConfigEntry) -> str:
    """Repair issue id for this entry."""
    return f"{key}_{entry.entry_id}"


@dataclass(frozen=True, kw_only=True)
class SunriseState:
    """What the entities show."""

    progress: float | None = None  # 0..1 while running
    last_outcome: Outcome | None = None


@dataclass(frozen=True, kw_only=True)
class Settings:
    """Used by a sunrise started without its own; the number entities restore them."""

    duration_min: float = DEFAULT_DURATION_MIN
    peak_pct: float = DEFAULT_PEAK_PCT


class SunriseCoordinator(DataUpdateCoordinator[SunriseState]):
    """Starts and stops sunrises on one WLED light, and pushes their progress to the entities."""

    config_entry: SunriseConfigEntry

    def __init__(self, hass: HomeAssistant, entry: SunriseConfigEntry) -> None:
        """Set up from the entry's calibration; nothing is running yet."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=entry.title,
            update_interval=None,
            always_update=False,
        )
        assert entry.unique_id is not None  # the config flow sets the MAC
        self.mac = entry.unique_id
        cal = entry.options.get(CONF_CALIBRATION, DEFAULT_CALIBRATION)
        red, green, blue, white = (float(cal[k]) for k in CONF_LUX)
        self.weights = (red, green, blue, white)
        self.settings = Settings()
        self.last_error: str | None = None
        self.data = SunriseState()
        self.device_info = DeviceInfo(
            identifiers={(DOMAIN, self.mac)},
            entry_type=DeviceEntryType.SERVICE,
            translation_key="sunrise",
            translation_placeholders={"name": entry.title},
        )
        self._playback: Playback | None = None
        self._start_lock = asyncio.Lock()

    @property
    def host(self) -> str | None:
        """The WLED integration's address for the light with this entry's MAC."""
        for wled in self.hass.config_entries.async_entries(WLED_DOMAIN):
            if wled.unique_id and format_mac(wled.unique_id) == self.mac:
                return str(wled.data[CONF_HOST])
        return None

    @property
    def running(self) -> bool:
        """Whether a sunrise is playing."""
        return self._playback is not None

    def client(self, host: str) -> WledClient:
        """A client for the light, on Home Assistant's shared HTTP session."""
        return WledClient(async_get_clientsession(self.hass), host)

    @override
    async def _async_setup(self) -> None:
        if (host := self.host) is None:
            raise ConfigEntryError(
                translation_domain=DOMAIN, translation_key="wled_missing"
            )
        try:
            _, _, problems = await probe(self.client(host))
        except WledError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"host": host},
            ) from err
        if Problem.NO_WHITE in problems:
            raise ConfigEntryError(
                translation_domain=DOMAIN, translation_key=Problem.NO_WHITE
            )
        self._async_update_issues(problems)

    @override
    async def _async_update_data(self) -> SunriseState:
        return self.data

    async def async_start(
        self,
        duration_s: float,
        peak_pct: float | None = None,
        *,
        hold_s: float | None = None,
    ) -> None:
        """Check the light, then play a sunrise in the background."""
        async with self._start_lock:
            if self._playback is not None:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="already_running"
                )
            if (host := self.host) is None:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="wled_missing"
                )
            client = self.client(host)
            try:
                _, cfg, problems = await probe(client)
            except WledError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="cannot_connect",
                    translation_placeholders={"host": host},
                ) from err
            self._async_update_issues(problems)
            if blocking := sorted(problems & BLOCKING):
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key=blocking[0]
                )
            peak = self.settings.peak_pct if peak_pct is None else peak_pct
            playback = Playback(
                client,
                partial(Renderer, Params(peak=peak / 100, weights=self.weights)),
                RunSpec(duration_s=duration_s, hold_s=hold_s),
                gamma=gamma_table(cfg),
                on_progress=self._async_on_progress,
            )
            self._playback = playback
            self.config_entry.async_create_background_task(
                self.hass, self._async_play(playback, host), f"{DOMAIN} {self.name}"
            )
            self.async_set_updated_data(replace(self.data, progress=0.0))

    @callback
    def async_stop(self) -> None:
        """Stop the sunrise and restore the light."""
        if self._playback is not None:
            self._playback.stop()

    async def _async_play(self, playback: Playback, host: str) -> None:
        stream_issue = issue_id(ISSUE_STREAM_BLOCKED, self.config_entry)
        self.last_error = None
        try:
            outcome = await playback.run()
        except WledNotLive as err:
            outcome = self._failed(err)
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                stream_issue,
                is_fixable=False,
                severity=ir.IssueSeverity.ERROR,
                translation_key=ISSUE_STREAM_BLOCKED,
                translation_placeholders={
                    "name": self.config_entry.title,
                    "host": host,
                },
            )
        except WledError as err:
            outcome = self._failed(err)
        except Exception:
            _LOGGER.exception("%s: sunrise failed", self.name)
            outcome = Outcome.ERROR
        finally:
            self._playback = None
        if playback.live_confirmed:
            ir.async_delete_issue(self.hass, DOMAIN, stream_issue)
        self.async_set_updated_data(SunriseState(last_outcome=outcome))

    def _failed(self, err: WledError) -> Outcome:
        self.last_error = str(err)
        _LOGGER.warning("%s: sunrise failed: %s", self.name, err)
        return Outcome.ERROR

    @callback
    def _async_on_progress(self, progress: float) -> None:
        self.async_set_updated_data(replace(self.data, progress=progress))

    @callback
    def _async_update_issues(self, problems: set[Problem]) -> None:
        for problem in SETTING_ISSUES:
            key = issue_id(problem, self.config_entry)
            if problem not in problems:
                ir.async_delete_issue(self.hass, DOMAIN, key)
                continue
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                key,
                is_fixable=False,
                severity=ir.IssueSeverity.ERROR
                if problem in BLOCKING
                else ir.IssueSeverity.WARNING,
                translation_key=problem,
                translation_placeholders={"name": self.config_entry.title},
            )
