"""
Card layer for the microSD adapter: bus setup, the patched driver, mount/unmount.

Owns nothing above the filesystem. Record logging, rotation and the degraded
state machine belong to storage.py, which drives this module.

The vendored micropython-lib driver in lib/sdcard.py is left untouched so it
stays a straight swap when upstream moves; the two behaviours a data logger
cannot live with are corrected in the SDCard subclass below.
"""

import os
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

# MicroPython-only; CPython's typeshed, which mypy reads for time, lacks them.
_ticks_ms = time.ticks_ms  # type: ignore[attr-defined]
_ticks_add = time.ticks_add  # type: ignore[attr-defined]
_ticks_diff = time.ticks_diff  # type: ignore[attr-defined]

# The SD specification allows up to 250 ms of programming time for a single
# block and 500 ms after a multi-block stop token. One second is generously
# clear of both, so this only trips on a card that is genuinely stuck.
BUSY_TIMEOUT_MS = 1000

_EIO = 5


class SDCard(sdcard.SDCard):
    """
    The vendored driver with its two logger-hostile failure modes corrected.

    Upstream discards a rejected data-response token and reports success, and
    waits for the card to finish programming in an unbounded loop. The first
    loses data silently; the second hangs the firmware outright when a card is
    removed or browns out mid-write.
    """

    def _wait_not_busy(self) -> None:
        """
        Waits for the card to stop holding the data line low.

        :return: None
        :raises OSError: If the card is still busy after BUSY_TIMEOUT_MS
        """
        deadline = _ticks_add(_ticks_ms(), BUSY_TIMEOUT_MS)
        while self.spi.read(1, 0xFF)[0] == 0x00:
            if _ticks_diff(deadline, _ticks_ms()) <= 0:
                self.cs(1)
                self.spi.write(b"\xff")
                raise OSError(_EIO)

    def write(self, token, buf) -> None:
        """
        Sends one data block and confirms the card accepted it.

        :param token: Start-of-block token for this transfer
        :param buf: Exactly one 512 byte block
        :return: None
        :raises OSError: If the card rejects the block or stays busy
        """
        self.cs(0)

        # send: start of block, data, checksum
        self.spi.read(1, token)
        self.spi.write(buf)
        self.spi.write(b"\xff")
        self.spi.write(b"\xff")

        # Check the response. Upstream returns here, so writeblocks reports
        # success and the filesystem believes a discarded block was written.
        if (self.spi.read(1, 0xFF)[0] & 0x1F) != 0x05:
            self.cs(1)
            self.spi.write(b"\xff")
            raise OSError(_EIO)

        self._wait_not_busy()

        self.cs(1)
        self.spi.write(b"\xff")

    def write_token(self, token) -> None:
        """
        Sends a single control token and waits for the card to finish.

        :param token: Token to send, e.g. stop-transmission
        :return: None
        :raises OSError: If the card stays busy past the timeout
        """
        self.cs(0)
        self.spi.read(1, token)
        self.spi.write(b"\xff")

        self._wait_not_busy()

        self.cs(1)
        self.spi.write(b"\xff")


def _init_bus() -> SPI:
    """
    Brings up the SPI bus with MISO pulled up.

    Bare microSD adapters have no pull-ups, so MISO floats between
    transactions. The pull must be configured BEFORE the SPI constructor:
    Pin(..., Pin.IN, ...) sets the pin's function to SIO, which disconnects
    SPI1 RX from the pad, and spi.init() never restores it. Claiming the pin
    for SPI afterwards leaves the pad's pull-up untouched.

    :return: Configured SPI bus
    :rtype: SPI
    """
    miso = Pin(SD_PIN_MISO, Pin.IN, Pin.PULL_UP)
    return SPI(
        SD_SPI_ID,
        baudrate=SD_SPI_BAUDRATE_HZ,
        polarity=0,
        phase=0,
        sck=Pin(SD_PIN_SCK),
        mosi=Pin(SD_PIN_MOSI),
        miso=miso,
    )


def mount(mount_point: str = SD_MOUNT_POINT):
    """
    Initialises the card and mounts its filesystem.

    Raises rather than reporting failure, so the caller's state machine sees
    one failure path whether the card is absent, unreadable or unformatted.

    :param mount_point: Path to mount the card at
    :return: The card object, whose ``sectors`` attribute gives its capacity
    :rtype: SDCard
    :raises OSError: If the card does not initialise or the mount fails
    """
    spi = _init_bus()

    # Idle CS high so the card is never selected before init_card() drives the
    # 74+ warm-up clocks that the SD spec requires with CS deasserted.
    cs = Pin(SD_PIN_CS, Pin.OUT, value=1)

    sd = SDCard(spi, cs, baudrate=SD_SPI_BAUDRATE_HZ)
    vfs.mount(sd, mount_point)
    return sd


def unmount(mount_point: str = SD_MOUNT_POINT) -> bool:
    """
    Unmounts the filesystem if it is mounted.

    :param mount_point: Path the card was mounted at
    :return: True if something was unmounted, False if nothing was
    :rtype: bool
    """
    try:
        vfs.umount(mount_point)
        return True
    except OSError:
        return False


def self_test(mount_point: str = SD_MOUNT_POINT) -> None:
    """
    Round-trips a file to prove the wiring and the filesystem work.

    Not run on import. Call it explicitly, or run this module directly.

    :param mount_point: Path to mount the card at
    :return: None
    :raises OSError: If any step of the round-trip fails
    """
    path = mount_point + "/sd_file.txt"

    mount(mount_point)
    print("mounted")
    try:
        print(os.listdir(mount_point))

        with open(path, "w") as file:
            file.write("Testing microSD Card \n")
        print(os.listdir(mount_point))

        with open(path) as file:
            print("File content:", file.read())

        os.remove(path)
        print(os.listdir(mount_point))
        print("self test passed")
    finally:
        unmount(mount_point)


if __name__ == "__main__":
    self_test()
