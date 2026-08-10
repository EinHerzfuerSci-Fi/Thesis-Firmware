import config
import wifi_helper
from storage import Storage

print("awake\n")
# =====================================================================
# WLAN Setup
# =====================================================================

wlan, net = wifi_helper.connect()
broker = wifi_helper.resolve_broker(wlan, net)

if wlan.isconnected():
    print(f"joined {net['ssid']} as {wlan.ifconfig()[0]}, broker {broker}")
else:
    print("WiFi connection failed")

# The card must be released before main.py returns: anything left mounted here
# stays mounted at the REPL, and the next filesystem walk blocks on it.
with Storage() as on_device_storage:
    on_device_storage._write({"Test": "Test"})
