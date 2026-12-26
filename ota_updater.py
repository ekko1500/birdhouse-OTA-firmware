from esp32 import Partition
import os

BLOCK_SIZE = 4096
APP_MAGIC = b"\x32\x54\xcd\xab"


def _running():
    return Partition(Partition.RUNNING)


def _next():
    return _running().get_next_update()


def _is_app_image(part):
    buf = bytearray(64)
    part.readblocks(0, buf)
    return buf[0] == 0xE9 and bytes(buf[32:36]) == APP_MAGIC


def status():
    r = _running()
    n = r.get_next_update()
    ri = r.info()
    ni = n.info()
    print("running:", ri[4], hex(ri[2]), ri[3], "bytes", "app_ok=" + str(_is_app_image(r)))
    print("next:   ", ni[4], hex(ni[2]), ni[3], "bytes", "app_ok=" + str(_is_app_image(n)))


def confirm_boot():
    Partition.mark_app_valid_cancel_rollback()
    return True


def set_boot_to_next():
    target = _next()
    info = target.info()
    if not _is_app_image(target):
        raise ValueError("inactive OTA slot does not contain a valid app image")
    target.set_boot()
    print("BOOT_SET", info[4], hex(info[2]))
    return info[4]


def update_from_file(path="/update.bin", restart=True):
    target = _next()
    info = target.info()
    length = os.stat(path)[6]
    if length == 0 or length > info[3]:
        raise ValueError("image size does not fit in " + info[4])
    with open(path, "rb") as f:
        head = f.read(64)
        if len(head) < 64 or head[0] != 0xE9 or head[32:36] != APP_MAGIC:
            raise ValueError("not an ESP32 app image")
        f.seek(0)
        blocks = (length + BLOCK_SIZE - 1) // BLOCK_SIZE
        for i in range(blocks):
            data = f.read(BLOCK_SIZE)
            if len(data) < BLOCK_SIZE:
                data += b"\xff" * (BLOCK_SIZE - len(data))
            target.writeblocks(i, data)
            if i % 32 == 31 or i == blocks - 1:
                print("writing", i + 1, "/", blocks)
        f.seek(0)
        for i in range(blocks):
            expected = f.read(BLOCK_SIZE)
            if len(expected) < BLOCK_SIZE:
                expected += b"\xff" * (BLOCK_SIZE - len(expected))
            buf = bytearray(BLOCK_SIZE)
            target.readblocks(i, buf)
            if bytes(buf) != expected:
                raise ValueError("verification failed at block %d" % i)
    target.set_boot()
    print("OTA_OK", info[4], hex(info[2]), length)
    if restart:
        import machine
        machine.reset()
    return True
