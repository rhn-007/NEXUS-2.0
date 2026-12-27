"""Static geometry for the NEXUS entity (numpy only: no Qt, no OpenGL).

Everything here is generated once from a fixed seed. The GPU animates it every
frame (see shaders.py), so nothing in this module runs per frame except
make_bolt(), which builds one new lightning filament at a time.

Two kinds of primitive are produced:

    points    float32 (N, 12): three vec4 per point  (A, B, C)
    segments  float32 (N, 12): three vec4 per line   (A, B, P)

What each vec4 means depends on the layer; the comments next to every builder
and the matching branch in shaders.py are the reference.

Seamless clocks
---------------
The shader computes motion as  speed * clock.  Clocks are wrapped at
CLOCK_PERIOD so float32 never loses precision, however long NEXUS runs. A wrap
is invisible only if speed * CLOCK_PERIOD is a whole number of turns, so every
speed is rounded to such a value here (q_trig / q_unit).
"""

import math

import numpy as np

TAU = math.tau
CLOCK_PERIOD = TAU * 64.0


def q_trig(speed):
    """Round an angular speed (rad/s) so that speed * CLOCK_PERIOD is a multiple of 2*pi."""
    return np.round(np.asarray(speed, dtype=np.float64) * 64.0) / 64.0


def q_unit(speed, unit=1.0):
    """Round a speed so that speed * CLOCK_PERIOD is a multiple of `unit` (1 = one cycle)."""
    return np.round(np.asarray(speed, dtype=np.float64) * CLOCK_PERIOD / unit) * unit / CLOCK_PERIOD


# (scale, flatten, thickness, brightness, inner)
RING_SPECS = (
    (1.40, 0.62, 1, 0.95, False), (1.27, 0.88, 3, 0.85, False),
    (1.16, 0.74, 1, 1.05, False), (1.08, 0.93, 1, 0.80, False),
    (1.33, 0.52, 1, 0.70, False),
    (0.31, 0.80, 1, 1.00, True), (0.24, 0.62, 1, 1.15, True),
    (0.19, 0.93, 1, 1.30, True),
)
MAX_RING_LINES = 16
SPOKE_PIECES = 22
BOLT_NODES = 17            # 4 rounds of midpoint displacement: 2 -> 3 -> 5 -> 9 -> 17
BOLT_SEGMENTS = BOLT_NODES - 1
WAVE_SEGMENTS = 144
MOTE_TRAIL = 7
SPARK_TRAIL = 5

# Capacity of the geometry (the highest quality). Lower qualities draw a prefix.
COUNTS = dict(dust=14000, frags=1500, arcs=90, bands=6, band_points=520,
              cloud=2400, motes=64, sparks=100, bolts=34, spokes=44, bokeh=14)


def _normalise(vectors):
    vectors = np.asarray(vectors, dtype=np.float64)
    length = np.linalg.norm(vectors, axis=-1, keepdims=True)
    return vectors / np.maximum(length, 1e-12)


def tangent_basis(normals):
    """Two unit vectors perpendicular to each row of `normals` (and to each other)."""
    normals = _normalise(normals)
    helper = np.where(np.abs(normals[:, 1:2]) < 0.9,
                      np.array([[0.0, 1.0, 0.0]]), np.array([[1.0, 0.0, 0.0]]))
    first = _normalise(np.cross(helper, normals))
    second = np.cross(normals, first)
    return first, second


def rotation_matrix(yaw, pitch, roll):
    """3x3 rotation; applied to column vectors (matrix @ v)."""
    cy, sy = math.cos(yaw), math.sin(yaw)
    cp, sp = math.cos(pitch), math.sin(pitch)
    cr, sr = math.cos(roll), math.sin(roll)
    ry = np.array([[cy, 0.0, sy], [0.0, 1.0, 0.0], [-sy, 0.0, cy]])
    rx = np.array([[1.0, 0.0, 0.0], [0.0, cp, -sp], [0.0, sp, cp]])
    rz = np.array([[cr, -sr, 0.0], [sr, cr, 0.0], [0.0, 0.0, 1.0]])
    return rz @ rx @ ry


def _vec4(*columns, count):
    """Stack columns (scalars, 1-D arrays or (n,3) arrays) into an (n, 4) float32 array."""
    out = np.zeros((count, 4), dtype=np.float32)
    at = 0
    for column in columns:
        column = np.asarray(column, dtype=np.float64)
        if column.ndim == 0:
            out[:, at] = column
            at += 1
        elif column.ndim == 1:
            out[:, at] = column
            at += 1
        else:
            width = column.shape[1]
            out[:, at:at + width] = column
            at += width
    return out


def _pack(a, b, c):
    return np.ascontiguousarray(np.concatenate((a, b, c), axis=1), dtype=np.float32)


class Geometry:
    """All static data the renderer uploads. Build once with Geometry()."""

    def __init__(self, seed=27011):
        self.rng = np.random.default_rng(seed)
        self.live_rng = np.random.default_rng(seed + 1)
        self.points = {}
        self.segments = {}
        self._clump_centres = self._unit_vectors(16)
        self._clump_sigma = self.rng.uniform(0.16, 0.46, 16)

        self._build_rings()
        self._build_dust()
        self._build_fragments()
        self._build_bands()
        self._build_spokes()
        self._build_bolts()
        self._build_core()
        self._build_particles()
        self._build_waves()

    # ------------------------------------------------------------------ helpers

    def _unit_vectors(self, count):
        return _normalise(self.rng.normal(size=(count, 3)))

    def _clumped(self, count, share=0.5):
        """Unit vectors: part uniform, part gathered in irregular patches. Shuffled."""
        clumped = int(count * share)
        uniform = self._unit_vectors(count - clumped)
        which = self.rng.integers(0, len(self._clump_centres), clumped)
        spread = self.rng.normal(size=(clumped, 3)) * self._clump_sigma[which, None]
        patches = _normalise(self._clump_centres[which] + spread)
        merged = np.concatenate((uniform, patches))
        return merged[self.rng.permutation(count)]

    # ------------------------------------------------------------------ rings

    def _build_rings(self):
        """Orbital ellipses (tilted, each turning about its own axis) with ticks and tiles."""
        rng = self.rng
        ring_count = len(RING_SPECS)
        self.ring_count = ring_count
        self.ring_normal = self._unit_vectors(ring_count)
        self.ring_u0, self.ring_v0 = tangent_basis(self.ring_normal)
        # Each ring turns at its own speed and direction (rad/s about its normal).
        self.ring_speed = rng.choice((-1.0, 1.0), ring_count) * rng.uniform(0.10, 0.34, ring_count)

        geom = np.zeros((MAX_RING_LINES, 4), dtype=np.float32)   # scale, flatten, base, ring id
        dash = np.zeros((MAX_RING_LINES, 4), dtype=np.float32)   # cycles, cycles/s, duty
        bump = np.zeros((MAX_RING_LINES, 4), dtype=np.float32)   # arc A, arc B, speed A, speed B
        self.ring_primary_line = []                               # ring id -> its first line
        line_ranges = []
        segments = []
        line = 0
        for ring, (scale, flatten, thickness, brightness, inner) in enumerate(RING_SPECS):
            offsets = (0.0,) if thickness == 1 else (-0.014, 0.0, 0.014)
            self.ring_primary_line.append(line + (0 if thickness == 1 else 1))
            steps = 160 if scale > 1.0 else 120 if scale > 0.5 else 72
            for offset in offsets:
                geom[line] = (scale + offset, flatten,
                              brightness * (0.55 if offset else 1.0), ring)
                dash[line] = (rng.integers(5, 15),
                              q_unit(rng.uniform(0.05, 0.25) * rng.choice((-1, 1))),
                              rng.uniform(0.45, 0.8), 0.0)
                bump[line] = (rng.uniform(0, TAU), rng.uniform(0, TAU),
                              q_trig(rng.uniform(0.4, 1.1) * rng.choice((-1, 1))),
                              q_trig(rng.uniform(0.3, 0.9) * rng.choice((-1, 1))))
                theta = np.linspace(0.0, TAU, steps + 1)
                a = _vec4(np.full(steps, line), theta[:-1], 0.0, 0.0, count=steps)
                b = _vec4(np.full(steps, line), theta[1:], 0.0, 0.0, count=steps)
                p = np.zeros((steps, 4), dtype=np.float32)
                segments.append(_pack(a, b, p))
                line_ranges.append((line, steps))
                line += 1
        self.ring_lines = line
        self.ring_geom, self.ring_dash, self.ring_bump = geom, dash, bump
        self.segments["rings"] = np.concatenate(segments)

        # Tick marks on the larger rings (short strokes pointing outward).
        ticks = []
        for ring in (0, 2, 3, 4):
            count = 90 if ring in (0, 2) else 60
            primary = self.ring_primary_line[ring]
            for index in range(count):
                long_tick = index % 5 == 0
                lo, hi = (0.010, 0.036) if long_tick else (0.010, 0.024)
                ticks.append((primary, TAU * index / count, lo, hi))
        ticks = np.array(ticks, dtype=np.float64)
        n = len(ticks)
        self.segments["ticks"] = _pack(
            _vec4(ticks, count=n), np.zeros((n, 4), np.float32),
            _vec4(0.34, 0.0, 0.0, 0.0, count=n))

        # Chunky data tiles riding the rings (like the blocks in the references).
        blocks = 26
        ring_choice = rng.choice([0, 1, 2, 4], blocks)
        lines = np.array([self.ring_primary_line[r] for r in ring_choice], dtype=np.float64)
        theta0 = rng.uniform(0, TAU, blocks)
        speed = q_trig(rng.choice((-1, 1), blocks) * rng.uniform(0.05, 0.22, blocks))
        length = rng.uniform(0.03, 0.11, blocks)
        self.segments["tiles"] = _pack(
            _vec4(lines, theta0, speed, length, count=blocks),
            np.zeros((blocks, 4), np.float32),
            _vec4(1.6, 2.4, 0.0, 0.0, count=blocks))

    # ------------------------------------------------------------------ shell

    def _build_dust(self):
        """The thin, irregular shell of golden sparks. A=(xyz, weight) B=(phase, rate)."""
        rng = self.rng
        count = COUNTS["dust"]
        directions = self._clumped(count, 0.45)
        radius = 1.0 + rng.normal(0.0, 0.011, count)
        stray = rng.random(count) < 0.035
        radius[stray] = rng.uniform(1.04, 1.5, stray.sum())
        brightness = rng.lognormal(-0.35, 0.65, count)
        brightness[rng.random(count) < 0.06] *= 3.2
        self.points["dust"] = _pack(
            _vec4(directions * radius[:, None], brightness * 0.55, count=count),
            _vec4(rng.uniform(0, TAU, count), q_trig(rng.uniform(0.6, 2.6, count)), 0, 0, count=count),
            np.zeros((count, 4), np.float32))

    def _build_fragments(self):
        """Circuit-board strokes lying on the shell, plus long arcs. Segments on the sphere.

        A=(start xyz) B=(end xyz) P=(weight, phase, rate). Pieces are short enough
        (<= 0.055 rad) that straight chords stay on the surface to well under a pixel.
        Fragments are emitted in random order and each fragment's pieces are
        consecutive, so drawing a prefix keeps whole fragments (adaptive density).
        """
        rng = self.rng
        count = COUNTS["frags"]
        centres = self._clumped(count, 0.55)
        east, north = tangent_basis(centres)
        aligned = rng.random(count) < 0.62
        quarter = rng.integers(0, 2, count) * (math.pi / 2)
        angle = np.where(aligned, quarter + rng.normal(0, 0.05, count),
                         rng.uniform(0, math.pi, count))
        length = np.clip(rng.lognormal(math.log(0.05), 0.62, count), 0.012, 0.22)
        chain = rng.random(count) < 0.34          # stair-step circuit trace
        elbow = rng.random(count) < 0.30
        phase = rng.uniform(0, TAU, count)
        rate = q_trig(rng.uniform(0.4, 3.0, count))
        strength = rng.lognormal(-0.1, 0.45, count) * 0.62

        starts, ends, params = [], [], []

        def add_path(path, w, ph, rt):
            path = _normalise(path)
            starts.append(path[:-1])
            ends.append(path[1:])
            params.append(np.tile([w, ph, rt, 0.0], (len(path) - 1, 1)))

        for i in range(count):
            direction = math.cos(angle[i]) * east[i] + math.sin(angle[i]) * north[i]
            side = _normalise(np.cross(centres[i], direction)[None, :])[0]
            span = length[i]
            if chain[i]:
                # Alternate along / across, like a trace on a circuit board.
                position = centres[i].copy()
                nodes = [position.copy()]
                for step in range(int(rng.integers(3, 7))):
                    axis = direction if step % 2 == 0 else side
                    run = rng.uniform(0.008, 0.045) * (1 if rng.random() < 0.7 else -1)
                    position = _normalise((position + axis * run)[None, :])[0]
                    nodes.append(position.copy())
                add_path(np.array(nodes), strength[i], phase[i], rate[i])
                continue
            pieces = max(1, int(math.ceil(span / 0.055)))
            along = np.linspace(-span / 2, span / 2, pieces + 1)
            add_path(centres[i][None, :] + direction[None, :] * along[:, None],
                     strength[i], phase[i], rate[i])
            if elbow[i]:
                base = centres[i] + direction * (span / 2)
                add_path(base[None, :] + side[None, :] * np.linspace(0, span * 0.45, 3)[:, None],
                         strength[i], phase[i], rate[i])

        # Long, faint arcs around the shell (the sweeping curves in the references).
        arc_centres = self._unit_vectors(COUNTS["arcs"])
        a_east, a_north = tangent_basis(arc_centres)
        for i in range(COUNTS["arcs"]):
            theta = rng.uniform(0, math.pi)
            direction = math.cos(theta) * a_east[i] + math.sin(theta) * a_north[i]
            span = rng.uniform(0.25, 0.9)
            pieces = int(math.ceil(span / 0.05))
            along = np.linspace(-span / 2, span / 2, pieces + 1)
            # Great-circle arc: rotate the centre toward `direction`.
            path = (np.cos(along)[:, None] * arc_centres[i][None, :]
                    + np.sin(along)[:, None] * direction[None, :])
            path *= 1.0 + rng.normal(0.0, 0.006)
            add_path(path, rng.uniform(0.14, 0.34), rng.uniform(0, TAU),
                     q_trig(rng.uniform(0.2, 0.9)))

        a = np.concatenate(starts)
        b = np.concatenate(ends)
        p = np.concatenate(params)
        n = len(a)
        zero = np.zeros((n, 1))
        self.segments["frags"] = _pack(np.hstack((a, zero)), np.hstack((b, zero)), p)
        # Where the long arcs start, so quality can keep them while thinning circuit pieces.
        self.frag_arc_start = n - sum(len(x) for x in starts[-COUNTS["arcs"]:])

    def _build_bands(self):
        """Streams of dust circling the sphere on tilted bands.

        A=(axis, weight) B=(polar angle, psi, speed, radius) C=(u axis, 0)
        """
        rng = self.rng
        bands = COUNTS["bands"]
        per_band = COUNTS["band_points"]
        axes = self._unit_vectors(bands)
        first, _second = tangent_basis(axes)
        polar = rng.uniform(0.35, 1.25, bands)
        speeds = q_trig(rng.choice((-1.0, 1.0), bands) * rng.uniform(0.15, 0.5, bands))
        band_id = np.repeat(np.arange(bands), per_band)
        total = bands * per_band
        psi = rng.uniform(0, TAU, total)
        keep = np.ones(total, dtype=bool)
        for band in range(bands):                   # gaps break each band into streams
            mask = np.where(band_id == band)[0]
            for centre in rng.uniform(0, TAU, 3):
                width = rng.uniform(0.25, 0.7)
                difference = np.abs((psi[mask] - centre + math.pi) % TAU - math.pi)
                keep[mask[difference < width]] = False
        ids = band_id[keep]
        n = int(keep.sum())
        order = rng.permutation(n)
        a = _vec4(axes[ids], rng.lognormal(-0.2, 0.5, n) * 0.7, count=n)
        b = _vec4(polar[ids] + rng.normal(0, 0.022, n), psi[keep], speeds[ids],
                  1.0 + rng.normal(0, 0.014, n), count=n)
        c = _vec4(first[ids], 0.0, count=n)
        self.points["bands"] = _pack(a, b, c)[order]

    # ------------------------------------------------------------------ interior

    def _build_spokes(self):
        """Long straight filaments crossing the interior like the spokes of a wheel.

        A=(start xyz, s0) B=(end xyz, s1) P=(base, pulse speed, offset, rank 0..1)
        Each spoke is cut into pieces so a bright pulse can travel along it.
        """
        rng = self.rng
        count = COUNTS["spokes"]
        # Radial, like the spokes of a wheel: from the shell (some poke out past it)
        # in toward the core. Nothing chords across the sphere, so no single
        # line can dominate the picture.
        direction = self._unit_vectors(count)
        start = direction * rng.uniform(1.0, 1.25, count)[:, None]
        end = _normalise(direction + rng.normal(size=(count, 3)) * 0.06) \
            * rng.uniform(0.10, 0.34, count)[:, None]
        speed = q_unit(rng.uniform(0.25, 0.7, count), 1.5)
        offset = rng.uniform(0, 1.5, count)
        base = rng.uniform(0.18, 0.45, count)
        rank = rng.permutation(count) / max(1, count - 1)
        pieces = SPOKE_PIECES
        s = np.linspace(0.0, 1.0, pieces + 1)
        out = np.zeros((count * pieces, 12), dtype=np.float32)
        for i in range(count):
            points = start[i][None, :] + (end[i] - start[i])[None, :] * s[:, None]
            rows = slice(i * pieces, (i + 1) * pieces)
            out[rows, 0:3] = points[:-1]
            out[rows, 3] = s[:-1]
            out[rows, 4:7] = points[1:]
            out[rows, 7] = s[1:]
            out[rows, 8] = base[i]
            out[rows, 9] = speed[i]
            out[rows, 10] = offset[i]
            out[rows, 11] = rank[i]
        self.segments["spokes"] = out

    @staticmethod
    def _bolt_nodes(rng, unit):
        start = _normalise(rng.normal(size=(1, 3)))
        if rng.random() < 0.55:
            end = _normalise(start + rng.normal(size=(1, 3)) * 0.95)
        else:
            end = _normalise(rng.normal(size=(1, 3))) * rng.uniform(0.05, 0.8)
        nodes = np.stack((start, end), axis=1)
        amplitude = 0.42
        for _ in range(4):
            mids = (nodes[:, :-1] + nodes[:, 1:]) / 2.0
            seg = np.linalg.norm(nodes[:, 1:] - nodes[:, :-1], axis=2, keepdims=True)
            mids = mids + rng.normal(size=mids.shape) * seg * amplitude
            merged = np.empty((1, nodes.shape[1] * 2 - 1, 3))
            merged[:, 0::2] = nodes
            merged[:, 1::2] = mids
            nodes = merged
            amplitude *= 0.72
        reach = np.linalg.norm(nodes, axis=2, keepdims=True)
        return (nodes * np.minimum(1.0, 1.06 / np.maximum(reach, 1e-9)))[0]

    def make_bolt(self, index, seed=None):
        """A lightning filament for slot `index`: float32 (BOLT_SEGMENTS, 12).

        With a seed the result is reproducible, so every view that replays the
        same re-form event draws exactly the same filament.
        """
        rng = self.live_rng if seed is None else np.random.default_rng(int(seed))
        nodes = self._bolt_nodes(rng, None)
        out = np.zeros((BOLT_SEGMENTS, 12), dtype=np.float32)
        out[:, 0:3] = nodes[:-1]
        out[:, 4:7] = nodes[1:]
        out[:, 8] = self._bolt_base[index]
        out[:, 9] = self._bolt_phase[index]
        out[:, 10] = self._bolt_rate[index]
        out[:, 11] = index
        return out

    def _build_bolts(self):
        """Jagged filaments that re-form at random. A,B = endpoints, P=(base, phase, rate, slot)."""
        rng = self.rng
        count = COUNTS["bolts"]
        self._bolt_base = rng.uniform(0.45, 1.1, count)
        self._bolt_phase = rng.uniform(0, TAU, count)
        self._bolt_rate = q_trig(rng.uniform(1.0, 5.0, count))
        self.segments["bolts"] = np.concatenate(
            [self.make_bolt(i, seed=1000 + i) for i in range(count)])
        self.bolt_count = count

    # ------------------------------------------------------------------ core

    def _build_core(self):
        """White-hot centre: a hollow reactor ring, spiral arms and an irregular cloud."""
        rng = self.rng
        # Reactor ring: a few concentric circles with a little depth so it reads as a torus.
        ring_specs = [(0.150, 0.000, 2.0), (0.160, 0.010, 1.3), (0.140, -0.010, 1.3),
                      (0.170, 0.020, 0.7), (0.130, -0.020, 0.7), (0.118, 0.0, 0.9)]
        steps = 112
        theta = np.linspace(0.0, TAU, steps + 1)
        pieces = []
        for radius, z, strength in ring_specs:
            a = _vec4(radius * np.cos(theta[:-1]), radius * np.sin(theta[:-1]), z, 0, count=steps)
            b = _vec4(radius * np.cos(theta[1:]), radius * np.sin(theta[1:]), z, 0, count=steps)
            p = _vec4(strength, 0.0, 0.0, 0.0, count=steps)
            pieces.append(_pack(a, b, p))
        self.segments["corering"] = np.concatenate(pieces)

        # Spiral arms: both sparkles and a thin line through them.
        arms, per_arm = 4, 150
        arm_id = np.repeat(np.arange(arms), per_arm)
        turn = np.tile(np.linspace(0.0, 1.0, per_arm), arms)
        base_angle = TAU * arm_id / arms + turn * 3.6 * math.pi
        radius = 0.13 + turn * 0.20 + rng.normal(0, 0.008, arms * per_arm)
        pos = np.stack((radius * np.cos(base_angle), radius * np.sin(base_angle),
                        rng.normal(0, 0.012, arms * per_arm)), axis=1)
        weight = (1.0 - turn * 0.7) * rng.lognormal(0, 0.4, arms * per_arm)
        n = arms * per_arm
        self.points["arms"] = _pack(_vec4(pos, weight, count=n),
                                    np.zeros((n, 4), np.float32), np.zeros((n, 4), np.float32))
        lines = []
        for arm in range(arms):
            rows = slice(arm * per_arm, (arm + 1) * per_arm)
            seg_a = pos[rows][:-1]
            seg_b = pos[rows][1:]
            m = len(seg_a)
            lines.append(_pack(_vec4(seg_a, 0.0, count=m), _vec4(seg_b, 0.0, count=m),
                               _vec4(weight[rows][:-1] * 0.55, 0.0, 0.0, 0.0, count=m)))
        self.segments["arms"] = np.concatenate(lines)

        cloud = COUNTS["cloud"]
        centres = self._unit_vectors(7) * rng.uniform(0.05, 0.36, (7, 1))
        which = rng.integers(0, 7, cloud)
        cloud_pos = centres[which] + rng.normal(size=(cloud, 3)) * rng.uniform(0.06, 0.2, (cloud, 1))
        self.points["cloud"] = _pack(
            _vec4(cloud_pos, rng.lognormal(-0.8, 0.6, cloud) * 0.5, count=cloud),
            _vec4(rng.uniform(0, TAU, cloud), 0, 0, 0, count=cloud),
            np.zeros((cloud, 4), np.float32))

        # The white-hot focal point.
        hot = np.array([[0.0, 0.0, 0.0], [0.012, 0.008, 0.01], [-0.01, 0.006, -0.01]])
        self.points["hot"] = _pack(_vec4(hot, 3.0, count=3), np.zeros((3, 4), np.float32),
                                   np.zeros((3, 4), np.float32))

    # ------------------------------------------------------------------ particles

    def _build_particles(self):
        """Travelling lights (with trails), sparks and a few soft out-of-focus lights."""
        rng = self.rng
        motes = COUNTS["motes"]
        trail = MOTE_TRAIL
        ring_choice = rng.integers(0, 5, motes)
        lines = np.array([self.ring_primary_line[r] for r in ring_choice], dtype=np.float64)
        theta = rng.uniform(0, TAU, motes)
        speed = q_trig(rng.choice((-1, 1), motes) * rng.uniform(0.4, 1.3, motes))
        on_spoke = rng.random(motes) < 0.45

        ring_rows, spoke_rows = [], []
        spoke_start = self.segments["spokes"][::SPOKE_PIECES, 0:3].astype(np.float64)
        spoke_end = self.segments["spokes"][SPOKE_PIECES - 1::SPOKE_PIECES, 4:7].astype(np.float64)
        # Riders only use spokes that end at the core, so "inward" really means inward.
        mote_spoke = rng.integers(0, len(spoke_start), motes)
        mote_offset = rng.uniform(0, 1, motes)
        for i in range(motes):
            for k in range(trail):
                if on_spoke[i]:
                    spoke_rows.append((*spoke_start[mote_spoke[i]], k,
                                       *spoke_end[mote_spoke[i]], mote_offset[i], 0, 0, 0, 0))
                else:
                    ring_rows.append((lines[i], theta[i], speed[i], k, 0, 0, 0, 0, 0, 0, 0, 0))
        self.points["motes_ring"] = np.array(ring_rows, dtype=np.float32).reshape(-1, 12)
        self.points["motes_spoke"] = np.array(spoke_rows, dtype=np.float32).reshape(-1, 12)

        sparks = COUNTS["sparks"]
        direction = self._unit_vectors(sparks)
        side, _ = tangent_basis(direction)
        rate = q_unit(rng.uniform(0.55, 1.5, sparks), 1.0)
        offset = rng.uniform(0, 1, sparks)
        rank = rng.permutation(sparks) / max(1, sparks - 1)
        rows = []
        for i in np.argsort(rank):            # ascending rank: a prefix is the lowest ranks
            for k in range(SPARK_TRAIL):
                rows.append((*direction[i], rank[i], *side[i], rate[i], offset[i], k, 0, 0))
        self.points["sparks"] = np.array(rows, dtype=np.float32)

        bokeh = COUNTS["bokeh"]
        pos = self._unit_vectors(bokeh) * rng.uniform(0.4, 1.35, (bokeh, 1))
        self.points["bokeh"] = _pack(
            _vec4(pos, rng.uniform(0.35, 0.9, bokeh), count=bokeh),
            _vec4(rng.uniform(0, TAU, bokeh), 0, 0, 0, count=bokeh),
            np.zeros((bokeh, 4), np.float32))

    def _build_waves(self):
        """A unit circle, drawn scaled up (outward) or down (inward) for pulses."""
        theta = np.linspace(0.0, TAU, WAVE_SEGMENTS + 1)
        a = _vec4(np.cos(theta[:-1]), np.sin(theta[:-1]), 0, 0, count=WAVE_SEGMENTS)
        b = _vec4(np.cos(theta[1:]), np.sin(theta[1:]), 0, 0, count=WAVE_SEGMENTS)
        self.segments["wave"] = _pack(a, b, np.zeros((WAVE_SEGMENTS, 4), np.float32))
