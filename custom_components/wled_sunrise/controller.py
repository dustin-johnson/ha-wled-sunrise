"""Per-device state: settings and the running sunrise."""
from __future__ import annotations

from collections.abc import Callable
import contextlib
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo, format_mac

from .const import (
    CONF_CALIBRATION,
    CONF_LUX,
    DEFAULT_CALIBRATION,
    DEFAULT_DURATION_MIN,
    DEFAULT_PEAK_PCT,
    DOMAIN,
    PREVIEW_HOLD_S,
    PREVIEW_S,
)
from .model import Params, Renderer
from .player import Playback, RunSpec
from .wled import WledNotLive

_LOGGER = logging.getLogger(__name__)


class SunriseController:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        cal = entry.options.get(CONF_CALIBRATION, DEFAULT_CALIBRATION)
        self.weights = tuple(float(cal.get(k, DEFAULT_CALIBRATION[k])) for k in CONF_LUX)

        self.duration_min = DEFAULT_DURATION_MIN
        self.peak_pct = DEFAULT_PEAK_PCT

        self.progress: float | None = None
        self.last_outcome: str | None = None
        self.last_error: str | None = None

        self._run: Playback | None = None
        self._listeners: set[Callable[[], None]] = set()

    @property
    def host(self) -> str | None:
        """The address the WLED integration has for the light with this entry's MAC."""
        for wled in self.hass.config_entries.async_entries("wled"):
            if wled.unique_id and format_mac(wled.unique_id) == self.entry.unique_id:
                return wled.data.get(CONF_HOST)
        return None

    @staticmethod
    def stream_blocked_issue(entry: ConfigEntry) -> str:
        return f"stream_blocked_{entry.entry_id}"

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(identifiers={(DOMAIN, self.entry.unique_id)}, name=f"{self.entry.title} Sunrise",
                          entry_type=DeviceEntryType.SERVICE)

    @property
    def running(self) -> bool:
        return self._run is not None

    @callback
    def async_add_listener(self, update: Callable[[], None]) -> Callable[[], None]:
        self._listeners.add(update)
        return lambda: self._listeners.discard(update)

    @callback
    def _notify(self) -> None:
        for update in list(self._listeners):
            update()

    async def async_shutdown(self) -> None:
        if run := self._run:
            run.stop()
            await self.hass.async_add_executor_job(run.join, 5)
        self._run = None

    @callback
    def async_set(self, **settings: float) -> None:
        for name, value in settings.items():
            setattr(self, name, value)
        self._notify()

    @callback
    def async_preview(self) -> None:
        self.async_start_run(PREVIEW_S, hold_s=PREVIEW_HOLD_S)

    @callback
    def async_start_run(self, duration_s: float, peak_pct: float | None = None, hold_s: float | None = None) -> None:
        if self._run is not None:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="already_running")
        if (host := self.host) is None:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="wled_missing")
        params = Params(peak=(peak_pct or self.peak_pct) / 100, weights=self.weights)
        run = Playback(host, lambda segments: Renderer(params, segments), RunSpec(duration_s=duration_s, hold_s=hold_s))
        run.on_progress = lambda p: self._threadsafe(self._on_progress, run, p)
        run.on_done = lambda outcome, err: self._threadsafe(self._on_done, run, outcome, err)
        self._run = run
        self.progress = 0.0
        self.last_outcome = self.last_error = None
        run.start()
        self._notify()

    @callback
    def async_stop_run(self) -> None:
        if self._run is not None:
            self._run.stop()

    def _threadsafe(self, func: Callable, *args) -> None:
        with contextlib.suppress(RuntimeError):  # event loop already closed
            self.hass.loop.call_soon_threadsafe(func, *args)

    @callback
    def _on_progress(self, run: Playback, progress: float) -> None:
        if run is self._run:
            self.progress = progress
            self._notify()

    @callback
    def _on_done(self, run: Playback, outcome: str, err: Exception | None) -> None:
        if run is not self._run:
            return
        self._run = None
        self.progress = None
        self.last_outcome = outcome
        if err is not None:
            self.last_error = str(err)
            _LOGGER.warning("%s: sunrise failed: %s", self.entry.title, err)
        issue_id = self.stream_blocked_issue(self.entry)
        if isinstance(err, WledNotLive):
            ir.async_create_issue(
                self.hass, DOMAIN, issue_id, is_fixable=False, severity=ir.IssueSeverity.ERROR,
                translation_key="stream_blocked", translation_placeholders={"name": self.entry.title, "host": run.host},
            )
        elif run.live_confirmed:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
        self._notify()
