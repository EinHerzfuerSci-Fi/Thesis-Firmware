# Freeze manifest for the production firmware, built by tools/build_fw.py.
#
# Everything that decides what the device does is frozen here and covered by
# the image's hash. Only main.py (hands over to supervisor), devices.py (literals,
# checked by tools/check_devices.py) and secrets.json stay on the filesystem.
#
# The functions and $(...) variables are provided by MicroPython's manifest
# tooling, see docs/reference/manifest.rst in the MicroPython tree.

# The upstream board manifest boards/THESIS_PICO2_W builds on: the port
# manifest plus the networking bundle and aioble. Passing this file as
# FROZEN_MANIFEST replaces it, so it has to be included here. build_fw.py
# checks before every build that this is still the one the board names.
include("$(PORT_DIR)/boards/RPI_PICO2_W/manifest.py")

# Firmware. Not main.py: MicroPython runs that from the filesystem.
module("alarms.py", base_path="pico")
module("app.py", base_path="pico")
module("capture.py", base_path="pico")
module("clock.py", base_path="pico")
module("config.py", base_path="pico")
module("counters.py", base_path="pico")
module("datenspec_const.py", base_path="pico")
module("errors.py", base_path="pico")
module("gain.py", base_path="pico")
module("health.py", base_path="pico")
module("log.py", base_path="pico")
module("profiles.py", base_path="pico")
module("records.py", base_path="pico")
module("run_control.py", base_path="pico")
module("run_profile.py", base_path="pico")
module("storage.py", base_path="pico")
module("supervisor.py", base_path="pico")
module("version.py", base_path="pico")  # written by tools/prepare.py
module("watchdog.py", base_path="pico")
package("drivers", base_path="pico")
package("net", base_path="pico")

# Vendored libraries, only those the firmware imports.
module("sdcard.py", base_path="pico/lib")
module("rtrobot_tcs3448.py", base_path="pico/lib")
package("umqtt", base_path="pico/lib")
