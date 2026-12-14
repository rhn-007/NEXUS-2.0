"""Interactive neural-memory workspace backed by NEXUS's existing SQLite records.

The graph is deliberately evidence-based: edges are created only when records
share explicit topic/tag metadata or meaningful terms. Such edges are labelled
as inferred associations in the detail panel; no memory content is fabricated.
"""
import hashlib
import math
import re
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QBrush, QFont, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import (
    QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QTextBrowser, QVBoxLayout, QWidget,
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

    # Deterministic cluster layout; the hash prevents the network reshuffling
    # every time the page is refreshed.
    cluster_names = sorted({node["cluster"] for node in nodes})
    cluster_centres = {}
    for index, name in enumerate(cluster_names):
        angle = -math.pi / 2 + (2 * math.pi * index / max(1, len(cluster_names)))
        cluster_centres[name] = (500 + 300 * math.cos(angle), 350 + 235 * math.sin(angle))
    grouped = {}
    for node in nodes:
        grouped.setdefault(node["cluster"], []).append(node)
    for name, members in grouped.items():
        cx, cy = cluster_centres[name]
        for index, node in enumerate(members):
            digest = hashlib.sha1(node["id"].encode("utf-8")).digest()
            jitter = int.from_bytes(digest[:2], "big") / 65535 * 0.22
            angle = index * 2.399963229728653 + jitter
            radius = 28 + 25 * math.sqrt(index + 1)
            node["x"] = cx + math.cos(angle) * radius
            node["y"] = cy + math.sin(angle) * radius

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
        self.scale = 0.78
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
        if self.selected_id:
            self._timer.start(50)

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def _animate(self):
        if not self.isVisible() or not self.selected_id:
            self._timer.stop()
            return
        self._phase = (self._phase + 0.09) % (2 * math.pi)
        self.update()

    def _point(self, node):
        base = min(self.width() / 1000.0, self.height() / 700.0)
        factor = base * self.scale
        cx, cy = self.width() / 2.0, self.height() / 2.0
        return QPointF(
            cx + (node["x"] - 500) * factor + self.offset.x(),
            cy + (node["y"] - 350) * factor + self.offset.y(),
        )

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
        painter.fillRect(self.rect(), QColor(3, 9, 22))
        # Quiet radial atmosphere, similar to the supplied neural-network reference.
        glow = QRadialGradient(self.width() * .52, self.height() * .48,
                               max(self.width(), self.height()) * .72)
        glow.setColorAt(0, QColor(10, 43, 88, 105))
        glow.setColorAt(1, QColor(2, 7, 18, 0))
        painter.fillRect(self.rect(), QBrush(glow))

        by_id = {node["id"]: node for node in self.nodes}
        active = self._neighbours(self.selected_id) if self.selected_id else set()
        for edge in self.edges:
            a, b = by_id.get(edge["source"]), by_id.get(edge["target"])
            if not a or not b or not self._shown(a) or not self._shown(b):
                continue
            selected_edge = self.selected_id in (edge["source"], edge["target"])
            dim = self.selected_id and not selected_edge
            color = QColor(255, 157, 57, 190) if selected_edge else QColor(45, 151, 226, 105)
            if dim:
                color.setAlpha(24)
            pen = QPen(color, 1.45 if selected_edge else 0.85)
            painter.setPen(pen)
            p1, p2 = self._point(a), self._point(b)
            painter.drawLine(p1, p2)
            if selected_edge:
                t = (self._phase / (2 * math.pi)) % 1.0
                pulse = p1 + (p2 - p1) * t
                painter.setPen(QPen(Qt.PenStyle.NoPen))
                painter.setBrush(QColor(255, 198, 112, 220))
                painter.drawEllipse(pulse, 2.2, 2.2)

        for node in self.nodes:
            if not self._shown(node):
                continue
            point = self._point(node)
            selected = node["id"] == self.selected_id
            hovered = node["id"] == self.hover_id
            matched = self._matches(node)
            neighbour = node["id"] in active
            if self.selected_id and not (selected or neighbour):
                alpha = 55
            else:
                alpha = 255 if matched else 65
            is_research = node["kind"] == "Research memory"
            is_fact = node["kind"] == "Personal fact"
            color = QColor(255, 166, 66) if selected or is_research else (
                QColor(91, 204, 255) if is_fact else QColor(54, 151, 255))
            radius = (7.0 if selected else 4.5 if hovered or neighbour else 3.0)
            color.setAlpha(alpha)
            painter.setPen(QPen(Qt.PenStyle.NoPen))
            painter.setBrush(color)
            painter.drawEllipse(point, radius, radius)
            if selected or hovered:
                halo = QColor(color)
                halo.setAlpha(50)
                painter.setBrush(halo)
                painter.drawEllipse(point, radius * 3.0, radius * 3.0)
            if self.scale > 0.95 or selected or hovered:
                painter.setPen(QColor(218, 233, 248, alpha))
                painter.setFont(QFont("Segoe UI", 8))
                painter.drawText(QPointF(point.x() + 9, point.y() - 7),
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
        toolbar.addWidget(self.search, 1)
        self.filter = QComboBox()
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
