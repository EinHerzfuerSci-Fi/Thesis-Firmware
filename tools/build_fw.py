"""
Builds the production firmware: MicroPython with the firmware frozen in.

The result is one UF2 per commit in build/, named after the firmware
version, next to a JSON file with its SHA256 and what it was built from and a
NOTICES.txt with every license notice the image has to be passed on with.
tools/flash.py refuses an image whose hash does not match the JSON file.

Reproducible means: a clean working tree (the version would end in .dirty
otherwise, and an untracked file under pico/ would be frozen without being
in git), MicroPython on an exact tag in vendor/micropython, and
SOURCE_DATE_EPOCH set to the commit time so the build date in the banner
comes from git, not the clock. A bit-identical image also needs the same
toolchain version; the JSON records which one was used.

Setup, once:

    git submodule add https://github.com/micropython/micropython vendor/micropython
    git -C vendor/micropython checkout v1.29.0

The board is boards/THESIS_PICO2_W in this repository: the stock Pico 2 W
with double-precision floats, which keep the header field up at millisecond
resolution beyond 4.5 hours of uptime.

Usage: python tools/build_fw.py [--allow-dirty] [-j N]
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import prepare

REPO_ROOT = prepare.REPO_ROOT
MICROPYTHON = REPO_ROOT / "vendor" / "micropython"
PORT_DIR = MICROPYTHON / "ports" / "rp2"
BOARD = "THESIS_PICO2_W"
BOARD_DIR = REPO_ROOT / "boards" / BOARD
# The upstream board BOARD_DIR includes; its manifest and pins are used.
BASE_BOARD = "RPI_PICO2_W"
MANIFEST = REPO_ROOT / "manifest.py"
OUT_DIR = REPO_ROOT / "build"

# Shipped with every image: frozen bytecode keeps no file headers, so the
# notices the licenses require have to travel next to it. Missing files
# (the MicroPython licence before the submodule is added) are skipped.
NOTICE_FILES = (
    REPO_ROOT / "THIRD_PARTY_NOTICES.md",
    REPO_ROOT / "LICENSE",
    REPO_ROOT / "pico" / "lib" / "LICENSE-micropython-lib",
    REPO_ROOT / "pico" / "lib" / "LICENSE-rtrobot-tcs3448",
    MICROPYTHON / "LICENSE",
)


def _git(*args: str, cwd: Path = REPO_ROOT) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def tree_problems() -> list:
    """
    Lists what keeps the working tree from producing a reproducible image.

    :return: One message per problem, empty for a clean tree
    :rtype: list
    """
    problems = []
    changed = _git("status", "--porcelain", "--untracked-files=no")
    if changed:
        problems.append("uncommitted changes:\n" + changed)
    # Ignored files (secrets.json, devices.py, version.py) are not listed and
    # are not frozen; anything else untracked under pico/ would be.
    status = _git("status", "--porcelain", "--untracked-files=all", "--", "pico")
    untracked = [line[3:] for line in status.splitlines() if line.startswith("??")]
    if untracked:
        problems.append(
            "untracked files under pico/, not in git:\n" + "\n".join(untracked)
        )
    return problems


def micropython_tag() -> str:
    """
    Returns the MicroPython tag the submodule is checked out at.

    :return: Tag name, e.g. v1.29.0
    :rtype: str
    :raises SystemExit: If the submodule is missing or not on a tag
    """
    if not (PORT_DIR / "Makefile").exists():
        raise SystemExit(
            "vendor/micropython is missing, see the setup in tools/build_fw.py"
        )
    try:
        return _git("describe", "--tags", "--exact-match", cwd=MICROPYTHON)
    except subprocess.CalledProcessError:
        raise SystemExit("vendor/micropython is not on a release tag") from None


def check_board_manifest() -> None:
    """
    Checks that manifest.py includes the manifest the upstream board names.

    FROZEN_MANIFEST replaces the board's manifest instead of adding to it, so
    manifest.py has to include it to keep networking and aioble. The board
    names it in its mpconfigboard.cmake; that is read here, so a MicroPython
    update that moves it fails the build instead of dropping modules.

    :raises SystemExit: If manifest.py does not include the board's manifest
    """
    cmake = (PORT_DIR / "boards" / BASE_BOARD / "mpconfigboard.cmake").read_text()
    found = re.search(r"set\(MICROPY_FROZEN_MANIFEST\s+(\S+)\)", cmake)
    if found is None:
        raise SystemExit(f"boards/{BASE_BOARD}/mpconfigboard.cmake names no manifest")
    used = (
        found.group(1)
        .replace("${MICROPY_BOARD_DIR}", f"$(PORT_DIR)/boards/{BASE_BOARD}")
        .replace("${MICROPY_PORT_DIR}", "$(PORT_DIR)")
    )
    if f'include("{used}")' not in MANIFEST.read_text():
        raise SystemExit(
            f"boards/{BASE_BOARD} uses {used}; manifest.py has to include that one"
        )


def check_float_override() -> None:
    """
    Checks that the port lets a board choose the float implementation.

    Up to v1.28.0, mpconfigport.h set MICROPY_FLOAT_IMPL unconditionally, and
    the board's double setting would clash with it. From v1.29.0 on it only
    sets the default.

    :raises SystemExit: If mpconfigport.h sets the float implementation
        without an #ifndef guard
    """
    header = (PORT_DIR / "mpconfigport.h").read_text()
    if "#ifndef MICROPY_FLOAT_IMPL" not in header:
        raise SystemExit(
            "ports/rp2/mpconfigport.h does not let the board set"
            f" MICROPY_FLOAT_IMPL; boards/{BOARD} needs MicroPython v1.29.0 or later"
        )


def toolchain() -> str:
    """
    Returns the compiler's version line for the build record.

    :return: First line of arm-none-eabi-gcc --version
    :rtype: str
    """
    return subprocess.run(
        ["arm-none-eabi-gcc", "--version"], check=True, capture_output=True, text=True
    ).stdout.splitlines()[0]


def sha256(path: Path) -> str:
    """
    Hashes a file.

    :param path: File to hash
    :return: Hex digest
    :rtype: str
    """
    return hashlib.sha256(path.read_bytes()).hexdigest()


def notices(record: dict, files=NOTICE_FILES) -> str:
    """
    Collects the license notices that go with an image into one text.

    :param record: The image's build record, for version and commit
    :param files: Notice and license files to include, in order
    :return: Text for the image's NOTICES file
    :rtype: str
    """
    parts = [
        f"Firmware {record['version']} for {record['board']}, built from commit"
        f" {record['commit']} with MicroPython {record['micropython']}.\n"
        "The corresponding source is this project's repository at that commit.\n"
    ]
    for path in files:
        if path.exists():
            name = path.relative_to(REPO_ROOT)
            parts.append(f"{'=' * 78}\n{name}\n{'=' * 78}\n\n{path.read_text()}")
    return "\n".join(parts)


def build(jobs: int) -> Path:
    """
    Runs mpy-cross and the rp2 port build with the frozen manifest.

    :param jobs: Parallel make jobs
    :return: Path of the UF2 the port build produced
    :rtype: Path
    """
    env = dict(os.environ, SOURCE_DATE_EPOCH=_git("log", "-1", "--format=%ct"))
    make = ["make", f"-j{jobs}"]
    subprocess.run([*make, "-C", str(MICROPYTHON / "mpy-cross")], env=env, check=True)
    port = [*make, "-C", str(PORT_DIR), f"BOARD_DIR={BOARD_DIR}"]
    subprocess.run([*port, "submodules"], env=env, check=True)
    subprocess.run([*port, f"FROZEN_MANIFEST={MANIFEST}"], env=env, check=True)
    return PORT_DIR / f"build-{BOARD}" / "firmware.uf2"


def main(argv: list) -> int:
    """
    Builds the image and writes it with its record to build/.

    :param argv: Command line arguments without the program name
    :return: Exit status
    :rtype: int
    """
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--allow-dirty",
        action="store_true",
        help="build anyway; the version then ends in .dirty",
    )
    parser.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 1)
    args = parser.parse_args(argv)

    problems = tree_problems()
    if problems and not args.allow_dirty:
        print("\n\n".join(problems), file=sys.stderr)
        print("\ncommit first, or pass --allow-dirty for a test build", file=sys.stderr)
        return 1

    tag = micropython_tag()
    check_board_manifest()
    check_float_override()
    version = prepare.prepare()
    uf2 = build(args.jobs)

    OUT_DIR.mkdir(exist_ok=True)
    target = OUT_DIR / f"firmware-{version}.uf2"
    shutil.copyfile(uf2, target)
    record = {
        "version": version,
        "sha256": sha256(target),
        "board": BOARD,
        "micropython": tag,
        "commit": _git("rev-parse", "HEAD"),
        "source_date_epoch": int(_git("log", "-1", "--format=%ct")),
        "toolchain": toolchain(),
    }
    target.with_name(target.name + ".json").write_text(
        json.dumps(record, indent=2) + "\n"
    )
    target.with_suffix(".NOTICES.txt").write_text(notices(record))
    print(f"{target.relative_to(REPO_ROOT)}  {record['sha256']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
