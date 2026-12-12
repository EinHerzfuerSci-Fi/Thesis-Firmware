"""
Local overrides for the development board, uploaded by the IDE.

Same rules as configs/devices/*.py: literal assignments only, checked by
tools/check_devices.py. Ignored by git like secrets.json.
"""

# for device 2: 68e19973c9b01f60

WATCHDOG_MS = 0  # an interrupted app must not reset the board mid-upload
LED_NIR_PIN_ID = 15
LED_BLUE_PIN_ID = 16
LED_VIS_PIN_ID = 18
DHT22_PIN_ID = 27