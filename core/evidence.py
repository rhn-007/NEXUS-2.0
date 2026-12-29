"""
Keeps what tools actually returned, so an answer can be checked against it.

A figure or link in a final answer is "supported" only when it appears in
the request or in a tool result (allowing for rounding and "million"
style wording). This catches invented values; it cannot prove that a
retrieved value is correct or was used in the right place.
"""

import re


_SCALES = {"thousand": 1e3, "ten thousand": 1e4, "million": 1e6,
           "billion": 1e9, "trillion": 1e12, "\u4e07": 1e4, "\u5104": 1e8}
_NUMBER = re.compile(
    r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?"
    r"(?:\s*((?:ten thousand|thousand|million|billion|trillion)\b|\u4e07|\u5104))?",
    re.IGNORECASE,
)
_URL = re.compile(r"https?://[^\s<>\"'\])]+")
_LIST_MARKER = re.compile(r"(?m)^\s*\d+[.)]\s|\[(?:source\s*)?\d+\]", re.IGNORECASE)

# Conversion factors and tiny counts that need no source.
CONSTANTS = frozenset({0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 24, 30, 52, 60,
                       100, 365, 1000, 1024, 3600, 1e6, 1e9})


def numbers(text):
    """(value, tolerance) for each number written in the text."""
    cleaned = _LIST_MARKER.sub(" ", _URL.sub(" ", str(text or "")))
    # 1億2439万 is one number.
    cleaned = re.sub(
        r"(\d+)\s*\u5104\s*(\d[\d,]*)\s*\u4e07",
        lambda m: str(int(m[1]) * 10**8 + int(m[2].replace(",", "")) * 10**4) + " ",
        cleaned)
    found = []
    for whole, fraction, scale in _NUMBER.findall(cleaned):
        factor = _SCALES.get(scale.lower(), 1) if scale else 1
        value = float(whole.replace(",", "") + fraction) * factor
        places = len(fraction) - 1 if fraction else 0
        # Half a unit in the last written digit: 37.5 also matches 37.4999.
        found.append((value, 0.5 * 10 ** -places * factor))
    return found


def unsupported_numbers(text, sources):
    known = [value for source in sources for value, _ in numbers(source)]
    missing = []
    for value, tolerance in numbers(text):
        if value in CONSTANTS:
            continue
        if any(abs(value - item) <= tolerance + 1e-9 * abs(item) for item in known):
            continue
        missing.append(f"{value:.12g}")
    return list(dict.fromkeys(missing))


def percent_fractions(sources):
    """25% written in a source may appear in a calculation as 0.25."""
    found = []
    for source in sources:
        for value in re.findall(r"(\d+(?:\.\d+)?)\s*(?:%|percent\b|per cent\b)",
                                str(source), re.IGNORECASE):
            found.append(f"{float(value) / 100:.12f}")
    return found


def remove_unknown_links(text, sources):
    known = {url.rstrip(".,;:/") for source in sources for url in _URL.findall(str(source))}

    def check(match):
        url = match.group(0)
        if url.rstrip(".,;:/") in known:
            return url
        return "[link removed: not returned by any tool]"

    return _URL.sub(check, str(text or ""))
