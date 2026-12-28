import time
from machine import Pin
import ota_state
try:
    import board_meta
    BLINK_MS = board_meta.BLINK_MS
except ImportError:
    BLINK_MS = 1000

ERROR_PATTERN = ((1, 100), (0, 100), (1, 100), (0, 100), (1, 100), (0, 1000))

led = Pin(2, Pin.OUT)
led.value(0)
current_state = None
on = False
pat_index = 0
last = time.ticks_ms()

while True:
    now = time.ticks_ms()
    state = ota_state.state
    if state != current_state:
        current_state = state
        last = now
        pat_index = 0
        on = False
        if state == ota_state.UPDATING:
            led.value(1)
            on = True
        elif state == ota_state.ERROR:
            led.value(ERROR_PATTERN[0][0])
        else:
            led.value(0)
    elif state == ota_state.UPDATING:
        led.value(1)
        on = True
    elif state == ota_state.ERROR:
        if time.ticks_diff(now, last) >= ERROR_PATTERN[pat_index][1]:
            pat_index = (pat_index + 1) % len(ERROR_PATTERN)
            last = now
            led.value(ERROR_PATTERN[pat_index][0])
    else:
        interval = 100 if state == ota_state.CHECKING else BLINK_MS
        if time.ticks_diff(now, last) >= interval:
            on = not on
            led.value(1 if on else 0)
            last = now
    time.sleep_ms(20)
