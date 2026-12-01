"""Heat: a hotspot in the thermal frame that is new for this time of day, stays, and grows.

Each frame (32 x 24, C) first has its own median taken off, so a warm afternoon or a passing cloud moves the
whole scene and cancels. What is left is compared, pixel by pixel, with the frames within 15 minutes either
side of this time of day on up to 7 earlier days. Sun matters: a rock is far warmer than the grass on a
clear afternoon than on a grey one. So each pixel's norm is a straight line in the frame's spread S (90th
minus 10th percentile of the non-sky pixels), fitted over those past frames:

    d(p)  = T(p) - median(T)
    d(p) ~ alpha(p) + beta(p) * S                                        (fitted on past days)
    a(p)  = d(p) - (alpha(p) + beta(p) * S_now)                          (anomaly, K)
    s(p)  = 1.4826 x MAD of the fit's residuals, widened when S_now is outside every S seen

Sky pixels (more than 6 K below the scene median in over 90 % of history) are never candidates. A pixel is a
candidate when a > 2.5 K and a > 4 s. A rock that warms every sunny afternoon is in its own history, so it
is not a candidate. Candidates are joined into clusters and tracked from frame to frame.

* WATCH: a track seen in 2 frames in a row.
* ALERT: a track whose summed anomaly rose in each of the last two frames, by 15 % or more in all, while its
  hottest pixel gained at least 1 K. Fires grow; sun on a rock or a reflection does not keep growing. Once
  alerted, a track stays alerted.
* Sun glint: a track that vanishes within 45 minutes is remembered with its pixels and time of day. For 14
  days, candidates on those pixels (and the pixels around them) within 40 minutes of that time are
  ignored, because a reflection of the sun comes back at nearly the same time the next clear day. A fire is
  never forgotten this way: it does not vanish.

With under 2 days of history there is no time-of-day norm yet, and a pixel must instead stand 8 K above its
5 x 5 neighbourhood.
"""
from __future__ import annotations

import warnings
from dataclasses import dataclass, field

import numpy as np
from scipy import ndimage

ROWS, COLS = 24, 32
SLOT = 300
SLOTS = 86400 // SLOT


@dataclass
class HeatParams:
    days: int = 7
    min_a: float = 2.5
    z: float = 4.0
    s_floor: float = 0.5
    growth: float = 1.15
    min_rise: float = 1.0          # K, peak anomaly gain over the last two frames
    glint_max_frames: int = 9       # 45 min
    glint_window_s: int = 2400      # 40 min
    glint_days: int = 14
    cold_start_k: float = 8.0
    sky_k: float = 6.0


@dataclass
class Track:
    pixels: set
    scores: list
    peaks: list
    start: int
    alerted: bool = False


@dataclass
class HeatState:
    level: int = 0
    reason: str = ""
    peak_a: float = 0.0
    n_pixels: int = 0
    where: tuple | None = None


@dataclass
class HeatDetector:
    p: HeatParams = field(default_factory=HeatParams)

    def __post_init__(self):
        self.hist = np.full((self.p.days, SLOTS, ROWS * COLS), np.nan, np.float32)
        self.hist_day = np.full(self.p.days, -1)
        self.xs = np.full((self.p.days, SLOTS), np.nan)
        self.tracks: list[Track] = []
        self.glints: list[tuple[int, int, int]] = []        # (pixel, time of day s, day)
        self.last_t = None

    def _norm(self, day, slot, x_now):
        """Per-pixel normal for this time of day, allowing for how sunny it is right now.

        Over the same 35 minutes of day on earlier days, fit d(p) = alpha(p) + beta(p) x S by least squares,
        where S is the frame's 90th minus 10th percentile (high on a sunny afternoon, low under cloud or at
        night). Returns the expected d now, and the spread of the fit's residuals."""
        keep = (self.hist_day >= 0) & (self.hist_day != day) & (self.hist_day >= day - self.p.days)
        if keep.sum() < 2:
            return None, None
        sl = [(slot + k) % SLOTS for k in range(-3, 4)]
        ix = np.ix_(np.flatnonzero(keep), sl)
        arr = self.hist[ix].reshape(-1, ROWS * COLS)
        S = self.xs[ix].reshape(-1)
        ok = np.isfinite(S) & np.isfinite(arr).all(axis=1)
        if ok.sum() < 10:
            return None, None
        arr, S = arr[ok].astype(float), S[ok]
        sm, mean = S.mean(), arr.mean(axis=0)
        vs = float(((S - sm) ** 2).sum())
        beta = (S - sm) @ (arr - mean) / vs if vs > 1.0 else np.zeros(arr.shape[1])
        x = float(x_now[0])
        fit = mean + beta * (x - sm)
        res = arr - mean - np.outer(S - sm, beta)
        s = 1.4826 * np.median(np.abs(res - np.median(res, axis=0)), axis=0)
        s = s + np.abs(beta) * max(0.0, x - S.max(), S.min() - x)     # sunnier or duller than anything seen
        return fit, np.maximum(s, self.p.s_floor)

    def _sky(self, day):
        """Pixels that are always far colder than the scene are sky (or something that cannot burn)."""
        keep = (self.hist_day >= 0) & (self.hist_day != day)
        if not keep.any():
            return np.zeros(ROWS * COLS, bool)
        h = self.hist[keep].reshape(-1, ROWS * COLS)
        h = h[np.isfinite(h).all(axis=1)]
        return (h < -self.p.sky_k).mean(axis=0) > 0.9 if len(h) else np.zeros(ROWS * COLS, bool)

    def _glint_mask(self, t, day):
        tod = t % 86400
        self.glints = [g for g in self.glints if day - g[2] <= self.p.glint_days]
        m = np.zeros(ROWS * COLS, bool)
        for px, gt, _ in self.glints:
            dtod = abs(tod - gt)
            if min(dtod, 86400 - dtod) <= self.p.glint_window_s:
                m[px] = True
        return ndimage.binary_dilation(m.reshape(ROWS, COLS), np.ones((3, 3), bool))

    def update(self, t: int, frame: np.ndarray) -> HeatState:
        """t: local time in seconds (time of day matters), frame: 24 x 32 in C, NaN where missing."""
        f = np.asarray(frame, float).reshape(ROWS, COLS)
        day, slot = t // 86400, (t % 86400) // SLOT
        if not np.isfinite(f).any():
            return HeatState()
        d = f - np.nanmedian(f)
        sky = self._sky(day) if slot == 0 or not hasattr(self, "_skymask") else self._skymask
        self._skymask = sky
        ground = d.ravel()[~sky]
        ground = ground[np.isfinite(ground)]
        spread_now = float(np.percentile(ground, 90) - np.percentile(ground, 10)) if len(ground) > 20 else np.nan
        x_now = np.array([spread_now])
        b, s = self._norm(day, slot, x_now) if np.isfinite(x_now).all() else (None, None)
        if b is not None:
            a = d.ravel() - b
            cand = (a > self.p.min_a) & (a > self.p.z * s)
            a, cand = a.reshape(ROWS, COLS), cand.reshape(ROWS, COLS)
        else:
            a = d - ndimage.median_filter(np.nan_to_num(d), size=5)
            cand = a > self.p.cold_start_k
        cand &= np.isfinite(a) & ~self._glint_mask(t, day) & ~sky.reshape(ROWS, COLS)
        # remember this frame for later days
        k = day % self.p.days
        if self.hist_day[k] != day:
            self.hist[k] = np.nan
            self.xs[k] = np.nan
            self.hist_day[k] = day
        self.hist[k, slot] = d.ravel()
        self.xs[k, slot] = spread_now
        return self._track(t, day, np.nan_to_num(a), cand)

    def _track(self, t, day, a, cand) -> HeatState:
        lab, n = ndimage.label(cand, np.ones((3, 3), bool))
        clusters = []
        for i in range(1, n + 1):
            idx = np.flatnonzero(lab.ravel() == i)
            clusters.append((set(idx.tolist()), float(a.ravel()[idx].sum()), float(a.ravel()[idx].max())))
        new_tracks, used = [], set()
        for tr in self.tracks:
            near = set()
            for px in tr.pixels:
                r, c = divmod(px, COLS)
                near |= {rr * COLS + cc for rr in range(r - 1, r + 2) for cc in range(c - 1, c + 2) if 0 <= rr < ROWS and 0 <= cc < COLS}
            hit = [j for j, cl in enumerate(clusters) if j not in used and cl[0] & near]
            if hit:
                used |= set(hit)
                tr.pixels = set().union(*(clusters[j][0] for j in hit))
                tr.scores.append(sum(clusters[j][1] for j in hit))
                tr.peaks.append(max(clusters[j][2] for j in hit))
                new_tracks.append(tr)
            elif len(tr.scores) <= self.p.glint_max_frames:
                tod = (tr.start + (len(tr.scores) - 1) * SLOT // 2) % 86400
                self.glints += [(px, tod, day) for px in tr.pixels]
        for j, cl in enumerate(clusters):
            if j not in used:
                new_tracks.append(Track(cl[0], [cl[1]], [cl[2]], t))
        self.tracks = new_tracks
        best = HeatState()
        for tr in self.tracks:
            sc = tr.scores
            lvl = 0
            pk = tr.peaks
            if len(sc) >= 3 and sc[-1] >= self.p.growth * sc[-3] and sc[-1] > sc[-2] > sc[-3] and pk[-1] - pk[-3] >= self.p.min_rise:
                tr.alerted = True
            if tr.alerted:
                lvl = 2
            elif len(sc) >= 2:
                lvl = 1
            if lvl > best.level or (lvl == best.level and lvl and tr.peaks[-1] > best.peak_a):
                r, c = divmod(min(tr.pixels), COLS)
                verb = "growing" if lvl == 2 else "steady so far"
                best = HeatState(lvl, f"{len(tr.pixels)}-pixel hotspot near row {r} col {c}, +{tr.peaks[-1]:.1f} K over "
                                      f"its usual for this time of day, seen {len(sc)} frames, {verb}",
                                 tr.peaks[-1], len(tr.pixels), (r, c))
        return best
