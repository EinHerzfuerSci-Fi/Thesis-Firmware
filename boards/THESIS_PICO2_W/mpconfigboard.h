// Production board: the stock Raspberry Pi Pico 2 W, plus double floats.
#include "boards/RPI_PICO2_W/mpconfigboard.h"

// The header field up is seconds since boot with millisecond resolution.
// Single precision keeps that only below 16 384 s (about 4.5 h); double
// keeps it for centuries. Measured on a Pico 2 W against the single build:
// +10.4 KiB flash, the same 16 B heap block per float, arithmetic 12 to 30 %
// slower, json.dumps of a data record 36 % faster. Needs MicroPython
// v1.29.0 or later, whose mpconfigport.h only sets the default.
#define MICROPY_FLOAT_IMPL (MICROPY_FLOAT_IMPL_DOUBLE)
