# Production board: the stock Raspberry Pi Pico 2 W with double-precision
# floats. Everything else comes from the upstream board, included rather than
# copied, so a MicroPython update carries its changes along.
include(${MICROPY_PORT_DIR}/boards/RPI_PICO2_W/mpconfigboard.cmake)

# The upstream file points these at its own directory; this one has neither.
# The frozen manifest is passed by tools/build_fw.py and wins over both.
set(MICROPY_BOARD_PINS ${MICROPY_PORT_DIR}/boards/RPI_PICO2_W/pins.csv)
set(MICROPY_FROZEN_MANIFEST ${MICROPY_PORT_DIR}/boards/RPI_PICO2_W/manifest.py)

# GCC 15 reports a false -Warray-bounds in mbedtls 3.6 (v3.6.6 in MicroPython
# v1.29.0), which -Werror turns into a failed build. It sits in the shared
# helper mbedtls_xor_no_simd in common.h, inlined into aes.c and gcm.c: its
# byte tail loop reads a[16], but for n = 16 the word loop has already done
# all 16 bytes, so the tail never runs; the early return that tells the
# compiler so is compiled only for IAR. Downgraded to a warning for these two
# files alone, so it still shows and everything else keeps -Werror. Drop
# this once a MicroPython release builds without it.
set_source_files_properties(
    ${MICROPY_DIR}/lib/mbedtls/library/aes.c
    ${MICROPY_DIR}/lib/mbedtls/library/gcm.c
    PROPERTIES
    COMPILE_OPTIONS "-Wno-error=array-bounds"
)
