import rp2
from machine import Pin, mem32
from micropython import const

TESTLED_PIN = const(16)
SM_HZ = const(1_000_000)          # ein Schleifendurchlauf = 1 µs

PADS_BANK0_BASE = const(0x40038000)   # RP2350
DRIVE_MASK = const(0x30)              # Bits 5:4, Reset-Wert 1 = 4 mA
DRIVE_12MA = const(0x30)              # Wert 3 << 4


def set_drive_12ma(gpio: int) -> None:
    addr = PADS_BANK0_BASE + 4 + 4 * gpio
    mem32[addr] = (mem32[addr] & ~DRIVE_MASK) | DRIVE_12MA


@rp2.asm_pio(out_init=rp2.PIO.OUT_LOW, out_shiftdir=rp2.PIO.SHIFT_RIGHT)
def led_gate():
    pull(block)                 # Wort 1: Bit 0 = LED, Bits 1..31 = Einschwingzeit in µs
    out(pins, 1)
    out(x, 31)
    label("settle")
    jmp(x_dec, "settle")
    irq(rel(0))                 # Licht stabil: CPU darf die Integration starten
    pull(block)                 # Wort 2: Haltezeit in µs
    out(x, 32)
    label("hold")
    jmp(x_dec, "hold")
    mov(pins, null)             # aus


Pin(TESTLED_PIN, Pin.OUT, value=0)
set_drive_12ma(TESTLED_PIN)

rp2.PIO(0).remove_program()     # alte Kopien aus früheren Läufen entfernen
sm = rp2.StateMachine(0, led_gate, freq=SM_HZ, out_base=Pin(TESTLED_PIN))
sm.irq(lambda _: print("stabil"))
sm.active(1)


def capture(settle_ms: int, on_ms: int) -> None:
    sm.put(1 | ((settle_ms * 1000) << 1))
    sm.put(on_ms * 1000)


capture(20, 100)