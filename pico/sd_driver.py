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
    # Init SPI communication. The SDCard driver re-initialises the bus at the
    # given baudrate, so pass SD_SPI_BAUDRATE_HZ to the SDCard constructor.
    spi = SPI(
        SD_SPI_ID,
        sck=Pin(SD_PIN_SCK),
        mosi=Pin(SD_PIN_MOSI),
        miso=Pin(SD_PIN_MISO),
    )
    cs = Pin(SD_PIN_CS, Pin.OUT)

    # Bare microSD adapters have no pull-ups. Enable the RP2040's internal
    # pull-up so MISO idles HIGH, which lets the card respond to CMD0.
    Pin(SD_PIN_MISO, Pin.IN, Pin.PULL_UP)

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
