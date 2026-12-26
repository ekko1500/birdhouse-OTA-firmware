# This file is executed on every boot (including wake-boot from deepsleep)
try:
    from esp32 import Partition
    Partition.mark_app_valid_cancel_rollback()
except Exception:
    pass
