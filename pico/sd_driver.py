import os
import sys
import time

import sdcard
import vfs
from config import (
    SD_MOUNT_POINT,
    SD_PIN_CS,
    SD_PIN_MISO,
    SD_PIN_MOSI,
    SD_PIN_SCK,
    SD_SPI_BAUDRATE_HZ,
    SD_SPI_ID,
)
from machine import SPI, Pin

FILE_PATH = SD_MOUNT_POINT + "/sd_file.txt"

time.sleep(2)
print("alive")


try:
    # Bare microSD adapters have no pull-ups, so MISO floats between
    # transactions; pull it up internally. This must happen BEFORE the SPI
    # constructor: Pin(..., Pin.IN, ...) sets the pin's function to SIO, which
    # disconnects SPI1 RX from the pad, and spi.init() never restores it.
    # Claiming the pin for SPI afterwards leaves the pad's pull-up untouched.
    miso = Pin(SD_PIN_MISO, Pin.IN, Pin.PULL_UP)

    # Init SPI communication. The SDCard driver drops to 100 kHz to initialise
    # the card, then re-initialises the bus at the baudrate passed to its own
    # constructor, so the baudrate here only applies up to that handover.
    spi = SPI(
        SD_SPI_ID,
        baudrate=SD_SPI_BAUDRATE_HZ,
        polarity=0,
        phase=0,
        sck=Pin(SD_PIN_SCK),
        mosi=Pin(SD_PIN_MOSI),
        miso=miso,
    )
    # Idle CS high so the card is never selected before init_card() drives the
    # 74+ warm-up clocks that the SD spec requires with CS deasserted.
    cs = Pin(SD_PIN_CS, Pin.OUT, value=1)

    sd = sdcard.SDCard(spi, cs, baudrate=SD_SPI_BAUDRATE_HZ)
    print("initialized")

    # Mount microSD card
    vfs.mount(sd, SD_MOUNT_POINT)
    print("mounted")

    # List files on the microSD card
    print(os.listdir(SD_MOUNT_POINT))

    # Create new file on the microSD card
    with open(FILE_PATH, "w") as file:
        # Write to the file
        file.write("Testing microSD Card \n")

    # Check that the file was created:
    print(os.listdir(SD_MOUNT_POINT))

    # Open the file in reading mode
    with open(FILE_PATH, "r") as file:
        # read the file content
        content = file.read()
        print("File content:", content)

    # Delete file from the microSD card
    os.remove(FILE_PATH)

    # Check that the file was deleted
    print(os.listdir(SD_MOUNT_POINT))

except Exception as e:
    sys.print_exception(e)
finally:
    # Always unmount, even if an error occurred (mount may have failed)
    try:
        vfs.umount(SD_MOUNT_POINT)
    except Exception:
        pass
