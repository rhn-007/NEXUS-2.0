"""Persistent, safe user-defined movement gesture profiles for NEXUS.

Profiles map a recognised path to a fixed action identifier. They never store
or execute shell commands from the gesture definition.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import tempfile

from .trajectory import sequence_similarity


ALLOWED_ACTIONS = frozenset({"scroll_up", "scroll_down"})
_ALLOWED_DIRECTIONS = frozenset({"E", "SE", "S", "SW", "W", "NW", "N", "NE"})
_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _-]{0,39}$")


class GestureLibrary:
    def __init__(self, path, *, match_threshold: float = 0.78, ambiguity_margin: float = 0.08):
        if not 0.5 <= match_threshold <= 1.0:
            raise ValueError("match_threshold must be between 0.5 and 1.")
        if not 0.0 <= ambiguity_margin < 1.0:
            raise ValueError("ambiguity_margin must be between 0 and 1.")
        self.path = Path(path)
        self.match_threshold = float(match_threshold)
        self.ambiguity_margin = float(ambiguity_margin)

    @staticmethod
    def _validate_name(name):
        value = str(name or "").strip()
        if not _NAME_PATTERN.fullmatch(value):
            raise ValueError("Gesture name must be 1-40 letters, numbers, spaces, '_' or '-'.")
        return value

    @staticmethod
    def _validate_sequence(sequence):
        tokens = [item for item in str(sequence or "").split("-") if item]
        if not tokens or any(token not in _ALLOWED_DIRECTIONS for token in tokens):
            raise ValueError("Gesture sequence is empty or contains an unknown direction.")
        if len(tokens) > 32:
            raise ValueError("Gesture sequence is too long.")
        return "-".join(tokens)

    @staticmethod
    def _validate_action(action_id):
        action = str(action_id or "").strip()
        if action not in ALLOWED_ACTIONS:
            raise ValueError("Unsupported gesture action.")
        return action

    def list_profiles(self):
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        profiles = data.get("gestures", []) if isinstance(data, dict) else []
        if not isinstance(profiles, list):
            return []
        valid = []
        for item in profiles:
            try:
                valid.append({
                    "name": self._validate_name(item.get("name")),
                    "sequence": self._validate_sequence(item.get("sequence")),
                    "action_id": self._validate_action(item.get("action_id")),
                })
            except (AttributeError, TypeError, ValueError):
                continue
        return valid

    def _unrecognised_entries(self):
        """Raw entries this version cannot use; refuse to touch a corrupt file."""
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            entries = data.get("gestures", [])
            if not isinstance(entries, list):
                raise ValueError("'gestures' is not a list")
        except (OSError, ValueError, AttributeError) as error:
            raise ValueError(
                f"Gesture file is unreadable and was left unchanged: {self.path}"
            ) from error
        unknown = []
        for item in entries:
            try:
                self._validate_name(item.get("name"))
                self._validate_sequence(item.get("sequence"))
                self._validate_action(item.get("action_id"))
            except (AttributeError, TypeError, ValueError):
                unknown.append(item)
        return unknown

    def _save(self, profiles):
        profiles = list(profiles) + self._unrecognised_entries()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"version": 1, "gestures": profiles}, indent=2)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", dir=str(self.path.parent),
                delete=False, suffix=".tmp"
            ) as handle:
                temporary = Path(handle.name)
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink(missing_ok=True)

    def add(self, name, sequence, action_id):
        profile = {
            "name": self._validate_name(name),
            "sequence": self._validate_sequence(sequence),
            "action_id": self._validate_action(action_id),
        }
        profiles = self.list_profiles()
        if any(item["name"].casefold() == profile["name"].casefold() for item in profiles):
            raise ValueError("A gesture with that name already exists.")
        if any(item["sequence"] == profile["sequence"] for item in profiles):
            raise ValueError("That movement sequence is already assigned.")
        profiles.append(profile)
        self._save(profiles)
        return dict(profile)

    def update(self, name, *, new_name=None, sequence=None, action_id=None):
        profiles = self.list_profiles()
        index = next(
            (i for i, item in enumerate(profiles) if item["name"].casefold() == str(name).casefold()),
            None,
        )
        if index is None:
            raise KeyError("Gesture profile not found.")
        updated = dict(profiles[index])
        if new_name is not None:
            updated["name"] = self._validate_name(new_name)
        if sequence is not None:
            updated["sequence"] = self._validate_sequence(sequence)
        if action_id is not None:
            updated["action_id"] = self._validate_action(action_id)
        for i, item in enumerate(profiles):
            if i == index:
                continue
            if item["name"].casefold() == updated["name"].casefold():
                raise ValueError("A gesture with that name already exists.")
            if item["sequence"] == updated["sequence"]:
                raise ValueError("That movement sequence is already assigned.")
        profiles[index] = updated
        self._save(profiles)
        return dict(updated)

    def delete(self, name):
        profiles = self.list_profiles()
        remaining = [item for item in profiles if item["name"].casefold() != str(name).casefold()]
        if len(remaining) == len(profiles):
            return False
        self._save(remaining)
        return True

    def match(self, sequence):
        try:
            candidate = self._validate_sequence(sequence)
        except ValueError:
            return None
        scored = [
            (sequence_similarity(candidate, item["sequence"]), item)
            for item in self.list_profiles()
        ]
        scored.sort(key=lambda pair: pair[0], reverse=True)
        if not scored or scored[0][0] < self.match_threshold:
            return None
        if len(scored) > 1 and scored[0][0] - scored[1][0] < self.ambiguity_margin:
            return None
        result = dict(scored[0][1])
        result["similarity"] = scored[0][0]
        return result
