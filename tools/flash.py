"""
Flashes a production image onto a Pico and provisions it, without the IDE.

Steps, each one checked before the next:

 1. the image's SHA256 against the record build_fw.py wrote next to it
 2. configs/devices/<name>.py through check_devices
 3. into BOOTSEL with mpremote, then the image with picotool (written and
    read back); without picotool it is copied onto the RP2350 drive
 4. the watchdog is held: the image's app arms one that cannot be stopped,
    and a provisioning step that takes longer than its timeout would reset
    the device halfway through a copy. A timer on the device feeds it until
    the last step, see HOLD_SCRIPT.
 5. code left on the filesystem is deleted: *.py and *.mpy anywhere except
    /devices.py. The filesystem comes before .frozen on sys.path, so a stale
    storage.py from a dev upload would silently replace the frozen one.
    Counters, buffers and secrets.json are not code and stay. With
    --no-firmware nothing is deleted: a device with code beyond main.py and
    devices.py is refused instead, because on a dev device those files are
    the firmware.
 6. main.py, devices.py and secrets.json are written
 7. FW_VERSION and the chip ID are read back and checked, then the device
    is reset and one line is appended to configs/flash-log.csv. A failure
    after step 4 resets the device as well, so it never stays held.

--fresh erases the whole flash first, filesystem included. That is right for
a new device only: it also resets the boot and run counters, so (dev, boot)
and (dev, run) pairs could repeat and records stop being unique.

Usage:
    python tools/flash.py --device NAME [--uf2 PATH] [--secrets PATH]
                          [--port PORT] [--fresh] [--no-firmware]
"""

import argparse
import ast
import csv
import datetime
import hashlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import check_devices

REPO_ROOT = check_devices.REPO_ROOT
BUILD_DIR = REPO_ROOT / "build"
MAIN = REPO_ROOT / "pico" / "main.py"
FLASH_LOG = REPO_ROOT / "configs" / "flash-log.csv"
LOCAL_SECRETS = REPO_ROOT / "pico" / "secrets.json"

# The UF2 drive the RP2350 bootrom presents, per host system.
BOOTSEL_DRIVES = (Path("/Volumes/RP2350"), Path("/media") / "RP2350")

# Runs on the device. Kept to what MicroPython's os offers (listdir, stat,
# remove, rmdir); CPython has the same calls, so the tests run it as well.
# A directory is removed only if this emptied it, never one that was empty.
# With DRY set it only lists what it would remove.
CLEAN_SCRIPT = """
import os

def _clean(path, keep, skip):
    removed = []
    for name in os.listdir(path or "/"):
        full = path + "/" + name
        if full in skip:
            continue
        if os.stat(full)[0] & 0x4000:
            inner = _clean(full, keep, skip)
            removed += inner
            if inner and not DRY and not os.listdir(full):
                os.rmdir(full)
        elif (name.endswith(".py") or name.endswith(".mpy")) and full not in keep:
            if not DRY:
                os.remove(full)
            removed.append(full)
    return removed

print(repr(_clean(ROOT, KEEP, SKIP)))
"""

# Holds the watchdog for the provisioning steps. app arms machine.WDT, which
# cannot be stopped; interrupted for provisioning, nothing feeds it and the
# board resets within WATCHDOG_MS, possibly in the middle of a copy. On rp2
# creating WDT again takes over the running one (and starts one if none
# runs), so this feeds it from a timer, independent of app's own object.
# The hold expires after HOLD_MS: if the host goes away halfway, the board
# still resets and boots normally. The final hard reset ends it otherwise.
# The callback allocates nothing, so it also works as a hard IRQ.
HOLD_SCRIPT = """
import time
from machine import Timer, WDT

_hold_until = time.ticks_add(time.ticks_ms(), HOLD_MS)
_hold_feed = WDT(timeout=WDT_MS).feed

def _hold_tick(t):
    if time.ticks_diff(_hold_until, time.ticks_ms()) > 0:
        _hold_feed()

_hold_timer = Timer(period=1000, callback=_hold_tick)
print(repr(True))
"""

# Longest timeout the rp2 port accepts, so the hold tolerates a late tick.
HOLD_WDT_MS = 8388
# Upper bound on a whole provisioning run; the steps take some 20 s.
HOLD_MS = 120_000

# Read back after provisioning. Importing config runs devices.py on the
# device, so a broken file shows up here and not at the next boot.
VERIFY_SCRIPT = """
import os, version, config
print(repr((version.FW_VERSION, config.DEVICE_ID, sorted(os.listdir("/")))))
"""


def clean_script(
    root: str = "", keep=("/devices.py",), skip=("/sd",), dry: bool = False
) -> str:
    """
    Returns the device-side cleanup script with its parameters filled in.

    :param root: Directory to clean, "" for the device's root
    :param keep: Absolute paths of code files to leave in place
    :param skip: Directories not to enter, e.g. the SD card mount
    :param dry: Only list what would be removed
    :return: Source for mpremote exec
    :rtype: str
    """
    keep = tuple(root + p for p in keep)
    skip = tuple(root + p for p in skip)
    header = f"ROOT = {root!r}\nKEEP = {keep!r}\nSKIP = {skip!r}\nDRY = {dry!r}\n"
    return header + CLEAN_SCRIPT


def hold_script(hold_ms: int = HOLD_MS, wdt_ms: int = HOLD_WDT_MS) -> str:
    """
    Returns the device-side watchdog hold with its parameters filled in.

    :param hold_ms: How long the timer keeps feeding
    :param wdt_ms: Watchdog timeout set while holding
    :return: Source for mpremote exec
    :rtype: str
    """
    return f"HOLD_MS = {hold_ms!r}\nWDT_MS = {wdt_ms!r}\n" + HOLD_SCRIPT


def latest_image() -> Path:
    """
    Picks the most recently built image in build/.

    :return: Path of the UF2
    :rtype: Path
    :raises SystemExit: If nothing has been built yet
    """
    images = sorted(BUILD_DIR.glob("firmware-*.uf2"), key=lambda p: p.stat().st_mtime)
    if not images:
        raise SystemExit("no image in build/, run tools/build_fw.py first")
    return images[-1]


def load_record(uf2: Path) -> dict:
    """
    Reads the build record of an image and checks the image against it.

    :param uf2: Image to check
    :return: The record build_fw.py wrote
    :rtype: dict
    :raises SystemExit: If the record is missing or the hash differs
    """
    record_path = uf2.with_name(uf2.name + ".json")
    if not record_path.exists():
        raise SystemExit(f"{record_path.name} missing: not an image from build_fw.py")
    record = json.loads(record_path.read_text())
    actual = hashlib.sha256(uf2.read_bytes()).hexdigest()
    if actual != record["sha256"]:
        raise SystemExit(f"{uf2.name}: SHA256 {actual} != {record['sha256']}")
    return record


class Device:
    """
    mpremote and picotool calls against one Pico.

    mpremote up to 1.28 soft-resets the device on the first command of every
    invocation, which would end the watchdog hold along with every other
    Python object. Once held, every call therefore starts with resume, which
    skips that reset; newer versions never reset and accept resume anyway.
    """

    def __init__(self, port: str | None) -> None:
        """
        Remembers how to reach the device.

        :param port: Serial port, or None for mpremote's auto detection
        """
        self._connect = ["connect", port] if port else []
        self.held = False

    def _argv(self, *args: str) -> list:
        resume = ["resume"] if self.held else []
        return [sys.executable, "-m", "mpremote", *self._connect, *resume, *args]

    def mpremote(self, *args: str, check: bool = True) -> str:
        """
        Runs one mpremote command against the device.

        :param args: mpremote command and its arguments
        :param check: Raise if mpremote fails
        :return: What mpremote printed
        :rtype: str
        """
        result = subprocess.run(self._argv(*args), capture_output=True, text=True)
        if check and result.returncode:
            raise SystemExit(f"mpremote {' '.join(args)} failed:\n{result.stderr}")
        return result.stdout

    def exec(self, source: str):
        """
        Runs a script on the device and evaluates the last line it printed.

        :param source: Script that ends by printing a repr()
        :return: The printed value
        """
        out = self.mpremote("exec", source).strip().splitlines()
        return ast.literal_eval(out[-1])

    def hold(self, timeout_s: float = 30) -> None:
        """
        Waits for MicroPython on the serial port and holds the watchdog.

        The soft reset first clears whatever app left on the heap; in raw
        REPL it does not run main.py, so app stays stopped. Polling with the
        hold itself leaves no gap in which an armed watchdog goes unfed.

        :param timeout_s: Seconds to wait for the device to answer
        :raises SystemExit: If the device does not come back
        """
        argv = self._argv("soft-reset", "exec", hold_script())
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if not subprocess.run(argv, capture_output=True).returncode:
                self.held = True
                return
            time.sleep(1)
        raise SystemExit("the device did not come back on the serial port")

    def reset(self) -> None:
        """Hard-resets the device, which also ends the hold and the watchdog."""
        self.mpremote("reset", check=False)
        self.held = False


def _wait_for(ready, what: str, timeout_s: float = 15):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        found = ready()
        if found:
            return found
        time.sleep(0.5)
    raise SystemExit(f"timed out waiting for {what}")


def write_image(device: Device, uf2: Path, fresh: bool) -> None:
    """
    Puts the device into BOOTSEL and writes the image.

    :param device: Target device
    :param uf2: Image to write
    :param fresh: Erase the whole flash first
    :raises SystemExit: If a step fails or --fresh is given without picotool
    """
    picotool = shutil.which("picotool")
    if fresh and not picotool:
        raise SystemExit("--fresh needs picotool: brew install picotool")

    device.mpremote("bootloader", check=False)  # the port drops, not an error
    if picotool:
        _wait_for(
            lambda: (
                subprocess.run([picotool, "info"], capture_output=True).returncode == 0
            ),
            "the device in BOOTSEL",
        )
        if fresh:
            subprocess.run([picotool, "erase", "-a"], check=True)
        # -v reads the flash back and compares, -x starts the image.
        subprocess.run([picotool, "load", "-v", "-x", str(uf2)], check=True)
    else:
        drive = _wait_for(
            lambda: next((d for d in BOOTSEL_DRIVES if d.is_dir()), None),
            "the RP2350 drive",
        )
        # The bootrom reboots into the image once the copy is complete.
        shutil.copyfile(uf2, drive / uf2.name)


def append_log(row: dict, path: Path = FLASH_LOG) -> None:
    """
    Appends one flashing to the log, writing the header for a new file.

    :param row: Values for the columns
    :param path: Log file
    """
    new = not path.exists()
    with path.open("a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(row))
        if new:
            writer.writeheader()
        writer.writerow(row)


def main(argv: list) -> int:
    """
    Flashes and provisions one device.

    :param argv: Command line arguments without the program name
    :return: Exit status
    :rtype: int
    """
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--device", required=True, help="name in configs/devices/")
    parser.add_argument("--uf2", type=Path, help="image, default: newest in build/")
    parser.add_argument("--secrets", type=Path, help="secrets.json to write")
    parser.add_argument("--port", help="serial port, default: auto")
    parser.add_argument("--fresh", action="store_true", help="erase all flash")
    parser.add_argument(
        "--no-firmware", action="store_true", help="provision only, keep the image"
    )
    args = parser.parse_args(argv)

    devices_file = check_devices.DEVICES_DIR / f"{args.device}.py"
    if not devices_file.exists():
        raise SystemExit(f"{devices_file.relative_to(REPO_ROOT)} not found")
    errors = check_devices.check(devices_file)
    if errors:
        raise SystemExit("\n".join(errors))
    secrets = args.secrets or (LOCAL_SECRETS if LOCAL_SECRETS.exists() else None)

    device = Device(args.port)
    record = None
    if not args.no_firmware:
        uf2 = args.uf2 or latest_image()
        record = load_record(uf2)
        print(f"writing {uf2.name}")
        write_image(device, uf2, args.fresh)

    device.hold()
    try:
        fw, dev = provision(device, devices_file, secrets, record, args.no_firmware)
    finally:
        device.reset()

    append_log(
        {
            "utc": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
            "device": args.device,
            "dev": dev,
            "fw": fw,
            "sha256": record["sha256"] if record else "",
            "fresh": int(args.fresh),
        }
    )
    print(f"{args.device} ({dev}) runs {fw}")
    return 0


def provision(
    device: Device,
    devices_file: Path,
    secrets: Path | None,
    record: dict | None,
    no_firmware: bool,
) -> tuple:
    """
    Cleans the filesystem, writes the files and checks the result.

    Runs while the watchdog is held; main() resets the device afterwards,
    also when this raises.

    :param device: Held target device
    :param devices_file: configs/devices/<name>.py to write as devices.py
    :param secrets: secrets.json to write, or None to keep the device's
    :param record: Build record of the image just written, None without one
    :param no_firmware: Only provision, refuse a device with code on it
    :return: Firmware version and chip ID read back from the device
    :rtype: tuple
    :raises SystemExit: If a check fails
    """
    if no_firmware:
        # Without a new image the code may be all the device has: a dev
        # device runs the official image with the firmware as files. Only a
        # production device, with nothing but main.py and devices.py, is
        # provisioned again.
        found = [p for p in device.exec(clean_script(dry=True)) if p != "/main.py"]
        if found:
            raise SystemExit(
                "code on the filesystem, not a production device: " + ", ".join(found)
            )
    else:
        removed = device.exec(clean_script())
        if removed:
            print("removed from the filesystem:", ", ".join(removed))
    device.mpremote("cp", str(MAIN), ":main.py")
    device.mpremote("cp", str(devices_file), ":devices.py")
    if secrets:
        device.mpremote("cp", str(secrets), ":secrets.json")

    fw, dev, listing = device.exec(VERIFY_SCRIPT)
    if record and fw != record["version"]:
        raise SystemExit(f"device runs {fw}, expected {record['version']}")
    stray = [n for n in listing if n.endswith((".py", ".mpy"))]
    if sorted(stray) != ["devices.py", "main.py"]:
        raise SystemExit(f"unexpected code on the filesystem: {stray}")
    if "secrets.json" not in listing:
        print("warning: no secrets.json on the device, it will not join Wi-Fi")
    return fw, dev


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
