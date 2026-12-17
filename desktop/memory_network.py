"""Interactive neural-memory workspace backed by NEXUS's existing SQLite records.

The graph is deliberately evidence-based: edges are created only when records
share explicit topic/tag metadata or meaningful terms. Such edges are labelled
as inferred associations in the detail panel; no memory content is fabricated.
"""
import hashlib
import html
import math
import random
import re
import time

from PySide6.QtCore import QLineF, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QBrush, QFont, QPainter, QPen, QPixmap, QRadialGradient
from PySide6.QtWidgets import (
    QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QTextBrowser, QVBoxLayout, QWidget, QSizePolicy,
)

from desktop import data_access
from desktop.theme import make_font


STOP_WORDS = {
    "about", "after", "again", "also", "and", "are", "been", "being",
    "from", "have", "into", "that", "the", "their", "them", "there",
    "these", "this", "those", "with", "your", "you", "for", "was",
    "were", "what", "when", "where", "which", "will", "would", "user",
}


def _tokens(*values):
    text = " ".join(str(value or "") for value in values).lower()
    return {word for word in re.findall(r"[a-z0-9_+-]{3,}", text)
            if word not in STOP_WORDS}


def build_memory_graph(records):
    """Convert real DB records into stable nodes and evidence-backed edges."""
    nodes = []
    for row in records.get("facts") or []:
        nodes.append({
            "id": f"fact:{row['id']}", "kind": "Personal fact",
            "cluster": "Personal", "title": str(row.get("key") or "Personal fact"),
            "content": str(row.get("value") or ""),
            "created": row.get("created_at"), "updated": row.get("created_at"),
            "source": "memories table", "tokens": _tokens(row.get("key"), row.get("value")),
            "meta": "Stored personal fact",
        })
    for row in records.get("knowledge") or []:
        title = row.get("title") or row.get("topic") or "Knowledge"
        topic = str(row.get("topic") or "General")
        nodes.append({
            "id": f"knowledge:{row['id']}", "kind": "Learned knowledge",
            "cluster": topic, "title": str(title),
            "content": str(row.get("content") or ""),
            "created": row.get("learned_at"), "updated": row.get("learned_at"),
            "source": row.get("source_name") or row.get("source_url") or "Knowledge database",
            "tokens": _tokens(topic, title, row.get("tags")),
            "meta": f"Verification: {row.get('verification_status') or 'unknown'}",
            "tags": row.get("tags"), "confidence": row.get("confidence"),
        })
    for row in records.get("research") or []:
        title = row.get("topic") or row.get("original_query") or "Research"
        topic = str(row.get("topic") or "Research")
        nodes.append({
            "id": f"research:{row['id']}", "kind": "Research memory",
            "cluster": "Research", "title": str(title),
            "content": str(row.get("summary") or row.get("original_query") or ""),
            "created": row.get("created_at"), "updated": row.get("completed_at"),
            "source": "Research database",
            "tokens": _tokens(topic, row.get("original_query"), row.get("summary")),
            "meta": f"Status: {row.get('status') or 'unknown'}",
        })

    # Distribute cluster centres over a 3D shell using a Fibonacci sphere.
    # Each cluster then occupies a compact 3D volume around its own centre.
    # All coordinates are deterministic so refreshes never reshuffle memories.
    cluster_names = sorted({node["cluster"] for node in nodes})
    cluster_centres = {}
    golden_angle = math.pi * (3.0 - math.sqrt(5.0))
    cluster_count = max(1, len(cluster_names))
    for index, name in enumerate(cluster_names):
        y_unit = 1.0 - (2.0 * (index + 0.5) / cluster_count)
        ring = math.sqrt(max(0.0, 1.0 - y_unit * y_unit))
        angle = golden_angle * index
        cluster_centres[name] = (
            265.0 * ring * math.cos(angle),
            205.0 * y_unit,
            265.0 * ring * math.sin(angle),
        )
    grouped = {}
    for node in nodes:
        grouped.setdefault(node["cluster"], []).append(node)
    for name, members in grouped.items():
        cx, cy, cz = cluster_centres[name]
        for index, node in enumerate(members):
            digest = hashlib.sha1(node["id"].encode("utf-8")).digest()
            # A second Fibonacci distribution fills a genuinely volumetric
            # cluster instead of placing every record on a 2D spiral.
            phase = index * golden_angle + (digest[0] / 255.0) * 0.35
            vertical = 1.0 - 2.0 * ((index + 0.5) / max(1, len(members)))
            radial = math.sqrt(max(0.0, 1.0 - vertical * vertical))
            distance = 34.0 + 76.0 * math.sqrt((index + 0.5) / max(1, len(members)))
            node["x"] = cx + math.cos(phase) * radial * distance
            node["y"] = cy + vertical * distance
            node["z"] = cz + math.sin(phase) * radial * distance

    edges = []
    # Use explicit shared topic/tag tokens only; limit degree to keep the map
    # legible. Each edge retains the shared terms that explain its existence.
    degree = {node["id"]: 0 for node in nodes}
    candidates = []
    for i, left in enumerate(nodes):
        for right in nodes[i + 1:]:
            shared = left["tokens"] & right["tokens"]
            if shared:
                candidates.append((len(shared), left, right, sorted(shared)))
    candidates.sort(key=lambda item: (-item[0], item[1]["id"], item[2]["id"]))
    for score, left, right, shared in candidates:
        if degree[left["id"]] >= 4 or degree[right["id"]] >= 4:
            continue
        edges.append({
            "source": left["id"], "target": right["id"],
            "reason": "Shared terms: " + ", ".join(shared[:5]),
            "strength": min(1.0, 0.35 + score * 0.15),
        })
        degree[left["id"]] += 1
        degree[right["id"]] += 1

    return nodes, edges


def _clamp(value, low, high):
    return low if value < low else high if value > high else value


class MemoryNetworkCanvas(QWidget):
    """Perspective-projected neural view of the memory graph, drawn with QPainter.

    Spheres and glows are cached as pixmaps and filaments are drawn in a few
    batched passes, so a frame costs blits and thin lines rather than hundreds
    of gradients. Only the display positions are computed here; the records and
    associations come unchanged from build_memory_graph().
    """

    node_selected = None

    FOCAL = 900.0
    VIEW_SCALE = 1.15
    MIN_ZOOM, MAX_ZOOM = 0.35, 3.2
    HOME_YAW, HOME_PITCH, HOME_ZOOM = 0.55, 0.22, 1.0
    PARTICLES = 90
    EDGE_STEPS = 6
    EDGE_BUCKETS = 6
    MAX_PULSES = 70
    MAX_SEARCH_LABELS = 12
    MAX_SPRITES = 900
    FRAME_MS = 33

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(420, 360)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.nodes = []
        self.edges = []
        self.visible_ids = None
        self.category = "All"
        self.query = ""
        self.selected_id = None
        self.selected_edge = None
        self.hover_id = None

        self.yaw, self.pitch = self.HOME_YAW, self.HOME_PITCH
        self.scale = self.HOME_ZOOM
        self.offset = QPointF(0, 0)
        self.target = [0.0, 0.0, 0.0]
        self._flight = None
        self._parallax = [0.0, 0.0]
        self._parallax_goal = [0.0, 0.0]
        self._focus_mix = 0.0

        self._drag = None
        self._time = 0.0
        self._last_tick = None

        # Per-node buffers, allocated once per graph and updated in place.
        self._index = {}
        self._world = []
        self._sx, self._sy, self._sf, self._sz = [], [], [], []
        self._depth, self._sr = [], []
        self._size, self._amber, self._match, self._visible = [], [], [], []
        self._order = []
        self._links = []  # (source index, target index, bend, edge)
        self._adjacent = []
        self._buckets = [[] for _ in range(self.EDGE_BUCKETS)]
        self._hot_lines = []
        self._pulses = []

        self._sprites = {}
        self._background = None
        self._label_font = QFont("Segoe UI", 8)
        self._label_bold = QFont("Segoe UI", 9, QFont.Weight.DemiBold)
        rng = random.Random(8)
        self._particles = [
            (rng.random(), rng.random(), rng.uniform(2.0, 6.0),
             rng.random() < 0.1, rng.uniform(0, 2 * math.pi), rng.uniform(0.04, 0.12))
            for _ in range(self.PARTICLES)
        ]

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._animate)

    # ------------------------------------------------------------------ data

    @staticmethod
    def _display_position(node):
        """Stable world position: the graph layout, spread into a deeper volume."""
        d = hashlib.sha1(node["id"].encode("utf-8")).digest()

        def jitter(i):  # roughly normal, in about [-2, 2]
            return (d[i] + d[i + 1] + d[i + 2] - 382.5) / 190.0

        return (node["x"] * 1.55 + jitter(1) * 75.0,
                node["y"] * 1.05 + jitter(4) * 65.0,
                node["z"] * 1.70 + jitter(7) * 100.0)

    def set_graph(self, nodes, edges):
        self.nodes, self.edges = nodes, edges
        count = len(nodes)
        self._index = {node["id"]: i for i, node in enumerate(nodes)}
        self._world = [self._display_position(node) for node in nodes]
        for name in ("_sx", "_sy", "_sf", "_sz", "_depth", "_sr"):
            setattr(self, name, [0.0] * count)
        self._order = list(range(count))
        self._adjacent = [set() for _ in range(count)]
        self._links = []
        degree = [0] * count
        for edge in edges:
            a, b = self._index.get(edge["source"]), self._index.get(edge["target"])
            if a is None or b is None:
                continue
            seed = hashlib.sha1((edge["source"] + edge["target"]).encode("utf-8")).digest()[0]
            self._links.append((a, b, (seed / 255.0 - 0.5) * 0.24, edge))
            self._adjacent[a].add(b)
            self._adjacent[b].add(a)
            degree[a] += 1
            degree[b] += 1
        importance = []
        for i, node in enumerate(nodes):
            try:
                confidence = float(node.get("confidence") or 0.0)
            except (TypeError, ValueError):
                confidence = 0.0
            if confidence > 1.0:
                confidence /= 100.0
            importance.append(degree[i] + 1.5 * _clamp(confidence, 0.0, 1.0))
        self._size = [2.6 + 0.6 * value for value in importance]
        # Amber is reserved for roughly the most important 6% of connected memories.
        ranked = sorted((i for i in range(count) if degree[i]),
                        key=lambda i: (-importance[i],
                                       hashlib.sha1(nodes[i]["id"].encode("utf-8")).digest()))
        self._amber = [False] * count
        for i in ranked[:math.ceil(count * 0.06) if count >= 12 else 0]:
            self._amber[i] = True
        if self.selected_id not in self._index:
            self.selected_id = None
        if self.selected_edge is not None:
            key = (self.selected_edge["source"], self.selected_edge["target"])
            self.selected_edge = next(
                (e for e in edges if (e["source"], e["target"]) == key), None)
        self.hover_id = None
        self._apply_filter()
        self._apply_query()
        self.update()

    def _apply_filter(self):
        category = self.category
        self._visible = [
            category == "All" or n["cluster"] == category or n["kind"] == category
            for n in self.nodes
        ]
        self.visible_ids = None if category == "All" else {
            n["id"] for n, shown in zip(self.nodes, self._visible) if shown
        }
        if self.visible_ids is not None:
            if self.selected_id and self.selected_id not in self.visible_ids:
                self.selected_id = None
            edge = self.selected_edge
            if edge and not {edge["source"], edge["target"]} <= self.visible_ids:
                self.selected_edge = None

    def _apply_query(self):
        self._match = [self._matches(node) for node in self.nodes]

    def set_filter(self, category):
        self.category = category or "All"
        self._apply_filter()
        self.update()

    def set_query(self, query):
        self.query = str(query or "").strip().lower()
        self._apply_query()
        self.update()

    def _shown(self, node):
        return self.visible_ids is None or node["id"] in self.visible_ids

    def _matches(self, node):
        return not self.query or self.query in (
            node["title"] + " " + node["content"] + " " + node["cluster"]
        ).lower()

    def _neighbours(self, node_id):
        i = self._index.get(node_id)
        if i is None:
            return set()
        return {self.nodes[j]["id"] for j in self._adjacent[i]}

    # ------------------------------------------------------- camera, timing

    def showEvent(self, event):
        super().showEvent(event)
        self._last_tick = None
        self._timer.start(self.FRAME_MS)

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def _animate(self):
        if not self.isVisible():
            self._timer.stop()
            return
        now = time.monotonic()
        dt = 0.033 if self._last_tick is None else min(0.1, now - self._last_tick)
        self._last_tick = now
        self.advance(dt)
        self.update()

    def advance(self, dt):
        """Move animation and camera transitions forward by dt seconds."""
        self._time += dt
        blend = 1.0 - math.exp(-6.0 * dt)
        for axis in (0, 1):
            self._parallax[axis] += (self._parallax_goal[axis] - self._parallax[axis]) * blend
        focused = self.selected_id is not None or self.selected_edge is not None
        self._focus_mix += ((1.0 if focused else 0.0) - self._focus_mix) * (1.0 - math.exp(-8.0 * dt))
        flight = self._flight
        if flight:
            flight["t"] = min(1.0, flight["t"] + dt / 0.7)
            t = flight["t"]
            k = t * t * (3.0 - 2.0 * t)
            a, b = flight["from"], flight["to"]
            self.target = [a[i] + (b[i] - a[i]) * k for i in range(3)]
            self.offset = QPointF(a[3] * (1 - k), a[4] * (1 - k))
            self.scale = a[5] + (b[5] - a[5]) * k
            if t >= 1.0:
                self._flight = None

    def focus_on(self, node_id):
        """Select a memory and glide the camera until it is centred."""
        i = self._index.get(node_id)
        if i is None or not self._visible[i]:
            return False
        self.selected_id, self.selected_edge = node_id, None
        self._flight = {
            "t": 0.0,
            "from": (*self.target, self.offset.x(), self.offset.y(), self.scale),
            "to": (*self._world[i], 0.0, 0.0, max(self.scale, 1.25)),
        }
        self.update()
        return True

    def reset_view(self):
        self.yaw, self.pitch = self.HOME_YAW, self.HOME_PITCH
        self._flight = {
            "t": 0.0,
            "from": (*self.target, self.offset.x(), self.offset.y(), self.scale),
            "to": (0.0, 0.0, 0.0, 0.0, 0.0, self.HOME_ZOOM),
        }
        self.update()

    def _project_all(self):
        yaw = self.yaw + 0.07 * math.sin(self._time * 0.11) + self._parallax[0]
        pitch = self.pitch + 0.035 * math.cos(self._time * 0.09) + self._parallax[1]
        cy, sy, cp, sp = math.cos(yaw), math.sin(yaw), math.cos(pitch), math.sin(pitch)
        tx, ty, tz = self.target
        unit = min(self.width() / 1300.0, self.height() / 780.0) * self.VIEW_SCALE * self.scale
        ox = self.width() / 2.0 + self.offset.x()
        oy = self.height() / 2.0 + self.offset.y()
        focal = self.FOCAL
        zoom_size = self.scale ** 0.5 * _clamp(unit / self.scale, 0.55, 1.3)
        for i, (wx, wy, wz) in enumerate(self._world):
            x, y, z = wx - tx, wy - ty, wz - tz
            x, z = x * cy + z * sy, z * cy - x * sy
            y, z = y * cp - z * sp, y * sp + z * cp
            f = focal / max(260.0, focal - z)
            self._sx[i] = ox + x * f * unit
            self._sy[i] = oy + y * f * unit
            self._sf[i] = f
            self._sz[i] = z
            self._depth[i] = _clamp((z + 520.0) / 1040.0, 0.0, 1.0)
            self._sr[i] = min(46.0, self._size[i] * f ** 1.5 * zoom_size)
        # Painter's algorithm: farthest (smallest z) first, nearest last.
        self._order.sort(key=self._sz.__getitem__)

    def _point(self, node):
        self._project_all()
        i = self._index[node["id"]]
        return QPointF(self._sx[i], self._sy[i])

    def _curve(self, a, b, bend):
        """Quadratic filament between two sphere surfaces, or None if they overlap."""
        x1, y1, x2, y2 = self._sx[a], self._sy[a], self._sx[b], self._sy[b]
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy)
        r1, r2 = self._sr[a], self._sr[b]
        if length <= r1 + r2 + 1.0:
            return None
        cx, cy = (x1 + x2) * 0.5 - dy * bend, (y1 + y2) * 0.5 + dx * bend
        # Trim along the curve's own end tangents so it meets each surface.
        d1 = math.hypot(cx - x1, cy - y1)
        d2 = math.hypot(cx - x2, cy - y2)
        return (x1 + (cx - x1) / d1 * r1, y1 + (cy - y1) / d1 * r1, cx, cy,
                x2 + (cx - x2) / d2 * r2, y2 + (cy - y2) / d2 * r2)

    # -------------------------------------------------------------- sprites

    def _sprite(self, kind, radius):
        ratio = self.devicePixelRatioF()
        key = (kind, radius, ratio)
        cached = self._sprites.get(key)
        if cached is not None:
            return cached
        if len(self._sprites) >= self.MAX_SPRITES:
            self._sprites.clear()
        side = radius * 2 + 2
        pixmap = QPixmap(math.ceil(side * ratio), math.ceil(side * ratio))
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        c = side / 2.0
        family, _, tone = kind.partition(":")
        if family == "sphere":
            stops = {
                "blue": ((225, 252, 255), (75, 205, 255), (10, 100, 220), (2, 22, 75)),
                "amber": ((255, 248, 225), (255, 185, 85), (215, 85, 15), (85, 25, 5)),
                "gold": ((255, 255, 248), (255, 232, 168), (245, 165, 55), (125, 58, 8)),
            }[tone]
            gradient = QRadialGradient(c - radius * 0.28, c - radius * 0.32, radius * 1.55)
            for stop, rgb in zip((0.0, 0.2, 0.6, 1.0), stops):
                gradient.setColorAt(stop, QColor(*rgb))
        else:
            rgb = {"blue": (25, 150, 255), "amber": (255, 135, 35),
                   "gold": (255, 196, 105), "light": (190, 240, 255)}[tone]
            curve = (((0, .75), (.45, .35), (1, 0)) if family == "soft"
                     else ((0, 1), (.3, .35), (.65, .08), (1, 0)))
            gradient = QRadialGradient(c, c, radius)
            for stop, k in curve:
                gradient.setColorAt(stop, QColor(*rgb, int(255 * k)))
        painter.setBrush(QBrush(gradient))
        painter.drawEllipse(QPointF(c, c), radius, radius)
        painter.end()
        self._sprites[key] = pixmap
        return pixmap

    def _blit(self, painter, kind, x, y, radius, opacity):
        step = 1 if radius < 24 else 4 if radius < 80 else 12
        r = max(1, int(radius / step + 0.5) * step)
        painter.setOpacity(opacity)
        painter.drawPixmap(int(x) - r - 1, int(y) - r - 1, self._sprite(kind, r))

    def _backdrop(self):
        ratio = self.devicePixelRatioF()
        size = self.size() * ratio
        if self._background is None or self._background.size() != size:
            pixmap = QPixmap(size)
            pixmap.setDevicePixelRatio(ratio)
            pixmap.fill(QColor(1, 4, 12))
            painter = QPainter(pixmap)
            w, h = self.width(), self.height()
            gradient = QRadialGradient(w * 0.55, h * 0.45, max(w, h) * 0.65)
            gradient.setColorAt(0, QColor(8, 42, 84))
            gradient.setColorAt(0.5, QColor(3, 16, 38))
            gradient.setColorAt(1, QColor(1, 4, 12))
            painter.fillRect(0, 0, w, h, QBrush(gradient))
            painter.end()
            self._background = pixmap
        return self._background

    # ------------------------------------------------------------- painting

    def _edge_state(self, a, b, edge):
        """'hot' if the current selection highlights this filament, else 'normal'."""
        if self.selected_edge is not None:
            return "hot" if edge is self.selected_edge else "normal"
        if self.selected_id and self.selected_id in (edge["source"], edge["target"]):
            return "hot"
        return "normal"

    def _highlighted(self):
        if self.selected_edge is not None:
            return {self._index[self.selected_edge["source"]],
                    self._index[self.selected_edge["target"]]}
        i = self._index.get(self.selected_id)
        return set() if i is None else self._adjacent[i] | {i}

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self._backdrop())
        self._project_all()
        w, h, t = self.width(), self.height(), self._time
        highlighted = self._highlighted()
        subdued = 1.0 - 0.72 * self._focus_mix
        plus = QPainter.CompositionMode.CompositionMode_Plus
        normal = QPainter.CompositionMode.CompositionMode_SourceOver

        painter.setCompositionMode(plus)
        for px, py, size, warm, phase, speed in self._particles:
            x = (px * w + 26 * math.sin(t * speed + phase)) % w
            y = (py * h + 20 * math.cos(t * speed * 0.8 + phase)) % h
            self._blit(painter, "glow:amber" if warm else "glow:blue", x, y, size,
                       0.28 + 0.14 * math.sin(t * 0.5 + phase))

        # Filaments: bucketed by brightness, one drawLines call per bucket.
        for bucket in self._buckets:
            bucket.clear()
        self._hot_lines.clear()
        self._pulses.clear()
        sx, sy, depth, visible = self._sx, self._sy, self._depth, self._visible
        steps, top = self.EDGE_STEPS, self.EDGE_BUCKETS - 1
        for n, (a, b, bend, edge) in enumerate(self._links):
            if not (visible[a] and visible[b]):
                continue
            if ((sx[a] < 0 and sx[b] < 0) or (sx[a] > w and sx[b] > w)
                    or (sy[a] < 0 and sy[b] < 0) or (sy[a] > h and sy[b] > h)):
                continue
            curve = self._curve(a, b, bend)
            if curve is None:
                continue
            x0, y0, cx, cy, x2, y2 = curve
            hot = self._edge_state(a, b, edge) == "hot"
            if hot:
                out = self._hot_lines
            else:
                d = (depth[a] + depth[b]) * 0.5
                length = abs(x2 - x0) + abs(y2 - y0)
                level = (0.1 + 0.9 * d * d) * edge["strength"] * min(1.0, 260.0 / length) * 1.5
                out = self._buckets[min(top, int(level * self.EDGE_BUCKETS))]
            lx, ly = x0, y0
            for s in range(1, steps + 1):
                u = s / steps
                v = 1.0 - u
                nx = v * v * x0 + 2 * v * u * cx + u * u * x2
                ny = v * v * y0 + 2 * v * u * cy + u * u * y2
                out.append(QLineF(lx, ly, nx, ny))
                lx, ly = nx, ny
            if (hot or n % 5 == 0) and len(self._pulses) < self.MAX_PULSES:
                u = (t * (0.11 + 0.05 * edge["strength"]) + n * 0.618) % 1.0
                v = 1.0 - u
                self._pulses.append((v * v * x0 + 2 * v * u * cx + u * u * x2,
                                     v * v * y0 + 2 * v * u * cy + u * u * y2,
                                     math.sin(u * math.pi), hot))
        painter.setOpacity(1.0)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        for level, bucket in enumerate(self._buckets):
            if bucket:
                alpha = int((14 + 150 * (level / top) ** 1.3) * subdued)
                painter.setPen(QPen(QColor(105, 200, 255, alpha), 0))
                painter.drawLines(bucket)
        if self._hot_lines:
            painter.setPen(QPen(QColor(255, 165, 70, 55), 4.0))
            painter.drawLines(self._hot_lines)
            painter.setPen(QPen(QColor(255, 218, 155, 225), 1.4))
            painter.drawLines(self._hot_lines)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        for x, y, fade, hot in self._pulses:
            self._blit(painter, "glow:gold" if hot else "glow:light", x, y, 7,
                       fade * (0.95 if hot else 0.75 * subdued))

        # Spheres, back to front.
        focused = self.selected_id is not None or self.selected_edge is not None
        for i in self._order:
            if not visible[i]:
                continue
            x, y, r, d = sx[i], sy[i], self._sr[i], depth[i]
            reach = r * 5
            if x < -reach or y < -reach or x > w + reach or y > h + reach:
                continue
            node_id = self.nodes[i]["id"]
            selected = node_id == self.selected_id or (
                self.selected_edge is not None and i in highlighted)
            tone = "gold" if selected else "amber" if self._amber[i] else "blue"
            opacity = 0.25 + 0.75 * d
            if not self._match[i]:
                opacity *= 0.25
            if focused and i not in highlighted:
                opacity *= subdued
            elif i in highlighted:
                opacity += (1.0 - opacity) * self._focus_mix
            if selected:
                r *= 1.0 + 0.35 * self._focus_mix
            elif node_id == self.hover_id:
                r *= 1.2
                opacity = 1.0
            breathe = 1.0 + 0.09 * math.sin(t * 1.1 + i * 1.7)
            painter.setCompositionMode(plus)
            if d < 0.30 and not (selected or i in highlighted):
                self._blit(painter, "soft:" + tone, x, y, r * 1.8 * breathe, opacity)
                continue
            self._blit(painter, "glow:" + tone, x, y, r * (4.2 if selected else 3.6) * breathe,
                       opacity * (0.75 if selected else 0.42))
            painter.setCompositionMode(normal)
            self._blit(painter, "sphere:" + tone, x, y, r, opacity)

        painter.setCompositionMode(normal)
        painter.setOpacity(1.0)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        selected_index = self._index.get(self.selected_id)
        if selected_index is not None:
            i = selected_index
            ring = self._sr[i] * (1.35 + 0.6 * self._focus_mix + 0.06 * math.sin(t * 1.8))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(255, 215, 150, 175), 1.15))
            painter.drawEllipse(QPointF(sx[i], sy[i]), ring, ring)
        self._draw_labels(painter, highlighted)
        painter.end()

    def _labelled(self, highlighted):
        labels = [i for i in highlighted if self._visible[i]]
        hover = self._index.get(self.hover_id)
        if hover is not None and hover not in highlighted:
            labels.append(hover)
        if self.query:
            found = 0
            for i in reversed(self._order):
                if found >= self.MAX_SEARCH_LABELS:
                    break
                if self._match[i] and self._visible[i] and i not in labels:
                    labels.append(i)
                    found += 1
        return labels

    def _draw_labels(self, painter, highlighted):
        for i in self._labelled(highlighted):
            node = self.nodes[i]
            strong = node["id"] in (self.selected_id, self.hover_id)
            painter.setFont(self._label_bold if strong else self._label_font)
            text = node["title"][:32]
            box = QRectF(painter.fontMetrics().boundingRect(text))
            x = self._sx[i] + self._sr[i] + 8
            y = self._sy[i] - self._sr[i] - 5
            box.moveLeft(x)
            box.moveTop(y - painter.fontMetrics().ascent())
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(2, 9, 22, 185))
            painter.drawRoundedRect(box.adjusted(-5, -2, 5, 2), 5, 5)
            painter.setPen(QColor(255, 226, 180) if strong else QColor(215, 235, 252))
            painter.drawText(QPointF(x, y), text)

    # ---------------------------------------------------------- interaction

    def _hit(self, point):
        """Nearest-to-camera visible sphere under the point."""
        self._project_all()
        px, py = point.x(), point.y()
        for i in reversed(self._order):
            if self._visible[i] and math.hypot(self._sx[i] - px, self._sy[i] - py) <= max(7.0, self._sr[i] + 2):
                return self.nodes[i]
        return None

    def _hit_edge(self, point, tolerance=6.0):
        """Association whose drawn filament passes closest to the point."""
        self._project_all()
        px, py = point.x(), point.y()
        best, best_distance = None, tolerance
        for a, b, bend, edge in self._links:
            if not (self._visible[a] and self._visible[b]):
                continue
            curve = self._curve(a, b, bend)
            if curve is None:
                continue
            x0, y0, cx, cy, x2, y2 = curve
            if (px < min(x0, cx, x2) - tolerance or px > max(x0, cx, x2) + tolerance
                    or py < min(y0, cy, y2) - tolerance or py > max(y0, cy, y2) + tolerance):
                continue
            lx, ly = x0, y0
            for s in range(1, 13):
                u = s / 12
                v = 1.0 - u
                nx = v * v * x0 + 2 * v * u * cx + u * u * x2
                ny = v * v * y0 + 2 * v * u * cy + u * u * y2
                dx, dy = nx - lx, ny - ly
                k = _clamp(((px - lx) * dx + (py - ly) * dy) / (dx * dx + dy * dy or 1.0), 0.0, 1.0)
                distance = math.hypot(lx + k * dx - px, ly + k * dy - py)
                if distance < best_distance:
                    best, best_distance = edge, distance
                lx, ly = nx, ny
        return best

    def select_at(self, point):
        node = self._hit(point)
        edge = None if node else self._hit_edge(point)
        if node:
            self.focus_on(node["id"])
        else:
            self.selected_id, self.selected_edge = None, edge
        self.node_selected = self.selected_id
        page = self.parent()
        if edge is not None:
            page._show_edge(edge)
        else:
            page._show_selected(self.selected_id)
        self.update()

    def mousePressEvent(self, event):
        button = event.button()
        if self._drag is None and button in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton,
                                             Qt.MouseButton.MiddleButton):
            pan = button != Qt.MouseButton.LeftButton or bool(
                event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            self._drag = [event.position(), False, pan, button]
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        position = event.position()
        if self._drag:
            last, moved, pan, _ = self._drag
            delta = position - last
            if moved or delta.manhattanLength() > 4:
                self._flight = None
                if pan:
                    self.offset += delta
                else:
                    self.yaw -= delta.x() * 0.006
                    self.pitch = _clamp(self.pitch + delta.y() * 0.005, -1.25, 1.25)
                self._drag[0], self._drag[1] = position, True
                self.update()
        else:
            self._parallax_goal[0] = -(position.x() / max(1, self.width()) - 0.5) * 0.08
            self._parallax_goal[1] = (position.y() / max(1, self.height()) - 0.5) * 0.05
            hit = self._hit(position)
            new_id = hit["id"] if hit else None
            if new_id != self.hover_id:
                self.hover_id = new_id
                self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._drag and event.button() == self._drag[3]:
            moved = self._drag[1]
            self._drag = None
            if not moved and event.button() == Qt.MouseButton.LeftButton:
                self.select_at(event.position())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        position = event.position()
        if (event.button() == Qt.MouseButton.LeftButton
                and self._hit(position) is None and self._hit_edge(position) is None):
            self.reset_view()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def leaveEvent(self, event):
        self._parallax_goal[0] = self._parallax_goal[1] = 0.0
        self.hover_id = None
        super().leaveEvent(event)

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if not delta:
            event.ignore()
            return
        self._flight = None
        old = self.scale
        self.scale = _clamp(self.scale * 1.15 ** _clamp(delta / 120.0, -3.0, 3.0),
                            self.MIN_ZOOM, self.MAX_ZOOM)
        ratio = self.scale / old
        cursor = event.position()
        centre = QPointF(self.width() / 2, self.height() / 2)
        self.offset = cursor - centre - (cursor - centre - self.offset) * ratio
        self.update()
        event.accept()


class MemoryPage(QWidget):
    """Zoomable neural map of real NEXUS facts, knowledge and research."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._nodes = []
        self._edges = []
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 12)
        root.setSpacing(10)

        header = QHBoxLayout()
        title = QVBoxLayout()
        heading = QLabel("MEMORY")
        heading.setFont(make_font(22, True, 5))
        heading.setStyleSheet("color:#FFC06B;")
        subtitle = QLabel("NEURAL MEMORY NETWORK  /  EXPLORE WHAT NEXUS KNOWS")
        subtitle.setStyleSheet("color:#8198B5;")
        subtitle.setFont(make_font(10, False, 2))
        title.addWidget(heading)
        title.addWidget(subtitle)
        header.addLayout(title)
        header.addStretch(1)
        self.stats = QLabel("LOADING MEMORY")
        self.stats.setStyleSheet("color:#8BCBFF;")
        header.addWidget(self.stats)
        root.addLayout(header)

        toolbar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search memories, topics or content...")
        self.search.textChanged.connect(self._search)
        self.search.returnPressed.connect(self._focus_search_result)
        self.search.setMinimumWidth(260)
        self.search.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        toolbar.addWidget(self.search, 1)
        self.filter = QComboBox()
        self.filter.setFixedWidth(190)
        self.filter.addItem("All")
        self.filter.currentTextChanged.connect(self._filter)
        toolbar.addWidget(self.filter)
        refresh = QPushButton("REFRESH")
        refresh.clicked.connect(self.refresh)
        toolbar.addWidget(refresh)
        root.addLayout(toolbar)

        body = QHBoxLayout()
        body.setSpacing(12)
        self.canvas = MemoryNetworkCanvas(self)
        body.addWidget(self.canvas, 7)

        self.detail = QFrame()
        self.detail.setMinimumWidth(250)
        self.detail.setMaximumWidth(330)
        self.detail.setStyleSheet(
            "QFrame{background:rgba(5,12,25,235);border:1px solid rgba(65,151,220,100);border-radius:12px;}"
        )
        detail_layout = QVBoxLayout(self.detail)
        self.detail_title = QLabel("SELECT A MEMORY NODE")
        self.detail_title.setWordWrap(True)
        self.detail_title.setFont(make_font(15, True))
        self.detail_title.setStyleSheet("color:#FFD29A;border:none;")
        detail_layout.addWidget(self.detail_title)
        self.detail_kind = QLabel("Choose a point in the network to inspect its context.")
        self.detail_kind.setWordWrap(True)
        self.detail_kind.setStyleSheet("color:#72C9FF;border:none;")
        detail_layout.addWidget(self.detail_kind)
        self.detail_text = QTextBrowser()
        self.detail_text.setOpenExternalLinks(False)
        self.detail_text.setStyleSheet(
            "QTextBrowser{background:transparent;border:none;color:#D6E5F5;padding:2px;}"
        )
        detail_layout.addWidget(self.detail_text, 1)
        body.addWidget(self.detail, 3)
        root.addLayout(body, 1)

        footer = QHBoxLayout()
        self.note = QLabel("SCROLL TO ZOOM  •  DRAG TO ROTATE  •  RIGHT-DRAG TO PAN  •  CLICK A MEMORY OR CONNECTION")
        self.note.setStyleSheet("color:#7791AE;")
        footer.addWidget(self.note, 1)
        self.network_count = QLabel("")
        self.network_count.setStyleSheet("color:#F4A84E;")
        footer.addWidget(self.network_count)
        root.addLayout(footer)
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        if not self._nodes:
            self.refresh()

    def _records(self):
        return data_access.memory_network_records()

    def refresh(self):
        records = self._records()
        if records is None:
            self._nodes, self._edges = [], []
            self.canvas.set_graph([], [])
            self.stats.setText("MEMORY DATABASE UNAVAILABLE")
            self.note.setText("NEXUS could not read its memory database.")
            self.detail_title.setText("MEMORY UNAVAILABLE")
            self.detail_text.clear()
            return
        self._nodes, self._edges = build_memory_graph(records)
        self.canvas.set_graph(self._nodes, self._edges)
        categories = sorted({node["cluster"] for node in self._nodes})
        current = self.filter.currentText()
        self.filter.blockSignals(True)
        self.filter.clear()
        self.filter.addItem("All")
        self.filter.addItems(categories)
        self.filter.blockSignals(False)
        if current in categories:
            self.filter.setCurrentText(current)
        self.canvas.set_filter(self.filter.currentText())
        self.stats.setText(
            f"{len(self._nodes)} MEMORIES  •  {len(self._edges)} ASSOCIATIONS  •  {len(categories)} CLUSTERS"
        )
        if not self.canvas.selected_id:
            cluster_counts = {}
            for memory in self._nodes:
                cluster_counts[memory["cluster"]] = cluster_counts.get(memory["cluster"], 0) + 1
            overview = [
                "<h3>NETWORK OVERVIEW</h3>",
                f"<p><b>{len(self._nodes)}</b> stored memories</p>",
                f"<p><b>{len(self._edges)}</b> evidence-based associations</p>",
                f"<p><b>{len(categories)}</b> memory clusters</p>",
                "<h3>CLUSTERS</h3><ul>",
            ]
            for name, count in sorted(cluster_counts.items(), key=lambda item: (-item[1], item[0]))[:12]:
                overview.append(f"<li>{html.escape(str(name))} — {count} memories</li>")
            overview.append("</ul><p>Select a sphere to inspect its content, source and related memories. Scroll to zoom; drag to rotate; right-drag to pan; double-click empty space to reset the view.</p>")
            self.detail_title.setText("MEMORY NETWORK OVERVIEW")
            self.detail_kind.setText("Live map of stored NEXUS knowledge")
            self.detail_text.setHtml("".join(overview))
        self.network_count.setText(f"{len(self._nodes)} NODES / {len(self._edges)} LINKS")
        if not self._nodes:
            self.note.setText("NO MEMORY RECORDS FOUND — THE NETWORK WILL APPEAR AS NEXUS LEARNS.")
        else:
            self.note.setText("SCROLL TO ZOOM  •  DRAG TO ROTATE  •  RIGHT-DRAG TO PAN  •  CLICK A MEMORY OR CONNECTION")
        self._search(self.search.text())

    def _filter(self, category):
        self.canvas.set_filter(category)

    def _focus_search_result(self):
        query = self.search.text().strip().lower()
        matches = [n for n in self._nodes if query and query in
                   (n["title"] + " " + n["content"] + " " + n["cluster"]).lower()]
        if not matches:
            self.note.setText("NO MATCHING MEMORIES FOUND.")
            return
        node = next((n for n in matches if self.canvas._shown(n)), None)
        if node is None:
            self.note.setText("MATCHING MEMORIES ARE HIDDEN BY THE CATEGORY FILTER.")
            return
        self.canvas.focus_on(node["id"])
        self._show_selected(node["id"])
        self.note.setText(f"FOCUSED: {node['title']}")

    def _search(self, query):
        self.canvas.set_query(query)
        matches = [n for n in self._nodes if query.strip().lower() in
                   (n["title"] + " " + n["content"] + " " + n["cluster"]).lower()]
        if query.strip():
            self.note.setText(f"{len(matches)} MATCHING MEMORIES — SELECT A HIGHLIGHTED NODE.")

    def _show_edge(self, edge):
        """Explain one association: both memories and the stored reason."""
        titles = {item["id"]: item["title"] for item in self._nodes}
        left = titles.get(edge["source"], edge["source"])
        right = titles.get(edge["target"], edge["target"])
        self.detail_title.setText("MEMORY CONNECTION")
        self.detail_kind.setText(f"Association strength: {round(edge['strength'] * 100)}%")
        self.detail_text.setHtml("".join([
            "<h3>CONNECTED MEMORIES</h3>",
            f"<p>{html.escape(left)}</p><p>{html.escape(right)}</p>",
            "<h3>WHY THEY ARE LINKED</h3>",
            f"<p>{html.escape(edge['reason'])}</p>",
            "<p>Connections are inferred from shared stored terms or metadata; "
            "they are not asserted as facts.</p>",
        ]))

    def _show_selected(self, node_id):
        node = next((item for item in self._nodes if item["id"] == node_id), None)
        if not node:
            self.detail_title.setText("SELECT A MEMORY NODE")
            self.detail_kind.setText("Choose a point in the network to inspect its context.")
            self.detail_text.clear()
            return
        self.detail_title.setText(node["title"])
        self.detail_kind.setText(f"{node['kind']}  •  {node['cluster']}")
        related = []
        for edge in self._edges:
            if edge["source"] == node_id:
                other = edge["target"]
            elif edge["target"] == node_id:
                other = edge["source"]
            else:
                continue
            match = next((item for item in self._nodes if item["id"] == other), None)
            if match:
                related.append((match["title"], edge["reason"]))
        import html
        parts = [
            "<h3>MEMORY CONTENT</h3>",
            f"<p>{html.escape(node['content'] or 'No content stored for this record.')}</p>",
            "<h3>CONTEXT</h3>",
            f"<p>{html.escape(node['meta'])}</p>",
            f"<p>Source: {html.escape(str(node['source'] or 'Not recorded'))}</p>",
            f"<p>Created: {html.escape(str(node['created'] or 'Not recorded'))}</p>",
            f"<p>Updated: {html.escape(str(node['updated'] or 'Not recorded'))}</p>",
            "<h3>CONNECTION BASIS</h3>",
            "<p>Connections are inferred from shared stored terms or metadata; they are not asserted as facts.</p>",
        ]
        if related:
            parts.append("<h3>RELATED MEMORIES</h3><ul>")
            for title, reason in related[:12]:
                parts.append(f"<li>{html.escape(title)}<br><small>{html.escape(reason)}</small></li>")
            parts.append("</ul>")
        self.detail_text.setHtml("".join(parts))
