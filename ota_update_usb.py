#!/usr/bin/env python3
import argparse
import csv
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
APP_MAGIC = b"\x32\x54\xcd\xab"


def run(cmd, capture=False, quiet=False):
    if not quiet:
        print("+", " ".join(str(c) for c in cmd), flush=True)
    return subprocess.run(cmd, check=True, capture_output=capture, text=True)


def mpremote(port, *args, capture=False, quiet=False):
    return run([sys.executable, "-m", "mpremote", "connect", port, *args], capture=capture, quiet=quiet)


def load_ota_parts(csv_path):
    parts = {}
    with open(csv_path, newline="") as f:
        for row in csv.reader(f):
            if not row or row[0].lstrip().startswith("#"):
                continue
            name, typ, subtype, offset, size = [x.strip() for x in row[:5]]
            if typ == "app" and subtype in ("ota_0", "ota_1"):
                parts[subtype] = (int(offset, 0), int(size, 0))
    if set(parts) != {"ota_0", "ota_1"}:
        raise SystemExit("partitions.csv must define ota_0 and ota_1 app partitions")
    return parts


def validate_image(path, max_size):
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        head = f.read(64)
    if len(head) < 64 or head[0] != 0xE9:
        raise SystemExit("firmware is not an ESP32 app image")
    if head[32:36] != APP_MAGIC:
        raise SystemExit("firmware is not an ESP-IDF app image (use the app .bin, not merged firmware.bin)")
    if size > max_size:
        raise SystemExit("firmware is too large: %d > %d" % (size, max_size))
    print("Firmware OK: %d bytes" % size)
    return size


def query_running(port, quiet=False):
    r = mpremote(port, "exec", "from esp32 import Partition; print(Partition(Partition.RUNNING).info()[4])", capture=True, quiet=quiet)
    lines = [line.strip() for line in r.stdout.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def wait_ready(port, timeout=25):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            label = query_running(port, quiet=True)
            if label:
                return label
        except subprocess.CalledProcessError:
            pass
        time.sleep(0.5)
    raise SystemExit("board did not become ready over USB")


def mpremote_retry(port, *args, attempts=10, delay=0.5):
    for attempt in range(attempts):
        try:
            return mpremote(port, *args)
        except subprocess.CalledProcessError:
            if attempt == attempts - 1:
                raise
            time.sleep(delay)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("firmware")
    ap.add_argument("--port", default="COM4")
    ap.add_argument("--baud", type=int, default=460800)
    ap.add_argument("--partitions", default=os.path.join(HERE, "partitions.csv"))
    ap.add_argument("--yes", action="store_true")
    args = ap.parse_args()

    parts = load_ota_parts(args.partitions)
    running = wait_ready(args.port)
    if running not in parts:
        raise SystemExit("unexpected running partition: %r" % running)
    target = "ota_1" if running == "ota_0" else "ota_0"
    offset, size = parts[target]
    validate_image(args.firmware, size)
    print("Running: %s -> target: %s at 0x%06x" % (running, target, offset))

    if not args.yes:
        answer = input("Write firmware to %s on %s? [y/N] " % (target, args.port)).strip().lower()
        if answer not in ("y", "yes"):
            raise SystemExit("Aborted")

    helper = os.path.join(HERE, "ota_updater.py")
    mpremote(args.port, "cp", helper, ":ota_updater.py")

    run([
        sys.executable, "-m", "esptool",
        "--chip", "esp32", "--port", args.port, "--baud", str(args.baud),
        "write-flash", "--flash-mode", "dio", "--flash-size", "4MB", "--flash-freq", "40m",
        hex(offset), args.firmware,
    ])

    wait_ready(args.port)
    mpremote_retry(args.port, "exec", "import ota_updater; ota_updater.set_boot_to_next()")
    mpremote_retry(args.port, "reset")

    deadline = time.time() + 25
    current = ""
    while time.time() < deadline:
        try:
            current = query_running(args.port, quiet=True)
            if current == target:
                break
        except subprocess.CalledProcessError:
            pass
        time.sleep(0.5)
    if current != target:
        raise SystemExit("OTA switch failed: board reports running %r, expected %r" % (current, target))

    mpremote_retry(args.port, "exec", "import ota_updater, sys; ota_updater.confirm_boot(); print(sys.implementation)")
    print("OTA verified: now running from", current)


if __name__ == "__main__":
    main()
