"""Per-device overrides for device 1, see configs/devices/example.py."""

BATTERY_POWERED = False
SAMPLE_INTERVAL = 5
DHT22_PIN_ID = 21
LED_NIR_PIN_ID = 16
LED_BLUE_PIN_ID = 15
LED_VIS_PIN_ID = 18
SD_SPI_BAUDRATE_HZ = 1_000_000
WATCHDOG_MS = 8000  # 0 on a development board
