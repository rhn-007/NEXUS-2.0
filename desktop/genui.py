"""Safe generative UI: validated component specs from model output (no Qt).

The model never produces code. It may write a fenced block like

    ```nexus-ui
    {"type": "table", "columns": ["Tech", "Speed"], "rows": [["A", "fast"]]}
    ```

(or {"components": [ ... ]} for several). This module parses it as JSON only,
checks every field against a schema from a fixed registry, limits sizes, and
returns plain dictionaries. A separate renderer (desktop/genui_render.py) turns
those into widgets. Anything unknown, oversized or malformed is dropped and
reported; the rest of the reply still shows, and a block that is not valid at
all falls back to its original text.

Adding a component type later means writing one validator and one renderer and
calling register(); nothing else changes.
"""

import json
import math
import re

FENCE = "nexus-ui"

MAX_COMPONENTS = 12
MAX_TEXT = 1500
MAX_LABEL = 120
MAX_ROWS = 50
MAX_COLUMNS = 12
MAX_ITEMS = 30
MAX_POINTS = 60
MAX_SERIES = 6
MAX_BLOCK_CHARS = 20000

TONES = ("info", "success", "warning", "error")
STATES = ("ok", "warn", "error", "off", "busy")
CHART_KINDS = ("bar", "line")

# What a button is allowed to do. The model can only pick from this list.
ACTIONS = {
    "ask": "send a follow-up question to NEXUS",
    "open_page": "open one of the NEXUS pages",
}
PAGES = ("home", "assistant", "research", "memory", "settings")


class ValidationError(ValueError):
    """A component spec does not match its schema."""


# ----------------------------------------------------------------------
# Field helpers
# ----------------------------------------------------------------------

def _text(value, field, limit=MAX_LABEL, required=False, default=""):
    if value is None or value == "":
        if required:
            raise ValidationError(f"{field} is required")
        return default
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValidationError(f"{field} must be text")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValidationError(f"{field} is not a valid number")
    return str(value).strip()[:limit]


def _number(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError(f"{field} must be a number")
    if not math.isfinite(value):
        raise ValidationError(f"{field} must be a finite number")
    return float(value)


def _choice(value, field, allowed, default):
    if value is None or value == "":
        return default
    value = str(value).strip().lower()
    if value not in allowed:
        raise ValidationError(f"{field} must be one of {', '.join(allowed)}")
    return value


def _list(value, field, limit, required=False):
    if value is None:
        if required:
            raise ValidationError(f"{field} is required")
        return []
    if not isinstance(value, list):
        raise ValidationError(f"{field} must be a list")
    if len(value) > limit:
        raise ValidationError(f"{field} has more than {limit} entries")
    return value


# ----------------------------------------------------------------------
# Component validators: raw dict -> clean dict
# ----------------------------------------------------------------------

def _card(raw):
    facts = []
    for fact in _list(raw.get("facts"), "facts", 12):
        if not isinstance(fact, dict):
            raise ValidationError("each fact must be an object")
        facts.append({"label": _text(fact.get("label"), "fact label", required=True),
                      "value": _text(fact.get("value"), "fact value", 200)})
    return {
        "type": "card",
        "title": _text(raw.get("title"), "title", required=True),
        "subtitle": _text(raw.get("subtitle"), "subtitle"),
        "body": _text(raw.get("body"), "body", MAX_TEXT),
        "tone": _choice(raw.get("tone"), "tone", TONES, "info"),
        "facts": facts,
    }


def _table(raw):
    columns = [_text(c, "column", 60, required=True)
               for c in _list(raw.get("columns"), "columns", MAX_COLUMNS, required=True)]
    if not columns:
        raise ValidationError("a table needs at least one column")
    rows = []
    for row in _list(raw.get("rows"), "rows", MAX_ROWS, required=True):
        if not isinstance(row, list):
            raise ValidationError("each row must be a list")
        if len(row) > len(columns):
            raise ValidationError("a row has more cells than columns")
        rows.append([_text(cell, "cell", 200) for cell in row]
                    + [""] * (len(columns) - len(row)))
    return {
        "type": "table",
        "title": _text(raw.get("title"), "title"),
        "columns": columns,
        "rows": rows,
        "sortable": bool(raw.get("sortable", True)),
    }


def _chart(raw):
    labels = [_text(x, "label", 60) for x in _list(raw.get("labels"), "labels", MAX_POINTS, required=True)]
    if not labels:
        raise ValidationError("a chart needs labels")
    series = []
    for item in _list(raw.get("series"), "series", MAX_SERIES, required=True):
        if not isinstance(item, dict):
            raise ValidationError("each series must be an object")
        values = [_number(v, "value") for v in _list(item.get("values"), "values", MAX_POINTS, required=True)]
        if len(values) != len(labels):
            raise ValidationError("a series must have one value per label")
        series.append({"name": _text(item.get("name"), "series name", 60), "values": values})
    if not series:
        raise ValidationError("a chart needs at least one series")
    return {
        "type": "chart",
        "kind": _choice(raw.get("kind"), "kind", CHART_KINDS, "bar"),
        "title": _text(raw.get("title"), "title"),
        "unit": _text(raw.get("unit"), "unit", 16),
        "labels": labels,
        "series": series,
    }


def _progress(raw):
    if raw.get("total") is not None:
        total = _number(raw.get("total"), "total")
        current = _number(raw.get("current", 0), "current")
        if total <= 0:
            raise ValidationError("total must be above zero")
        value = max(0.0, min(100.0, current * 100.0 / total))
    else:
        value = max(0.0, min(100.0, _number(raw.get("value"), "value")))
    return {
        "type": "progress",
        "label": _text(raw.get("label"), "label", required=True),
        "value": value,
        "detail": _text(raw.get("detail"), "detail", 200),
        "tone": _choice(raw.get("tone"), "tone", TONES, "info"),
    }


def _status(raw):
    items = []
    for item in _list(raw.get("items"), "items", MAX_ITEMS, required=True):
        if not isinstance(item, dict):
            raise ValidationError("each status item must be an object")
        items.append({
            "label": _text(item.get("label"), "label", required=True),
            "state": _choice(item.get("state"), "state", STATES, "off"),
            "detail": _text(item.get("detail"), "detail", 200),
        })
    if not items:
        raise ValidationError("a status panel needs items")
    return {"type": "status", "title": _text(raw.get("title"), "title"), "items": items}


def _list_component(raw):
    items = [_text(i, "item", 300, required=True)
             for i in _list(raw.get("items"), "items", MAX_ITEMS, required=True)]
    if not items:
        raise ValidationError("a list needs items")
    return {"type": "list", "title": _text(raw.get("title"), "title"),
            "ordered": bool(raw.get("ordered", False)), "items": items}


def _expandable(raw):
    items = [_text(i, "item", 300) for i in _list(raw.get("items"), "items", MAX_ITEMS)]
    body = _text(raw.get("body"), "body", MAX_TEXT)
    if not body and not items:
        raise ValidationError("an expandable section needs a body or items")
    return {"type": "expandable", "title": _text(raw.get("title"), "title", required=True),
            "body": body, "items": items, "expanded": bool(raw.get("expanded", False))}


def _button(raw):
    action = _choice(raw.get("action"), "action", tuple(ACTIONS), "")
    if not action:
        raise ValidationError("a button needs an action")
    payload = _text(raw.get("payload"), "payload", 300, required=True)
    if action == "open_page" and payload.lower() not in PAGES:
        raise ValidationError(f"open_page payload must be one of {', '.join(PAGES)}")
    return {"type": "button", "label": _text(raw.get("label"), "label", 60, required=True),
            "action": action, "payload": payload.lower() if action == "open_page" else payload}


# ----------------------------------------------------------------------
# Registry
# ----------------------------------------------------------------------

REGISTRY = {}


def register(type_name, validator):
    """Add a component type. The validator returns a clean dict or raises ValidationError."""
    REGISTRY[str(type_name)] = validator


for _name, _validator in (("card", _card), ("table", _table), ("chart", _chart),
                          ("progress", _progress), ("status", _status),
                          ("list", _list_component), ("expandable", _expandable),
                          ("button", _button)):
    register(_name, _validator)


def validate_component(raw):
    """Validate one component spec. Raises ValidationError."""
    if not isinstance(raw, dict):
        raise ValidationError("a component must be an object")
    kind = raw.get("type")
    validator = REGISTRY.get(kind) if isinstance(kind, str) else None
    if validator is None:
        raise ValidationError(f"unknown component type: {str(kind)[:40]!r}")
    return validator(raw)


def parse_block(source):
    """
    Parse the JSON inside one nexus-ui fence. Returns (components, problems):
    the valid components and a list of short problem descriptions.
    """
    if len(source) > MAX_BLOCK_CHARS:
        return [], ["the component block is too large"]
    try:
        data = json.loads(source)
    except ValueError as error:
        return [], [f"not valid JSON ({error})"]

    if isinstance(data, dict) and "components" in data:
        raw_items = data["components"]
        if not isinstance(raw_items, list):
            return [], ["components must be a list"]
    else:
        raw_items = [data]

    if len(raw_items) > MAX_COMPONENTS:
        return [], [f"more than {MAX_COMPONENTS} components"]

    components, problems = [], []
    for index, raw in enumerate(raw_items, start=1):
        try:
            components.append(validate_component(raw))
        except ValidationError as error:
            problems.append(f"component {index}: {error}")
        except Exception as error:      # a validator bug must never crash the UI
            problems.append(f"component {index}: {error.__class__.__name__}")
    return components, problems


# ----------------------------------------------------------------------
# Splitting a reply into text and components
# ----------------------------------------------------------------------

TEXT, COMPONENT, NOTICE, PENDING = "text", "component", "notice", "pending"

_OPEN = re.compile(r"^[ \t]*```[ \t]*" + re.escape(FENCE) + r"[ \t]*$", re.M)
_CLOSE = re.compile(r"^[ \t]*```[ \t]*$", re.M)


def parse_message(text):
    """
    Split a reply into an ordered list of segments:
      (TEXT, markdown) | (COMPONENT, clean dict) | (NOTICE, message)
      | (PENDING, "") for a component block that is still being written.
    Works on half-written text, so it can be used while streaming.
    """
    text = str(text or "")
    segments = []
    position = 0

    while True:
        opening = _OPEN.search(text, position)
        if not opening:
            break
        if opening.start() > position:
            segments.append((TEXT, text[position:opening.start()]))
        closing = _CLOSE.search(text, opening.end())
        if not closing:
            segments.append((PENDING, ""))
            return _tidy(segments)
        source = text[opening.end():closing.start()].strip()
        components, problems = parse_block(source)
        for component in components:
            segments.append((COMPONENT, component))
        if problems:
            if not components:
                # Nothing usable: show the original block as ordinary text.
                segments.append((TEXT, f"```json\n{source}\n```"))
            segments.append((NOTICE, "Some interface content could not be shown: "
                                     + "; ".join(problems[:3])))
        position = closing.end()

    if position < len(text):
        segments.append((TEXT, text[position:]))
    return _tidy(segments)


def _tidy(segments):
    return [s for s in segments if not (s[0] == TEXT and not s[1].strip())]


def strip_components(text):
    """The reply with nexus-ui blocks removed (for speech and plain-text copy)."""
    return "".join(s[1] for s in parse_message(text) if s[0] == TEXT).strip()


def has_components(segments):
    return any(kind == COMPONENT for kind, _ in segments)


def is_allowed_action(action, payload):
    """Final gate before a button does anything."""
    if action not in ACTIONS:
        return False
    if action == "open_page":
        return str(payload).lower() in PAGES
    return bool(str(payload).strip()) and len(str(payload)) <= 300
