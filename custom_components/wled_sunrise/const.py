from __future__ import annotations

from .model import DEFAULT_LUX

DOMAIN = "wled_sunrise"

CONF_WLED_ENTRY = "wled_entry"
CONF_ALARM_ENTITY = "alarm_entity"
CONF_PRESENCE_ENTITY = "presence_entity"
CONF_CLOCK_PACKAGES = "clock_packages"
CONF_CALIBRATION = "calibration"
CONF_LUX = ("lux_red", "lux_green", "lux_blue", "lux_white")

DEFAULT_CLOCK_PACKAGES = [
    "com.google.android.deskclock",
    "com.sec.android.app.clockpackage",
    "com.android.deskclock",
    "com.oneplus.deskclock",
    "com.coloros.alarmclock",
    "com.urbandroid.sleep",
    "droom.sleepIfUCan",
]
DEFAULT_CALIBRATION = dict(zip(CONF_LUX, DEFAULT_LUX))

DEFAULT_DURATION_MIN = 15.0
DEFAULT_FINISH_OFFSET_MIN = 0.0
DEFAULT_PEAK_PCT = 100.0

PREVIEW_S = 60.0
PREVIEW_HOLD_S = 5.0
