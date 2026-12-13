# WLED Sunrise

A Home Assistant integration that plays a slow, flicker-free sunrise on a WLED **RGBW** strip. It runs on stock
WLED firmware: Home Assistant renders each frame and streams it to the controller over DDP (WLED's UDP realtime
input). Nothing is flashed or compiled.

It doesn't decide *when*. Start a sunrise from an automation; [an example timed to an Android alarm](#timing-it-to-an-android-alarm)
is below.

## Why not WLED's own Sunrise effect

- Color and brightness are coupled. Its brightness comes from WLED's global brightness, so it can't be
  shaped alongside the color.
- It ignores the white channel.
- At the dim start, one 8-bit step of the whole strip is a visible jump: going from code 3 to 4 is +33%.

## How this one stays smooth

- **Every pixel and every channel has its own target**, stored as a float and quantized separately. Within each
  8-bit step, pixels cross one at a time, from the center outward. Parallel strips and the two halves of each
  strip take turns, so a single code step spreads into hundreds of tiny ones.
- **Nothing ever dims.** Every channel of every pixel only goes up, so there is no twinkle or shimmer.
- **The sun is in the middle.** The edges of each segment trail the center, then catch up by the end.
- **Brightness rises exponentially**, which looks steady to the eye. It's normalized by the measured lux of each
  channel, so a color shift never shows as a brightness change.
- **The palette is ember red → red-orange → golden → warm white → neutral → every channel at full**, with the
  white LEDs taking over from the warm-white stage. It stays pure red until red is about 30 codes, so the first
  green steps are small hue changes rather than pops.
- WLED's global brightness stays at 255 and gamma is bypassed for realtime data. Below 255, WLED would round
  the white channel to 7 bits.

## Requirements

- Home Assistant 2026.12 or newer.
- The light set up in Home Assistant's **WLED** integration. This integration takes the controller's address
  from it, matching by MAC address.
- A WLED controller driving an RGBW strip. This was built on WLED 16 with a QuinLED Dig-Quad driving two
  parallel strips. Any WLED version with DDP support (0.13 or newer) should work.
- In WLED **Config → Sync Interfaces → Realtime**: *Receive UDP realtime* on and *Skip gamma correction* on
  (both are the defaults). *Use main segment only* off.
- In WLED **Config → LED Preferences**: *Auto-calculate white channel from RGB* set to **None**.
- UDP port 4048 from Home Assistant to the controller. Check your firewall if they're on different VLANs.
- Each WLED segment is treated as one strip, and the sun rises in the middle of each. For two parallel strips,
  use two segments.

## Install

**HACS (Marketplace).** Open the three-dot menu → *Custom repositories*, add
`https://github.com/dustin-johnson/ha-wled-sunrise` with type *Integration*, then download **WLED Sunrise** and
restart Home Assistant.

**Manual.** Copy `custom_components/wled_sunrise` into your `config/custom_components/` and restart.

Then go to **Settings → Devices & services → Add integration → WLED Sunrise** and pick the light. The integration
reads the controller's settings and refuses a light without a white channel or with realtime input off. Any other
setting that would distort the sunrise becomes a repair. Settings are checked again whenever a sunrise starts, so
a repair clears once it's fixed in WLED.

## Entities

Each light gets a device named after it, such as *Bedroom Sunrise*, with these entities:

| Entity | |
| --- | --- |
| *Bedroom Sunrise* (switch) | On while a sunrise is running. Turn on to start one now; turn off to stop it and put the light back as it was. |
| **Preview** (button) | The whole sunrise in one minute, a five-second hold, then the light is restored. Use it to check that the setup works. |
| **Duration** (number) | Minutes, 1–60. Default 15. Used by the switch, and by the action when it's given no duration. |
| **Peak brightness** (number) | Percent of full drive at the end, 1–100. Default 80. |
| **Progress** (sensor) | Percent while running. |
| **Last outcome** (diagnostic sensor) | How the last sunrise ended: completed, stopped, interrupted or error. Errors are logged. |

The settings are restored after a restart. A sunrise that's running when Home Assistant stops is stopped, and
the light is put back as it was.

### How a sunrise ends

- **Completed:** the light stays at the final color as an ordinary WLED solid color. Turn it off however you
  normally would.
- **Stopped** with the switch: the light goes back to its state before the sunrise.
- **Interrupted:** a change to the light from anywhere else (the WLED app, Home Assistant, a button) ends the
  sunrise, and your change stays.

## Actions

```yaml
action: wled_sunrise.start
target:
  entity_id: switch.bedroom_sunrise
data:
  duration: 20   # minutes; optional, defaults to the Duration entity
  peak: 80       # percent; optional
```

To stop a sunrise and restore the light, turn the switch off.

## Timing it to an Android alarm

Android keeps a single "next alarm" slot for the whole phone. Calendar reminders and other apps use it too, so
the companion app's *Next alarm* sensor often shows a reminder instead of your wake-up alarm, and its allow list
only freezes the sensor while a reminder holds the slot. This template sensor remembers the last alarm reported
by a clock app instead:

- A report from a clock app sets the alarm.
- A report from another app that's **earlier** than the remembered alarm only hides it, so the alarm is kept.
- A report from another app that's **later** means the clock alarm is gone, since it would otherwise be next.
- No alarm (the sensor is `unavailable`) clears it.

Leave the companion app's allow list for the Next alarm sensor empty, and add this to `configuration.yaml`,
replacing `sensor.phone_next_alarm`:

```yaml
template:
  - triggers:
      - trigger: state
        entity_id: sensor.phone_next_alarm
        not_to: unknown
    sensor:
      - name: Clock alarm
        unique_id: clock_alarm
        device_class: timestamp
        state: >
          {% set clocks = ['com.google.android.deskclock', 'com.sec.android.app.clockpackage',
                           'com.android.deskclock', 'com.oneplus.deskclock', 'com.coloros.alarmclock',
                           'com.urbandroid.sleep', 'droom.sleepIfUCan'] %}
          {% set report = trigger.to_state %}
          {% set when = as_datetime(report.state, none) if report is not none else none %}
          {% set package = report.attributes.get('Package') if report is not none else none %}
          {% set kept = as_datetime(this.state, none) %}
          {% set kept = kept if kept is not none and kept > now() else none %}
          {% if when is none %}{{ none }}
          {% elif package in clocks %}{{ when.isoformat() }}
          {% elif kept is not none and when <= kept %}{{ kept.isoformat() }}
          {% else %}{{ none }}
          {% endif %}
```

Then an automation that starts the sunrise so it peaks as the alarm rings. Keep the offset and the duration
equal. The light-off condition stops a second alarm from restarting a finished sunrise:

```yaml
alias: Sunrise before the alarm
triggers:
  - trigger: time
    at:
      entity_id: sensor.clock_alarm
      offset: "-00:15:00"
conditions:
  - condition: state
    entity_id: person.you
    state: home
  - condition: state
    entity_id: light.bedroom
    state: "off"
actions:
  - action: wled_sunrise.start
    target:
      entity_id: switch.bedroom_sunrise
    data:
      duration: 15
```

## Calibration

The defaults are pillow-level lux readings from the author's valance, measured with one channel of the whole
strip at full. Your strip, diffuser and room will differ. To measure your own, darken the room, open a light
meter app on your phone at your pillow, and run:

```sh
python tools/sunrise.py lux --host <wled-address>
```

It shows black, then red, green, blue and white each at full, then all four, and prints a timeline to match
against the meter's graph. It then puts the light back. Enter each channel's reading minus the black reading in
the integration's options under **Brightness calibration**. Only the ratios matter.

`tools/sunrise.py` also has `sim`, which prints smoothness metrics for a set of parameters, and `stream`, which
plays a sunrise from your computer, for example `--speed 10` to watch a 15-minute sunrise in 90 seconds. Ctrl+C
stops it and restores the light. It needs Python 3.14 and `pip install aiohttp`.

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| Preview turns the light off for a few seconds, then puts it back, and a repair appears | UDP 4048 from Home Assistant to the controller is blocked. Allow it in your firewall. HTTP getting through doesn't mean UDP does. |
| The end of the sunrise looks too white or too cold | Auto-white is on in LED Preferences. A repair says so. |
| The start steps visibly | *Skip gamma correction* is off in Sync Interfaces. A repair says so. |
| The sunrise stops after a few seconds | Something else changed the light, such as an automation, or another realtime source took over. *Last outcome* shows *interrupted*. |
| WLED Sunrise fails to load | The light isn't in the WLED integration. Add it there, then reload WLED Sunrise. It finds the light by MAC address, so re-adding the WLED entry is fine. |
| WLED Sunrise keeps retrying setup | The controller is unreachable. It loads once the controller answers. |

The integration's diagnostics download includes the settings, the last error and what the controller reports
about itself.

## Development

```sh
pip install -r requirements_test.txt
pytest --cov
mypy
ruff check && ruff format --check
```

This tests against the latest Home Assistant. The oldest supported version is `homeassistant` in `hacs.json`;
to test it, also install `pytest-homeassistant==` that version. CI runs the tests weekly against the oldest
supported version, the latest release and the current beta. A test fails if Home Assistant reports the
integration for using a deprecated API.

## License

MIT
