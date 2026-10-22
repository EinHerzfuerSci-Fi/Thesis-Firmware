"""
Local overrides for the development board, uploaded by the IDE.

Same rules as configs/devices/*.py: literal assignments only, checked by
tools/check_devices.py. Ignored by git like secrets.json.
"""

WATCHDOG_MS = 0  # an interrupted app must not reset the board mid-upload
LED_NIR_PIN_ID = 15
LED_BLUE_PIN_ID = 16
LED_VIS_PIN_ID = 18