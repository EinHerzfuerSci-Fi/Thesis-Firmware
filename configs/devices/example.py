"""
Per-device overrides for config.py: copied to /devices.py on the device.

Only literal assignments are allowed, and only for names config.py reads
through _device(). Anything else is rejected by tools/check_devices.py, so
this file can change what the firmware is set to but never what it does.
Omitted names keep the default from config.py.
"""

BATTERY_POWERED = False
SAMPLE_INTERVAL = 5
DHT22_PIN_ID = 21
LED_NIR_PIN_ID = 16
LED_BLUE_PIN_ID = 15
LED_VIS_PIN_ID = 18
SD_SPI_BAUDRATE_HZ = 1_000_000
WATCHDOG_MS = 8000  # 0 on a development board
