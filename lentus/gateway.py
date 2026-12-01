"""The server side: LoRa packets in, alerts with reasons out.

The gateway board (firmware/gateway) prints every packet it hears as  RX,<rssi>,<hex>  on USB serial. This class
decodes them, rebuilds each node's thermal frame from its four chunks, runs the detectors and fuses them.

nodes.json:
    {"nodes": {"1": {"lat": 43.75, "lon": -79.27, "utc_offset_h": -5,
                     "alarm_distance_m": 0.6}}}
alarm_distance_m is how far below the ultrasonic sensor the water is when it should raise the alarm (for a
culvert: the distance from the sensor down to the culvert's crown). Leave it out for a node with no stream.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from . import lora
from .fuse import Alert, NodeFusion
from .heat import HeatDetector
from .smoke import SmokeDetector
from .water import WaterDetector

SLOT = 300


@dataclass
class NodeState:
    cfg: dict
    heat: HeatDetector = field(default_factory=HeatDetector)
    water: WaterDetector | None = None
    fusion: NodeFusion | None = None
    last_heat: object = None
    last_water: object = None
    pending: dict = field(default_factory=dict)        # seq -> Report


class Gateway:
    def __init__(self, cfg: dict):
        self.nodes = {}
        for k, c in cfg["nodes"].items():
            n = int(k)
            st = NodeState(c, fusion=NodeFusion(n))
            if c.get("alarm_distance_m") is not None:
                st.water = WaterDetector(0.0, -float(c["alarm_distance_m"]))
            self.nodes[n] = st
        self.smoke = SmokeDetector({n: (s.cfg["lat"], s.cfg["lon"]) for n, s in self.nodes.items()})
        self.frames = lora.FrameAssembler()
        self.slots: dict[int, dict] = {}
        self.dropped = 0
        self.log: list[str] = []

    @classmethod
    def from_file(cls, path):
        return cls(json.load(open(path)))

    def feed(self, raw: bytes, rx_time: float | None = None) -> list[Alert]:
        """rx_time: the receive time (unix s). Nodes have no real clock, only a relative one, so a live
        gateway stamps reports with the time it heard them."""
        p = lora.unpack(raw)
        if p is None:
            self.dropped += 1
            return []
        if isinstance(p, lora.Report):
            st = self.nodes.get(p.node)
            if st is None:
                return []
            if rx_time is not None:
                p.t = int(rx_time)
            out = []
            for seq in [s for s in st.pending if s != p.seq]:       # an older cycle never completed
                out += self._finish(p.node, seq)
            st.pending[p.seq] = p
            out += self._close_slots(p.t // SLOT)
            if not p.flags & lora.F_MLX:          # no frame coming for this cycle
                out += self._finish(p.node, p.seq)
            return out
        node, seq, k, px = p
        if node not in self.nodes:
            return []
        self.frames.add(node, seq, k, px)
        return self._finish(node, seq) if k == lora.CHUNKS - 1 else []

    def _finish(self, node, seq) -> list[Alert]:
        st = self.nodes[node]
        r = st.pending.pop(seq, None)
        frame = self.frames.take(node, seq)
        if r is None:
            return []
        local = r.t + int(3600 * st.cfg.get("utc_offset_h", -5))
        if frame is not None and r.flags & lora.F_MLX:
            st.last_heat = st.heat.update(local, frame)
        if st.water is not None:
            st.last_water = st.water.update(r.t, r.dist_mm if r.flags & lora.F_JSN else None)
        self.slots.setdefault(r.t // SLOT, {})[node] = r.pm25 if r.flags & lora.F_SPS30 else None
        return []

    def _close_slots(self, now_slot) -> list[Alert]:
        out = []
        for slot in sorted(s for s in self.slots if s < now_slot):
            ss = self.smoke.update(self.slots.pop(slot))
            for n, st in self.nodes.items():
                out += st.fusion.update(slot * SLOT, heat=st.last_heat, smoke=ss[n], water=st.last_water)
                st.last_heat = st.last_water = None
        return out

    def flush(self) -> list[Alert]:
        out = []
        for n, st in self.nodes.items():
            for seq in list(st.pending):
                out += self._finish(n, seq)
        return out + self._close_slots(1 << 62)


def serial_lines(port: str, baud: int = 115200):
    import serial          # pyserial, the [gateway] extra
    with serial.Serial(port, baud, timeout=1) as s:
        while True:
            line = s.readline().decode("ascii", "replace").strip()
            if line:
                yield line


def parse_rx(line: str) -> bytes | None:
    parts = line.split(",")
    if len(parts) != 3 or parts[0] != "RX":
        return None
    try:
        return bytes.fromhex(parts[2])
    except ValueError:
        return None
