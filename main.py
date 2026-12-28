import time
from machine import Pin
import ota_state
try:
    import board_meta
    BLINK_MS = board_meta.BLINK_MS
except ImportError:
    BLINK_MS = 1000

led = Pin(2, Pin.OUT)
led.value(0)
blink_state = False
next_toggle = time.ticks_ms()

while True:
    if ota_state.updating:
        led.value(1)
        blink_state = True
        next_toggle = time.ticks_ms()
    else:
        if blink_state:
            blink_state = False
            led.value(0)
            next_toggle = time.ticks_ms()
        if time.ticks_diff(time.ticks_ms(), next_toggle) >= BLINK_MS:
            blink_state = not blink_state
            led.value(1 if blink_state else 0)
            next_toggle = time.ticks_ms()
    time.sleep_ms(20)
