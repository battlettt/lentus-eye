"""Packets between a Lentus Eye node and the gateway over LoRa (915 MHz, Canada's 902 to 928 MHz band).

Every 5 minutes a node sends one REPORT and four FRAME chunks. All little-endian, each ending in a
CRC-16/CCITT (poly 0x1021, init 0xFFFF) so a corrupted packet is dropped, never half-used.

REPORT (26 bytes):
    type u8 = 1 | node u16 | seq u16 | t u32 (unix s) | batt_mv u16 | flags u8 |
    pm1 u16 | pm25 u16 | pm10 u16 (0.1 ug/m3) | dist_mm u16 (0xFFFF = no echo) |
    t_air i16 (0.01 C, the camera's own sensor) | t_max i16 (0.01 C, hottest pixel) | crc u16

FRAME chunk (200 bytes):
    type u8 = 2 | node u16 | seq u16 | chunk u8 (0..3) | 192 pixels u8 | crc u16
    pixel byte b means (b / 2 - 20) C, so -20 to +107 C in 0.5 C steps; 254 = 107 C or hotter,
    255 = no data. Chunk k holds rows 6k to 6k+5 of the 32 x 24 frame. The exact hottest
    pixel travels in the REPORT, so saturating the frame bytes loses nothing the detectors need.

The firmware in firmware/node/node.ino builds exactly these bytes; tests/test_lentus.py checks both ends.
"""
from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field

import numpy as np

T_REPORT, T_FRAME = 1, 2
F_SPS30, F_MLX, F_JSN, F_CLEANED, F_LOWBATT = 1, 2, 4, 8, 16
REPORT_FMT = "<BHHIHBHHHHhh"
REPORT_SIZE = struct.calcsize(REPORT_FMT) + 2
FRAME_HDR = "<BHHB"
ROWS, COLS, CHUNKS = 24, 32, 4
CHUNK_PX = ROWS * COLS // CHUNKS
FRAME_SIZE = struct.calcsize(FRAME_HDR) + CHUNK_PX + 2
NO_ECHO = 0xFFFF


def _crc_table():
    t = []
    for i in range(256):
        c = i << 8
        for _ in range(8):
            c = ((c << 1) ^ 0x1021) & 0xFFFF if c & 0x8000 else (c << 1) & 0xFFFF
        t.append(c)
    return t


_TABLE = _crc_table()


def crc16(data: bytes) -> int:
    c = 0xFFFF
    for b in data:
        c = ((c << 8) & 0xFFFF) ^ _TABLE[((c >> 8) ^ b) & 0xFF]
    return c


def _seal(body: bytes) -> bytes:
    return body + struct.pack("<H", crc16(body))


def _ok(b: bytes) -> bool:
    return len(b) >= 3 and crc16(b[:-2]) == struct.unpack("<H", b[-2:])[0]


@dataclass
class Report:
    node: int
    seq: int
    t: int
    batt_mv: int
    flags: int
    pm1: float | None
    pm25: float | None
    pm10: float | None
    dist_mm: int | None
    t_air: float | None
    t_max: float | None


def _u16(x, scale):
    return 0xFFFF if x is None else max(0, min(0xFFFE, int(round(x * scale))))


def _i16(x):
    return -32768 if x is None else max(-32767, min(32767, int(round(x * 100))))


def pack_report(r: Report) -> bytes:
    return _seal(struct.pack(REPORT_FMT, T_REPORT, r.node, r.seq & 0xFFFF, r.t & 0xFFFFFFFF, r.batt_mv, r.flags,
                             _u16(r.pm1, 10), _u16(r.pm25, 10), _u16(r.pm10, 10),
                             NO_ECHO if r.dist_mm is None else max(0, min(0xFFFE, int(r.dist_mm))),
                             _i16(r.t_air), _i16(r.t_max)))


def quantize_bytes(frame) -> np.ndarray:
    f = np.asarray(frame, float).reshape(ROWS * COLS)
    return np.where(np.isnan(f), 255, np.clip(np.round((np.nan_to_num(f) + 20) * 2), 0, 254)).astype(np.uint8)


def quantize(frame) -> np.ndarray:
    """What a frame looks like after the trip over the air (same as pack_frame then unpack)."""
    q = quantize_bytes(frame).astype(float)
    return np.where(q == 255, np.nan, q / 2 - 20).reshape(ROWS, COLS)


def pack_frame(node: int, seq: int, frame: np.ndarray) -> list[bytes]:
    """32 x 24 frame in C (NaN = no data) to four chunk packets."""
    q = quantize_bytes(frame)
    return [_seal(struct.pack(FRAME_HDR, T_FRAME, node, seq & 0xFFFF, k) + q[k * CHUNK_PX:(k + 1) * CHUNK_PX].tobytes())
            for k in range(CHUNKS)]


def unpack(b: bytes):
    """Returns a Report, a (node, seq, chunk, pixels) tuple, or None for anything corrupt or unknown."""
    if not _ok(b):
        return None
    if b[0] == T_REPORT and len(b) == REPORT_SIZE:
        _, node, seq, t, mv, fl, p1, p25, p10, d, ta, tm = struct.unpack(REPORT_FMT, b[:-2])
        f = lambda v: None if v == 0xFFFF else v / 10.0  # noqa: E731
        return Report(node, seq, t, mv, fl, f(p1), f(p25), f(p10), None if d == NO_ECHO else d,
                      None if ta == -32768 else ta / 100.0, None if tm == -32768 else tm / 100.0)
    if b[0] == T_FRAME and len(b) == FRAME_SIZE:
        _, node, seq, k = struct.unpack(FRAME_HDR, b[:6])
        if k >= CHUNKS:
            return None
        q = np.frombuffer(b[6:-2], np.uint8).astype(float)
        return node, seq, k, np.where(q == 255, np.nan, q / 2 - 20)
    return None


@dataclass
class FrameAssembler:
    """Collects the four chunks of each frame; a frame with a lost chunk keeps NaN rows."""
    parts: dict = field(default_factory=dict)

    def add(self, node: int, seq: int, k: int, px: np.ndarray) -> None:
        f = self.parts.setdefault((node, seq), np.full(ROWS * COLS, np.nan))
        f[k * CHUNK_PX:(k + 1) * CHUNK_PX] = px

    def take(self, node: int, seq: int) -> np.ndarray | None:
        f = self.parts.pop((node, seq), None)
        for key in [k for k in self.parts if k[0] == node and (seq - k[1]) & 0xFFFF < 0x8000]:
            del self.parts[key]       # older, never completed
        return None if f is None else f.reshape(ROWS, COLS)


def airtime_s(payload: int, sf: int = 7, bw_hz: float = 125e3, cr: int = 1, preamble: int = 8,
              explicit_header: bool = True, crc: bool = True) -> float:
    """LoRa time on air, using the time-on-air formula in Semtech's SX1276 datasheet."""
    ts = 2 ** sf / bw_hz
    de = 1 if ts > 0.016 else 0
    ih = 0 if explicit_header else 1
    n = 8 + max(math.ceil((8 * payload - 4 * sf + 28 + 16 * crc - 20 * ih) / (4 * (sf - 2 * de))) * (cr + 4), 0)
    return (preamble + 4.25) * ts + n * ts

