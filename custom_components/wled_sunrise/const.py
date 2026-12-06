"""Constants for WLED Sunrise."""

from .model import DEFAULT_LUX

DOMAIN = "wled_sunrise"
WLED_DOMAIN = "wled"

CONF_WLED_ENTRY = "wled_entry"
CONF_CALIBRATION = "calibration"
CONF_LUX = ("lux_red", "lux_green", "lux_blue", "lux_white")

DEFAULT_CALIBRATION = dict(zip(CONF_LUX, DEFAULT_LUX, strict=True))

DEFAULT_DURATION_MIN = 15.0
DEFAULT_PEAK_PCT = 100.0

PREVIEW_S = 60.0
PREVIEW_HOLD_S = 5.0

ISSUE_STREAM_BLOCKED = "stream_blocked"
