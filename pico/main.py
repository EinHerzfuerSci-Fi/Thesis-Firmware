import config
import wifi_helper

# =====================================================================
# WLAN Setup
# =====================================================================

wlan, net = wifi_helper.connect()
broker = wifi_helper.resolve_broker(wlan, net)

if wlan.isconnected():
    print("Connected:", wlan.ifconfig())
else:
    print("WiFi connection failed")
