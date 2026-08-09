import config
import wifi_helper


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
