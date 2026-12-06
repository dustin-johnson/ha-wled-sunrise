# WLED Sunrise

A Home Assistant integration that plays a slow, flicker-free sunrise on a WLED **RGBW** strip and times it to
your phone's alarm. It runs on stock WLED firmware: Home Assistant renders each frame and streams it to the
controller over DDP (WLED's UDP realtime input). Nothing is flashed or compiled.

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

- Home Assistant 2025.2 or newer.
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

Then go to **Settings → Devices & services → Add integration → WLED Sunrise**:

| Field | |
| --- | --- |
| WLED device | Pick the light from the WLED integration. The address follows that integration, so the controller doesn't need a fixed IP. |
| Host | Used only if no WLED device is picked. |
| Next alarm sensor | Optional. A phone's next-alarm sensor; the sunrise is timed to it. |
| Only when home | Optional. A person, device tracker, zone (state is a count) or on/off entity checked when the sunrise is due. |

Before creating the entry, the integration reads the controller's settings and warns about anything that would
distort the sunrise.

## Entities

They're added to the WLED device's page.

| Entity | |
| --- | --- |
| **Sunrise** (switch) | On while a sunrise is running. Turn on to start one now; turn off to stop it and put the light back as it was. |
| **Preview sunrise** (button) | The whole sunrise in one minute, a five-second hold, then the light is restored. Use it to check that the setup works. |
| **Wake with alarm** (switch) | Lets the alarm start sunrises. |
| **Sunrise duration** (number) | Minutes, 1–60. Default 15. |
| **Sunrise finish after alarm** (number) | Minutes, −30 to 30. 0 means the sunrise peaks as the alarm rings; 5 means the alarm rings five minutes before the end. |
| **Sunrise peak brightness** (number) | Percent of full drive at the end. |
| **Next sunrise** (sensor) | When the next alarm-triggered sunrise starts. |
| **Clock alarm** (sensor) | The phone's next clock alarm, as tracked by the integration (see below). |
| **Sunrise progress** (sensor) | Percent while running. Attributes `last_outcome` and `last_error`. |

The settings are restored after a restart. A sunrise that's running when Home Assistant stops is stopped, and
the light is put back as it was.

### How a sunrise ends

- **Completed:** the light stays at the final color as an ordinary WLED solid color. Turn it off however you
  normally would.
- **Stopped** with the switch or action: the light goes back to its state before the sunrise.
- **Interrupted:** a change to the light from anywhere else (the WLED app, Home Assistant, a button) ends the
  sunrise, and your change stays.

## Timing to an Android alarm

A sunrise starts at *alarm + finish offset − duration*, if **Wake with alarm** is on and the presence entity
(if set) is home or on at that moment.

Android keeps a single "next alarm" slot for the whole phone. Calendar reminders and other apps use it too, so
the companion app's *Next alarm* sensor often shows a reminder instead of your wake-up alarm. This integration
remembers the last alarm reported by a clock app and applies these rules:

- A report from a clock app sets the alarm.
- A report from another app that's **earlier** than the remembered alarm only hides it, so the alarm is kept.
- A report from another app that's **later** means the clock alarm is gone, since it would otherwise be next.
  The alarm is cleared.
- No alarm (the sensor is `unavailable`), or the alarm time passing, clears it.

The clock apps are listed in the integration's options. The defaults cover Google, Samsung, AOSP, OnePlus and
ColorOS clocks, Sleep as Android and Alarmy. **Leave the companion app's allow list for the Next alarm sensor
empty**, so the integration can see what the slot is doing.

For other triggers (iOS, a calendar, a fixed time), use the action below in an automation.

## Actions

```yaml
action: wled_sunrise.start
data:
  config_entry_id: 0123456789abcdef  # pick it in the UI
  duration: 20   # minutes; optional, defaults to the Sunrise duration entity
  peak: 80       # percent; optional
```

`wled_sunrise.stop` takes `config_entry_id`, stops the sunrise and restores the light.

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
plays a sunrise from your computer, for example `--speed 10` to watch a 15-minute sunrise in 90 seconds. It
needs only Python 3.10 or newer.

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| Preview turns the light off for a few seconds, then puts it back, and a repair appears | UDP 4048 from Home Assistant to the controller is blocked. Allow it in your firewall. HTTP getting through doesn't mean UDP does. |
| The end of the sunrise looks too white or too cold | Auto-white is on in LED Preferences. |
| The start steps visibly | *Skip gamma correction* is off in Sync Interfaces. |
| The sunrise stops after a few seconds | Something else changed the light, such as an automation, or another realtime source took over. Check `last_outcome`. |
| No sunrise at the alarm | Check **Clock alarm** and **Next sunrise**. If Clock alarm is empty, the phone's clock app may not be in the options' list. |

## License

MIT
