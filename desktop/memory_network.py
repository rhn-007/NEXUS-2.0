"""Interactive neural-memory workspace backed by NEXUS's existing SQLite records.

The graph is deliberately evidence-based: edges are created only when records
share explicit topic/tag metadata or meaningful terms. Such edges are labelled
as inferred associations in the detail panel; no memory content is fabricated.
"""
import hashlib
import html
import math
import re
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QBrush, QFont, QPainter, QPen, QRadialGradient, QPainterPath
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


class MemoryNetworkCanvas(QWidget):
    """GPU-light custom-painted graph with zoom-to-cursor, pan and selection."""

    node_selected = None

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(420, 360)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.nodes = []
        self.edges = []
        self.visible_ids = None
        self.query = ""
        self.selected_id = None
        self.hover_id = None
        self.scale = 1.38
        self.offset = QPointF(0, 0)
        self._drag = None
        self._phase = 0.0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._animate)

    def set_graph(self, nodes, edges):
        self.nodes, self.edges = nodes, edges
        self.selected_id = self.selected_id if any(n["id"] == self.selected_id for n in nodes) else None
        self.update()

    def set_filter(self, category):
        self.visible_ids = None if category == "All" else {
            n["id"] for n in self.nodes
            if n["cluster"] == category or n["kind"] == category
        }
        self.update()

    def set_query(self, query):
        self.query = str(query or "").strip().lower()
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        self._timer.start(40)

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def _animate(self):
        if not self.isVisible():
            self._timer.stop()
            return
        self._phase = (self._phase + 0.055) % (2 * math.pi)
        self.update()

    def _camera_space(self, node):
        # Slow camera orbit exposes the volume from changing angles. The
        # underlying memory coordinates remain fixed and deterministic.
        yaw = 0.16 * math.sin(self._phase * 0.22)
        pitch = 0.10 * math.cos(self._phase * 0.18)
        x, y, z = float(node["x"]), float(node["y"]), float(node["z"])
        cy, sy = math.cos(yaw), math.sin(yaw)
        x, z = x * cy + z * sy, -x * sy + z * cy
        cp, sp = math.cos(pitch), math.sin(pitch)
        y, z = y * cp - z * sp, y * sp + z * cp
        return x, y, z

    def _perspective(self, node):
        _, _, depth = self._camera_space(node)
        return 980.0 / max(420.0, 1120.0 - depth)

    def _point(self, node):
        base = min(self.width() / 1000.0, self.height() / 700.0)
        x, y, _ = self._camera_space(node)
        factor = base * self.scale * self._perspective(node)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        return QPointF(
            cx + x * factor + self.offset.x(),
            cy + y * factor + self.offset.y(),
        )

    def _radius(self, node, selected=False, hovered=False, neighbour=False):
        perspective = self._perspective(node)
        base = 11.8 if selected else 9.0 if hovered or neighbour else 7.2
        return max(2.4, base * (0.72 + perspective * 0.38) * min(1.5, self.scale ** 0.18))

    def _shown(self, node):
        return self.visible_ids is None or node["id"] in self.visible_ids

    def _matches(self, node):
        return not self.query or self.query in (
            node["title"] + " " + node["content"] + " " + node["cluster"]
        ).lower()

    def _neighbours(self, node_id):
        result = set()
        for edge in self.edges:
            if edge["source"] == node_id:
                result.add(edge["target"])
            elif edge["target"] == node_id:
                result.add(edge["source"])
        return result

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.fillRect(self.rect(), QColor(2, 7, 18))

        # Deep blue atmospheric field and faint distant stars.
        glow = QRadialGradient(self.width() * .52, self.height() * .46,
                               max(self.width(), self.height()) * .78)
        glow.setColorAt(0, QColor(7, 48, 91, 145))
        glow.setColorAt(.55, QColor(4, 23, 49, 75))
        glow.setColorAt(1, QColor(1, 5, 14, 0))
        painter.fillRect(self.rect(), QBrush(glow))
        for index in range(54):
            x = (index * 173 + 37) % max(1, self.width())
            y = (index * 97 + 19) % max(1, self.height())
            alpha = 28 + int(18 * (0.5 + 0.5 * math.sin(self._phase + index)))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(73, 173, 232, alpha))
            painter.drawEllipse(QPointF(x, y), 1.0, 1.0)

        by_id = {node["id"]: node for node in self.nodes}
        active = self._neighbours(self.selected_id) if self.selected_id else set()

        # Soft spatial fields distinguish real memory clusters without adding fake nodes.
        cluster_points = {}
        for node in self.nodes:
            if self._shown(node):
                cluster_points.setdefault(node["cluster"], []).append(self._point(node))
        for cluster_name, points in cluster_points.items():
            if not points:
                continue
            centre = QPointF(
                sum(point.x() for point in points) / len(points),
                sum(point.y() for point in points) / len(points),
            )
            spread = max((math.hypot(point.x() - centre.x(), point.y() - centre.y()) for point in points), default=36.0)
            field_radius = max(42.0, min(150.0, spread + 34.0))
            hue = int(hashlib.sha1(str(cluster_name).encode("utf-8")).hexdigest()[:4], 16) % 360
            field_color = QColor.fromHsv(hue, 175, 245, 24)
            field = QRadialGradient(centre, field_radius)
            field.setColorAt(0.0, field_color)
            field.setColorAt(0.72, QColor(field_color.red(), field_color.green(), field_color.blue(), 8))
            field.setColorAt(1.0, QColor(field_color.red(), field_color.green(), field_color.blue(), 0))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(field))
            painter.drawEllipse(centre, field_radius, field_radius)

        # Draw distant edges first. Their endpoints stop at the spherical surfaces.
        for edge in self.edges:
            a, b = by_id.get(edge["source"]), by_id.get(edge["target"])
            if not a or not b or not self._shown(a) or not self._shown(b):
                continue
            selected_edge = self.selected_id in (edge["source"], edge["target"])
            dim = self.selected_id and not selected_edge
            p1, p2 = self._point(a), self._point(b)
            dx, dy = p2.x() - p1.x(), p2.y() - p1.y()
            length = max(1.0, math.hypot(dx, dy))
            ux, uy = dx / length, dy / length
            r1 = self._radius(a, selected=(a["id"] == self.selected_id))
            r2 = self._radius(b, selected=(b["id"] == self.selected_id))
            start = QPointF(p1.x() + ux * r1 * .82, p1.y() + uy * r1 * .82)
            end = QPointF(p2.x() - ux * r2 * .82, p2.y() - uy * r2 * .82)

            color = QColor(255, 157, 57, 205) if selected_edge else QColor(31, 166, 245, 125)
            if dim:
                color.setAlpha(17)
            # A gentle deterministic bow gives filaments an organic spatial
            # feel while preserving the exact endpoints on the memory spheres.
            bend_seed = hashlib.sha1((edge["source"] + edge["target"]).encode("utf-8")).digest()[0]
            bend = (bend_seed / 255.0 - 0.5) * min(22.0, length * 0.10)
            control = QPointF((start.x() + end.x()) * 0.5 - uy * bend,
                              (start.y() + end.y()) * 0.5 + ux * bend)
            filament = QPainterPath(start)
            filament.quadTo(control, end)

            # Soft filament halo followed by a crisp luminous core.
            halo = QColor(color)
            halo.setAlpha(max(5, color.alpha() // 3))
            painter.setPen(QPen(halo, 4.2 if selected_edge else 2.8, Qt.PenStyle.SolidLine,
                                Qt.PenCapStyle.RoundCap))
            painter.drawPath(filament)
            painter.setPen(QPen(color, 1.45 if selected_edge else .9,
                                Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawPath(filament)

            if not dim and length > 18:
                # A travelling light gives every real association a subtle pulse.
                phase = (self._phase / (2 * math.pi) + (len(edge["source"]) % 7) / 7.0) % 1.0
                pulse = QPointF(start.x() + (end.x() - start.x()) * phase,
                                start.y() + (end.y() - start.y()) * phase)
                particle_glow = QRadialGradient(pulse, 6.0)
                particle_glow.setColorAt(0, QColor(210, 245, 255, 210))
                particle_glow.setColorAt(1, QColor(45, 174, 255, 0))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QBrush(particle_glow))
                painter.drawEllipse(pulse, 6.0, 6.0)
                painter.setBrush(QColor(190, 237, 255, 225))
                painter.drawEllipse(pulse, 1.5, 1.5)

        # Spheres are painted back-to-front to strengthen the 3D depth cue.
        for node in sorted(self.nodes, key=lambda item: item.get("z", 0.0), reverse=True):
            if not self._shown(node):
                continue
            point = self._point(node)
            selected = node["id"] == self.selected_id
            hovered = node["id"] == self.hover_id
            neighbour = node["id"] in active
            matched = self._matches(node)
            if self.selected_id and not (selected or neighbour):
                alpha = 62
            else:
                alpha = 255 if matched else 72
            is_research = node["kind"] == "Research memory"
            is_fact = node["kind"] == "Personal fact"
            warm = selected or is_research
            core = QColor(255, 174, 75) if warm else (
                QColor(105, 224, 255) if is_fact else QColor(53, 166, 255))
            core.setAlpha(alpha)
            radius = self._radius(node, selected, hovered, neighbour)

            # Atmospheric outer glow.
            halo_radius = radius * (3.8 if selected else 3.0 if hovered or neighbour else 2.35)
            halo = QRadialGradient(point, halo_radius)
            halo_color = QColor(core)
            halo_color.setAlpha(int(alpha * (0.24 if selected or hovered else 0.14)))
            halo.setColorAt(0, halo_color)
            halo.setColorAt(.48, QColor(core.red(), core.green(), core.blue(),
                                        int(alpha * .055)))
            halo.setColorAt(1, QColor(core.red(), core.green(), core.blue(), 0))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(halo))
            painter.drawEllipse(point, halo_radius, halo_radius)

            # A radial gradient and specular highlight make each point read as a sphere.
            sphere_center = QPointF(point.x() - radius * .28, point.y() - radius * .34)
            sphere = QRadialGradient(sphere_center, radius * 1.85)
            if warm:
                sphere.setColorAt(0, QColor(255, 246, 220, alpha))
                sphere.setColorAt(.22, QColor(255, 190, 91, alpha))
                sphere.setColorAt(.66, QColor(255, 112, 25, alpha))
                sphere.setColorAt(1, QColor(104, 35, 15, alpha))
            else:
                sphere.setColorAt(0, QColor(235, 252, 255, alpha))
                sphere.setColorAt(.2, QColor(111, 225, 255, alpha))
                sphere.setColorAt(.62, QColor(18, 139, 245, alpha))
                sphere.setColorAt(1, QColor(5, 39, 112, alpha))
            painter.setBrush(QBrush(sphere))
            painter.setPen(QPen(QColor(core.red(), core.green(), core.blue(),
                                       min(220, alpha)), .7))
            painter.drawEllipse(point, radius, radius)

            # Small specular glint and selected-node orbit.
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, min(235, alpha)))
            painter.drawEllipse(QPointF(point.x() - radius * .32,
                                        point.y() - radius * .38),
                                max(1.0, radius * .17), max(1.0, radius * .17))
            if selected:
                ring_radius = radius * (1.75 + .08 * math.sin(self._phase * 1.7))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(QColor(255, 190, 103, 175), 1.15))
                painter.drawEllipse(point, ring_radius, ring_radius)

            if self.scale > 1.0 or selected or hovered:
                label_color = QColor(225, 240, 252, alpha)
                painter.setPen(label_color)
                painter.setFont(QFont("Segoe UI", 8 if not selected else 9))
                painter.drawText(QPointF(point.x() + radius + 5,
                                         point.y() - radius - 3),
                                 node["title"][:32])
        painter.end()

    def _hit(self, point):
        best, best_dist = None, 15.0
        for node in self.nodes:
            if not self._shown(node):
                continue
            p = self._point(node)
            distance = math.hypot(p.x() - point.x(), p.y() - point.y())
            if distance < best_dist:
                best, best_dist = node, distance
        return best

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag = (event.position().toPoint(), False)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        point = event.position().toPoint()
        if self._drag:
            origin, moved = self._drag
            delta = point - origin
            if moved or delta.manhattanLength() > 4:
                self.offset += QPointF(delta)
                self._drag = (point, True)
                self.update()
        else:
            hit = self._hit(point)
            new_id = hit["id"] if hit else None
            if new_id != self.hover_id:
                self.hover_id = new_id
                self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._drag:
            _, moved = self._drag
            self._drag = None
            if not moved:
                hit = self._hit(event.position().toPoint())
                self.selected_id = hit["id"] if hit else None
                self.node_selected = self.selected_id
                if self.selected_id:
                    self._timer.start(50)
                else:
                    self._timer.stop()
                self.update()
                self.parent()._show_selected(self.selected_id)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event):
        old = self.scale
        self.scale = max(0.35, min(3.2, self.scale * (1.15 if event.angleDelta().y() > 0 else 1 / 1.15)))
        cursor = event.position()
        ratio = self.scale / old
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
        self.note = QLabel("SCROLL TO ZOOM  •  DRAG TO PAN  •  SELECT A NODE TO EXPLORE")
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
            overview.append("</ul><p>Select a sphere to inspect its content, source and related memories. Scroll to zoom; drag to move through the network.</p>")
            self.detail_title.setText("MEMORY NETWORK OVERVIEW")
            self.detail_kind.setText("Live map of stored NEXUS knowledge")
            self.detail_text.setHtml("".join(overview))
        self.network_count.setText(f"{len(self._nodes)} NODES / {len(self._edges)} LINKS")
        if not self._nodes:
            self.note.setText("NO MEMORY RECORDS FOUND — THE NETWORK WILL APPEAR AS NEXUS LEARNS.")
        else:
            self.note.setText("SCROLL TO ZOOM  •  DRAG TO PAN  •  SELECT A NODE TO EXPLORE")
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
        node = matches[0]
        self.canvas.selected_id = node["id"]
        self.canvas._timer.start(50)
        base = min(self.canvas.width() / 1000.0, self.canvas.height() / 700.0)
        factor = base * self.canvas.scale
        self.canvas.offset = QPointF(
            -(node["x"] - 500) * factor,
            -(node["y"] - 350) * factor,
        )
        self.canvas.update()
        self._show_selected(node["id"])
        self.note.setText(f"FOCUSED: {node['title']}")

    def _search(self, query):
        self.canvas.set_query(query)
        matches = [n for n in self._nodes if query.strip().lower() in
                   (n["title"] + " " + n["content"] + " " + n["cluster"]).lower()]
        if query.strip():
            self.note.setText(f"{len(matches)} MATCHING MEMORIES — SELECT A HIGHLIGHTED NODE.")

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
