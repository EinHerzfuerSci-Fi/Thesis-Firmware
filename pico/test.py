import time

from machine import Pin

miso = Pin(12, Pin.IN, Pin.PULL_UP)  # DO from card
print("MISO idle:", miso.value())  # expect 1

# Toggle CLK/MOSI/CS by hand and watch MISO — proves the lines are yours
sck = Pin(10, Pin.OUT)
mosi = Pin(11, Pin.OUT)
cs = Pin(13, Pin.OUT, value=1)
for _ in range(3):
    sck.value(1)
    mosi.value(1)
    print("hi ->", miso.value())
    time.sleep(0.1)
    sck.value(0)
    mosi.value(0)
    print("lo ->", miso.value())
    time.sleep(0.1)
