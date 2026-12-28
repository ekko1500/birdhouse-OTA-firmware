import gc
import hashlib
import json
import network
import ota_state
import socket
import time
from esp32 import Partition

BLOCK_SIZE = 4096
APP_MAGIC = b"\x32\x54\xcd\xab"


_quiet = False


def _log(*args):
    if not _quiet:
        print(*args)


def _hex(data):
    return "".join("%02x" % b for b in data)


class _Writer:
    def __init__(self, part, max_size):
        self.part = part
        self.max_size = max_size
        self.block = 0
        self.total = 0
        self.buf = bytearray()
        self.hash = hashlib.sha256()

    def write(self, data):
        if not data:
            return
        self.total += len(data)
        if self.total > self.max_size:
            raise ValueError("firmware does not fit in partition")
        self.hash.update(data)
        self.buf.extend(data)
        while len(self.buf) >= BLOCK_SIZE:
            chunk = bytes(self.buf[:BLOCK_SIZE])
            self.buf = self.buf[BLOCK_SIZE:]
            self.part.writeblocks(self.block, chunk)
            self.block += 1
            if self.block % 64 == 0:
                _log("  written", self.block * BLOCK_SIZE)

    def finish(self):
        if self.buf:
            pad = b"\xff" * (BLOCK_SIZE - len(self.buf))
            chunk = bytes(self.buf) + pad
            self.buf = bytearray()
            self.part.writeblocks(self.block, chunk)
            self.block += 1
        if self.total == 0:
            raise ValueError("empty firmware")
        return self.hash.digest(), self.total


def _connect(ssid, password, timeout):
    wlan = network.WLAN(network.STA_IF)
    if not wlan.active():
        wlan.active(True)
    if not wlan.isconnected():
        wlan.connect(ssid, password)
        start = time.ticks_ms()
        while not wlan.isconnected():
            if time.ticks_diff(time.ticks_ms(), start) > timeout * 1000:
                raise OSError("WiFi connect failed, status=%d" % wlan.status())
            time.sleep_ms(250)
    _log("WiFi connected:", wlan.ifconfig()[0])
    return wlan


def _parse_url(url):
    if url.startswith("https://"):
        rest = url[8:]
        port = 443
        secure = True
    elif url.startswith("http://"):
        rest = url[7:]
        port = 80
        secure = False
    else:
        raise ValueError("unsupported URL")
    slash = rest.find("/")
    if slash < 0:
        hostport = rest
        path = "/"
    else:
        hostport = rest[:slash]
        path = rest[slash:]
    if ":" in hostport:
        host, port = hostport.rsplit(":", 1)
        port = int(port)
    else:
        host = hostport
    return host, port, path, secure


def _read_exact(sock, count):
    data = bytearray()
    while len(data) < count:
        chunk = sock.read(count - len(data))
        if not chunk:
            raise OSError("unexpected EOF")
        data.extend(chunk)
    return bytes(data)


def _open_http(url, redirects=5):
    host, port, path, secure = _parse_url(url)
    ai = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)[0]
    sock = socket.socket(ai[0], socket.SOCK_STREAM, ai[2])
    sock.settimeout(20)
    try:
        sock.connect(ai[-1])
        if secure:
            import tls
            ctx = tls.SSLContext(tls.PROTOCOL_TLS_CLIENT)
            ctx.verify_mode = tls.CERT_NONE
            sock = ctx.wrap_socket(sock, server_hostname=host)
        req = "GET %s HTTP/1.1\r\nHost: %s\r\nUser-Agent: MicroPython-OTA\r\nAccept: */*\r\nConnection: close\r\n\r\n" % (path, host)
        sock.write(req.encode())
        line = sock.readline()
        parts = line.split(None, 2)
        if len(parts) < 2:
            raise OSError("bad HTTP status line")
        status = int(parts[1])
        headers = {}
        while True:
            line = sock.readline()
            if not line or line in (b"\r\n", b"\n"):
                break
            k, _, v = line.partition(b":")
            headers[k.strip().lower()] = v.strip()
        if status in (301, 302, 303, 307, 308) and redirects:
            loc = headers.get(b"location")
            sock.close()
            if not loc:
                raise OSError("redirect without Location")
            loc = loc.decode()
            if loc.startswith("/"):
                loc = "%s://%s%s" % ("https" if secure else "http", host, loc)
            return _open_http(loc, redirects - 1)
        if status != 200:
            raise OSError("HTTP status %d" % status)
        return sock, headers
    except Exception:
        try:
            sock.close()
        except Exception:
            pass
        raise


def _body_chunks(sock, headers):
    te = headers.get(b"transfer-encoding", b"").lower()
    if b"chunked" in te:
        while True:
            line = sock.readline()
            if not line:
                raise OSError("truncated chunked response")
            line = line.strip()
            if not line:
                continue
            size = int(line.split(b";", 1)[0], 16)
            if size == 0:
                while True:
                    trailer = sock.readline()
                    if not trailer or trailer in (b"\r\n", b"\n"):
                        return
                continue
            left = size
            while left > 0:
                data = sock.read(min(left, 1024))
                if not data:
                    raise OSError("truncated chunk")
                left -= len(data)
                yield data
            if _read_exact(sock, 2) != b"\r\n":
                raise OSError("bad chunk terminator")
    else:
        cl = headers.get(b"content-length")
        if cl is not None:
            left = int(cl)
            while left > 0:
                data = sock.read(min(left, 1024))
                if not data:
                    raise OSError("truncated response")
                left -= len(data)
                yield data
        else:
            while True:
                data = sock.read(1024)
                if not data:
                    return
                yield data


def _download_small(url, limit=4096):
    sock = None
    try:
        sock, headers = _open_http(url)
        data = bytearray()
        for chunk in _body_chunks(sock, headers):
            data.extend(chunk)
            if len(data) > limit:
                raise ValueError("response too large")
        return bytes(data)
    finally:
        if sock:
            sock.close()


def _download(url, writer):
    sock = None
    try:
        sock, headers = _open_http(url)
        cl = headers.get(b"content-length")
        if cl is not None and int(cl) > writer.max_size:
            raise ValueError("remote file does not fit in partition")
        for chunk in _body_chunks(sock, headers):
            writer.write(chunk)
    finally:
        if sock:
            sock.close()


def current_version():
    try:
        import board_meta
        return int(board_meta.FW_VERSION)
    except ImportError:
        return 1


def fetch_manifest(bases):
    best = None
    last_error = None
    for base in bases:
        if "cdn.jsdelivr.net" in base:
            try:
                _download_small(base.replace("cdn.jsdelivr.net", "purge.jsdelivr.net") + "manifest.json", 4096)
            except Exception as e:
                _log("purge failed:", repr(e))
        url = base + "manifest.json"
        for attempt in range(2):
            try:
                data = _download_small(url)
                item = json.loads(data.decode())
                version = int(item["version"])
                size = int(item["size"])
                sha = str(item["sha256"]).lower()
                name = str(item["file"])
                if len(sha) != 64:
                    raise ValueError("bad sha256 in manifest")
                if best is None or version > int(best["version"]):
                    best = {"version": version, "size": size, "sha256": sha, "file": name}
                _log("manifest:", version, "from", base)
                break
            except (OSError, ValueError) as e:
                last_error = e
                _log("manifest failed:", base, repr(e))
                time.sleep(1)
    if best is None:
        raise last_error if last_error else OSError("no manifest")
    return best


def _verify_readback(part, total, digest_hex):
    head = bytearray(64)
    part.readblocks(0, head)
    if head[0] != 0xE9 or bytes(head[32:36]) != APP_MAGIC:
        raise ValueError("downloaded image is not an ESP32 app binary")
    hasher = hashlib.sha256()
    full = total // BLOCK_SIZE
    rem = total - full * BLOCK_SIZE
    for i in range(full):
        buf = bytearray(BLOCK_SIZE)
        part.readblocks(i, buf)
        hasher.update(buf)
    if rem:
        buf = bytearray(BLOCK_SIZE)
        part.readblocks(full, buf)
        hasher.update(buf[:rem])
    got = _hex(hasher.digest())
    if got != digest_hex:
        raise ValueError("flash readback SHA256 mismatch: " + got)


def run(restart=True, rounds=2, force=False, manifest=None):
    import wifi_ota_config as cfg

    if manifest is None:
        ota_state.state = ota_state.CHECKING
        print("[OTA] checking for updates...")
    try:
        _connect(cfg.WIFI_SSID, cfg.WIFI_PASSWORD, 25)
        if manifest is None:
            manifest = fetch_manifest(cfg.MANIFEST_BASES)
        version = int(manifest["version"])
        current = current_version()
        if not force and version <= current:
            ota_state.state = ota_state.IDLE
            print("[OTA] OK: up to date (version %d)" % current)
            return None
        size = int(manifest["size"])
        sha = str(manifest["sha256"]).lower()
        name = manifest.get("file", "micropython.bin")
        urls = [base + name for base in cfg.MANIFEST_BASES]
        running = Partition(Partition.RUNNING)
        target = running.get_next_update()
        info = target.info()
        _log("OTA slot:", running.info()[4], "->", info[4], hex(info[2]), info[3], "bytes")
        ota_state.state = ota_state.UPDATING
        print("[OTA] updating version %d -> %d (slot %s)" % (current, version, info[4]))
        last_error = None
        for _ in range(rounds):
            for url in urls:
                try:
                    gc.collect()
                    _log("free mem:", gc.mem_free())
                    writer = _Writer(target, info[3])
                    _log("downloading:", url)
                    start = time.ticks_ms()
                    _download(url, writer)
                    elapsed = time.ticks_diff(time.ticks_ms(), start)
                    digest, total = writer.finish()
                    digest_hex = _hex(digest)
                    if total != size:
                        raise ValueError("unexpected size %d" % total)
                    if digest_hex != sha:
                        raise ValueError("download SHA256 mismatch: " + digest_hex)
                    _log("download verified:", total, "bytes", digest_hex, "in", elapsed, "ms")
                    _verify_readback(target, total, digest_hex)
                    _log("flash readback verified")
                    target.set_boot()
                    _log("BOOT_SET", info[4], hex(info[2]))
                    print("[OTA] OK: version %d verified; boot slot %s" % (version, info[4]))
                    if restart:
                        import machine
                        machine.reset()
                    ota_state.state = ota_state.IDLE
                    return version
                except (OSError, ValueError) as e:
                    last_error = e
                    _log("failed:", url, repr(e))
                    time.sleep(1)
        if last_error is None:
            last_error = OSError("update failed")
        raise last_error
    except Exception as e:
        ota_state.state = ota_state.ERROR
        print("[OTA] ERROR:", repr(e))
        raise


def auto_check():
    try:
        return run(restart=True)
    except Exception:
        return False


def _auto_check_thread():
    global _quiet
    _quiet = True
    try:
        auto_check()
    except Exception:
        pass
    finally:
        _quiet = False


def start_auto_check(stack_size=16384):
    import _thread
    _thread.stack_size(stack_size)
    return _thread.start_new_thread(_auto_check_thread, ())
