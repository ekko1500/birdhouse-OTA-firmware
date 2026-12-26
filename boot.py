# This file is executed on every boot (including wake-boot from deepsleep)
try:
    from esp32 import Partition
    Partition.mark_app_valid_cancel_rollback()
except Exception:
    pass
try:
    import wifi_ota
    wifi_ota.start_auto_check()
except Exception as e:
    print("OTA check skipped:", e)
