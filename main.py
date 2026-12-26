import time
from machine import Pin
try:
    import board_meta
    BLINK_MS = board_meta.BLINK_MS
except ImportError:
    BLINK_MS = 1000
led = Pin(2, Pin.OUT)
while True:
    led.value(not led.value())
    time.sleep_ms(BLINK_MS)
