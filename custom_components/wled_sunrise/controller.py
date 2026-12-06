"""Per-device state: settings, the remembered clock alarm, the schedule and the running sunrise."""
from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, STATE_HOME, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.event import async_track_point_in_time, async_track_state_change_event
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .alarm import AlarmTracker
from .const import (
    CONF_ALARM_ENTITY,
    CONF_CALIBRATION,
    CONF_CLOCK_PACKAGES,
    CONF_LUX,
    CONF_PRESENCE_ENTITY,
    CONF_WLED_ENTRY,
    DEFAULT_CALIBRATION,
    DEFAULT_CLOCK_PACKAGES,
    DEFAULT_DURATION_MIN,
    DEFAULT_FINISH_OFFSET_MIN,
    DEFAULT_PEAK_PCT,
    DOMAIN,
    PREVIEW_HOLD_S,
    PREVIEW_S,
)
from .model import Params
from .renderer import RunSpec, SunriseRun, WledNotLive

_LOGGER = logging.getLogger(__name__)

SKIPPED_AWAY = "skipped_away"


class SunriseController:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        opts = entry.options
        self.alarm_entity: str | None = opts.get(CONF_ALARM_ENTITY)
        self.presence_entity: str | None = opts.get(CONF_PRESENCE_ENTITY)
        self.tracker = AlarmTracker(tuple(opts.get(CONF_CLOCK_PACKAGES, DEFAULT_CLOCK_PACKAGES)))
        cal = opts.get(CONF_CALIBRATION, DEFAULT_CALIBRATION)
        self.weights = tuple(float(cal.get(k, DEFAULT_CALIBRATION[k])) for k in CONF_LUX)

        self.duration_min = DEFAULT_DURATION_MIN
        self.finish_offset_min = DEFAULT_FINISH_OFFSET_MIN
        self.peak_pct = DEFAULT_PEAK_PCT
        self.wake_enabled = True

        self.next_start: datetime | None = None
        self.progress: float | None = None
        self.last_outcome: str | None = None
        self.last_error: str | None = None

        self._run: SunriseRun | None = None
        self._fired_alarm: datetime | None = None
        self._listeners: set[Callable[[], None]] = set()
        self._unsubs: list[Callable[[], None]] = []
        self._start_timer: Callable[[], None] | None = None
        self._expire_timer: Callable[[], None] | None = None
        self._store: Store[dict] = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}")

    @property
    def host(self) -> str:
        wled_id = self.entry.data.get(CONF_WLED_ENTRY)
        if wled_id and (wled := self.hass.config_entries.async_get_entry(wled_id)) and wled.data.get(CONF_HOST):
            return wled.data[CONF_HOST]
        return self.entry.data[CONF_HOST]

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            connections={(CONNECTION_NETWORK_MAC, self.entry.unique_id)},
            default_manufacturer="WLED",
            default_name=self.entry.title,
        )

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

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        if (raw := data.get("alarm")) and (when := dt_util.parse_datetime(raw)):
            self.tracker.alarm = dt_util.as_utc(when)
            self.tracker.expire(dt_util.utcnow())

    @callback
    def async_start(self) -> None:
        if self.alarm_entity:
            self._unsubs.append(async_track_state_change_event(self.hass, self.alarm_entity, self._alarm_event))
            if state := self.hass.states.get(self.alarm_entity):
                self._observe(state)
        self._reschedule()

    async def async_shutdown(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        self._cancel_timers()
        if run := self._run:
            run.stop()
            await self.hass.async_add_executor_job(run.join, 5)
        self._run = None

    @callback
    def async_set(self, **settings: float | bool) -> None:
        for name, value in settings.items():
            setattr(self, name, value)
        self._reschedule()

    def start_for(self, alarm: datetime) -> datetime:
        return alarm + timedelta(minutes=self.finish_offset_min - self.duration_min)

    @callback
    def _alarm_event(self, event: Event[EventStateChangedData]) -> None:
        if (state := event.data["new_state"]) is not None:
            self._observe(state)

    @callback
    def _observe(self, state: State) -> None:
        if state.state == STATE_UNAVAILABLE:
            when = None
        elif state.state == STATE_UNKNOWN or (when := dt_util.parse_datetime(state.state)) is None:
            return
        else:
            when = dt_util.as_utc(when)
        package = state.attributes.get("Package", state.attributes.get("package"))
        if self.tracker.observe(when, package, dt_util.utcnow()):
            self._save()
        self._reschedule()

    @callback
    def _save(self) -> None:
        alarm = self.tracker.alarm
        self._store.async_delay_save(lambda: {"alarm": alarm.isoformat() if alarm else None}, 1)

    @callback
    def _cancel_timers(self) -> None:
        for unsub in (self._start_timer, self._expire_timer):
            if unsub:
                unsub()
        self._start_timer = self._expire_timer = None

    @callback
    def _reschedule(self) -> None:
        self._cancel_timers()
        self.next_start = None
        alarm = self.tracker.alarm
        if alarm is not None:
            self._expire_timer = async_track_point_in_time(self.hass, self._alarm_passed, alarm)
            start = self.start_for(alarm)
            if self.wake_enabled and alarm != self._fired_alarm and start > dt_util.utcnow():
                self.next_start = start
                self._start_timer = async_track_point_in_time(self.hass, self._scheduled, start)
        self._notify()

    @callback
    def _alarm_passed(self, now: datetime) -> None:
        self._expire_timer = None
        if self.tracker.expire(now):
            self._save()
            self._reschedule()

    @callback
    def _scheduled(self, now: datetime) -> None:
        self._start_timer = None
        self._fired_alarm = self.tracker.alarm
        if not self._present():
            _LOGGER.info("%s: nobody home, skipping the sunrise", self.entry.title)
            self.last_outcome = SKIPPED_AWAY
        elif not self.running:
            self.async_start_run(self.duration_min * 60)
        self._reschedule()

    def _present(self) -> bool:
        if not self.presence_entity:
            return True
        state = self.hass.states.get(self.presence_entity)
        if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            return True  # waking an empty room beats missing a wake-up
        if state.domain == "zone":
            return state.state.isdigit() and int(state.state) > 0
        return state.state in (STATE_HOME, STATE_ON)

    @callback
    def async_preview(self) -> None:
        self.async_start_run(PREVIEW_S, hold_s=PREVIEW_HOLD_S)

    @callback
    def async_start_run(self, duration_s: float, peak_pct: float | None = None, hold_s: float | None = None) -> None:
        if self._run is not None:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="already_running")
        params = Params(peak=(peak_pct or self.peak_pct) / 100, weights=self.weights)
        run = SunriseRun(self.host, params, RunSpec(duration_s=duration_s, hold_s=hold_s))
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
        try:
            self.hass.loop.call_soon_threadsafe(func, *args)
        except RuntimeError:
            pass  # event loop already closed

    @callback
    def _on_progress(self, run: SunriseRun, progress: float) -> None:
        if run is self._run:
            self.progress = progress
            self._notify()

    @callback
    def _on_done(self, run: SunriseRun, outcome: str, err: Exception | None) -> None:
        if run is not self._run:
            return
        self._run = None
        self.progress = None
        self.last_outcome = outcome
        if err is not None:
            self.last_error = str(err)
            _LOGGER.warning("%s: sunrise failed: %s", self.entry.title, err)
        issue_id = f"stream_blocked_{self.entry.entry_id}"
        if isinstance(err, WledNotLive):
            ir.async_create_issue(
                self.hass, DOMAIN, issue_id, is_fixable=False, severity=ir.IssueSeverity.ERROR,
                translation_key="stream_blocked", translation_placeholders={"name": self.entry.title, "host": run.host},
            )
        elif run.live_confirmed:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
        self._notify()
