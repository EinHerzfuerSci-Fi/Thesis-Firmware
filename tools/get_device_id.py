"""
Prints the device ID the firmware uses as dev and in every topic.

Run on the Pico, e.g. mpremote run tools/get_device_id.py. The ID is the
chip's unique_id as 16 lowercase hex digits, the same as config.DEVICE_ID.
"""

import ubinascii
from machine import unique_id


def get_device_id() -> str:
    """
    The chip's unique ID as lowercase hex.

    :return: 16 hex digits on the RP2350
    :rtype: str
    """
    return ubinascii.hexlify(unique_id()).decode("utf-8")


if __name__ == "__main__":
    print("Device id is:", get_device_id())
