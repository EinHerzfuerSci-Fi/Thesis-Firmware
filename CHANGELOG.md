## v2.2.0 (2026-11-16)

### Feat

- fluor_long profile, fluor_blue's gated capture with the longest integration

## v2.1.0 (2026-11-05)

### Feat

- TCS3448 read latched to ASTATUS, one-shot engine and INT data ready

## v2.0.0 (2026-10-30)

### BREAKING CHANGE

- records carry schema v3 (data m.tcs3448[].gated, run start
cfg.capture.captures in place of sequence, settle_ms and on_ms); readers need
datenspec 1.0.0. Profiles name their timing per capture; the run-wide
settle_ms and on_ms become defaults.

### Feat

- timing per capture, dark gaps and gated captures per datenspec 1.0.0

## v1.0.0 (2026-10-22)

### Feat

- steady light for test_blue and test_nir, off only for the dark capture
- Wi-Fi and SD card come back in the loop, without blocking it
- initial implementation of robust firmware supervisor
- info at boot, tele every 60 s, log records instead of print
- cmds wired into the loop, redelivered cmd IDs answered once
- three gain strategies for the TCS3448 to compare per run
- alarms on the DHT22 inside and outside runs, data up aligned to dt
- full LED duty as a steady level, and a dimmed profile
- app samples on the active run's profile
- run control for cmd start/stop with a named profile
- profiles group of the info record
- Profile.cfg() builds the run start record's cfg
- DHT22 driver shaped to m.dht22, LED pins per device
- run profiles frozen into the image, selected by name
- m.ds18b20 shaped to the data spec
- three-LED PWM gate driver, JSON run profile and the capture cycle
- PIO-timed gate driver for the NIR LED, pulsed from main as a test
- err records from on_error of storage and the MQTT uplink
- SNTP client for ts against the NTP server on the Mac
- record header core: records, clock and flash counters
- production image on MicroPython v1.29.0 with double floats
- license notices next to every image; license wording corrected
- build and flash tools for a frozen production image
- per-device overrides for config.py from devices.py
- flash buffer tier for Storage, plus position and read_lines
- MQTT layer on Datenspec topics with a corrected umqtt.simple
- Storage status surface for tele.sd, tele.buf and info.sd
- log rotation, unfinished-tail repair and remount leak fix in Storage
- report Storage errors through an on_error callback
- bounded, ordered RAM buffer in Storage
- public Storage.write_record with single serialisation
- storage state vocabulary from Datenspec and host test harness
- manual data gathering for function test in workshop
- enhance `Storage` class with improved error handling and remount logic
- add driver support for TCS3448 spectral sensor on I2C
- added support for DS18B20 temperature sensor
- refine `Storage` class with improved SD card handling and buffering logic
- further wiriting of storage file.
- working on storage handeling
- allow for multiple known Wi-Fi networks

### Fix

- flash.py holds the watchdog while it provisions
- boot survives foreign SSIDs and counter faults; watchdog fed in long steps
- TCS3448 is probed again after a bus failure; capture aborts become err records
- profile timing holds for every capture, no per-capture override
- LICENSE is GPL version 3, not version 2
- TCS3448 capture fields, sensor recovery and consistent saturation flag
- broker discovery in wifi_helper crashed on its first call
- read_lines degrades only when the card is gone; binary log writes
- run the Storage flush timer on ticks_ms instead of the wall clock
- microSD pull-up and SPI

### Refactor

- drivers and uplink as packages, configuration in configs/
