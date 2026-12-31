"""Unified memory access layer for NEXUS."""
import math


class MemoryStore:
    """Stable application-facing interface over the existing SQLite database."""

    PROCEDURAL_KEYS = {
        "preference", "learning_preference", "learning_approach",
        "learning_style", "study_method", "interaction_preference",
        "response_style", "workflow_preference"
    }

    def __init__(self, database):
        self.db = database

    @classmethod
    def category_for(cls, key, memory_type="fact"):
        if memory_type == "conversation":
            return "episodic"
        if memory_type == "procedure":
            return "procedural"
        if str(key or "").strip().casefold() in cls.PROCEDURAL_KEYS:
            return "procedural"
        return "semantic"

    @staticmethod
    def _validate(key, value, confidence):
        key = str(key or "").strip().casefold()
        value = str(value or "").strip()
        try:
            confidence = float(confidence)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("Memory confidence must be a number.")
        if not key or not value:
            raise ValueError("Memory key and value cannot be empty.")
        if not math.isfinite(confidence) or not 0.0 <= confidence <= 1.0:
            raise ValueError("Memory confidence must be between 0 and 1.")
        return key, value, confidence

    def create(
        self, key, value, category=None, provenance="user_statement",
        confidence=1.0, source_type="conversation", source_id=None,
        evidence=None, memory_type="fact"
    ):
        """Create or return an exact active duplicate."""
        key, value, confidence = self._validate(key, value, confidence)
        if not isinstance(memory_type, str) or memory_type not in {
            "fact", "procedure", "conversation"
        }:
            raise ValueError("Unsupported memory type.")
        category = (
            self.category_for(key, memory_type) if category is None else category
        )
        if not isinstance(category, str) or category not in {
            "semantic", "episodic", "procedural", "associative"
        }:
            raise ValueError("Unsupported memory category.")
        provenance = str(provenance or "").strip().lower()
        if provenance not in {"user_statement", "user_correction", "explicit",
                              "inferred", "legacy", "system_observation"}:
            raise ValueError("Unsupported memory provenance.")
        evidence = str(evidence).strip() if evidence is not None else None
        if evidence and len(evidence) > 2000:
            raise ValueError("Memory evidence cannot exceed 2000 characters.")

        cursor = self.db.connection.cursor()
        try:
            cursor.execute("""
                SELECT id FROM memories
                WHERE type = ? AND category = ? AND status = 'active'
                  AND LOWER(key) = LOWER(?) AND LOWER(value) = LOWER(?)
                ORDER BY id DESC LIMIT 1
            """, (memory_type, category, key, value))
            existing = cursor.fetchone()
            if existing:
                self.db.connection.commit()
                return int(existing["id"])
            cursor.execute("""
                INSERT INTO memories (
                    key, value, type, created_at, category, provenance,
                    confidence, source_type, source_id, evidence, status,
                    updated_at
                ) VALUES (?, ?, ?, datetime('now'), ?, ?, ?, ?, ?, ?, 'active',
                          datetime('now'))
            """, (
                key, value, memory_type, category, provenance, confidence,
                str(source_type or "unknown"), source_id, evidence
            ))
            memory_id = int(cursor.lastrowid)
            self.db.connection.commit()
            return memory_id
        except Exception:
            self.db.connection.rollback()
            raise

    def get(self, memory_id, include_inactive=False):
        query = "SELECT * FROM memories WHERE id = ?"
        if not include_inactive:
            query += " AND status = 'active'"
        row = self.db.connection.execute(query, (int(memory_id),)).fetchone()
        return dict(row) if row else None

    def search(self, query, categories=None, limit=30):
        """Search personal memory only; researched knowledge stays separate."""
        term = str(query or "").strip()
        if not term:
            return []
        limit = max(1, min(int(limit), 200))
        sql = """
            SELECT * FROM memories
            WHERE status = 'active'
              AND type IN ('fact', 'procedure', 'conversation')
              AND (key LIKE ? OR value LIKE ? OR evidence LIKE ?)
        """
        params = [f"%{term}%", f"%{term}%", f"%{term}%"]
        if categories is not None:
            if isinstance(categories, str):
                categories = [categories]
            try:
                selected = tuple(dict.fromkeys(str(item) for item in categories))
            except TypeError as exc:
                raise ValueError("Memory categories must be a string or iterable.") from exc
            if not selected:
                return []
            allowed = {"semantic", "episodic", "procedural", "associative"}
            if any(item not in allowed for item in selected):
                raise ValueError("Unsupported memory category filter.")
            sql += " AND category IN (" + ",".join("?" for _ in selected) + ")"
            params.extend(selected)
        sql += " ORDER BY confidence DESC, updated_at DESC, id DESC LIMIT ?"
        params.append(limit)
        return [dict(row) for row in self.db.connection.execute(sql, params).fetchall()]

    def correct(
        self, key, old_value, new_value, memory_type="fact",
        source_type=None, source_id=None, evidence=None, category=None
    ):
        """Supersede the old value and retain evidence for the correction."""
        old = str(old_value or "").strip()
        new = str(new_value or "").strip()
        if not old or not new:
            raise ValueError("Both old and replacement values are required.")
        if not isinstance(memory_type, str) or memory_type not in {
            "fact", "procedure", "conversation"
        }:
            raise ValueError("Unsupported memory type.")
        category = self.category_for(key, memory_type) if category is None else category
        if not isinstance(category, str) or category not in {
            "semantic", "episodic", "procedural", "associative"
        }:
            raise ValueError("Unsupported memory category.")
        if source_type is not None:
            source_type = str(source_type).strip() or None
        if evidence is not None:
            evidence = str(evidence).strip()
            if len(evidence) > 2000:
                raise ValueError("Memory evidence cannot exceed 2000 characters.")
        return self.db.replace_memory(
            key, old, new, memory_type, category=category,
            source_type=source_type, source_id=source_id, evidence=evidence
        )

    def delete(self, memory_id):
        cursor = self.db.connection.cursor()
        try:
            selected_id = int(memory_id)
            cursor.execute(
                "UPDATE memories SET superseded_by_id = NULL "
                "WHERE superseded_by_id = ?",
                (selected_id,)
            )
            cursor.execute("DELETE FROM memories WHERE id = ?", (selected_id,))
            deleted = cursor.rowcount > 0
            self.db.connection.commit()
            return deleted
        except Exception:
            self.db.connection.rollback()
            raise

    def delete_matching(self, key=None, value=None, memory_type="fact"):
        return self.db.delete_memories(
            key=key, value=value, memory_type=memory_type
        )

    def evidence(self, memory_id):
        record = self.get(memory_id, include_inactive=True)
        if not record:
            return None
        return {
            "memory_id": record["id"],
            "category": record["category"],
            "provenance": record["provenance"],
            "confidence": record["confidence"],
            "source_type": record["source_type"],
            "source_id": record["source_id"],
            "evidence": record["evidence"],
            "status": record["status"],
            "created_at": record["created_at"],
            "updated_at": record["updated_at"],
            "superseded_by_id": record["superseded_by_id"]
        }
