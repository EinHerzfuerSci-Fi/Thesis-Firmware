# Freeze manifest for the production firmware, built by tools/build_fw.py.
#
# Everything that decides what the device does is frozen here and covered by
# the image's hash. Only main.py (one import), devices.py (literals, checked
# by tools/check_devices.py) and secrets.json stay on the filesystem.
#
# The functions and $(...) variables are provided by MicroPython's manifest
# tooling, see docs/reference/manifest.rst in the MicroPython tree.

# RPI_PICO2_W has no manifest of its own; its mpconfigboard.cmake points at
# the Pico W one, which adds the networking bundle to the port manifest.
# build_fw.py checks that this is still so before every build.
include("$(PORT_DIR)/boards/RPI_PICO_W/manifest.py")

# Firmware. Not main.py: MicroPython runs that from the filesystem.
module("app.py", base_path="pico")
module("config.py", base_path="pico")
module("datenspec_const.py", base_path="pico")
module("storage.py", base_path="pico")
module("version.py", base_path="pico")  # written by tools/prepare.py
package("drivers", base_path="pico")
package("net", base_path="pico")

# Vendored libraries, only those the firmware imports.
module("sdcard.py", base_path="pico/lib")
module("rtrobot_tcs3448.py", base_path="pico/lib")
package("umqtt", base_path="pico/lib")
