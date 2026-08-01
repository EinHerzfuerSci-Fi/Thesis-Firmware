import config
import network
import time
import rp2

# =====================================================================
# WLAN Setup
# =====================================================================

rp2.country(config.WIFI_COUNTRY)

wlan = network.WLAN(network.STA_IF)
wlan.active(True)
wlan.config(pm=getattr(network.WLAN, config.WIFI_POWER_MANAGEMENT))
wlan.connect(config.WIFI_SSID, config.WIFI_PASSWORD)

timeout = config.WIFI_CONNECT_TIMEOUT
while not wlan.isconnected() and timeout > 0:
    time.sleep(1)
    timeout -= 1

if wlan.isconnected():
    print("Connected:", wlan.ifconfig())
else:
    print("WiFi connection failed")