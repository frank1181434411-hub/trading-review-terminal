import json
import socket
import struct
from datetime import UTC, datetime, timedelta
from threading import Lock
from time import monotonic_ns, time_ns

from .paths import write_json
from .timebase import as_utc, utc

NTP_UNIX_DELTA = 2_208_988_800
NTP_ERA = 2**32
BILLION = 1_000_000_000
CACHE_TTL = timedelta(hours=12)
MAX_OFFSET_US = 300_000_000
DEFAULT_SERVER = "time.windows.com"


def ntp_packet(timestamp_ns):
    whole, part = divmod(timestamp_ns, BILLION)
    stamp = struct.pack("!II", (whole + NTP_UNIX_DELTA) % NTP_ERA, (part << 32) // BILLION)
    return bytes([0x23]) + bytes(39) + stamp


def decode_stamp(data, reference_ns):
    seconds, fraction = struct.unpack("!II", data)
    reference = reference_ns // BILLION + NTP_UNIX_DELTA
    era = (reference - seconds + NTP_ERA // 2) // NTP_ERA
    return (seconds + era * NTP_ERA - NTP_UNIX_DELTA) * BILLION + (fraction * BILLION >> 32)


def offset_from_reply(reply, request, sent, received):
    if (
        len(reply) < 48
        or reply[0] & 7 != 4
        or (reply[0] >> 3) & 7 not in (3, 4)
        or reply[0] >> 6 == 3
        or not 1 <= reply[1] <= 15
    ):
        raise ValueError("NTP 返回无效或时钟未同步")
    if reply[24:32] != request[40:48] or reply[32:40] == bytes(8) or reply[40:48] == bytes(8):
        raise ValueError("NTP 返回的时间戳与请求不匹配")
    remote_in = decode_stamp(reply[32:40], sent)
    remote_out = decode_stamp(reply[40:48], sent)
    elapsed = received - sent
    if remote_out < remote_in or remote_out - remote_in > elapsed + 100_000_000:
        raise ValueError("NTP 返回的延迟异常")
    offset = ((remote_in - sent) + (remote_out - received)) // 2000
    if abs(offset) > MAX_OFFSET_US:
        raise ValueError("NTP 偏移超出可采纳范围")
    return offset


def query_ntp(server=DEFAULT_SERVER, timeout=2):
    family, kind, proto, _, address = socket.getaddrinfo(server, 123, type=socket.SOCK_DGRAM)[0]
    with socket.socket(family, kind, proto) as sock:
        sock.settimeout(timeout)
        sock.connect(address)
        sent = time_ns()
        start = monotonic_ns()
        request = ntp_packet(sent)
        sock.send(request)
        reply = sock.recv(512)
        return offset_from_reply(reply, request, sent, sent + monotonic_ns() - start)


class NetworkClock:
    def __init__(self, path, *, system=lambda: datetime.now(UTC)):
        self.path = path
        self.system = system
        self._guard = Lock()
        self._sample = None

    def read_cache(self):
        try:
            row = json.loads(self.path.read_text(encoding="utf-8"))
            instant, offset = as_utc(row["sampled_at"]), row["offset_us"]
            if type(offset) is int and abs(offset) <= MAX_OFFSET_US:
                with self._guard:
                    if self._sample is None:
                        self._sample = (instant, offset)
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            return

    def offset(self):
        with self._guard:
            if self._sample is None:
                return None
            stamp, offset = self._sample
            age = self.system() - stamp
            return offset if timedelta(seconds=-60) <= age <= CACHE_TTL else None

    def utcnow(self):
        current = as_utc(self.system())
        return current + timedelta(microseconds=self.offset() or 0)

    def synchronize(self, query=query_ntp):
        self.read_cache()
        try:
            offset = query()
            if type(offset) is not int or abs(offset) > MAX_OFFSET_US:
                raise ValueError("NTP 偏移无效")
        except (OSError, ValueError):
            with self._guard:
                self._sample = None
            return None
        stamp = as_utc(self.system())
        with self._guard:
            self._sample = stamp, offset
        try:
            write_json(self.path, {"sampled_at": utc(stamp), "offset_us": offset})
        except OSError:
            pass
        return offset
